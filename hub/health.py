"""Service health and local inventory checks.

The page is deliberately forgiving: every check is best-effort and a failure
is reported as a warning instead of raising. Keep the public helpers
``collect_health(config)`` and ``collect_inventory(config)`` stable.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, jsonify, render_template

from .checks import scas_divergence
from .config import resolve_app_icon
from .jobs import JobRunner

bp = Blueprint("health", __name__)

PROBE_TIMEOUT = 2.0
PROBE_WORKERS = 6
STALE_AFTER_S = 36 * 3600
LIST_CAP = 50
LATEST_CAP = 5

# Standard 3GPP filenames: 33511-k00.pdf, 33129-1-020.pdf, 33226-k10.pdf.
_FILENAME_RE = re.compile(
    r"^(?P<series>\d{2})(?P<num>\d{3})"
    r"(?:-(?P<part>\d{1,2}))?"
    r"(?:-(?P<tag>[a-z]\d{2}|\d{3}))?$",
    re.IGNORECASE,
)

# Entries in expected lists: 33.128, 33128 or 33129-1.
_SPEC_RE = re.compile(r"^(\d{2})[.\s-]?(\d{3})(?:-(\d{1,2}))?$")


# -- small helpers -----------------------------------------------------------
def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_now() -> str:
    return _now().isoformat(timespec="seconds")


def _warn(warnings: list[dict], source: str, message: str) -> None:
    warnings.append({"source": source, "message": message})


def _first_line(error: object, limit: int = 200) -> str:
    text = str(error).strip().splitlines()
    return (text[0] if text else type(error).__name__)[:limit]


def _capped(items, cap: int = LIST_CAP) -> dict:
    values = sorted(items)
    return {"count": len(values), "items": values[:cap]}


def _normalise_spec(value: object) -> str | None:
    """Return a canonical spec number such as ``33.128`` or ``33.129-1``."""
    if value is None:
        return None
    match = _SPEC_RE.match(str(value).strip())
    if not match:
        return None
    series, number, part = match.groups()
    spec = f"{series}.{number}"
    return f"{spec}-{part}" if part else spec


def _compact_spec(value: object) -> str:
    spec = _normalise_spec(value)
    return spec.replace(".", "") if spec else str(value).strip().lower()


def _parse_spec_filename(stem: str) -> dict | None:
    """Parse a standard 3GPP PDF stem into spec, release and version."""
    match = _FILENAME_RE.match(stem)
    if not match:
        return None
    series = match.group("series")
    if not 21 <= int(series) <= 55:
        return None
    spec = f"{series}.{match.group('num')}"
    part = match.group("part")
    if part:
        spec = f"{spec}-{part}"
    release = None
    version = None
    tag = match.group("tag")
    if tag:
        if tag[0].isalpha():
            release = tag[0].lower()
            digits = tag[1:]
        else:
            digits = tag
        version = ".".join(str(int(char)) for char in digits)
    return {"spec": spec, "release": release, "version": version, "tag": tag}


def _read_expected(path: Path, warnings: list[dict], source: str,
                   compact: bool = False) -> list[str] | None:
    try:
        text = Path(path).read_text()
    except OSError as error:
        _warn(warnings, source, f"cannot read {path}: {_first_line(error)}")
        return None
    entries: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        for token in line.split():
            spec = _normalise_spec(token)
            if spec:
                entries.append(spec.replace(".", "") if compact else spec)
    return list(dict.fromkeys(entries))


def _difference(actual: set[str], expected: set[str]) -> tuple[dict, dict]:
    return _capped(expected - actual), _capped(actual - expected)


def _age_seconds(finished: object, now: datetime) -> int | None:
    if not isinstance(finished, str) or not finished:
        return None
    try:
        stamp = datetime.fromisoformat(finished.replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return max(0, int((now - stamp).total_seconds()))


# -- service probes ----------------------------------------------------------
def _probe(url: str, timeout: float = PROBE_TIMEOUT) -> tuple[int | None, float, str | None]:
    """Return ``(status_code, latency_ms, error)`` for one URL; never raises."""
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": "3gpp-hub-health"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            code = getattr(response, "status", None) or response.getcode()
            response.read(256)
    except urllib.error.HTTPError as error:
        return error.code, round((time.monotonic() - started) * 1000, 1), _first_line(error)
    except Exception as error:  # one broken app must not break the page
        return None, round((time.monotonic() - started) * 1000, 1), _first_line(error)
    return code, round((time.monotonic() - started) * 1000, 1), None


def _fetch_manifest(url: str, timeout: float = PROBE_TIMEOUT) -> tuple[dict | None, str | None]:
    """Fetch one app's ``/api/status`` manifest; never raises."""
    request = urllib.request.Request(url, headers={"User-Agent": "3gpp-hub-health"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(65536)
    except Exception as error:
        return None, _first_line(error)
    try:
        data = json.loads(payload)
    except ValueError as error:
        return None, f"invalid manifest JSON: {_first_line(error)}"
    return (data, None) if isinstance(data, dict) else (None, "manifest is not an object")


def _attach_manifest(service: dict, app, warnings: list[dict]) -> None:
    url = getattr(app, "status_url", "")
    if not url:
        return
    manifest, error = _fetch_manifest(url)
    if manifest is None:
        service["manifest_error"] = error
        _warn(warnings, f"manifest:{app.name}", f"status manifest unavailable: {error}")
        return
    service["manifest"] = {
        "name": manifest.get("name"),
        "version": manifest.get("version"),
        "health": manifest.get("health") if isinstance(manifest.get("health"), dict) else {},
        "data": manifest.get("data") if isinstance(manifest.get("data"), dict) else {},
        "capabilities": manifest.get("capabilities") or [],
        "links": manifest.get("links") if isinstance(manifest.get("links"), dict) else {},
    }
    health = service["manifest"]["health"]
    if health.get("ok") is False:
        service["ok"] = False
        service["error"] = health.get("detail") or "manifest reports unhealthy"
        _warn(
            warnings,
            f"service:{app.name}",
            f"manifest reports unhealthy: {service['error']}",
        )


def _collect_services(config, warnings: list[dict], probe: bool = True) -> list[dict]:
    apps = list(config.apps)
    targets = [
        (index, app)
        for index, app in enumerate(apps)
        if probe and (app.health_url or app.url)
    ]
    results: dict[int, tuple] = {}
    if targets:
        workers = min(PROBE_WORKERS, len(targets))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(_probe, app.health_url or app.url): index
                for index, app in targets
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    results[index] = future.result()
                except Exception as error:  # defensive only
                    results[index] = (None, 0.0, _first_line(error))

    services = []
    for index, app in enumerate(apps):
        url = app.health_url or app.url
        icon = resolve_app_icon(app.name, getattr(app, "icon", "") or "")
        base = {
            "name": app.name,
            "url": app.url,
            "description": getattr(app, "description", ""),
            "health_url": app.health_url,
            "category": app.category,
            "icon": icon,
        }
        if not probe:
            services.append({
                **base,
                "ok": None,
                "status_code": None,
                "latency_ms": None,
                "error": None,
            })
            continue
        if not url:
            services.append({
                **base,
                "ok": None,
                "status_code": None,
                "latency_ms": None,
                "error": None,
            })
            continue
        code, latency, error = results.get(index, (None, None, "check did not run"))
        ok = code is not None and 200 <= code < 400
        if not ok:
            detail = f"HTTP {code}" if code is not None else (error or "no response")
            _warn(warnings, f"service:{app.name}", f"health check failed: {detail}")
        services.append({
            **base,
            "ok": ok,
            "status_code": code,
            "latency_ms": latency,
            "error": error,
        })
    if probe:
        for app, service in zip(apps, services):
            _attach_manifest(service, app, warnings)
    return services


# -- jobs --------------------------------------------------------------------
def _collect_jobs(config, warnings: list[dict]) -> list[dict]:
    runner = JobRunner(config)
    now = _now()
    jobs = []
    for name, job in config.jobs.items():
        raw = runner.read_status(name)
        status = raw if isinstance(raw, dict) else {}
        state = status.get("status") or "never run"
        finished = status.get("finished")
        age = _age_seconds(finished, now)
        daily = job.schedule == "daily"
        stale = daily and (age is None or age > STALE_AFTER_S)
        error = status.get("error")
        if state == "failed":
            message = f"job failed: {error}" if error else "job failed"
            _warn(warnings, f"job:{name}", message)
        jobs.append({
            "name": name,
            "schedule": job.schedule or "manual",
            "status": state,
            "finished": finished if isinstance(finished, str) else None,
            "age_s": age,
            "stale": stale,
            "error": error if isinstance(error, str) else None,
        })
    return jobs


def collect_health(config, probe_services: bool = True) -> dict:
    warnings: list[dict] = []
    jobs = _collect_jobs(config, warnings)
    services = _collect_services(config, warnings, probe=probe_services)
    return {
        "services": services,
        "jobs": jobs,
        "warnings": warnings,
        "generated_at": _iso_now(),
    }


# -- spec archive ------------------------------------------------------------
def _collect_catalog(path: Path | None, warnings: list[dict]) -> tuple[dict, set[str]]:
    catalog = {
        "path": str(path) if path else None,
        "exists": False,
        "generated_at": None,
        "specs": 0,
        "error": None,
    }
    if not path:
        return catalog, set()
    if not Path(path).is_file():
        _warn(warnings, "spec_catalog", f"catalog not found: {path}")
        return catalog, set()
    catalog["exists"] = True
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        catalog["error"] = _first_line(error)
        _warn(warnings, "spec_catalog", f"cannot parse {path}: {catalog['error']}")
        return catalog, set()
    if not isinstance(data, dict):
        catalog["error"] = "expected a JSON object"
        _warn(warnings, "spec_catalog", f"{path}: expected a JSON object")
        return catalog, set()

    catalog["generated_at"] = data.get("generated_at")
    raw_specs = data.get("specs")
    keys: set[str] = set()
    if isinstance(raw_specs, dict):
        for key in raw_specs:
            keys.add(_normalise_spec(key) or str(key).strip())
        catalog["specs"] = len(raw_specs)
    elif isinstance(raw_specs, list):
        for item in raw_specs:
            key = item.get("spec") if isinstance(item, dict) else item
            if key is not None:
                keys.add(_normalise_spec(key) or str(key).strip())
        catalog["specs"] = len(raw_specs)
    return catalog, keys


def _collect_spec_archive(config, warnings: list[dict]) -> dict:
    inventory = config.inventory
    path = inventory.spec_archive
    archive = {
        "path": str(path) if path else None,
        "exists": False,
        "pdf_count": 0,
        "docx_count": 0,
        "doc_count": 0,
        "release_count": 0,
        "releases": [],
        "latest": [],
        "parse_failures": _capped([]),
        "conversion_failures": _capped([]),
        "catalog": {},
        "missing_titles": _capped([]),
        "expected_count": 0,
        "missing": _capped([]),
        "unexpected": _capped([]),
    }

    parsed: list[dict] = []
    specs: set[str] = set()
    if path:
        base = Path(path)
        if not base.is_dir():
            _warn(warnings, "spec_archive", f"archive not found: {base}")
        else:
            archive["exists"] = True
            failures: list[str] = []
            pdf_stems: set[str] = set()
            docx_files: list[Path] = []
            for entry in sorted(base.iterdir()):
                if not entry.is_file():
                    continue
                suffix = entry.suffix.lower()
                if suffix == ".pdf":
                    archive["pdf_count"] += 1
                    pdf_stems.add(entry.stem)
                    item = _parse_spec_filename(entry.stem)
                    if item is None:
                        failures.append(entry.name)
                    else:
                        parsed.append(item)
                        specs.add(item["spec"])
                elif suffix in (".doc", ".docx"):
                    archive["docx_count"] += 1
                    docx_files.append(entry)

            fallbacks: list[str] = []
            for entry in docx_files:
                if entry.stem in pdf_stems:
                    continue
                item = _parse_spec_filename(entry.stem)
                if item is None:
                    failures.append(entry.name)
                    fallbacks.append(entry.stem)
                else:
                    parsed.append(item)
                    specs.add(item["spec"])
                    label = (
                        f"{item['spec']} {item['tag']}" if item["tag"] else item["spec"]
                    )
                    fallbacks.append(label)
            archive["conversion_failures"] = _capped(fallbacks)
            if fallbacks:
                shown = archive["conversion_failures"]["items"][:5]
                suffix = "…" if len(fallbacks) > len(shown) else ""
                _warn(
                    warnings,
                    "spec_archive",
                    f"{len(fallbacks)} DOCX fallback(s) without PDF "
                    f"(conversion failed or pending): {', '.join(shown)}{suffix}",
                )
            archive["doc_count"] = len(specs)
            archive["parse_failures"] = _capped(failures)

            counts: dict[str, int] = {}
            for item in parsed:
                key = item["release"] or "unknown"
                counts[key] = counts.get(key, 0) + 1
            archive["releases"] = [
                {"release": release, "count": count}
                for release, count in sorted(counts.items(), reverse=True)
            ]
            archive["release_count"] = len(
                {item["release"] for item in parsed if item["release"]}
            )
            archive["latest"] = [
                f"{item['spec']} {item['tag']}" if item["tag"] else item["spec"]
                for item in _latest(parsed)
            ]

    catalog, catalog_specs = _collect_catalog(inventory.spec_catalog, warnings)
    archive["catalog"] = catalog
    if catalog["exists"] and catalog["error"] is None:
        archive["missing_titles"] = _capped(specs - catalog_specs)

    if inventory.spec_expected:
        expected = _read_expected(
            inventory.spec_expected, warnings, "spec_expected"
        )
        if expected is not None:
            archive["expected_count"] = len(expected)
            archive["missing"], archive["unexpected"] = _difference(
                specs, set(expected)
            )
    return archive


def _latest(parsed: list[dict]) -> list[dict]:
    def key(item: dict):
        release = ord(item["release"]) if item["release"] else 0
        version = tuple(int(part) for part in (item["version"] or "").split(".") if part)
        return release, version

    return sorted(parsed, key=key, reverse=True)[:LATEST_CAP]


# -- SCAS --------------------------------------------------------------------
def _read_scas_db(db_path: Path) -> dict:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }

        def count(table: str) -> int:
            if table not in tables:
                return 0
            return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

        columns = (
            {row[1] for row in con.execute("PRAGMA table_info(doc)")}
            if "doc" in tables
            else set()
        )
        releases = []
        if "release" in columns:
            releases = [
                {"release": release or "unknown", "count": total}
                for release, total in con.execute(
                    "SELECT release, count(*) FROM doc GROUP BY release "
                    "ORDER BY release DESC"
                )
            ]

        latest = []
        wanted = ("doc_number", "release", "mid_v", "min_v", "nf_name")
        selected = [column for column in wanted if column in columns]
        if selected:
            query = f"SELECT {', '.join(selected)} FROM doc"
            try:
                rows = con.execute(
                    f"{query} ORDER BY rowid DESC LIMIT ?", (LATEST_CAP,)
                )
            except sqlite3.Error:
                rows = con.execute(f"{query} LIMIT ?", (LATEST_CAP,))
            for row in rows:
                item = dict(zip(selected, row))
                if item.get("mid_v") is not None and item.get("min_v") is not None:
                    item["version"] = f"{item['mid_v']}.{item['min_v']}"
                latest.append(item)

        doc_ids = set()
        doc_numbers = set()
        if "doc" in tables:
            if "doc_id" in columns:
                doc_ids = {
                    str(row[0])
                    for row in con.execute("SELECT doc_id FROM doc")
                    if row[0] is not None
                }
            if "doc_number" in columns:
                doc_numbers = {
                    _compact_spec(row[0])
                    for row in con.execute("SELECT doc_number FROM doc")
                    if row[0] is not None
                }

        return {
            "docs": count("doc"),
            "tests": count("test"),
            "links": count("test_to_doc"),
            "releases": releases,
            "latest": latest,
            "doc_ids": doc_ids,
            "doc_numbers": doc_numbers,
        }
    finally:
        con.close()


def _scas_divergence(config, canonical: Path) -> dict | None:
    for job in config.jobs.values():
        if job.type == "scas" and job.viewer_database:
            return scas_divergence(canonical, job.viewer_database)
    return None


def _collect_scas(config, warnings: list[dict]) -> dict:
    state_dir = Path(config.state_dir)
    scas_dir = state_dir / "scas"
    db_path = scas_dir / "scas.db"
    scas = {
        "path": str(db_path),
        "exists": False,
        "docs": 0,
        "tests": 0,
        "links": 0,
        "releases": [],
        "latest": [],
        "zip_count": 0,
        "unprocessed_zips": _capped([]),
        "expected_count": 0,
        "missing": _capped([]),
        "unexpected": _capped([]),
        "divergence": None,
        "error": None,
    }

    zip_paths = (
        sorted(
            entry
            for entry in scas_dir.iterdir()
            if entry.is_file() and entry.suffix.lower() == ".zip"
        )
        if scas_dir.is_dir()
        else []
    )
    scas["zip_count"] = len(zip_paths)
    expected = None
    if config.inventory.scas_expected:
        expected = _read_expected(
            config.inventory.scas_expected, warnings, "scas_expected", compact=True
        )

    if not db_path.is_file():
        _warn(warnings, "scas", f"SCAS database not found: {db_path}")
        return scas

    scas["exists"] = True
    try:
        data = _read_scas_db(db_path)
    except Exception as error:  # sqlite errors on a corrupt/not-a-database file
        scas["error"] = _first_line(error)
        _warn(warnings, "scas", f"cannot read {db_path}: {scas['error']}")
        return scas

    scas.update({
        "docs": data["docs"],
        "tests": data["tests"],
        "links": data["links"],
        "releases": data["releases"],
        "latest": data["latest"],
    })
    scas["unprocessed_zips"] = _capped(
        entry.name for entry in zip_paths if entry.stem not in data["doc_ids"]
    )

    if config.inventory.scas_expected and expected is not None:
        scas["expected_count"] = len(expected)
        scas["missing"], scas["unexpected"] = _difference(
            data["doc_numbers"], set(expected)
        )

    try:
        scas["divergence"] = _scas_divergence(config, db_path)
    except Exception as error:
        _warn(warnings, "scas", f"divergence check failed: {_first_line(error)}")
    return scas


# -- summary -----------------------------------------------------------------
def _job_summary(config) -> tuple[int, int]:
    runner = JobRunner(config)
    failing = stale = 0
    now = _now()
    for name, job in config.jobs.items():
        status = runner.read_status(name)
        status = status if isinstance(status, dict) else {}
        if status.get("status") == "failed":
            failing += 1
        if job.schedule == "daily":
            age = _age_seconds(status.get("finished"), now)
            if age is None or age > STALE_AFTER_S:
                stale += 1
    return failing, stale


def collect_inventory(config) -> dict:
    warnings: list[dict] = []
    archive = _collect_spec_archive(config, warnings)
    scas = _collect_scas(config, warnings)
    failing, stale = _job_summary(config)
    summary = [
        {"label": "Spec PDFs", "value": archive["pdf_count"]},
        {"label": "DOCX fallbacks", "value": archive["conversion_failures"]["count"]},
        {"label": "Unique specs", "value": archive["doc_count"]},
        {"label": "SCAS docs", "value": scas["docs"]},
        {"label": "SCAS tests", "value": scas["tests"]},
        {"label": "Jobs failing", "value": failing},
        {"label": "Stale jobs", "value": stale},
        {"label": "Warnings", "value": len(warnings)},
    ]
    return {
        "spec_archive": archive,
        "scas": scas,
        "summary": summary,
        "warnings": warnings,
    }


# -- routes ------------------------------------------------------------------
@bp.get("/health")
def page():
    config = current_app.config["HUB"]
    return render_template(
        "health.html",
        health=collect_health(config),
        inventory=collect_inventory(config),
    )


@bp.get("/health/data")
def data():
    config = current_app.config["HUB"]
    return jsonify(
        health=collect_health(config),
        inventory=collect_inventory(config),
    )
