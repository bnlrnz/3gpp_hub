"""Change feed and watchlist.

Events are stored in ``<state_dir>/feed.sqlite``. Collectors are deliberately
defensive: missing archives, catalogs and databases simply produce no events.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from . import auth

bp = Blueprint("feed", __name__)

PAGE_LIMIT = 100
PAGE_LIMIT_MAX = 500
DATA_LIMIT_MAX = 1000
EXPORT_LIMIT = 5000

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SCAS_KINDS = {"scas.new_document", "scas.divergence", "scas.divergence_cleared"}
SPEC_KINDS = {
    "spec.new_pdf",
    "spec.removed_pdf",
    "spec.docx_fallback",
    "spec.docx_fallback_cleared",
    "spec.catalog_updated",
}
NEW_DOCUMENT_KINDS = {"scas.new_document", "spec.new_pdf"}

_DOC_ID = re.compile(r"^(\d{2})(\d{3})(?:[-_].*)?$")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_spec(value: object) -> str:
    """Normalize ``33128``, ``33.128`` and ``33511-k00`` to ``33.128``/``33.511``."""
    text = str(value or "").strip()
    if not text:
        return ""
    name = text.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    for suffix in (".pdf", ".docx", ".doc"):
        if name.lower().endswith(suffix):
            name = name[: -len(suffix)]
            break
    if "." in name:
        parts = re.findall(r"\d+", name)
        if len(parts) >= 2:
            return f"{parts[0]}.{parts[1]}"
        return name
    match = _DOC_ID.match(name)
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    return name


def _normalized_set(values) -> set[str]:
    return {normalize_spec(value) for value in (values or []) if normalize_spec(value)}


# -- storage -------------------------------------------------------------


def _db_path(config) -> Path:
    return Path(config.state_dir) / "feed.sqlite"


def _connect(config, *, create: bool) -> sqlite3.Connection | None:
    path = _db_path(config)
    if not path.is_file() and not create:
        return None
    try:
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        if create:
            con.executescript(SCHEMA)
        return con
    except (OSError, sqlite3.Error):
        return None


def _meta_get(con: sqlite3.Connection, key: str) -> str | None:
    row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _meta_set(con: sqlite3.Connection, key: str, value: str) -> None:
    con.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def _event(
    *,
    key: str,
    kind: str,
    source: str,
    title: str,
    severity: str = "info",
    detail: str = "",
    subject: str = "",
    url: str = "",
    payload: dict | None = None,
    created_at: str | None = None,
) -> dict:
    return {
        "key": key,
        "kind": kind,
        "source": source,
        "severity": severity,
        "title": title,
        "detail": detail,
        "subject": subject,
        "url": url,
        "payload": payload or {},
        "created_at": created_at or _now(),
    }


def _insert(con: sqlite3.Connection, event: dict) -> bool:
    cursor = con.execute(
        "INSERT OR IGNORE INTO events "
        "(key, kind, source, severity, title, detail, subject, url, payload, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            event["key"],
            event["kind"],
            event["source"],
            event["severity"],
            event["title"],
            event["detail"],
            event["subject"],
            event["url"],
            json.dumps(event.get("payload") or {}, sort_keys=True),
            event["created_at"],
        ),
    )
    return cursor.rowcount > 0


def _store_events(config, events: list[dict]) -> list[dict]:
    if not events:
        return []
    con = _connect(config, create=True)
    if con is None:
        return []
    inserted: list[dict] = []
    try:
        for event in events:
            if _insert(con, event):
                inserted.append(event)
        con.commit()
    except sqlite3.Error:
        con.rollback()
        return []
    finally:
        con.close()
    return inserted


def _row_to_event(row: sqlite3.Row) -> dict:
    event = dict(row)
    try:
        event["payload"] = json.loads(event.get("payload") or "{}")
    except ValueError:
        event["payload"] = {}
    return event


def make_event(**kwargs) -> dict:
    """Build one event dict for :func:`record_events`."""
    return _event(**kwargs)


def record_events(config, events: list[dict]) -> list[dict]:
    """Persist externally built events, deduplicating by key."""
    return _store_events(config, events)


# -- collectors ----------------------------------------------------------


def _previous_status(previous: object) -> str | None:
    if isinstance(previous, dict):
        return previous.get("status")
    if isinstance(previous, str):
        return previous
    return None


def _first_line(value: object) -> str:
    text = str(value or "").strip()
    return text.splitlines()[0] if text else ""


def _divergence_detail(divergence: dict) -> str:
    return (
        f"canonical {divergence.get('canonical')} "
        f"vs viewer {divergence.get('viewer')}"
    )


def _job_events(result: dict, previous: object) -> list[dict]:
    name = str(result.get("name") or "")
    status = result.get("status")
    previous_status = _previous_status(previous)
    previous_divergence = previous.get("divergence") if isinstance(previous, dict) else None
    started = result.get("started") or ""
    finished = result.get("finished") or ""
    events: list[dict] = []

    if status == "failed" and previous_status != "failed":
        stamp = started or finished or _now()
        events.append(
            _event(
                key=f"job.failed:{name}:{stamp}",
                kind="job.failed",
                source="jobs",
                severity="error",
                title=f"Job {name} failed",
                detail=_first_line(result.get("error")),
                payload={"job": name, "started": started, "finished": finished},
            )
        )

    if status == "ok" and previous_status == "failed":
        stamp = finished or started or _now()
        events.append(
            _event(
                key=f"job.recovered:{name}:{stamp}",
                kind="job.recovered",
                source="jobs",
                title=f"Job {name} recovered",
                detail="The job is succeeding again.",
                payload={"job": name, "started": started, "finished": finished},
            )
        )

    current_divergence = result.get("divergence")
    if isinstance(current_divergence, dict) and isinstance(previous_divergence, dict):
        was = bool(previous_divergence.get("differ"))
        now = bool(current_divergence.get("differ"))
        if was != now:
            stamp = finished or started or _now()
            kind = "scas.divergence" if now else "scas.divergence_cleared"
            title = (
                f"SCAS data diverges for {name}"
                if now
                else f"SCAS divergence cleared for {name}"
            )
            events.append(
                _event(
                    key=f"{kind}:{name}:{stamp}",
                    kind=kind,
                    source="scas",
                    severity="warn" if now else "info",
                    title=title,
                    detail=_divergence_detail(current_divergence),
                    payload={"job": name, "divergence": current_divergence},
                )
            )

    return events


def record_job_results(config, results, previous_statuses=None) -> list[dict]:
    """Turn job run results into feed events."""
    previous_statuses = previous_statuses or {}
    events: list[dict] = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        if result.get("status") == "busy":
            continue
        name = str(result.get("name") or "")
        previous = previous_statuses.get(name)

        for doc_id in result.get("new_documents") or []:
            doc_id = str(doc_id)
            events.append(
                _event(
                    key=f"scas.new_document:{doc_id}",
                    kind="scas.new_document",
                    source="scas",
                    title=f"New SCAS document {doc_id}",
                    subject=normalize_spec(doc_id),
                    payload={"document": doc_id, "job": name},
                )
            )

        events.extend(_job_events(result, previous))

    return _store_events(config, events)


def _scan_pdfs(con: sqlite3.Connection, archive: Path) -> list[dict]:
    try:
        current = sorted(path.name for path in archive.glob("*.pdf") if path.is_file())
        docx_files = sorted(
            path
            for path in archive.iterdir()
            if path.is_file() and path.suffix.lower() in (".doc", ".docx")
        )
    except OSError:
        return []

    pdf_stems = {Path(name).stem for name in current}
    current_fallbacks = sorted(
        path.name for path in docx_files if path.stem not in pdf_stems
    )
    raw = _meta_get(con, "spec_pdfs")
    current_set = set(current)
    if raw is None:
        _meta_set(con, "spec_pdfs", json.dumps(current))
        _meta_set(con, "spec_docx_fallbacks", json.dumps(current_fallbacks))
        return []

    try:
        previous = {str(name) for name in json.loads(raw)}
    except (ValueError, TypeError):
        previous = set()

    raw_fallbacks = _meta_get(con, "spec_docx_fallbacks")
    try:
        previous_fallbacks = (
            {str(name) for name in json.loads(raw_fallbacks)}
            if raw_fallbacks is not None
            else set()
        )
    except (ValueError, TypeError):
        previous_fallbacks = set()

    events: list[dict] = []
    for name in sorted(current_set - previous):
        events.append(
            _event(
                key=f"spec.new_pdf:{name}",
                kind="spec.new_pdf",
                source="spec",
                title=f"New spec PDF {name}",
                subject=normalize_spec(name),
                payload={"filename": name},
            )
        )
    for name in sorted(previous - current_set):
        events.append(
            _event(
                key=f"spec.removed_pdf:{name}",
                kind="spec.removed_pdf",
                source="spec",
                severity="warn",
                title=f"Spec PDF removed {name}",
                subject=normalize_spec(name),
                payload={"filename": name},
            )
        )
    fallback_set = set(current_fallbacks)
    for name in sorted(fallback_set - previous_fallbacks):
        events.append(
            _event(
                key=f"spec.docx_fallback:{name}",
                kind="spec.docx_fallback",
                source="spec",
                severity="warn",
                title=f"Spec PDF conversion failed: DOCX fallback {name}",
                detail=(
                    "A newer document version is available as DOC/DOCX only; "
                    "the PDF is missing."
                ),
                subject=normalize_spec(name),
                payload={"filename": name},
            )
        )
    for name in sorted(previous_fallbacks - fallback_set):
        events.append(
            _event(
                key=f"spec.docx_fallback_cleared:{name}",
                kind="spec.docx_fallback_cleared",
                source="spec",
                title=f"Spec DOCX fallback cleared {name}",
                detail="A PDF is now available or the DOC/DOCX file was removed.",
                subject=normalize_spec(name),
                payload={"filename": name},
            )
        )

    _meta_set(con, "spec_pdfs", json.dumps(current))
    _meta_set(con, "spec_docx_fallbacks", json.dumps(current_fallbacks))
    return events


def _scan_catalog(con: sqlite3.Connection, catalog: Path) -> list[dict]:
    try:
        data = json.loads(catalog.read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    generated_at = data.get("generated_at")
    if not generated_at:
        return []
    generated_at = str(generated_at)

    previous = _meta_get(con, "spec_catalog.generated_at")
    if previous is None:
        _meta_set(con, "spec_catalog.generated_at", generated_at)
        return []
    if previous == generated_at:
        return []

    _meta_set(con, "spec_catalog.generated_at", generated_at)
    return [
        _event(
            key=f"spec.catalog_updated:{generated_at}",
            kind="spec.catalog_updated",
            source="spec",
            title="Spec catalog updated",
            detail=f"Catalog generated at {generated_at}",
            payload={"generated_at": generated_at},
        )
    ]


def record_spec_changes(config) -> list[dict]:
    """Scan the Spec Butler archive and catalog for changes."""
    inventory = getattr(config, "inventory", None)
    if inventory is None:
        return []
    archive = getattr(inventory, "spec_archive", None)
    catalog = getattr(inventory, "spec_catalog", None)

    archive = Path(archive) if archive else None
    catalog = Path(catalog) if catalog else None
    has_archive = bool(archive and archive.is_dir())
    has_catalog = bool(catalog and catalog.is_file())
    if not has_archive and not has_catalog:
        return []

    con = _connect(config, create=True)
    if con is None:
        return []
    events: list[dict] = []
    try:
        if has_archive:
            events.extend(_scan_pdfs(con, archive))
        if has_catalog:
            events.extend(_scan_catalog(con, catalog))
        events = [event for event in events if _insert(con, event)]
        con.commit()
    except (OSError, ValueError, sqlite3.Error):
        con.rollback()
        return []
    finally:
        con.close()
    return events


# -- reading and matching ------------------------------------------------


def _limit(value: object, default: int = 100, maximum: int = 1000) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(number, maximum))


def _offset(value: object) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _parse_date(value: object) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None
    return parsed.isoformat()


def _date_bounds(date_from: str | None, date_to: str | None) -> tuple[str | None, str | None]:
    """Turn local YYYY-MM-DD bounds into UTC ISO boundaries for stored events."""
    start = end = None
    if date_from:
        day = datetime.strptime(date_from, "%Y-%m-%d").date()
        start = (
            datetime.combine(day, time.min)
            .astimezone()
            .astimezone(timezone.utc)
            .isoformat(timespec="seconds")
        )
    if date_to:
        day = datetime.strptime(date_to, "%Y-%m-%d").date() + timedelta(days=1)
        end = (
            datetime.combine(day, time.min)
            .astimezone()
            .astimezone(timezone.utc)
            .isoformat(timespec="seconds")
        )
    return start, end


def _event_conditions(
    *,
    kind=None,
    source=None,
    severity=None,
    q=None,
    date_from=None,
    date_to=None,
) -> tuple[list[str], list[object]]:
    conditions: list[str] = []
    params: list[object] = []
    for column, value in (("kind", kind), ("source", source), ("severity", severity)):
        if value:
            conditions.append(f"{column} = ?")
            params.append(value)
    if q:
        pattern = f"%{q}%"
        conditions.append(
            "(title LIKE ? OR detail LIKE ? OR subject LIKE ? OR kind LIKE ? OR source LIKE ?)"
        )
        params.extend([pattern] * 5)
    start, end = _date_bounds(_parse_date(date_from), _parse_date(date_to))
    if start:
        conditions.append("created_at >= ?")
        params.append(start)
    if end:
        conditions.append("created_at < ?")
        params.append(end)
    return conditions, params


def recent_events(
    config,
    limit=100,
    kind=None,
    source=None,
    severity=None,
    q=None,
    date_from=None,
    date_to=None,
    offset=0,
) -> list[dict]:
    """Return stored events, newest first, optionally filtered and paginated."""
    con = _connect(config, create=False)
    if con is None:
        return []

    conditions, params = _event_conditions(
        kind=kind,
        source=source,
        severity=severity,
        q=q,
        date_from=date_from,
        date_to=date_to,
    )
    sql = "SELECT * FROM events"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.append(_limit(limit, maximum=EXPORT_LIMIT))
    params.append(_offset(offset))

    try:
        rows = con.execute(sql, params).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    return [_row_to_event(row) for row in rows]


def count_events(
    config,
    kind=None,
    source=None,
    severity=None,
    q=None,
    date_from=None,
    date_to=None,
) -> int:
    con = _connect(config, create=False)
    if con is None:
        return 0
    conditions, params = _event_conditions(
        kind=kind,
        source=source,
        severity=severity,
        q=q,
        date_from=date_from,
        date_to=date_to,
    )
    sql = "SELECT count(*) FROM events"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    try:
        row = con.execute(sql, params).fetchone()
    except sqlite3.Error:
        return 0
    finally:
        con.close()
    return int(row[0]) if row else 0


def matches_watchlist(config, event: dict) -> bool:
    """Return True when ``event`` should reach the watchlist."""
    watchlist = getattr(config, "watchlist", None)
    if watchlist is None:
        return True

    kinds = {str(kind).strip() for kind in (watchlist.kinds or []) if str(kind).strip()}
    kind = str(event.get("kind") or "")
    if kinds and kind not in kinds:
        return False

    # Operational failures are never silently filtered out.
    if event.get("severity") == "error":
        return True

    subject = normalize_spec(event.get("subject") or "")
    if not subject:
        return True

    specs = _normalized_set(getattr(watchlist, "specs", None))
    scas = _normalized_set(getattr(watchlist, "scas", None))
    if not specs and not scas:
        return True

    if kind in SCAS_KINDS:
        return subject in scas
    if kind in SPEC_KINDS:
        return subject in specs
    return subject in specs or subject in scas


def format_events(events: list[dict]) -> str:
    """Render events as a plain-text section for mail bodies."""
    lines: list[str] = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        created = event.get("created_at") or ""
        severity = event.get("severity") or "info"
        title = event.get("title") or event.get("kind") or "event"
        line = f"- {created} [{severity}] {title}".strip()
        detail = str(event.get("detail") or "").strip()
        if detail:
            line += f"\n  {detail}"
        lines.append(line)
    return "\n".join(lines) if lines else "No changes."


# -- web -----------------------------------------------------------------


def _filters() -> dict:
    date_from = _parse_date(request.args.get("from"))
    date_to = _parse_date(request.args.get("to"))
    return {
        "kind": (request.args.get("kind") or "").strip(),
        "source": (request.args.get("source") or "").strip(),
        "severity": (request.args.get("severity") or "").strip(),
        "q": (request.args.get("q") or "").strip(),
        "date_from": date_from or "",
        "date_to": date_to or "",
    }


def _filter_args(filters: dict) -> dict:
    mapping = (
        ("kind", "kind"),
        ("source", "source"),
        ("severity", "severity"),
        ("q", "q"),
        ("date_from", "from"),
        ("date_to", "to"),
    )
    return {
        arg: filters.get(key)
        for key, arg in mapping
        if filters.get(key)
    }


def _filter_kwargs(filters: dict) -> dict:
    return {
        "kind": filters.get("kind") or None,
        "source": filters.get("source") or None,
        "severity": filters.get("severity") or None,
        "q": filters.get("q") or None,
        "date_from": filters.get("date_from") or None,
        "date_to": filters.get("date_to") or None,
    }


def _filtered(config, filters: dict, limit: int = PAGE_LIMIT, offset: int = 0) -> list[dict]:
    return recent_events(
        config,
        limit=_limit(limit, default=PAGE_LIMIT, maximum=EXPORT_LIMIT),
        offset=_offset(offset),
        **_filter_kwargs(filters),
    )


def _has_filters(filters: dict) -> bool:
    return any(filters.get(key) for key in ("kind", "source", "severity", "q", "date_from", "date_to"))


def page_context(config, filters: dict | None = None) -> dict:
    """Template context for the changes feed (shared by /changes and /actions)."""
    filters = _filters() if filters is None else filters
    limit = _limit(request.args.get("limit"), default=PAGE_LIMIT, maximum=PAGE_LIMIT_MAX)
    offset = _offset(request.args.get("offset"))
    events = _filtered(config, filters, limit=limit, offset=offset)
    matched_count = count_events(config, **_filter_kwargs(filters))
    all_events = recent_events(config, limit=500)
    watched_count = sum(1 for event in all_events if matches_watchlist(config, event))
    filter_args = _filter_args(filters)
    filter_qs = urlencode(filter_args)
    next_offset = offset + len(events) if offset + len(events) < matched_count else None
    load_more_url = None
    if next_offset is not None:
        load_more_url = f"{request.path}?{urlencode({**filter_args, 'offset': next_offset, 'limit': limit})}"
    refresh_next = request.full_path.rstrip("?")
    return {
        "events": events,
        "watchlist": config.watchlist,
        "watched_count": watched_count,
        "total_count": len(all_events),
        "matched_count": matched_count,
        "filters": filters,
        "filter_args": filter_args,
        "filter_qs": filter_qs,
        "has_filters": _has_filters(filters),
        "limit": limit,
        "offset": offset,
        "next_offset": next_offset,
        "load_more_url": load_more_url,
        "clear_url": request.path,
        "refresh_next": refresh_next,
        "kinds": sorted({event["kind"] for event in all_events}),
        "sources": sorted({event["source"] for event in all_events}),
        "severities": sorted({event["severity"] for event in all_events}),
    }


@bp.get("/changes")
def page():
    config = current_app.config["HUB"]
    return render_template("feed.html", **page_context(config))


@bp.post("/changes/refresh")
@auth.operator_required
def refresh():
    config = current_app.config["HUB"]
    auth.require_csrf()
    record_spec_changes(config)
    target = (request.form.get("next") or "").strip()
    if target.startswith("/") and not target.startswith("//"):
        return redirect(target)
    return redirect(url_for("feed.page"))


@bp.get("/changes/data")
def data():
    config = current_app.config["HUB"]
    filters = _filters()
    limit = _limit(request.args.get("limit"), default=PAGE_LIMIT, maximum=DATA_LIMIT_MAX)
    offset = _offset(request.args.get("offset"))
    return jsonify(list(_filtered(config, filters, limit=limit, offset=offset)))


def _export_events(config, filters: dict) -> list[dict]:
    return _filtered(config, filters, limit=EXPORT_LIMIT, offset=0)


@bp.get("/changes/export.csv")
def export_csv():
    config = current_app.config["HUB"]
    filters = _filters()
    events = _export_events(config, filters)
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    columns = (
        "id", "created_at", "kind", "source", "severity",
        "subject", "title", "detail", "url",
    )
    writer.writerow(columns)
    for event in events:
        writer.writerow([event.get(column, "") for column in columns])
    return Response(
        output.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="feed.csv"'},
    )


@bp.get("/changes/export.json")
def export_json():
    config = current_app.config["HUB"]
    filters = _filters()
    events = _export_events(config, filters)
    return Response(
        json.dumps(events, indent=2),
        mimetype="application/json",
        headers={"Content-Disposition": 'attachment; filename="feed.json"'},
    )
