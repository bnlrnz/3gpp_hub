import json
import os
import re
import sys
import time
from pathlib import Path

import pytest
from werkzeug.exceptions import NotFound

from hub import analytics
from hub.analytics_spec import CHART_KEYS, artifact_caption, get_recipe, public_recipes_for
from hub.config import Analytics, AnalyticsTool, Auth, Config, Notify
from hub.web import create_app

SA3_SCRIPT = r"""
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
    (out / "data.csv").write_text("meeting,count\nSA3#1,10\n")
    (out / "notes.txt").write_text("hello analytics\n")
    nested = out / "nested"
    nested.mkdir(exist_ok=True)
    (nested / "detail.md").write_text("# detail\n")
else:
    raise SystemExit(f"unknown command {command}")
print("ok")
"""

GPP_SCRIPT = r"""
import sys
from pathlib import Path

args = sys.argv[1:]


def opt(name, default=None):
    if name in args:
        return args[args.index(name) + 1]
    return default


def write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)


command = args[:2]
if command == ["report", "table"]:
    print("country total")
    print("Germany 10")
    print("total 10")
    raise SystemExit(0)
if command == ["report", "pies"]:
    write(opt("--out", "pies.png"), b"\x89PNG\r\n\x1a\n")
    write(opt("--roles-out", "roles.png"), b"\x89PNG\r\n\x1a\n")
elif command == ["report", "series"]:
    out = Path(opt("--out-dir", "."))
    out.mkdir(parents=True, exist_ok=True)
    for name in ("country_series.csv", "hhi.csv", "newcomers.csv", "f2f_ratio.csv", "org_churn.csv"):
        write(out / name, "a,b\n1,2\n")
elif command == ["report", "animate"]:
    write(opt("--out", "countries.gif"), b"GIF89a")
elif command == ["report", "timeline"]:
    write(opt("--out", "timeline.png"), b"\x89PNG\r\n\x1a\n")
elif command == ["graph", "build"]:
    out = Path(opt("--out-dir", "."))
    out.mkdir(parents=True, exist_ok=True)
    write(out / "person_edges.csv", "person_a,person_b\n1,2\n")
elif command == ["graph", "report"]:
    out = Path(opt("--out-dir", "."))
    out.mkdir(parents=True, exist_ok=True)
    write(out / "network.png", b"\x89PNG\r\n\x1a\n")
    write(out / "brokerage.csv", "person,score\n1,0.5\n")
    write(out / "graph.gexf", "<gexf/>")
else:
    raise SystemExit("unknown command: " + " ".join(args))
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
    if kind == "sa3_stats":
        _write(repo / "stats.py", SA3_SCRIPT)
        name = name or "SA3 contributions"
        data_dir = repo
        database = None
        raw = None
    else:
        _write(repo / "gpp_stats" / "__init__.py", "")
        _write(repo / "gpp_stats" / "__main__.py", GPP_SCRIPT)
        name = name or "3GPP participation"
        data_dir = None
        database = tmp_path / "gpp.sqlite"
        raw = tmp_path / "raw"
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    tool = AnalyticsTool(
        name=name,
        kind=kind,
        repo=repo,
        python=sys.executable,
        data_dir=data_dir,
        database=database,
        raw=raw,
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
    assert re.fullmatch(r"\d{8}T\d{6}Z-[0-9a-f]{8}", manifest["id"])

    command = manifest["command"]
    assert command[1] == "stats.py"
    assert command[2] == "plot"
    assert command[command.index("--only") + 1] == "meetings"
    assert command[command.index("--data-dir") + 1] == str(config.analytics.tools[0].repo)
    assert command[command.index("--output-dir") + 1] == str(run_dir / "artifacts")

    kinds = {artifact["path"]: artifact["kind"] for artifact in manifest["artifacts"]}
    assert kinds == {
        "chart.png": "image",
        "data.csv": "table",
        "notes.txt": "text",
        "nested/detail.md": "text",
    }
    assert all(artifact["size"] > 0 for artifact in manifest["artifacts"])
    assert all(artifact["caption"] for artifact in manifest["artifacts"])

    assert analytics.get_run(config, slug, manifest["id"])["id"] == manifest["id"]
    assert analytics.get_run(config, slug, "../escape") is None
    runs = analytics.list_runs(config, tool_slug=slug)
    assert [run["id"] for run in runs] == [manifest["id"]]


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
    config = make_config(tmp_path, max_runs=2)
    slug = "sa3-contributions"
    for top in (1, 2, 3):
        manifest = analytics.run_now(
            config, slug, "sa3.plot", {**PLOT_PARAMS, "top": top}
        )
        assert manifest["status"] == "ok", manifest.get("error")

    runs_dir = Path(config.analytics.cache_dir) / slug / "runs"
    assert len([path for path in runs_dir.iterdir() if path.is_dir()]) == 2
    runs = analytics.list_runs(config, limit=10)
    assert len(runs) == 2
    assert [run["params"]["top"] for run in runs] == [3, 2]
    assert {run["params"]["top"] for run in runs} == {2, 3}


def test_import_existing_copies_newest_files_and_manifest(tmp_path):
    output = tmp_path / "out"
    (output / "nested").mkdir(parents=True)
    (output / ".hidden").mkdir()
    (output / "latest.png").write_bytes(b"\x89PNG\r\n\x1a\n")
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
    assert (imported / "nested" / "table.csv").is_file()
    assert not (imported / ".hidden").exists()

    manifest = json.loads((imported / "manifest.json").read_text())
    assert manifest["tool_slug"] == slug
    assert manifest["kind"] == "sa3_stats"
    paths = {artifact["path"] for artifact in manifest["artifacts"]}
    assert paths == {"latest.png", "nested/table.csv", "old.txt"}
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
    assert analytics.import_existing(config, slug) == 2
    assert not (imported / "latest.png").exists()
    manifest = json.loads((imported / "manifest.json").read_text())
    assert "latest.png" not in {artifact["path"] for artifact in manifest["artifacts"]}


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


def test_gpp_output_flags(tmp_path):
    gpp_dir = tmp_path / "gpp"
    gpp_dir.mkdir()
    config = make_config(gpp_dir, kind="gpp_stats")
    tool = config.analytics.tools[0]
    out = gpp_dir / "artifacts"

    recipe = get_recipe("gpp.report.pies")
    params = analytics.validate_params(recipe, {"weighted": True, "version": 2})
    argv = analytics.build_command(tool, recipe, params, out)
    assert argv[3:5] == ["report", "pies"]
    assert argv[argv.index("--out") + 1] == str(out / "pies.png")
    assert argv[argv.index("--roles-out") + 1] == str(out / "roles.png")
    assert "--weighted" in argv
    assert argv[argv.index("--version") + 1] == "2"

    series = get_recipe("gpp.report.series")
    params = analytics.validate_params(series, {"grain": "month"})
    argv = analytics.build_command(tool, series, params, out)
    assert argv[argv.index("--grain") + 1] == "month"
    assert argv[argv.index("--out-dir") + 1] == str(out)



    config = make_config(tmp_path, kind="gpp_stats")
    slug = "3gpp-participation"

    manifest = analytics.run_now(config, slug, "gpp.report.table", {})
    assert manifest["status"] == "ok", manifest.get("error")
    run_dir = run_path(config, slug, manifest["id"])
    table = run_dir / "artifacts" / "table.txt"
    assert table.read_text().startswith("country total")
    assert {artifact["path"] for artifact in manifest["artifacts"]} == {"table.txt"}

    command = manifest["command"]
    assert command[1:5] == ["-m", "gpp_stats", "report", "table"]
    assert command[command.index("--db") + 1] == str(config.analytics.tools[0].database)
    assert "--raw" not in command

    report = analytics.run_now(
        config,
        slug,
        "gpp.graph.report",
        {
            "min_meetings": 3,
            "meeting_size": 50,
            "top": 10,
            "network_nodes": 50,
            "gexf_nodes": 60,
            "org_top": 10,
        },
    )
    assert report["status"] == "ok", report.get("error")
    kinds = {artifact["path"]: artifact["kind"] for artifact in report["artifacts"]}
    assert kinds == {
        "network.png": "image",
        "brokerage.csv": "table",
        "graph.gexf": "graph",
    }
    command = report["command"]
    assert command[command.index("--network-nodes") + 1] == "50"
    assert command[command.index("--gexf-nodes") + 1] == "60"
    assert command[command.index("--org-top") + 1] == "10"
    assert command[command.index("--out-dir") + 1] == str(
        run_path(config, slug, report["id"]) / "artifacts"
    )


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
    for key in CHART_KEYS:
        class_id, caption = artifact_caption(f"{key}.png", "image")
        assert class_id == key, key
        assert caption
        assert artifact_caption(f"{key}_clean.png", "image")[0] == key
        assert artifact_caption(f"{key}_timeline.gif", "image")[0] == key

    # gpp_stats classes and kind fallbacks.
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
    stored["artifacts"].append(
        {"name": "meetings.png", "path": "meetings.png", "kind": "image",
         "size": 8, "title": "Meetings"}
    )
    (run_dir / "manifest.json").write_text(json.dumps(stored))
    views = analytics.latest_views(config)
    meetings = next(v for v in views if v["artifact"]["path"] == "meetings.png")
    assert meetings["artifact"]["image_class"] == "meetings"
    assert "per meeting" in meetings["artifact"]["caption"]


def test_preview_is_a_dialog_with_captions(tmp_path):
    config = make_config(tmp_path)
    body = create_app(config).test_client().get("/analytics").get_data(as_text=True)
    assert '<dialog id="preview-dialog"' in body
    assert 'id="preview-caption"' in body
    assert 'id="preview-prev"' in body and 'id="preview-next"' in body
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
