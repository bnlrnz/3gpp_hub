"""Cached analytics runs for the two statistics projects.

Every run is a directory under ``config.analytics.cache_dir`` with a
``manifest.json`` and an ``artifacts/`` tree.  The run id is a hash of recipe
+ params (no timestamp): regenerating the same recipe with the same params
overwrites the previous run in place.  The timestamp lives only in the
manifest metadata (``created_at``/``finished_at``).  A successful run also
prunes its counterparts (same filename core and kind, clean/unclean
variants included) from older runs, deleting runs it empties, so the cache
never holds duplicate images of the same chart; the merged view additionally
dedupes imported vs generated copies (see ``_dedupe_merged_artifacts``).
Commands are built from the
declarative recipes in :mod:`hub.analytics_spec`; no user value is ever handed
to a shell.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    send_from_directory,
)
from werkzeug.exceptions import NotFound

from . import auth
from .analytics_spec import (
    ARTIFACT_CAPTIONS,
    CATEGORY_LABELS,
    KIND_CAPTIONS,
    RECIPES,
    artifact_caption,
    artifact_tags,
    choice_values,
    current_date_iso,
    get_recipe,
    public_recipes_for,
    recipes_for,
)

bp = Blueprint("analytics", __name__)

TAIL = 8000
IMPORT_INTERVAL = 60
IMPORT_LIMIT = 200
MAX_LIMIT = 500

IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "svg", "webp"}
TABLE_EXTENSIONS = {"csv", "tsv"}
TEXT_EXTENSIONS = {"txt", "log", "md"}
GRAPH_EXTENSIONS = {"gexf"}
ARTIFACT_EXTENSIONS = (
    IMAGE_EXTENSIONS | TABLE_EXTENSIONS | TEXT_EXTENSIONS | GRAPH_EXTENSIONS
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_SAFE_NAME = re.compile(r"^[^/\\\x00]+$")

_LOCK_REGISTRY: dict[str, threading.Lock] = {}
_LOCK_GUARD = threading.Lock()
_IMPORT_AT: dict[str, float] = {}

__all__ = [
    "RECIPES",
    "artifact_response",
    "build_command",
    "get_run",
    "import_existing",
    "list_imported",
    "list_runs",
    "latest_views",
    "maybe_import",
    "recipes_for",
    "run_now",
    "slugify",
    "start_run",
    "validate_params",
]


# -- small helpers ---------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def slugify(name: str) -> str:
    return _SLUG_RE.sub("-", name.lower()).strip("-") or "tool"


def _safe(value: str | None) -> bool:
    return bool(value) and bool(_SAFE_NAME.fullmatch(value)) and value not in (".", "..")


def _cache(config) -> Path:
    return Path(config.analytics.cache_dir)


def _runs_dir(config, tool_slug: str) -> Path:
    return _cache(config) / tool_slug / "runs"


def _imported_dir(config, tool_slug: str) -> Path:
    return _cache(config) / tool_slug / "imported"


def _tools(config):
    return [(tool, slugify(tool.name)) for tool in config.analytics.tools]


def _find_tool(config, tool_slug: str):
    for tool, slug in _tools(config):
        if slug == tool_slug:
            return tool, slug
    return None, None


def _lock_for(tool_slug: str) -> threading.Lock:
    with _LOCK_GUARD:
        return _LOCK_REGISTRY.setdefault(tool_slug, threading.Lock())


def _tail(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode(errors="replace")
    return str(value)[-TAIL:]


# -- manifests and artifacts ----------------------------------------------


def _write_manifest(run_dir: Path, manifest: dict) -> None:
    path = run_dir / "manifest.json"
    tmp = run_dir / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=2))
    os.replace(tmp, path)


def _read_manifest(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def artifact_kind(name: str) -> str:
    suffix = Path(name).suffix.lower().lstrip(".")
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in TABLE_EXTENSIONS:
        return "table"
    if suffix in TEXT_EXTENSIONS:
        return "text"
    if suffix in GRAPH_EXTENSIONS:
        return "graph"
    return "other"


def _artifact_title(name: str) -> str:
    stem = re.sub(r"[_-]+", " ", Path(name).stem).strip()
    return stem[:1].upper() + stem[1:] if stem else name


def _parse_sidecar_header(path: Path) -> dict:
    """Parse the ``# key: value`` metadata header of a .txt sidecar file.

    statistics tools write plain-text sidecars next to each image/animation:
    comment lines up to ``# ---``, then the data rows.  Returns ``{}`` for
    files without such a header.
    """
    meta: dict[str, str] = {}
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if len(meta) > 200 or line.strip() == "# ---":
                    break
                if not line.startswith("# "):
                    break
                body = line[2:].strip()
                if ": " in body:
                    key, value = body.split(": ", 1)
                elif ":" in body:
                    key, _, value = body.partition(":")
                else:
                    continue
                meta[key.strip()] = value.strip()
    except (OSError, UnicodeError):
        return {}
    return meta


def _pair_sidecars(artifacts: list[dict], meta_by_path: dict) -> list[dict]:
    """Attach .txt sidecars to their image and drop them as separate artifacts.

    A .txt file in the same directory belongs to an image when its metadata
    names it via ``image_file`` or when both files share the same stem
    (``chart.png`` / ``chart.txt``).  The image artifact gains ``sidecar``
    (for the download link), ``description`` and the header ``meta`` from
    the sidecar, and ``image_class`` refined from the header's
    ``chart_class`` when present.  A sidecar ``description``, when
    present, also becomes the artifact ``caption`` so charts never fall
    back to the generic kind caption when their text file describes them.
    Unpaired files are kept as-is.
    """
    images = [item for item in artifacts if item.get("kind") == "image"]

    def parent_of(item: dict) -> str:
        return PurePosixPath(item.get("path") or item.get("name") or "").parent.as_posix()

    by_name = {(parent_of(item), (item.get("name") or "").lower()): item for item in images}
    by_stem = {
        (parent_of(item), Path(item.get("name") or "").stem.lower()): item for item in images
    }

    kept: list[dict] = []
    for artifact in artifacts:
        target = None
        meta: dict = {}
        if artifact.get("kind") == "text" and (artifact.get("name") or "").lower().endswith(".txt"):
            meta = meta_by_path.get(artifact.get("path") or "", {}) or {}
            parent = parent_of(artifact)
            image_file = meta.get("image_file")
            if image_file:
                target = by_name.get((parent, Path(image_file).name.lower()))
            if target is None:
                target = by_stem.get(
                    (parent, Path(artifact.get("name") or "").stem.lower())
                )
        if target is None:
            kept.append(artifact)
            continue
        target["sidecar"] = {
            "name": artifact.get("name"),
            "path": artifact.get("path"),
        }
        if meta:
            # "meetings" is a long semicolon list; count/first/last carry the
            # same information compactly. Cap values to bound manifest size.
            target["meta"] = {
                key: value[:500]
                for key, value in meta.items()
                if key != "meetings"
            }
            if meta.get("chart_class"):
                class_id, caption = artifact_caption(meta["chart_class"], "image")
                if caption:
                    target["image_class"] = class_id
                    target["caption"] = caption
            if meta.get("description"):
                # The sidecar's own description is the most specific text
                # for this chart; it wins over the generic filename/class
                # caption above (which may be a kind fallback).
                target["description"] = meta["description"]
                target["caption"] = meta["description"]
    return kept


def scan_artifacts(directory: Path) -> list[dict]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    artifacts = []
    meta_by_path: dict[str, dict] = {}
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if any(part.startswith(".") for part in relative.parts):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        kind = artifact_kind(path.name)
        image_class, caption = artifact_caption(path.name, kind)
        artifacts.append(
            {
                "name": path.name,
                "path": relative.as_posix(),
                "kind": kind,
                "size": size,
                "title": _artifact_title(path.name),
                "image_class": image_class,
                "caption": caption,
            }
        )
        if kind == "text" and path.name.lower().endswith(".txt"):
            meta_by_path[relative.as_posix()] = _parse_sidecar_header(path)
    return _pair_sidecars(artifacts, meta_by_path)


def _artifacts_base(config, run: dict) -> Path:
    if run.get("imported"):
        return _imported_dir(config, run.get("tool_slug") or "")
    return (
        _runs_dir(config, run.get("tool_slug") or "")
        / (run.get("id") or "")
        / "artifacts"
    )


def _read_sidecar_meta(base: Path, relative: str) -> dict:
    """Parse a sidecar header under ``base``; ``{}`` when unreadable/unsafe."""
    if not relative:
        return {}
    try:
        target = (base / relative).resolve()
        target.relative_to(base.resolve())
    except (OSError, ValueError):
        return {}
    return _parse_sidecar_header(target)


def _refresh_sidecars(config, run: dict) -> dict:
    """Return a copy of ``run`` with sidecar pairings/descriptions refreshed.

    Manifests cached before pairing existed (or before a sidecar
    description was promoted to ``caption``) are re-paired from the text
    files still on disk, so served charts show the description written
    next to them instead of a generic kind caption.  Idempotent for
    manifests that were already paired correctly.
    """
    artifacts = [dict(item) for item in run.get("artifacts") or []]
    if not artifacts:
        return {**run, "artifacts": artifacts}
    base = _artifacts_base(config, run)
    meta_by_path: dict[str, dict] = {}
    for item in artifacts:
        if item.get("kind") == "text" and (item.get("name") or "").lower().endswith(".txt"):
            path = item.get("path") or ""
            meta_by_path[path] = _read_sidecar_meta(base, path)
        elif item.get("kind") == "image" and item.get("sidecar"):
            path = item["sidecar"].get("path") or ""
            if path and path not in meta_by_path:
                meta_by_path[path] = _read_sidecar_meta(base, path)
    paired = _pair_sidecars(artifacts, meta_by_path)
    for item in paired:
        if not item.get("description") and item.get("sidecar"):
            meta = meta_by_path.get(item["sidecar"].get("path") or "", {})
            if meta.get("description"):
                item["description"] = meta["description"]
            if meta and not item.get("meta"):
                item["meta"] = {
                    key: value[:500]
                    for key, value in meta.items()
                    if key != "meetings"
                }
        if item.get("description"):
            item["caption"] = item["description"]
        elif item.get("caption") and item["caption"] == KIND_CAPTIONS.get(
            item.get("kind") or "", ""
        ):
            # Stored generic fallback from before this filename mapped to
            # a class (e.g. old single-meeting outputs): re-derive it.
            class_id, caption = artifact_caption(
                item.get("name") or item.get("path") or "", item.get("kind")
            )
            if caption != item["caption"]:
                item["image_class"] = class_id
                item["caption"] = caption
    return {**run, "artifacts": paired}


# -- parameter validation --------------------------------------------------


def _is_integer(param: dict) -> bool:
    step = param.get("step")
    if step is None:
        return True
    try:
        return float(step).is_integer()
    except (TypeError, ValueError):
        return True


def _validate_param(param: dict, value):
    name = param["name"]
    kind = param["type"]
    default = param.get("default")
    nullable = bool(param.get("nullable"))
    required = bool(param.get("required"))

    if kind == "multiselect":
        if value is None:
            return list(default) if default is not None else []
        if isinstance(value, str):
            values = [item.strip() for item in value.split(",") if item.strip()]
        elif isinstance(value, (list, tuple)):
            values = [str(item).strip() for item in value if str(item).strip()]
        else:
            raise ValueError(f"{name}: expected a list of values")
        allowed = choice_values(param)
        for item in values:
            if allowed and item not in allowed:
                raise ValueError(f"{name}: invalid choice {item!r}")
        values = list(dict.fromkeys(values))
        if required and not values:
            raise ValueError(f"{name}: select at least one value")
        return values

    if kind == "checkbox":
        if value is None:
            return bool(default)
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("1", "true", "on", "yes"):
            return True
        if text in ("0", "false", "off", "no", ""):
            return False
        raise ValueError(f"{name}: expected a boolean")

    if kind in ("slider", "number"):
        if value is None or (isinstance(value, str) and not value.strip()):
            if nullable:
                return None
            if default is not None:
                return default
            raise ValueError(f"{name}: a value is required")
        if isinstance(value, bool):
            raise ValueError(f"{name}: expected a number")
        text = str(value).strip()
        try:
            number = int(text) if _is_integer(param) else float(text)
        except ValueError:
            raise ValueError(f"{name}: expected a number") from None
        minimum = param.get("min")
        maximum = param.get("max")
        if minimum is not None and number < minimum:
            raise ValueError(f"{name}: must be at least {minimum}")
        if maximum is not None and number > maximum:
            raise ValueError(f"{name}: must be at most {maximum}")
        return number

    if value is None:
        text = ""
    elif isinstance(value, (list, tuple, dict)):
        raise ValueError(f"{name}: expected a single value")
    else:
        text = str(value).strip()

    if kind in ("select", "meeting", "file"):
        if not text:
            if nullable:
                return None
            if default not in (None, ""):
                return default
            if required:
                raise ValueError(f"{name}: a value is required")
            return ""
        if kind == "file" and (not _safe(text) or text.startswith("-")):
            raise ValueError(f"{name}: expected a file name")
        allowed = choice_values(param)
        if allowed and text not in allowed:
            raise ValueError(f"{name}: invalid choice {text!r}")
        return text

    # Plain text.
    if not text:
        if nullable:
            return None
        if default not in (None, ""):
            return default
        if required:
            raise ValueError(f"{name}: a value is required")
        return ""
    pattern = param.get("pattern")
    if pattern and not re.fullmatch(pattern, text, re.IGNORECASE):
        raise ValueError(f"{name}: {param.get('help') or 'invalid format'}")
    max_length = int(param.get("max_length", 500))
    if len(text) > max_length:
        raise ValueError(f"{name}: value is too long")
    return text


def validate_params(recipe: dict, raw: dict | None) -> dict:
    raw = raw or {}
    params = {}
    for param in recipe["params"]:
        params[param["name"]] = _validate_param(param, raw.get(param["name"]))
    if recipe["id"] == "sa3.animate":
        if params.get("last") is not None and (params.get("from") or params.get("to")):
            raise ValueError("last cannot be combined with from/to")
    range_params = {
        "sa3.countries": ("start", "end"),
        "sa3.all": ("countries_start", "countries_end"),
    }.get(recipe["id"])
    if range_params:
        start_name, end_name = range_params
        start, end = params.get(start_name), params.get(end_name)
        if not start and not end:
            # Neither date given: fall back to the recipe's default range
            # (2016-01-01 to the current date), refreshing a "today"
            # default rather than reusing the import-time value.
            by_name = {param["name"]: param for param in recipe["params"]}
            end_param = by_name.get(end_name) or {}
            start = (by_name.get(start_name) or {}).get("default") or None
            end = (
                current_date_iso()
                if end_param.get("date_default") == "today"
                else end_param.get("default") or None
            )
            if start and end:
                params[start_name] = start
                params[end_name] = end
        if bool(start) != bool(end):
            raise ValueError(f"{start_name} and {end_name} must be given together")
        if start and end and start > end:
            raise ValueError(f"{start_name} must not be after {end_name}")
    return params


# -- argv construction -----------------------------------------------------


def build_command(tool, recipe: dict, params: dict, artifacts_dir: Path) -> list[str]:
    artifacts_dir = Path(artifacts_dir)
    common: list[str] = []
    if tool.kind == "sa3_stats":
        data_dir = Path(tool.data_dir) if tool.data_dir else Path(tool.repo)
        argv = [str(tool.python), "stats.py", *recipe["command"]]
        common = [
            "--data-dir",
            str(data_dir),
            "--registry",
            str(data_dir / "meetings.toml"),
        ]
    else:
        raise ValueError(f"unknown tool kind {tool.kind!r}")

    for param in recipe["params"]:
        if param.get("positional"):
            value = params.get(param["name"])
            if value not in (None, ""):
                argv.append(str(value))
    argv += common

    for param in recipe["params"]:
        if param.get("positional"):
            continue
        name = param["name"]
        value = params.get(name)
        flag = param.get("flag")

        if param["type"] == "checkbox":
            emit = bool(value)
            if param.get("invert"):
                emit = not emit
            if flag and emit:
                argv.append(flag)
            continue

        if not flag:
            continue
        if param.get("omit_if") and params.get(param["omit_if"]) not in (None, ""):
            continue
        if value is None or value == "" or value == []:
            continue
        if param.get("multiple") or param["type"] == "multiselect":
            joined = ",".join(str(item) for item in value)
            if joined:
                argv += [flag, joined]
        else:
            argv += [flag, str(value)]

    output = recipe.get("output") or {}
    if output.get("dir_flag"):
        argv += [output["dir_flag"], str(artifacts_dir)]
    for spec in output.get("files", []):
        argv += [spec["flag"], str(artifacts_dir / spec["name"])]
    if output.get("sa3_animate"):
        graph = params.get("graph") or "chart"
        argv += ["--output", str(artifacts_dir / f"{graph}_timeline.gif")]
        if params.get("save_data"):
            argv += ["--save-data", str(artifacts_dir / f"{graph}_timeline.csv")]
    return argv


# -- run execution ---------------------------------------------------------


def _param_hash(recipe_id: str, params: dict) -> str:
    payload = json.dumps(
        {"recipe": recipe_id, "params": params}, sort_keys=True, default=str
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:8]


def _run_id_for(recipe_id: str, params: dict) -> str:
    """Deterministic run id: hash of recipe + params, no timestamp.

    Regenerating with the same recipe/params reuses (and overwrites)
    the same run directory; the timestamp is kept only in the
    manifest's ``created_at``/``finished_at`` metadata.  Per-tool run
    locking (see ``run_now``/``start_run``) serialises runs, so reuse
    cannot collide with an in-flight run.
    """
    return _param_hash(recipe_id, params)


def _prepare(config, tool, tool_slug: str, recipe: dict, raw_params):
    params = validate_params(recipe, raw_params)
    runs_dir = _runs_dir(config, tool_slug)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = _run_id_for(recipe["id"], params)
    run_dir = runs_dir / run_id
    if run_dir.exists():
        # Same recipe + params as a previous run: overwrite in place
        # (caller holds the per-tool lock, so no run is in flight here).
        shutil.rmtree(run_dir)
    artifacts_dir = run_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    command = build_command(tool, recipe, params, artifacts_dir)
    manifest = {
        "id": run_id,
        "tool": tool.name,
        "tool_name": tool.name,
        "tool_slug": tool_slug,
        "kind": tool.kind,
        "recipe": recipe["id"],
        "recipe_title": recipe["title"],
        "params": params,
        "command": command,
        "status": "running",
        "created_at": _now(),
        "finished_at": None,
        "duration_s": None,
        "error": None,
        "artifacts": [],
    }
    _write_manifest(run_dir, manifest)
    return run_id, run_dir, manifest


def _output_tail(run_dir: Path, limit: int = TAIL) -> str:
    """Last ``limit`` bytes of a run's streamed ``output.log`` (progress)."""
    try:
        data = (Path(run_dir) / "output.log").read_bytes()
    except OSError:
        return ""
    return data[-limit:].decode(errors="replace") if limit > 0 else ""


def _execute(config, tool, recipe: dict, run_dir: Path, manifest: dict) -> None:
    started = time.monotonic()
    artifacts_dir = run_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    timeout = max(1, int(tool.timeout))
    try:
        # Stream stdout/stderr into output.log as the command runs so the
        # status endpoint can report progress (tail + files written so
        # far) instead of staying silent until the run finishes.
        # The tool's data plane (portal cache + country DB) lives in its
        # data dir, which may be outside the (possibly read-only) code
        # tree; generation never fetches, it only reads/builds from there.
        env = {**os.environ}
        env.setdefault(
            "GPPSTATS_DATA_DIR",
            str(Path(tool.data_dir) if getattr(tool, "data_dir", None) else Path(tool.repo)),
        )
        with (run_dir / "output.log").open("w", encoding="utf-8") as log:
            proc = subprocess.Popen(
                manifest["command"],
                cwd=str(tool.repo),
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                env=env,
            )
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        if returncode != 0:
            raise RuntimeError(
                f"command exited with {returncode}:\n{_tail(_output_tail(run_dir))}"
            )
        # Some recipes only warn (exit 0) when a required step failed
        # upstream (stats.py all swallows country-chart errors); treat the
        # warning as a failed run so partial results are never cached as ok.
        full_output = _output_tail(run_dir, 1 << 20)
        for marker in recipe.get("fail_on") or []:
            if marker in full_output:
                line = next(
                    (item for item in full_output.splitlines() if marker in item),
                    marker,
                )
                raise RuntimeError(f"upstream reported a failed step: {line}")
        output = recipe.get("output") or {}
        if output.get("stdout"):
            (artifacts_dir / output["stdout"]).write_text(_output_tail(run_dir, 1 << 62))
    except subprocess.TimeoutExpired:
        manifest["status"] = "failed"
        manifest["error"] = f"timed out after {timeout}s\n{_tail(_output_tail(run_dir))}"
    except Exception as error:  # recorded in the manifest, never swallowed
        manifest["status"] = "failed"
        manifest["error"] = str(error)
    else:
        manifest["status"] = "ok"
    manifest["finished_at"] = _now()
    manifest["duration_s"] = round(time.monotonic() - started, 2)
    manifest["artifacts"] = scan_artifacts(artifacts_dir)
    _write_manifest(run_dir, manifest)
    if manifest["status"] == "ok":
        # The new run replaces its counterparts in older runs; a failed run
        # must not delete previously good images with partial output.
        _prune_overwritten(
            config, manifest["tool_slug"], manifest["id"], manifest["artifacts"]
        )
    _cleanup(config, manifest["tool_slug"])


def _counterpart_key(path: str) -> tuple[str, str]:
    """Identity of an artifact's chart: directory + filename core.

    Mirrors ``variantKey`` in analytics.js: the clean/unclean tokens are
    dropped (``meetings_clean.png`` and ``meetings_unclean.png`` are the
    same chart), everything else — including ``timeline`` — is kept, so
    static and timeline renderings stay distinct.
    """
    parsed = PurePosixPath(str(path or ""))
    stem = Path(parsed.name).stem.lower()
    core = "_".join(
        token
        for token in re.split(r"[_-]+", stem)
        if token and token not in ("clean", "unclean")
    )
    return (parsed.parent.as_posix(), core)


def _unlink_artifact(base: Path, relative: str) -> None:
    """Delete ``relative`` under ``base``; ignore missing/unsafe paths."""
    if not relative:
        return
    try:
        target = (base / relative).resolve()
        target.relative_to(base.resolve())
        target.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def _prune_overwritten(
    config, tool_slug: str, keep_run_id: str, artifacts: list[dict]
) -> None:
    """Delete counterparts of a fresh run's artifacts from older runs.

    A counterpart shares the fresh artifact's filename core and kind, so a
    newly generated image overwrites both the older clean and unclean
    variants (plus a pruned image's .txt sidecar).  Older manifests are
    rewritten without the removed entries, and a run left with no
    artifacts is deleted entirely.  Imported outputs are not pruned: they
    are refreshed from the tool's output directory, so deletions would
    simply be re-imported.
    """
    fresh = {
        (_counterpart_key(item.get("path") or item.get("name") or ""), item.get("kind"))
        for item in artifacts
        if item.get("kind")
    }
    if not fresh:
        return
    runs_dir = _runs_dir(config, tool_slug)
    if not runs_dir.is_dir():
        return
    try:
        run_dirs = [path for path in runs_dir.iterdir() if path.is_dir()]
    except OSError:
        return
    for run_dir in run_dirs:
        if run_dir.name == keep_run_id:
            continue
        manifest = _read_manifest(run_dir / "manifest.json")
        if not manifest or manifest.get("status") == "running":
            continue
        kept: list[dict] = []
        removed: list[dict] = []
        for item in manifest.get("artifacts") or []:
            key = (
                _counterpart_key(item.get("path") or item.get("name") or ""),
                item.get("kind"),
            )
            (removed if key in fresh else kept).append(item)
        if not removed:
            continue
        # Files to delete: the pruned artifacts, their paired sidecars, and
        # any unpaired .txt sharing a pruned image's exact stem (which
        # would otherwise be orphaned as a standalone artifact).
        image_stems = {
            (
                PurePosixPath(item.get("path") or item.get("name") or "").parent.as_posix(),
                Path(item.get("name") or "").stem.lower(),
            )
            for item in removed
            if item.get("kind") == "image"
        }
        still_kept: list[dict] = []
        for item in kept:
            parsed = PurePosixPath(item.get("path") or item.get("name") or "")
            stem_key = (parsed.parent.as_posix(), Path(parsed.name).stem.lower())
            is_sidecar = (
                item.get("kind") == "text"
                and parsed.name.lower().endswith(".txt")
                and stem_key in image_stems
            )
            (removed if is_sidecar else still_kept).append(item)
        kept = still_kept
        base = run_dir / "artifacts"
        for item in removed:
            _unlink_artifact(base, item.get("path") or item.get("name") or "")
            sidecar = (item.get("sidecar") or {}).get("path")
            if sidecar:
                _unlink_artifact(base, sidecar)
        if kept:
            manifest["artifacts"] = kept
            _write_manifest(run_dir, manifest)
        else:
            shutil.rmtree(run_dir, ignore_errors=True)


def _cleanup(config, tool_slug: str) -> None:
    runs_dir = _runs_dir(config, tool_slug)
    if not runs_dir.is_dir():
        return
    max_runs = max(1, int(config.analytics.max_runs))
    try:
        directories = [path for path in runs_dir.iterdir() if path.is_dir()]
    except OSError:
        return

    def order(path: Path) -> tuple[str, str]:
        manifest = _read_manifest(path / "manifest.json") or {}
        return (str(manifest.get("created_at") or ""), path.name)

    directories.sort(key=order, reverse=True)
    for old in directories[max_runs:]:
        shutil.rmtree(old, ignore_errors=True)


def _resolve_run(config, tool_slug: str, recipe_id: str):
    tool, slug = _find_tool(config, tool_slug)
    if tool is None:
        raise ValueError(f"unknown analytics tool {tool_slug!r}")
    recipe = get_recipe(recipe_id)
    if recipe is None:
        raise ValueError(f"unknown recipe {recipe_id!r}")
    if recipe["kind"] != tool.kind:
        raise ValueError(f"recipe {recipe_id!r} is not available for {tool.name}")
    return tool, slug, recipe


def run_now(config, tool_slug: str, recipe_id: str, params) -> dict:
    """Synchronous run used by tests and scripted callers."""
    tool, slug, recipe = _resolve_run(config, tool_slug, recipe_id)
    lock = _lock_for(slug)
    lock.acquire()
    try:
        _run_id, run_dir, manifest = _prepare(
            config, tool, slug, recipe, params
        )
        _execute(config, tool, recipe, run_dir, manifest)
        return _read_manifest(run_dir / "manifest.json") or manifest
    finally:
        lock.release()


def start_run(config, tool_slug: str, recipe_id: str, params) -> dict:
    """Start a run in a daemon thread and return its initial manifest."""
    tool, slug, recipe = _resolve_run(config, tool_slug, recipe_id)
    lock = _lock_for(slug)
    if not lock.acquire(blocking=False):
        raise RuntimeError(f"{tool.name} is already running")
    try:
        _run_id, run_dir, manifest = _prepare(
            config, tool, slug, recipe, params
        )
        thread = threading.Thread(
            target=_run_locked,
            args=(lock, config, tool, recipe, run_dir, manifest),
            name=f"analytics-{slug}",
            daemon=True,
        )
        thread.start()
        return manifest
    except Exception:
        lock.release()
        raise


def _run_locked(lock, config, tool, recipe: dict, run_dir: Path, manifest: dict) -> None:
    try:
        _execute(config, tool, recipe, run_dir, manifest)
    except Exception as error:  # defensive: keep the manifest truthful
        manifest["status"] = "failed"
        manifest["error"] = str(error)
        manifest["finished_at"] = _now()
        try:
            _write_manifest(run_dir, manifest)
        except OSError:
            pass
    finally:
        lock.release()


# -- cache reads -----------------------------------------------------------


def get_run(config, tool_slug: str, run_id: str) -> dict | None:
    if not _safe(tool_slug) or not _safe(run_id):
        return None
    run_dir = _runs_dir(config, tool_slug) / run_id
    if not run_dir.is_dir():
        return None
    manifest = _read_manifest(run_dir / "manifest.json")
    if manifest is None:
        return None
    manifest.setdefault("tool_slug", tool_slug)
    manifest.setdefault("id", run_id)
    return manifest


def list_runs(config, limit: int = 50, tool_slug: str | None = None, kind: str | None = None):
    cache = _cache(config)
    if not cache.is_dir():
        return []
    try:
        directories = sorted(cache.iterdir())
    except OSError:
        return []
    found = []
    for directory in directories:
        if not directory.is_dir():
            continue
        slug = directory.name
        if tool_slug and slug != tool_slug:
            continue
        runs_dir = directory / "runs"
        if not runs_dir.is_dir():
            continue
        try:
            run_dirs = list(runs_dir.iterdir())
        except OSError:
            continue
        for run_dir in run_dirs:
            if not run_dir.is_dir():
                continue
            manifest = _read_manifest(run_dir / "manifest.json")
            if not manifest:
                continue
            if kind and manifest.get("kind") != kind:
                continue
            manifest.setdefault("tool_slug", slug)
            manifest.setdefault("id", run_dir.name)
            found.append(manifest)

    max_runs = max(1, int(config.analytics.max_runs))
    by_tool: dict[str, list[dict]] = {}
    for manifest in found:
        by_tool.setdefault(manifest["tool_slug"], []).append(manifest)
    capped = []
    for items in by_tool.values():
        items.sort(key=_run_order, reverse=True)
        capped.extend(items[:max_runs])
    capped.sort(key=_run_order, reverse=True)
    if limit is not None:
        capped = capped[: max(0, int(limit))]
    return capped


def _run_order(manifest: dict) -> tuple[str, str]:
    return (str(manifest.get("created_at") or ""), str(manifest.get("id") or ""))


def list_imported(config, tool_slug: str | None = None, kind: str | None = None) -> list[dict]:
    result = []
    for tool, slug in _tools(config):
        if tool_slug and slug != tool_slug:
            continue
        if kind and tool.kind != kind:
            continue
        manifest = _read_manifest(_imported_dir(config, slug) / "manifest.json")
        if not manifest:
            continue
        artifacts = manifest.get("artifacts") or []
        if not artifacts:
            continue
        generated = manifest.get("generated_at")
        timestamps = [
            str(artifact.get("mtime"))
            for artifact in artifacts
            if artifact.get("mtime")
        ]
        created = max(timestamps) if timestamps else generated
        result.append(
            {
                "id": "imported",
                "tool": tool.name,
                "tool_name": tool.name,
                "tool_slug": slug,
                "kind": tool.kind,
                "recipe": "imported",
                "recipe_title": "Imported outputs",
                "params": {},
                "command": [],
                "status": "ok",
                "created_at": created,
                "finished_at": generated,
                "duration_s": 0,
                "error": None,
                "artifacts": artifacts,
                "imported": True,
            }
        )
    return result


def _artifact_variant(artifact: dict) -> str:
    """Clean/unclean variant of an artifact, mirroring ``variantOf`` in
    ``analytics.js``: the sidecar meta wins, else an ``unclean`` filename
    token marks the unclean variant."""
    meta_variant = ((artifact.get("meta") or {}).get("variant") or "").lower()
    if meta_variant in ("clean", "unclean"):
        return meta_variant
    stem = Path(artifact.get("name") or artifact.get("path") or "").stem.lower()
    return "unclean" if "unclean" in re.split(r"[_-]+", stem) else "clean"


def _dedupe_merged_artifacts(runs: list[dict]) -> list[dict]:
    """Drop artifacts already provided by a newer run.

    ``_merged_runs`` concatenates cached generated runs with the imported
    run (copied from the tool's output directory). Imported outputs are
    never pruned from disk (a re-import would restore them), so without
    this the same chart showed up twice in the panel: once from the newest
    generated run and once from the imported copy. Runs are newest-first;
    the first (newest) occurrence of each counterpart+kind+variant wins —
    clean and unclean variants of the same chart both survive, matching
    ``_prune_overwritten`` semantics. Completed runs emptied by the dedupe
    are dropped (running runs are kept so progress polling still sees them).
    """
    seen: set = set()
    result: list[dict] = []
    for run in runs:
        kept: list[dict] = []
        for artifact in run.get("artifacts") or []:
            key = (
                run.get("tool_slug") or "",
                _counterpart_key(artifact.get("path") or artifact.get("name") or ""),
                artifact.get("kind"),
                _artifact_variant(artifact),
            )
            if key in seen:
                continue
            seen.add(key)
            kept.append(artifact)
        run["artifacts"] = kept
        if kept or run.get("status") == "running":
            result.append(run)
    return result


def _merged_runs(
    config,
    limit: int = 50,
    tool_slug: str | None = None,
    kind: str | None = None,
    include_imported: bool = True,
) -> list[dict]:
    items = list_runs(config, limit=limit, tool_slug=tool_slug, kind=kind)
    if include_imported:
        items.extend(list_imported(config, tool_slug=tool_slug, kind=kind))
    items.sort(key=_run_order, reverse=True)
    items = items[: max(0, int(limit))]
    # Re-pair sidecars from disk so runs cached before pairing (or before
    # descriptions became captions) still show their chart's description.
    refreshed = [_refresh_sidecars(config, run) for run in items]
    for run in refreshed:
        for artifact in run.get("artifacts") or []:
            artifact["tags"] = artifact_tags(
                artifact.get("name") or artifact.get("path") or "",
                artifact.get("kind"),
                artifact.get("image_class"),
            )
    return _dedupe_merged_artifacts(refreshed)


# -- importing pre-existing outputs ---------------------------------------


def import_existing(config, tool_slug: str | None = None) -> int:
    """Copy the newest files from each tool's output_dir into imported/."""
    total = 0
    for tool, slug in _tools(config):
        if tool_slug and slug != tool_slug:
            continue
        total += _import_tool(config, tool, slug)
    return total


def _import_tool(config, tool, tool_slug: str) -> int:
    if not tool.output_dir:
        return 0
    source = Path(tool.output_dir)
    if not source.is_dir():
        return 0
    destination = _imported_dir(config, tool_slug)
    destination.mkdir(parents=True, exist_ok=True)

    candidates = []
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        if relative.as_posix() == "manifest.json":
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.suffix.lower().lstrip(".") not in ARTIFACT_EXTENSIONS:
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        candidates.append((mtime, path, relative))
    candidates.sort(key=lambda item: item[0], reverse=True)
    candidates = candidates[:IMPORT_LIMIT]

    artifacts = []
    keep: set[str] = set()
    for _mtime, path, relative in candidates:
        target = destination / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            stat = path.stat()
        except OSError:
            continue
        keep.add(relative.as_posix())
        kind = artifact_kind(path.name)
        image_class, caption = artifact_caption(path.name, kind)
        artifacts.append(
            {
                "name": path.name,
                "path": relative.as_posix(),
                "kind": kind,
                "size": stat.st_size,
                "title": _artifact_title(path.name),
                "image_class": image_class,
                "caption": caption,
                "mtime": datetime.fromtimestamp(
                    stat.st_mtime, timezone.utc
                ).isoformat(timespec="seconds"),
            }
        )

    for path in destination.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(destination).as_posix()
        if relative == "manifest.json" or relative in keep:
            continue
        try:
            path.unlink()
        except OSError:
            pass
    for path in sorted(
        (item for item in destination.rglob("*") if item.is_dir()),
        key=lambda item: len(item.parts),
        reverse=True,
    ):
        try:
            path.rmdir()
        except OSError:
            pass

    meta_by_path = {
        artifact["path"]: _parse_sidecar_header(destination / artifact["path"])
        for artifact in artifacts
        if artifact["kind"] == "text" and artifact["name"].lower().endswith(".txt")
    }
    artifacts = _pair_sidecars(artifacts, meta_by_path)

    payload = {
        "tool": tool.name,
        "tool_name": tool.name,
        "tool_slug": tool_slug,
        "kind": tool.kind,
        "generated_at": _now(),
        "output_dir": str(source),
        "artifacts": artifacts,
    }
    tmp = destination / "manifest.json.tmp"
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, destination / "manifest.json")
    return len(artifacts)


def maybe_import(config) -> None:
    """Refresh imported outputs, at most once per tool per minute."""
    now = time.monotonic()
    for tool, slug in _tools(config):
        if now - _IMPORT_AT.get(slug, 0.0) < IMPORT_INTERVAL:
            continue
        _IMPORT_AT[slug] = now
        try:
            import_existing(config, slug)
        except Exception:
            pass  # never block the analytics page on an import


def latest_views(config, limit: int = 8, images_only: bool = True) -> list[dict]:
    """Flatten the newest cached artifacts for landing-page tiles."""
    views: list[dict] = []
    for run in _merged_runs(config, limit=max(10, int(limit) * 3)):
        # _merged_runs already re-paired .txt sidecars with their images
        # from the cached files; artifacts here carry their descriptions.
        for artifact in run.get("artifacts") or []:
            if images_only and artifact.get("kind") != "image":
                continue
            when = (
                artifact.get("mtime")
                if run.get("imported") and artifact.get("mtime")
                else run.get("created_at")
            )
            # Runs cached before captions existed: derive them on the fly.
            artifact = dict(artifact)
            if not artifact.get("caption"):
                image_class, caption = artifact_caption(
                    artifact.get("name") or artifact.get("path") or "",
                    artifact.get("kind"),
                )
                artifact.setdefault("image_class", image_class)
                artifact["caption"] = caption
            views.append({**run, "artifact": artifact, "when": when})
    views.sort(key=lambda item: str(item.get("when") or ""), reverse=True)
    return views[: max(0, int(limit))]


# -- Flask routes ----------------------------------------------------------


@bp.get("/analytics")
def page():
    config = current_app.config["HUB"]
    if auth.is_public_visitor(config):
        from .publications import public_releases

        return render_template("public_analytics.html", releases=public_releases(config))
    analytics = config.analytics
    enabled = bool(analytics.enabled and analytics.tools)
    if not enabled:
        return render_template(
            "analytics.html",
            analytics=analytics,
            enabled=False,
            tools=[],
            data_json="{}",
        )
    try:
        maybe_import(config)
    except Exception:
        pass
    tools = [
        {
            "name": tool.name,
            "slug": slug,
            "kind": tool.kind,
            "recipes": public_recipes_for(tool.kind, tool),
        }
        for tool, slug in _tools(config)
    ]
    payload = {
        "tools": tools,
        "categories": [
            {"value": value, "label": label} for value, label in CATEGORY_LABELS
        ],
        "runs": _merged_runs(config, limit=40),
        # Lets the browser caption artifacts from runs cached before
        # captions were stored in their manifests.
        "captions": {"classes": ARTIFACT_CAPTIONS, "kinds": KIND_CAPTIONS},
    }
    data_json = json.dumps(payload).replace("</", "<\\/")
    return render_template(
        "analytics.html",
        analytics=analytics,
        enabled=True,
        tools=tools,
        data_json=data_json,
    )


def _form_params(recipe: dict, form) -> dict:
    raw = {}
    for param in recipe["params"]:
        key = f"param_{param['name']}"
        if param.get("multiple") or param["type"] == "multiselect":
            raw[param["name"]] = form.getlist(key) if key in form else None
        else:
            raw[param["name"]] = form.get(key)
    return raw


@bp.post("/analytics/generate")
def generate():
    config = current_app.config["HUB"]
    if not auth.is_operator():
        return jsonify({"error": "operator login required"}), 403
    auth.require_csrf()
    if not (config.analytics.enabled and config.analytics.tools):
        return jsonify({"error": "analytics is disabled"}), 400
    tool_slug = (request.form.get("tool") or "").strip()
    recipe_id = (request.form.get("recipe") or "").strip()
    if not tool_slug or not recipe_id:
        return jsonify({"error": "tool and recipe are required"}), 400
    recipe = get_recipe(recipe_id)
    if recipe is None:
        return jsonify({"error": f"unknown recipe {recipe_id!r}"}), 400
    try:
        raw = _form_params(recipe, request.form)
        run = start_run(config, tool_slug, recipe_id, raw)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        return jsonify({"error": str(error)}), 409
    except Exception as error:  # keep the API JSON-only
        return jsonify({"error": str(error)}), 500
    return jsonify({"run": run})


@bp.get("/analytics/status/<tool_slug>/<run_id>")
@auth.private_read
def status(tool_slug: str, run_id: str):
    config = current_app.config["HUB"]
    manifest = get_run(config, tool_slug, run_id)
    if manifest is None:
        return jsonify({"error": "run not found"}), 404
    if manifest.get("status") == "running":
        run_dir = _runs_dir(config, tool_slug) / run_id
        manifest["output_tail"] = _output_tail(run_dir, 4000)
        artifacts_dir = run_dir / "artifacts"
        try:
            manifest["artifacts_sofar"] = sum(
                1 for path in artifacts_dir.rglob("*") if path.is_file()
            )
        except OSError:
            manifest["artifacts_sofar"] = 0
    return jsonify(manifest)


def _serve(directory: Path, name: str):
    directory = Path(directory)
    if not directory.is_dir():
        abort(404)
    try:
        root = directory.resolve()
        target = (directory / name).resolve()
        target.relative_to(root)
    except (OSError, ValueError):
        abort(404)
    try:
        return send_from_directory(root, name)
    except NotFound:
        abort(404)


@bp.get("/analytics/artifact/<tool_slug>/imported/<path:name>")
@auth.private_read
def imported_artifact(tool_slug: str, name: str):
    config = current_app.config["HUB"]
    if not _safe(tool_slug):
        abort(404)
    return _serve(_imported_dir(config, tool_slug), name)


@bp.get("/analytics/artifact/<tool_slug>/<run_id>/<path:name>")
@auth.private_read
def artifact(tool_slug: str, run_id: str, name: str):
    config = current_app.config["HUB"]
    return artifact_response(config, tool_slug, run_id, name)


def artifact_response(config, tool_slug: str, run_id: str, name: str):
    if not _safe(tool_slug) or not _safe(run_id):
        abort(404)
    if run_id == "imported":
        return _serve(_imported_dir(config, tool_slug), name)
    if get_run(config, tool_slug, run_id) is None:
        abort(404)
    return _serve(_runs_dir(config, tool_slug) / run_id / "artifacts", name)


@bp.get("/analytics/runs")
@auth.private_read
def runs():
    config = current_app.config["HUB"]
    try:
        limit = int(request.args.get("limit", "50"))
    except ValueError:
        limit = 50
    limit = max(1, min(limit, MAX_LIMIT))
    include_imported = request.args.get("imported", "1").lower() not in (
        "0",
        "false",
        "no",
    )
    return jsonify(
        _merged_runs(
            config,
            limit=limit,
            tool_slug=request.args.get("tool") or None,
            kind=request.args.get("kind") or None,
            include_imported=include_imported,
        )
    )


MAX_BUNDLE_ITEMS = 200


def _artifact_file(config, tool_slug: str, run_id: str, name: str) -> Path | None:
    """Resolve one artifact file for bundling; None when unsafe/missing."""
    if not _safe(tool_slug) or not _safe(run_id) or not name:
        return None
    if run_id == "imported":
        base = _imported_dir(config, tool_slug)
    else:
        if get_run(config, tool_slug, run_id) is None:
            return None
        base = _runs_dir(config, tool_slug) / run_id / "artifacts"
    try:
        target = (base / name).resolve()
        target.relative_to(base.resolve())
    except (OSError, ValueError):
        return None
    return target if target.is_file() else None


def _run_manifest_for(config, tool_slug: str, run_id: str) -> dict | None:
    if run_id == "imported":
        return _read_manifest(_imported_dir(config, tool_slug) / "manifest.json")
    return get_run(config, tool_slug, run_id)


def bundle_visible(config, items: list[dict]) -> io.BytesIO:
    """Zip the requested artifacts (plus their .txt sidecars) into memory.

    Unsafe or missing entries are skipped.  Duplicate archive names (same
    relative path in several runs) are disambiguated with the run id.
    """
    buffer = io.BytesIO()
    used: set[str] = set()
    added = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for item in items[:MAX_BUNDLE_ITEMS]:
            if not isinstance(item, dict):
                continue
            tool_slug = str(item.get("tool_slug") or "")
            run_id = str(item.get("run_id") or "")
            name = str(item.get("path") or "")
            files = [(name, run_id)]
            manifest = _run_manifest_for(config, tool_slug, run_id)
            artifact = next(
                (
                    entry
                    for entry in (manifest or {}).get("artifacts") or []
                    if (entry.get("path") or entry.get("name")) == name
                ),
                None,
            )
            sidecar = (artifact or {}).get("sidecar") or {}
            if sidecar.get("path"):
                files.append((sidecar["path"], run_id))
            for relative, owner in files:
                source = _artifact_file(config, tool_slug, run_id, relative)
                if source is None:
                    continue
                arcname = relative
                if arcname in used:
                    arcname = f"{owner}/{relative}"
                counter = 2
                base_arcname = arcname
                while arcname in used:
                    arcname = f"{base_arcname}-{counter}"
                    counter += 1
                used.add(arcname)
                archive.write(source, arcname)
                added += 1
    if not added:
        raise ValueError("no downloadable files among the visible views")
    buffer.seek(0)
    return buffer


@bp.post("/analytics/download-visible")
@auth.operator_required
def download_visible():
    config = current_app.config["HUB"]
    auth.require_csrf()
    if not (config.analytics.enabled and config.analytics.tools):
        return jsonify({"error": "analytics is disabled"}), 400
    payload = request.get_json(silent=True) or {}
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return jsonify({"error": "items list is required"}), 400
    try:
        buffer = bundle_visible(config, items)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return send_file(
        buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"analytics-{stamp}.zip",
    )


@bp.post("/analytics/import")
@auth.operator_required
def rescan():
    auth.require_csrf()
    config = current_app.config["HUB"]
    try:
        count = import_existing(config)
    except Exception as error:
        return jsonify({"error": str(error)}), 500
    return jsonify({"count": count})
