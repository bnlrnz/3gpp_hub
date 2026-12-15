import json
import os
import re
import sys
import time
from datetime import date
from pathlib import Path

import pytest
from werkzeug.exceptions import NotFound

from hub import analytics
from hub.analytics_spec import (
    ANIMATION_CHART_KEYS,
    STATIC_CHART_KEYS,
    artifact_caption,
    artifact_tags,
    get_recipe,
    public_recipes_for,
)
from hub.config import Analytics, AnalyticsTool, Auth, Config, Notify
from hub.web import create_app

SA3_SCRIPT = r"""
import os
import sys
from pathlib import Path

args = sys.argv[1:]


def opt(name, default=None):
    if name in args:
        return args[args.index(name) + 1]
    return default


if not args:
    raise SystemExit("missing command")

if opt("--variant") == "unclean":
    print("boom: unclean requested", file=sys.stderr)
    raise SystemExit(3)

command = args[0]
# Mirror upstream validation (gppstats.charts key sets, single is clean-only):
STATIC_KEYS = {"meetings", "meetings-positive", "spec", "wi", "scas", "delegate", "coop"}
ANIMATION_KEYS = STATIC_KEYS | {"type"}
if command == "animate":
    graph = args[1] if len(args) > 1 else ""
    if graph not in ANIMATION_KEYS:
        raise SystemExit(f"invalid graph choice: {graph}")
elif command == "plot":
    only = opt("--only", "") or ""
    unknown = {key for key in only.split(",") if key} - STATIC_KEYS
    if unknown:
        raise SystemExit(f"unknown chart(s): {', '.join(sorted(unknown))}")
elif command == "single" and "--variant" in args:
    raise SystemExit("unrecognized arguments: --variant")

if command == "animate":
    out = Path(opt("--output", "timeline.gif"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"GIF89a" + b"\x00" * 8)
    save = opt("--save-data")
    if save:
        Path(save).write_text("frame,value\n1,10\n")
elif command in ("plot", "single", "all"):
    out = Path(opt("--output-dir", "."))
    out.mkdir(parents=True, exist_ok=True)
    (out / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    (out / "chart.txt").write_text(
        "# chart_class: meetings\n"
        "# kind: static_chart\n"
        "# description: Total contributions per meeting.\n"
        "# image_file: chart.png\n"
        "# variant: clean\n"
        "# meetings_count: 3\n"
        "# meetings: A; B; C\n"
        "# ---\n"
        "Meeting,Count\nA,1\n"
    )
    (out / "data.csv").write_text("meeting,count\nSA3#1,10\n")
    (out / "notes.txt").write_text("hello analytics\n")
    if command == "all" and "--skip-countries" not in args:
        (out / "country_shares.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
        (out / "country_shares.txt").write_text(
            "# chart_class: country_shares\n"
            "# description: Delegate share by country.\n"
            "# image_file: country_shares.png\n"
            "# ---\n"
            "Country,Share\nDE,10\n"
        )
    nested = out / "nested"
    nested.mkdir(exist_ok=True)
    (nested / "detail.md").write_text("# detail\n")
elif command == "countries":
    if ("--start" in args) != ("--end" in args):
        print("error: --start and --end must be given together", file=sys.stderr)
        raise SystemExit(2)
    out = Path(opt("--output-dir", "."))
    out.mkdir(parents=True, exist_ok=True)
    (out / "country_shares.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    (out / "country_shares.txt").write_text(
        "# chart_class: country_shares\n"
        "# description: Delegate share by country.\n"
        "# image_file: country_shares.png\n"
        "# ---\n"
        "Country,Share\nDE,10\n"
    )
    (out / "country_attendance_timeline_f2f.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    (out / "country_shares_timeline_f2f.gif").write_bytes(b"GIF89a" + b"\x00" * 8)
    (out / "data_dir_env.txt").write_text(os.environ.get("GPPSTATS_DATA_DIR", ""))
else:
    raise SystemExit(f"unknown command {command}")
print("ok")
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def make_config(
    tmp_path: Path,
    *,
    kind: str = "sa3_stats",
    max_runs: int = 5,
    output_dir: Path | None = None,
    name: str | None = None,
) -> Config:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    _write(repo / "stats.py", SA3_SCRIPT)
    name = name or "SA3 contributions"
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    tool = AnalyticsTool(
        name=name,
        kind=kind,
        repo=repo,
        python=sys.executable,
        data_dir=repo,
        output_dir=output_dir,
        timeout=30,
    )
    return Config(
        server_host="127.0.0.1",
        server_port=8090,
        state_dir=state,
        apps=[],
        jobs={},
        notify=Notify(),
        analytics=Analytics(
            enabled=True,
            cache_dir=tmp_path / "cache",
            max_runs=max_runs,
            tools=[tool],
        ),
        auth=Auth(operator_token="secret"),
    )


def login(client):
    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "csrf"
    return {"X-CSRF-Token": "csrf"}


def run_path(config: Config, slug: str, run_id: str) -> Path:
    return Path(config.analytics.cache_dir) / slug / "runs" / run_id


PLOT_PARAMS = {
    "charts": ["meetings"],
    "variant": "clean",
    "source": "bsi",
    "top": 5,
    "dpi": 144,
    "figsize": "10x6",
    "data": True,
}


def test_run_now_creates_manifest_and_artifacts(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)

    assert manifest["status"] == "ok", manifest.get("error")
    assert manifest["tool_slug"] == slug
    assert manifest["tool_name"] == "SA3 contributions"
    assert manifest["recipe"] == "sa3.plot"
    assert manifest["params"]["charts"] == ["meetings"]
    assert manifest["params"]["dpi"] == 144
    assert manifest["created_at"] and manifest["finished_at"]
    assert manifest["duration_s"] is not None

    run_dir = run_path(config, slug, manifest["id"])
    assert (run_dir / "manifest.json").is_file()
    assert re.fullmatch(r"[0-9a-f]{8}", manifest["id"])

    command = manifest["command"]
    assert command[1] == "stats.py"
    assert command[2] == "plot"
    assert command[command.index("--only") + 1] == "meetings"
    assert command[command.index("--data-dir") + 1] == str(config.analytics.tools[0].repo)
    assert command[command.index("--output-dir") + 1] == str(run_dir / "artifacts")

    kinds = {artifact["path"]: artifact["kind"] for artifact in manifest["artifacts"]}
    # chart.txt is a sidecar of chart.png, not a standalone artifact.
    assert kinds == {
        "chart.png": "image",
        "data.csv": "table",
        "notes.txt": "text",
        "nested/detail.md": "text",
    }
    assert all(artifact["size"] > 0 for artifact in manifest["artifacts"])
    assert all(artifact["caption"] for artifact in manifest["artifacts"])
    chart = next(a for a in manifest["artifacts"] if a["path"] == "chart.png")
    assert chart["sidecar"] == {"name": "chart.txt", "path": "chart.txt"}
    assert chart["description"] == "Total contributions per meeting."
    assert chart["meta"]["variant"] == "clean"
    assert chart["meta"]["meetings_count"] == "3"
    assert "meetings" not in chart["meta"]  # long list dropped from the manifest
    assert chart["image_class"] == "meetings"  # refined from chart_class header

    assert analytics.get_run(config, slug, manifest["id"])["id"] == manifest["id"]
    assert analytics.get_run(config, slug, "../escape") is None
    runs = analytics.list_runs(config, tool_slug=slug)
    assert [run["id"] for run in runs] == [manifest["id"]]


def test_rerun_same_params_overwrites_same_run_dir(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    first = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    run_dir = run_path(config, slug, first["id"])
    stale = run_dir / "artifacts" / "stale.png"
    stale.write_bytes(b"\x89PNG")

    second = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)

    # Deterministic id (params hash, no timestamp): same dir, overwritten.
    assert second["id"] == first["id"]
    assert not stale.exists()
    runs_dir = run_dir.parent
    assert [p.name for p in runs_dir.iterdir() if p.is_dir()] == [first["id"]]
    assert analytics.get_run(config, slug, first["id"])["id"] == first["id"]


def test_run_streams_output_log_and_status_reports_progress(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    run_dir = run_path(config, slug, manifest["id"])
    # Subprocess output was streamed to output.log during the run.
    assert (run_dir / "output.log").read_text().strip() == "ok"
    assert manifest["status"] == "ok", manifest.get("error")

    # Simulate a still-running run: status reports the streamed tail and
    # how many artifact files exist so far.
    stored = json.loads((run_dir / "manifest.json").read_text())
    stored["status"] = "running"
    (run_dir / "manifest.json").write_text(json.dumps(stored))
    (run_dir / "output.log").write_text("rendering meetings\nwriting spec chart\n")
    (run_dir / "artifacts" / "extra.png").write_bytes(b"\x89PNG")
    client = create_app(config).test_client()
    payload = client.get(f"/analytics/status/{slug}/{manifest['id']}").get_json()
    assert payload["status"] == "running"
    assert payload["output_tail"].endswith("writing spec chart\n")
    assert payload["artifacts_sofar"] >= 2  # chart.png + data.csv/notes + extra


def test_failed_run_records_output_tail(tmp_path):
    config = make_config(tmp_path)
    manifest = analytics.run_now(
        config,
        "sa3-contributions",
        "sa3.plot",
        {"charts": ["meetings"], "variant": "unclean"},
    )
    assert manifest["status"] == "failed"
    assert "exited with 3" in manifest["error"]
    assert "boom: unclean requested" in manifest["error"]


def test_parameter_validation_rejects_bad_values(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"

    with pytest.raises(ValueError, match="charts"):
        analytics.run_now(config, slug, "sa3.plot", {"charts": ["bogus"]})
    with pytest.raises(ValueError, match="dpi"):
        analytics.run_now(config, slug, "sa3.plot", {**PLOT_PARAMS, "dpi": 1000})
    with pytest.raises(ValueError, match="variant"):
        analytics.run_now(config, slug, "sa3.plot", {**PLOT_PARAMS, "variant": "sideways"})
    with pytest.raises(ValueError, match="unknown recipe"):
        analytics.run_now(config, slug, "sa3.nope", {})
    with pytest.raises(ValueError, match="already running|not available|unknown"):
        analytics.run_now(config, "no-such-tool", "sa3.plot", {})

    recipe = get_recipe("sa3.plot")
    validated = analytics.validate_params(recipe, {"dpi": "144", "charts": "meetings,spec"})
    assert validated["dpi"] == 144
    assert validated["charts"] == ["meetings", "spec"]
    assert validated["variant"] == "both"

    with pytest.raises(ValueError):
        analytics.validate_params(get_recipe("sa3.animate"), {"last": 5, "from": "SA3#1"})


def test_max_runs_cleanup(tmp_path):
    # Distinct graphs produce distinct counterpart keys, so the max_runs
    # cap (not counterpart pruning) is what drops the oldest run here.
    config = make_config(tmp_path, max_runs=2)
    slug = "sa3-contributions"
    for graph in ("meetings", "spec", "wi"):
        manifest = analytics.run_now(
            config, slug, "sa3.animate", {"graph": graph}
        )
        assert manifest["status"] == "ok", manifest.get("error")

    runs_dir = Path(config.analytics.cache_dir) / slug / "runs"
    assert len([path for path in runs_dir.iterdir() if path.is_dir()]) == 2
    runs = analytics.list_runs(config, limit=10)
    assert len(runs) == 2
    assert [run["params"]["graph"] for run in runs] == ["wi", "spec"]


def test_counterpart_key_groups_clean_and_unclean():
    key = analytics._counterpart_key
    assert key("meetings_clean.png") == key("meetings_unclean.png") == key("meetings.png")
    assert key("meetings_timeline.gif") != key("meetings_clean.png")
    assert key("nested/meetings_clean.png") != key("meetings_clean.png")


def test_new_run_overwrites_older_counterparts(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    first = analytics.run_now(config, slug, "sa3.all", {})
    assert first["status"] == "ok", first.get("error")
    first_dir = run_path(config, slug, first["id"]) / "artifacts"
    assert (first_dir / "chart.png").is_file()
    assert (first_dir / "country_shares.png").is_file()

    # Different params -> different run, but the fake tool writes the same
    # filenames, so chart.png/data.csv/... are counterparts of the first run.
    second = analytics.run_now(config, slug, "sa3.plot", {**PLOT_PARAMS, "top": 9})
    assert second["status"] == "ok", second.get("error")
    assert second["id"] != first["id"]

    # Counterparts (and the pruned image's sidecar) are gone from disk and
    # from the older run's manifest; non-counterparts survive.
    assert not (first_dir / "chart.png").exists()
    assert not (first_dir / "chart.txt").exists()
    assert not (first_dir / "data.csv").exists()
    assert (first_dir / "country_shares.png").is_file()
    assert (first_dir / "country_shares.txt").is_file()
    stored = analytics.get_run(config, slug, first["id"])
    assert [a["path"] for a in stored["artifacts"]] == ["country_shares.png"]

    # No duplicate chart.png remains anywhere in the cache listing.
    paths = [
        a["path"]
        for run in analytics.list_runs(config, limit=10)
        for a in run["artifacts"]
    ]
    assert paths.count("chart.png") == 1


def test_new_run_deletes_emptied_older_run_and_failed_run_prunes_nothing(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    first = analytics.run_now(config, slug, "sa3.plot", {**PLOT_PARAMS, "top": 1})
    first_dir = run_path(config, slug, first["id"])

    # A failed run must not delete the older run's good images.
    failed = analytics.run_now(
        config, slug, "sa3.plot", {"charts": ["meetings"], "variant": "unclean"}
    )
    assert failed["status"] == "failed"
    assert (first_dir / "artifacts" / "chart.png").is_file()
    assert analytics.get_run(config, slug, first["id"]) is not None

    # A successful run whose artifacts are all counterparts empties the
    # older run, which is then deleted entirely.
    second = analytics.run_now(config, slug, "sa3.plot", {**PLOT_PARAMS, "top": 2})
    assert second["status"] == "ok", second.get("error")
    assert not first_dir.exists()
    assert analytics.get_run(config, slug, first["id"]) is None


def test_import_existing_copies_newest_files_and_manifest(tmp_path):
    output = tmp_path / "out"
    (output / "nested").mkdir(parents=True)
    (output / ".hidden").mkdir()
    (output / "latest.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (output / "latest.txt").write_text(
        "# chart_class: spec\n"
        "# description: Contributions per specification.\n"
        "# image_file: latest.png\n"
        "# variant: unclean\n"
        "# ---\n"
        "Spec,Count\n33.501,4\n"
    )
    (output / "nested" / "table.csv").write_text("a,b\n1,2\n")
    (output / ".hidden" / "secret.txt").write_text("hidden")
    (output / "old.txt").write_text("old")
    (output / "stats.py").write_text("print('not an artifact')")
    (output / "meetings.toml").write_text("[meetings]\n")
    old = time.time() - 1000
    os.utime(output / "old.txt", (old, old))

    config = make_config(tmp_path, output_dir=output)
    slug = "sa3-contributions"
    assert analytics.import_existing(config, slug) == 3

    imported = Path(config.analytics.cache_dir) / slug / "imported"
    assert (imported / "latest.png").is_file()
    assert (imported / "latest.txt").is_file()  # sidecar file is kept for download
    assert (imported / "nested" / "table.csv").is_file()
    assert not (imported / ".hidden").exists()

    manifest = json.loads((imported / "manifest.json").read_text())
    assert manifest["tool_slug"] == slug
    assert manifest["kind"] == "sa3_stats"
    paths = {artifact["path"] for artifact in manifest["artifacts"]}
    assert paths == {"latest.png", "nested/table.csv", "old.txt"}  # latest.txt paired
    latest = next(a for a in manifest["artifacts"] if a["path"] == "latest.png")
    assert latest["sidecar"] == {"name": "latest.txt", "path": "latest.txt"}
    assert latest["description"] == "Contributions per specification."
    assert latest["meta"]["variant"] == "unclean"
    assert latest["image_class"] == "spec"
    assert all(artifact["mtime"] for artifact in manifest["artifacts"])
    assert {artifact["kind"] for artifact in manifest["artifacts"]} == {"image", "table", "text"}

    imported_runs = analytics.list_imported(config, tool_slug=slug)
    assert len(imported_runs) == 1
    assert imported_runs[0]["imported"] is True
    assert len(imported_runs[0]["artifacts"]) == 3

    app = create_app(config)
    client = app.test_client()
    response = client.get(f"/analytics/artifact/{slug}/imported/latest.png")
    assert response.status_code == 200
    assert response.data.startswith(b"\x89PNG")

    # A second scan is stable, and stale files are removed.
    assert analytics.import_existing(config, slug) == 3
    (output / "latest.png").unlink()
    (output / "latest.txt").unlink()
    assert analytics.import_existing(config, slug) == 2
    assert not (imported / "latest.png").exists()
    manifest = json.loads((imported / "manifest.json").read_text())
    assert "latest.png" not in {artifact["path"] for artifact in manifest["artifacts"]}


def _artifact(name, kind="image", variant=None):
    item = {"name": name, "path": name, "kind": kind}
    if variant:
        item["meta"] = {"variant": variant}
    return item


def test_dedupe_merged_artifacts_generated_vs_imported():
    # Newest (generated) run first: its clean+unclean pair and data.csv win;
    # the imported copy of the same charts is dropped, its unique file kept.
    generated = {
        "tool_slug": "sa3-contributions", "id": "gen1", "status": "ok",
        "artifacts": [
            _artifact("chart.png"),
            _artifact("unclean_chart.png"),
            _artifact("data.csv", kind="table"),
        ],
    }
    imported = {
        "tool_slug": "sa3-contributions", "id": "imported", "status": "ok",
        "imported": True,
        "artifacts": [
            _artifact("chart.png"),
            _artifact("unclean_chart.png"),
            _artifact("data.csv", kind="table"),
            _artifact("only_imported.png"),
        ],
    }
    emptied = {
        "tool_slug": "sa3-contributions", "id": "old1", "status": "ok",
        "artifacts": [_artifact("chart.png")],
    }
    running = {
        "tool_slug": "sa3-contributions", "id": "run1", "status": "running",
        "artifacts": [],
    }
    merged = analytics._dedupe_merged_artifacts([generated, imported, emptied, running])
    by_id = {run["id"]: [a["path"] for a in run["artifacts"]] for run in merged}
    assert by_id["gen1"] == ["chart.png", "unclean_chart.png", "data.csv"]
    assert by_id["imported"] == ["only_imported.png"]
    assert "old1" not in by_id  # emptied completed run dropped
    assert by_id["run1"] == []  # running run kept for polling


def test_merged_runs_dedupes_imported_against_generated(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    (output / "chart.png").write_bytes(b"imported")
    (output / "unclean_chart.png").write_bytes(b"imported-unclean")
    (output / "data.csv").write_text("a,b\n1,2\n")
    old = time.time() - 1000
    for path in output.iterdir():
        os.utime(path, (old, old))
    config = make_config(tmp_path, output_dir=output)
    slug = "sa3-contributions"
    assert analytics.import_existing(config, slug) == 3
    analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)

    merged = analytics._merged_runs(config, tool_slug=slug)
    paths = [a["path"] for run in merged for a in run["artifacts"]]
    assert paths.count("chart.png") == 1
    assert paths.count("data.csv") == 1
    # No generated unclean variant exists, so the imported one survives.
    assert paths.count("unclean_chart.png") == 1
    views = analytics.latest_views(config, limit=20)
    view_names = [v["artifact"]["path"] for v in views]
    assert view_names.count("chart.png") == 1


def test_import_existing_caps_file_count(tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    for index in range(205):
        (output / f"chart_{index:03d}.png").write_bytes(b"x")
    config = make_config(tmp_path, output_dir=output)
    slug = "sa3-contributions"
    assert analytics.import_existing(config, slug) == 200
    manifest = json.loads(
        (Path(config.analytics.cache_dir) / slug / "imported" / "manifest.json").read_text()
    )
    assert len(manifest["artifacts"]) == 200


def test_build_command_maps_animate_and_plot_flags(tmp_path):
    config = make_config(tmp_path)
    tool = config.analytics.tools[0]
    out = tmp_path / "artifacts"

    recipe = get_recipe("sa3.animate")
    params = analytics.validate_params(
        recipe,
        {
            "graph": "spec",
            "variant": "unclean",
            "from": "SA3#1",
            "to": "SA3#5",
            "step": 2,
            "mode": "single",
            "top": 3,
            "sort": "name",
            "scale": "frame",
            "fps": 2.5,
            "frame_duration": 4.0,
            "hold_last": 1.5,
            "hold_first": 0.5,
            "dpi": 96,
            "figsize": "8x5",
            "no_loop": True,
            "no_labels": True,
            "title": "Custom",
            "save_data": True,
        },
    )
    argv = analytics.build_command(tool, recipe, params, out)
    assert argv[2] == "animate"
    assert "spec" in argv
    assert argv.index("spec") < argv.index("--variant")
    assert argv[argv.index("--from") + 1] == "SA3#1"
    assert argv[argv.index("--to") + 1] == "SA3#5"
    assert argv[argv.index("--fps") + 1] == "2.5"
    assert "--frame-duration" not in argv
    assert argv[argv.index("--output") + 1] == str(out / "spec_timeline.gif")
    assert argv[argv.index("--save-data") + 1] == str(out / "spec_timeline.csv")
    assert "--no-loop" in argv and "--no-labels" in argv
    assert argv[argv.index("--title") + 1] == "Custom"

    plot = get_recipe("sa3.plot")
    plot_params = analytics.validate_params(plot, {**PLOT_PARAMS, "data": False})
    argv = analytics.build_command(tool, plot, plot_params, out)
    assert "--no-data" in argv
    assert argv[argv.index("--variant") + 1] == "clean"
    assert argv[argv.index("--dpi") + 1] == "144"
    assert argv[argv.index("--figsize") + 1] == "10x6"
    assert argv[argv.index("--top") + 1] == "5"

    assert analytics.artifact_kind("preview.SVG") == "image"
    assert analytics.artifact_kind("rows.tsv") == "table"
    assert analytics.artifact_kind("run.log") == "text"
    assert analytics.artifact_kind("network.gexf") == "graph"
    assert analytics.artifact_kind("archive.bin") == "other"


def test_meeting_and_file_choices(tmp_path):
    config = make_config(tmp_path)
    tool = config.analytics.tools[0]
    _write(
        tool.data_dir / "meetings.toml",
        'meetings = [{ file = "TDoc_List_Meeting_SA3#1.xlsx", '
        'label = "SA3#1", date = "2025-01-01" }]',
    )
    _write(tool.data_dir / "TDoc_List_Meeting_SA3#1.xlsx", "x")

    recipes = public_recipes_for("sa3_stats", tool)
    animate = next(recipe for recipe in recipes if recipe["id"] == "sa3.animate")
    source = next(param for param in animate["params"] if param["name"] == "from")
    assert source["type"] == "meeting"
    assert source["choices"] == [{"value": "SA3#1", "label": "SA3#1 (2025-01-01)"}]

    single = next(recipe for recipe in recipes if recipe["id"] == "sa3.single")
    file_param = next(param for param in single["params"] if param["name"] == "file")
    assert file_param["choices"] == [
        {"value": "TDoc_List_Meeting_SA3#1.xlsx", "label": "TDoc_List_Meeting_SA3#1.xlsx"}
    ]

    (tool.data_dir / "meetings.toml").unlink()
    recipes = public_recipes_for("sa3_stats", tool)
    animate = next(recipe for recipe in recipes if recipe["id"] == "sa3.animate")
    source = next(param for param in animate["params"] if param["name"] == "from")
    assert source["type"] == "text"


def test_generate_requires_operator(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    response = client.post(
        "/analytics/generate",
        data={"tool": "sa3-contributions", "recipe": "sa3.plot"},
    )
    assert response.status_code == 403
    assert "operator" in response.get_json()["error"]


def test_generate_status_and_artifact_routes(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    app = create_app(config)
    client = app.test_client()
    headers = login(client)

    response = client.post(
        "/analytics/generate",
        headers=headers,
        data={
            "tool": slug,
            "recipe": "sa3.plot",
            "param_charts": ["meetings"],
            "param_variant": "clean",
            "param_data": "true",
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    run = response.get_json()["run"]
    run_id = run["id"]

    manifest = None
    for _ in range(200):
        status = client.get(f"/analytics/status/{slug}/{run_id}")
        assert status.status_code == 200
        manifest = status.get_json()
        if manifest["status"] != "running":
            break
        time.sleep(0.05)
    assert manifest is not None
    assert manifest["status"] == "ok", manifest.get("error")

    artifact = client.get(f"/analytics/artifact/{slug}/{run_id}/chart.png")
    assert artifact.status_code == 200
    assert artifact.data.startswith(b"\x89PNG")

    items = client.get("/analytics/runs").get_json()
    assert any(item["id"] == run_id for item in items)

    page = client.get("/analytics")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    match = re.search(
        r'<script type="application/json" id="analytics-data">(.*?)</script>',
        body,
        re.S,
    )
    assert match
    payload = json.loads(match.group(1))
    assert payload["tools"][0]["slug"] == slug
    assert payload["tools"][0]["recipes"][0]["id"] == "sa3.plot"


def test_generate_rejects_bad_params_and_busy_tool(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    client = create_app(config).test_client()
    headers = login(client)

    response = client.post(
        "/analytics/generate",
        headers=headers,
        data={"tool": slug, "recipe": "sa3.plot", "param_charts": ["nope"]},
    )
    assert response.status_code == 400
    assert "invalid choice" in response.get_json()["error"]

    lock = analytics._lock_for(slug)
    assert lock.acquire(blocking=False)
    try:
        response = client.post(
            "/analytics/generate",
            headers=headers,
            data={"tool": slug, "recipe": "sa3.plot", "param_charts": ["meetings"]},
        )
        assert response.status_code == 409
        assert "already running" in response.get_json()["error"]
    finally:
        lock.release()


def test_artifact_path_traversal_is_rejected(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    app = create_app(config)
    client = app.test_client()

    response = client.get(f"/analytics/artifact/{slug}/{manifest['id']}/..%2Fmanifest.json")
    assert response.status_code == 404

    with app.test_request_context():
        with pytest.raises(NotFound):
            analytics.artifact_response(config, slug, manifest["id"], "../manifest.json")
        with pytest.raises(NotFound):
            analytics.artifact_response(config, slug, "..", "manifest.json")
        with pytest.raises(NotFound):
            analytics.artifact_response(config, slug, manifest["id"], "/etc/passwd")


def test_artifact_captions_cover_every_image_class():
    # Every SA3 chart class has a dedicated caption, including its
    # clean/unclean variants and timeline animations.
    for key in STATIC_CHART_KEYS:
        class_id, caption = artifact_caption(f"{key}.png", "image")
        assert class_id == key, key
        assert caption
        assert artifact_caption(f"{key}_clean.png", "image")[0] == key
    for key in ANIMATION_CHART_KEYS:
        assert artifact_caption(f"{key}_timeline.gif", "image")[0] == key

    # Recipes must only offer keys the current upstream CLI accepts:
    # plot rejects unknown --only keys, animate rejects unknown graphs,
    # and single has no --variant flag (clean only).
    plot = get_recipe("sa3.plot")
    plot_charts = next(p for p in plot["params"] if p["name"] == "charts")
    assert {c["value"] if isinstance(c, dict) else c for c in plot_charts["choices"]} == set(
        STATIC_CHART_KEYS
    )
    animate = get_recipe("sa3.animate")
    graph = next(p for p in animate["params"] if p["name"] == "graph")
    assert {c["value"] if isinstance(c, dict) else c for c in graph["choices"]} == set(
        ANIMATION_CHART_KEYS
    )
    single = get_recipe("sa3.single")
    assert all(p["name"] != "variant" for p in single["params"])

    # Attendance/country + contribution classes (via sa3.all) and fallbacks.
    from hub.analytics_spec import RECIPES

    assert {recipe["kind"] for recipe in RECIPES} == {"sa3_stats"}
    assert not any(recipe["id"].startswith("gpp.") for recipe in RECIPES)
    for chart_class in [
        "country_pie",
        "roles_pie",
        "country_timeline",
        "animated_pie",
        "group_bridges_heatmap",
        "org_lift_heatmap",
        "country_contributions",
        "country_leverage",
        "country_outcomes",
        "company_outcomes",
        "contribution_concentration",
        "host_effect",
        "negative_host_effect",
        "negative_host_effect_all",
        "negative_host_effect_all_by_year",
        "company_efficiency",
        "country_spec_heatmap",
        "company_spec_heatmap",
        "country_wi_heatmap",
        "company_wi_heatmap",
        "country_cooperation",
        "company_cooperation",
        "presence_effect",
        "single-wi",
        "single-agenda",
    ]:
        class_id, caption = artifact_caption(chart_class, "image")
        assert caption and class_id != "image", chart_class
    # Per-year negative-host-effect files canonicalise to the by-year class
    # (any 4-digit year), while the pooled chart keeps its own class.
    assert artifact_caption(
        "negative_host_effect_all_2025.png", "image"
    )[0] == "negative-host-effect-all-by-year"
    assert artifact_caption(
        "negative_host_effect_all_2016.png", "image"
    )[0] == "negative-host-effect-all-by-year"
    assert artifact_caption(
        "negative_host_effect_all.png", "image"
    )[0] == "negative-host-effect-all"
    assert artifact_caption("negative_host_effect.png", "image")[0] == (
        "negative-host-effect"
    )
    # The whole family is browseable under Attendance (incl. legacy stored
    # class ids that still carry the year), not just the Static form tag.
    for name, class_id in [
        ("negative_host_effect.png", "negative-host-effect"),
        ("negative_host_effect_all.png", "negative-host-effect-all"),
        ("negative_host_effect_all_2025.png", "negative-host-effect-all-by-year"),
        ("negative_host_effect_all_2025.png", "negative-host-effect-all-2025"),
    ]:
        tags = artifact_tags(name, "image", class_id)
        assert "attendance" in tags and "static" in tags, (name, class_id, tags)
    assert artifact_caption("pies.png", "image")[0] == "pies"
    assert artifact_caption("country_series.csv", "table")[0] == "country-series"
    assert artifact_caption("person_edges.csv", "table")[0] == "edges"
    assert artifact_caption("something_new.png", "image")[0] == "image"
    assert artifact_caption("graph.gexf", "graph")[0] == "graph"
    assert artifact_caption("archive.bin", "other")[0] == "other"
    for name, kind in [
        ("pies.png", "image"),
        ("hhi.csv", "table"),
        ("notes.txt", "text"),
        ("mystery.bin", "other"),
    ]:
        assert artifact_caption(name, kind)[1]


def test_latest_views_captions_old_artifacts(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    # Simulate a run cached before captions were stored in the manifest.
    run_dir = run_path(config, slug, manifest["id"])
    stored = json.loads((run_dir / "manifest.json").read_text())
    for artifact in stored["artifacts"]:
        artifact.pop("caption", None)
        artifact.pop("image_class", None)
    artifacts_dir = run_dir / "artifacts"
    (artifacts_dir / "meetings.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (artifacts_dir / "meetings.txt").write_text(
        "# chart_class: meetings\n"
        "# description: Volume per meeting (from sidecar).\n"
        "# image_file: meetings.png\n"
        "# variant: clean\n"
        "# ---\n"
        "Meeting,Count\nSA3#1,3\n"
    )
    stored["artifacts"].append(
        {"name": "meetings.png", "path": "meetings.png", "kind": "image",
         "size": 8, "title": "Meetings"}
    )
    stored["artifacts"].append(
        {"name": "meetings.txt", "path": "meetings.txt", "kind": "text",
         "size": 80, "title": "Meetings"}
    )
    (run_dir / "manifest.json").write_text(json.dumps(stored))
    views = analytics.latest_views(config)
    meetings = next(v for v in views if v["artifact"]["path"] == "meetings.png")
    assert meetings["artifact"]["image_class"] == "meetings"
    assert "per meeting" in meetings["artifact"]["caption"]
    # Sidecar pairing and metadata are derived from the cached files too.
    assert meetings["artifact"]["sidecar"]["path"] == "meetings.txt"
    assert meetings["artifact"]["description"] == "Volume per meeting (from sidecar)."
    assert meetings["artifact"]["meta"]["variant"] == "clean"
    assert all(v["artifact"]["path"] != "meetings.txt" for v in views)


def test_sidecar_description_becomes_caption(tmp_path):
    # A sidecar description wins over the generic kind caption, even when
    # its chart_class is unknown to the hub's caption map.
    (tmp_path / "mystery.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "mystery.txt").write_text(
        "# chart_class: brand_new_chart\n"
        "# description: Brand-new chart, described by its text file.\n"
        "# image_file: mystery.png\n"
        "# ---\n"
        "A,B\n1,2\n"
    )
    (tmp_path / "plain.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "plain.txt").write_text(
        "# description: Plain chart, described by its text file.\n"
        "# ---\n"
        "A,B\n1,2\n"
    )
    artifacts = {a["path"]: a for a in analytics.scan_artifacts(tmp_path)}
    assert artifacts["mystery.png"]["image_class"] == "image"  # unknown class
    assert artifacts["mystery.png"]["caption"] == "Brand-new chart, described by its text file."
    assert artifacts["plain.png"]["caption"] == "Plain chart, described by its text file."
    assert "mystery.txt" not in artifacts and "plain.txt" not in artifacts

    # Old single-meeting outputs (no description header) still map by name.
    assert artifact_caption(
        "contributions_per_WI_TDoc_List_Meeting_SA3#125.xlsx.png", "image"
    )[0] == "single-wi"
    assert artifact_caption(
        "contributions_per_agenda_TDoc_List_Meeting_SA3#125.png", "image"
    )[0] == "single-agenda"


def test_negative_host_effect_by_year_scan(tmp_path):
    # A per-year file as written by 3gpp_stats render_all: filename carries
    # the year, sidecar chart_class is the canonical by-year class.
    (tmp_path / "negative_host_effect_all_2025.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "negative_host_effect_all_2025.txt").write_text(
        "# chart_class: negative_host_effect_all_by_year\n"
        "# description: Per-year negative host effect (from sidecar).\n"
        "# image_file: negative_host_effect_all_2025.png\n"
        "# year: 2025\n"
        "# period: 2025-01-01..2025-12-31 (by meeting start date)\n"
        "# ---\n"
        "host_country,delegate_country\nChina,United States\n"
    )
    (tmp_path / "negative_host_effect_all.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "negative_host_effect_all.txt").write_text(
        "# chart_class: negative_host_effect_all\n"
        "# description: Pooled negative host effect (from sidecar).\n"
        "# image_file: negative_host_effect_all.png\n"
        "# ---\n"
        "host_country,delegate_country\nChina,United States\n"
    )
    artifacts = {a["path"]: a for a in analytics.scan_artifacts(tmp_path)}
    by_year = artifacts["negative_host_effect_all_2025.png"]
    assert by_year["image_class"] == "negative-host-effect-all-by-year"
    assert by_year["caption"] == "Per-year negative host effect (from sidecar)."
    assert by_year["meta"]["year"] == "2025"
    assert by_year["sidecar"]["path"] == "negative_host_effect_all_2025.txt"
    assert "negative_host_effect_all_2025.txt" not in artifacts
    # Pooled chart is a separate artifact with its own class (not grouped
    # with or overwritten by its per-year siblings).
    pooled = artifacts["negative_host_effect_all.png"]
    assert pooled["image_class"] == "negative-host-effect-all"
    assert pooled["sidecar"]["path"] == "negative_host_effect_all.txt"


def test_negative_host_effect_by_year_no_sidecar(tmp_path):
    # Without a sidecar the filename alone still resolves class + caption.
    (tmp_path / "negative_host_effect_all_2024.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    artifacts = {a["path"]: a for a in analytics.scan_artifacts(tmp_path)}
    artifact = artifacts["negative_host_effect_all_2024.png"]
    assert artifact["image_class"] == "negative-host-effect-all-by-year"
    assert "Per-calendar-year" in artifact["caption"]
    assert artifact["title"] == "Negative host effect all 2024"


def test_served_runs_repair_generic_captions_from_sidecars(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    run_dir = run_path(config, slug, manifest["id"])
    client = create_app(config).test_client()

    def served_chart():
        runs = client.get("/analytics/runs").get_json()
        run = next(r for r in runs if r["id"] == manifest["id"])
        return next(a for a in run["artifacts"] if a["path"] == "chart.png"), run

    # Simulate a manifest cached before sidecar pairing existed: generic
    # caption stored, description/meta/sidecar absent, .txt listed separately.
    stored = json.loads((run_dir / "manifest.json").read_text())
    for artifact in stored["artifacts"]:
        if artifact["path"] == "chart.png":
            artifact.pop("description", None)
            artifact.pop("meta", None)
            artifact.pop("sidecar", None)
            artifact["image_class"] = "image"
            artifact["caption"] = (
                "A chart image produced by a statistics run. Open it to "
                "inspect the axes, legend and values at full size."
            )
    stored["artifacts"].append(
        {"name": "chart.txt", "path": "chart.txt", "kind": "text",
         "size": 10, "title": "Chart"}
    )
    (run_dir / "manifest.json").write_text(json.dumps(stored))
    chart, run = served_chart()
    assert chart["description"] == "Total contributions per meeting."
    assert chart["caption"] == "Total contributions per meeting."
    assert chart["sidecar"]["path"] == "chart.txt"
    assert all(a["path"] != "chart.txt" for a in run["artifacts"])

    # Already paired, but the caption stayed generic while the specific
    # sidecar description was stored alongside it.
    for artifact in stored["artifacts"]:
        if artifact["path"] == "chart.png":
            artifact["description"] = "Total contributions per meeting."
            artifact["caption"] = (
                "A chart image produced by a statistics run. Open it to "
                "inspect the axes, legend and values at full size."
            )
    stored["artifacts"] = [a for a in stored["artifacts"] if a["path"] != "chart.txt"]
    (run_dir / "manifest.json").write_text(json.dumps(stored))
    chart, _run = served_chart()
    assert chart["caption"] == "Total contributions per meeting."


def test_preview_is_a_dialog_with_captions(tmp_path):
    config = make_config(tmp_path)
    body = create_app(config).test_client().get("/analytics").get_data(as_text=True)
    assert '<dialog id="preview-dialog"' in body
    assert 'id="preview-caption"' in body
    assert 'id="preview-prev"' in body and 'id="preview-next"' in body
    assert 'id="preview-settings"' in body
    # Generation settings are collapsed by default behind a <details> handle.
    assert '<details id="preview-settings-details"' in body
    assert "<summary>Generation settings</summary>" in body
    assert 'id="preview-variants"' in body
    assert 'id="preview-sidecar-download"' in body
    assert "preview-pane" not in body
    payload = json.loads(
        re.search(
            r'<script type="application/json" id="analytics-data">(.*?)</script>',
            body,
            re.S,
        ).group(1)
    )
    assert payload["captions"]["classes"]["meetings"]
    assert payload["captions"]["kinds"]["image"]

    js = Path(analytics.__file__).parent.joinpath("static/analytics.js").read_text()
    assert "scrollIntoView" not in js
    assert "showModal" in js
    assert "data-link" in js  # sidecar download link on gallery thumbnails
    assert "sidecarFor" in js
    # Clean/unclean counterparts grouped into one tile, switched in the dialog.
    assert "variantGroupFor" in js and "renderVariantSwitch" in js
    assert "clean + unclean variants" in js
    # Backdrop dismissal must key on the click target, not the dialog rect:
    # switching variants swaps in an unloaded image before the click bubbles
    # to the dialog, shrinking/re-centering it (see analytics.js).
    assert "event.target === els.previewDialog" in js
    assert "getBoundingClientRect" not in js


def test_disabled_page(tmp_path):
    config = make_config(tmp_path)
    config.analytics.enabled = False
    body = create_app(config).test_client().get("/analytics").get_data(as_text=True)
    assert "Analytics disabled" in body
    assert "analytics-data" not in body


def test_page_without_tools_is_disabled(tmp_path):
    config = make_config(tmp_path)
    config.analytics.tools = []
    body = create_app(config).test_client().get("/analytics").get_data(as_text=True)
    assert "Analytics disabled" in body


def test_artifact_tags_semantic():
    assert artifact_tags("delegate_timeline.gif", "image") == ["timelines", "delegates"]
    assert set(artifact_tags("meetings_clean.png", "image", "meetings")) == {"static", "meetings"}
    assert set(artifact_tags("country_series.csv", "table", "country-series")) == {"tables", "attendance"}
    assert set(artifact_tags("spec_timeline.csv", "table", "spec")) == {"tables", "timelines", "specs"}
    assert set(artifact_tags("coop.png", "image", "coop")) == {"static", "cooperation"}
    assert set(artifact_tags("wi_timeline.gif", "image", "wi")) == {"timelines", "work-items"}
    assert "network" in artifact_tags("network.gexf", "graph", "network")


def test_payload_categories_and_tags(tmp_path):
    config = make_config(tmp_path)
    manifest = analytics.run_now(config, "sa3-contributions", "sa3.plot", PLOT_PARAMS)
    client = create_app(config).test_client()
    body = client.get("/analytics").get_data(as_text=True)
    assert 'id="category-filters"' in body
    assert 'id="tool-filters"' not in body
    assert 'id="kind-filters"' not in body
    payload = json.loads(
        re.search(
            r'<script type="application/json" id="analytics-data">(.*?)</script>',
            body,
            re.S,
        ).group(1)
    )
    values = [c["value"] for c in payload["categories"]]
    assert values[:3] == ["static", "timelines", "tables"]
    assert "delegates" in values and "network" in values
    run = next(r for r in payload["runs"] if r["id"] == manifest["id"])
    chart = next(a for a in run["artifacts"] if a["path"] == "chart.png")
    assert chart["tags"] == ["static", "meetings"]

    js = Path(analytics.__file__).parent.joinpath("static/analytics.js").read_text()
    assert "category-filters" in js
    assert "tool-filters" not in js and "kind-filters" not in js
    assert '"sa3.all"' in js  # default recipe


def test_countries_recipe_range_validation_and_flags(tmp_path):
    config = make_config(tmp_path)
    tool = config.analytics.tools[0]
    out = tmp_path / "artifacts"

    recipe = get_recipe("sa3.countries")
    params = analytics.validate_params(
        recipe,
        {"start": "2025-01-01", "end": "2025-12-31", "grain": "month"},
    )
    argv = analytics.build_command(tool, recipe, params, out)
    assert argv[2] == "countries"
    assert argv[argv.index("--start") + 1] == "2025-01-01"
    assert argv[argv.index("--end") + 1] == "2025-12-31"
    assert argv[argv.index("--grain") + 1] == "month"
    assert argv[argv.index("--output-dir") + 1] == str(out)

    with pytest.raises(ValueError, match="together"):
        analytics.validate_params(recipe, {"start": "2025-01-01"})
    with pytest.raises(ValueError, match="must not be after"):
        analytics.validate_params(recipe, {"start": "2026-01-01", "end": "2025-01-01"})
    with pytest.raises(ValueError, match="start"):
        analytics.validate_params(recipe, {"start": "Jan 2025", "end": "2025-12-31"})


def test_all_recipe_passes_countries_range(tmp_path):
    config = make_config(tmp_path)
    tool = config.analytics.tools[0]
    recipe = get_recipe("sa3.all")
    params = analytics.validate_params(
        recipe, {"countries_start": "2024-01-01", "countries_end": "2024-12-31"}
    )
    argv = analytics.build_command(tool, recipe, params, tmp_path / "out")
    assert "--skip-countries" not in argv
    assert argv[argv.index("--countries-start") + 1] == "2024-01-01"
    assert argv[argv.index("--countries-end") + 1] == "2024-12-31"
    with pytest.raises(ValueError, match="together"):
        analytics.validate_params(recipe, {"countries_end": "2024-12-31"})


def test_country_recipes_default_to_2016_through_today(tmp_path):
    config = make_config(tmp_path)
    tool = config.analytics.tools[0]
    today = date.today().isoformat()
    ranges = {
        "sa3.countries": ("start", "end", "--start", "--end"),
        "sa3.all": ("countries_start", "countries_end", "--countries-start", "--countries-end"),
    }
    # The form is pre-filled with the default range for both recipes.
    public = {recipe["id"]: recipe for recipe in public_recipes_for(tool.kind, tool)}
    for recipe_id, (start_name, end_name, start_flag, end_flag) in ranges.items():
        defaults = {p["name"]: p["default"] for p in public[recipe_id]["params"]}
        assert defaults[start_name] == "2016-01-01"
        assert defaults[end_name] == today

        # Omitting both dates (e.g. a scripted run) uses the same range.
        recipe = get_recipe(recipe_id)
        params = analytics.validate_params(recipe, {})
        assert params[start_name] == "2016-01-01"
        assert params[end_name] == today
        argv = analytics.build_command(tool, recipe, params, tmp_path / "out")
        assert argv[argv.index(start_flag) + 1] == "2016-01-01"
        assert argv[argv.index(end_flag) + 1] == today

        # Giving only one date is still rejected.
        with pytest.raises(ValueError, match="together"):
            analytics.validate_params(recipe, {start_name: "2025-01-01"})


def test_run_now_countries_and_all_include_country_artifacts(tmp_path):
    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(
        config,
        slug,
        "sa3.countries",
        {"start": "2025-01-01", "end": "2025-12-31"},
    )
    assert manifest["status"] == "ok", manifest.get("error")
    paths = {a["path"] for a in manifest["artifacts"]}
    assert "country_shares.png" in paths
    assert "country_attendance_timeline_f2f.png" in paths
    assert "country_shares_timeline_f2f.gif" in paths

    manifest = analytics.run_now(config, slug, "sa3.all", {})
    assert manifest["status"] == "ok", manifest.get("error")
    paths = {a["path"] for a in manifest["artifacts"]}
    # One `all` call must refresh the country charts alongside the SA3 ones.
    assert "country_shares.png" in paths
    assert "chart.png" in paths


def test_all_run_fails_when_upstream_skips_countries(tmp_path):
    config = make_config(tmp_path)
    script = config.analytics.tools[0].repo / "stats.py"
    script.write_text(
        "import sys\n"
        "print('warning: attendance/country charts skipped: boom', file=sys.stderr)\n"
    )
    manifest = analytics.run_now(config, "sa3-contributions", "sa3.all", {})
    assert manifest["status"] == "failed"
    assert "attendance/country charts skipped" in manifest["error"]


def test_download_visible_bundles_files_and_sidecars(tmp_path):
    import io
    import zipfile

    config = make_config(tmp_path)
    slug = "sa3-contributions"
    manifest = analytics.run_now(config, slug, "sa3.plot", PLOT_PARAMS)
    client = create_app(config).test_client()
    headers = login(client)

    response = client.post(
        "/analytics/download-visible",
        headers=headers,
        json={
            "items": [
                {"tool_slug": slug, "run_id": manifest["id"], "path": "chart.png"},
                {"tool_slug": slug, "run_id": manifest["id"], "path": "data.csv"},
                {"tool_slug": slug, "run_id": manifest["id"], "path": "../manifest.json"},
                {"tool_slug": slug, "run_id": manifest["id"], "path": "missing.png"},
            ]
        },
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    disposition = response.headers["Content-Disposition"]
    assert re.search(r'filename="?analytics-\d{8}T\d{6}Z\.zip"?', disposition)
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = archive.namelist()
    assert "chart.png" in names
    assert "chart.txt" in names  # sidecar bundled with its image
    assert "data.csv" in names
    assert not any("manifest" in name for name in names)

    empty = client.post(
        "/analytics/download-visible",
        headers=headers,
        json={"items": [{"tool_slug": slug, "run_id": manifest["id"], "path": "../x"}]},
    )
    assert empty.status_code == 400


def test_page_has_no_tool_selection(tmp_path):
    config = make_config(tmp_path)
    body = create_app(config).test_client().get("/analytics").get_data(as_text=True)
    assert 'id="tool-select"' not in body
    assert 'id="download-visible-button"' in body
    assert "Download visible" in body
    js = Path(analytics.__file__).parent.joinpath("static/analytics.js").read_text()
    assert "tool-select" not in js
    assert "download-visible" in js


def test_run_passes_tool_data_dir_as_gppstats_data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("GPPSTATS_DATA_DIR", raising=False)
    config = make_config(tmp_path)
    manifest = analytics.run_now(config, "sa3-contributions", "sa3.countries", {})
    assert manifest["status"] == "ok", manifest.get("error")
    env_file = (
        run_path(config, "sa3-contributions", manifest["id"])
        / "artifacts"
        / "data_dir_env.txt"
    )
    # make_config points data_dir at the tool repo.
    assert env_file.read_text() == str(config.analytics.tools[0].data_dir)
