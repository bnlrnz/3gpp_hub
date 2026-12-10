"""Run every daily-scheduled job and send the digest."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .config import Config
from .feed import (
    NEW_DOCUMENT_KINDS,
    format_events,
    matches_watchlist,
    record_job_results,
    record_spec_changes,
)
from .jobs import JobBusy, JobRunner
from .notify import format_digest, send_digest


def _previous_status(runner: JobRunner, name: str) -> dict | None:
    reader = getattr(runner, "read_status", None)
    if not callable(reader):
        return None
    try:
        return reader(name)
    except Exception:
        return None


def _mail_subject(config: Config, events: list[dict], changed: bool, failed: bool) -> str | None:
    watchlist = config.watchlist
    if watchlist.specs or watchlist.scas or watchlist.kinds:
        watched = [event for event in events if matches_watchlist(config, event)]
        if not watched:
            return None
        if any(event.get("kind") in NEW_DOCUMENT_KINDS for event in watched):
            return "new documents"
        if any(event.get("severity") == "error" for event in watched):
            return "daily run failed"
        return "changes"

    if changed:
        return "new documents"
    if failed:
        return "daily run failed"
    return None


def run_daily(config: Config) -> tuple[list[dict], bool]:
    runner = JobRunner(config)
    results: list[dict] = []
    previous: dict[str, dict | None] = {}

    for name, job in config.jobs.items():
        if job.schedule != "daily":
            continue
        previous[name] = _previous_status(runner, name)
        try:
            results.append(runner.run(name))
        except JobBusy as error:
            results.append({"name": name, "status": "busy", "error": str(error)})

    events = record_job_results(config, results, previous)
    events.extend(record_spec_changes(config))

    changed = any(result.get("new_documents") for result in results)
    failed = any(result["status"] not in ("ok", "busy") for result in results)
    subject = _mail_subject(config, events, changed, failed)

    notified = False
    if subject:
        body = format_digest(results)
        body_events = events
        if config.watchlist.specs or config.watchlist.scas or config.watchlist.kinds:
            body_events = [event for event in events if matches_watchlist(config, event)]
        if body_events:
            body += "\n\nChanges:\n" + format_events(body_events)
        notified = send_digest(config.notify, body, subject=subject)

    report = {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "results": results,
        "notified": notified,
        "events": events,
    }
    path = config.state_dir / "daily.json"
    path.write_text(json.dumps(report, indent=2))
    return results, failed
