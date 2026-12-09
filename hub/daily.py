"""Run every daily-scheduled job and send the digest."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from .config import Config
from .jobs import JobBusy, JobRunner
from .notify import format_digest, send_digest


def run_daily(config: Config) -> tuple[list[dict], bool]:
    runner = JobRunner(config)
    results: list[dict] = []

    for name, job in config.jobs.items():
        if job.schedule != "daily":
            continue
        try:
            results.append(runner.run(name))
        except JobBusy as error:
            results.append({"name": name, "status": "busy", "error": str(error)})

    body = format_digest(results)
    send_digest(config.notify, body)

    report = {
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "results": results,
    }
    path = config.state_dir / "daily.json"
    path.write_text(json.dumps(report, indent=2))
    failed = any(result["status"] not in ("ok", "busy") for result in results)
    return results, failed
