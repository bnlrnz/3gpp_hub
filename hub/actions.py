"""Config-defined actions with tracked status and feed audit events."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from . import auth, feed
from .checks import scas_divergence
from .config import Action, Config
from .jobs import JobRunner

bp = Blueprint("actions", __name__)

TAIL = 8000


class ActionBusy(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _actions_dir(config: Config) -> Path:
    path = Path(config.state_dir) / "actions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def status_path(config: Config, name: str) -> Path:
    return _actions_dir(config) / f"{name}.json"


def read_status(config: Config, name: str) -> dict | None:
    try:
        data = json.loads(status_path(config, name).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def list_statuses(config: Config) -> dict[str, dict | None]:
    return {name: read_status(config, name) for name in config.actions}


def safe_next(target: str | None, fallback: str) -> str:
    target = (target or "").strip()
    if target.startswith("/") and not target.startswith("//"):
        return target
    return fallback


def collect_operations(config: Config) -> list[dict]:
    """One row per job plus standalone actions, de-duplicated.

    A job wrapped by a ``type = "job"`` action appears once, using the
    action's label/confirm and its tracked status.  Unwrapped jobs get a
    synthesized row from the job itself.  ``command``/``http`` actions
    follow in config order.
    """
    runner = JobRunner(config)
    job_actions: dict[str, Action] = {}
    for action in config.actions.values():
        if action.type == "job" and action.job:
            job_actions.setdefault(action.job, action)

    operations: list[dict] = []
    for job_name, job in config.jobs.items():
        job_status = runner.read_status(job_name)
        divergence = None
        if job.type == "scas":
            divergence = scas_divergence(
                runner.scas_database(job), job.viewer_database
            )
        action = job_actions.get(job_name)
        if action is not None:
            action_status = read_status(config, action.name)
            operations.append(
                {
                    "name": action.name,
                    "label": action.label,
                    "description": action.description or job.description,
                    "type": "job",
                    "schedule": job.schedule,
                    "status": action_status or job_status,
                    "action_status": action_status,
                    "job_status": job_status,
                    "divergence": divergence,
                    "endpoint": "actions.run",
                    "run_name": action.name,
                    "confirm": bool(action.confirm),
                    "job_name": job_name,
                    "wrapped": True,
                }
            )
        else:
            operations.append(
                {
                    "name": job_name,
                    "label": job_name,
                    "description": job.description,
                    "type": "job",
                    "schedule": job.schedule,
                    "status": job_status,
                    "action_status": None,
                    "job_status": job_status,
                    "divergence": divergence,
                    "endpoint": "run_job",
                    "run_name": job_name,
                    "confirm": False,
                    "job_name": job_name,
                    "wrapped": False,
                }
            )
    for action in config.actions.values():
        if action.type == "job":
            continue
        status = read_status(config, action.name)
        operations.append(
            {
                "name": action.name,
                "label": action.label,
                "description": action.description,
                "type": action.type,
                "schedule": "",
                "status": status,
                "action_status": status,
                "job_status": None,
                "divergence": None,
                "endpoint": "actions.run",
                "run_name": action.name,
                "confirm": bool(action.confirm),
                "job_name": None,
                "wrapped": False,
            }
        )
    return operations


def _write_status(config: Config, status: dict) -> None:
    path = status_path(config, status["name"])
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(status, indent=2))
    os.replace(tmp, path)


def _first_line(value: object, limit: int = 300) -> str:
    text = str(value or "").strip().splitlines()
    return (text[0] if text else "")[:limit]


def _tail(value: object) -> str:
    return str(value or "")[-TAIL:]


def _execute(config: Config, action: Action) -> str:
    if action.type == "job":
        runner = JobRunner(config)
        previous = runner.read_status(str(action.job))
        result = runner.run(str(action.job))
        feed.record_job_results(config, [result], {str(action.job): previous})
        if result.get("status") != "ok":
            raise RuntimeError(
                result.get("error") or f"job {action.job} ended as {result.get('status')}"
            )
        return _tail(result.get("output")) or f"job {action.job} finished"

    if action.type == "command":
        merged = {**os.environ, **(action.env or {})}
        result = subprocess.run(
            action.command,
            cwd=str(action.cwd) if action.cwd else None,
            env=merged,
            capture_output=True,
            text=True,
            timeout=max(1, int(action.timeout)),
        )
        combined = _tail((result.stdout or "") + (result.stderr or ""))
        if result.returncode != 0:
            raise RuntimeError(
                f"{Path(action.command[0]).name} exited with {result.returncode}:\n{combined}"
            )
        return combined or "command finished"

    if action.type == "http":
        headers = dict(action.headers or {})
        data = None
        if action.json_body is not None:
            data = json.dumps(action.json_body).encode()
            headers.setdefault("Content-Type", "application/json")
        elif action.body:
            data = action.body.encode()
            headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        request = urllib.request.Request(
            action.url,
            data=data,
            headers=headers,
            method=action.method,
        )
        try:
            with urllib.request.urlopen(request, timeout=max(1, int(action.timeout))) as response:
                code = getattr(response, "status", None) or response.getcode()
                body = response.read(TAIL).decode(errors="replace")
        except urllib.error.HTTPError as error:
            body = error.read(TAIL).decode(errors="replace")
            raise RuntimeError(f"HTTP {error.code}: {_first_line(body)}") from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"request failed: {error.reason}") from error
        if code and code >= 400:
            raise RuntimeError(f"HTTP {code}: {_first_line(body)}")
        return f"HTTP {code}\n{body}"[-TAIL:]

    raise RuntimeError(f"unknown action type {action.type!r}")


def _audit(config: Config, status: dict, kind: str, title: str, detail: str = "") -> None:
    severity = "error" if kind == "action.failed" else "info"
    feed.record_events(
        config,
        [
            feed.make_event(
                key=f"{kind}:{status['name']}:{status['run_id']}",
                kind=kind,
                source="actions",
                severity=severity,
                title=title,
                detail=detail,
                payload={"action": status["name"], "run_id": status["run_id"]},
            )
        ],
    )


def _run(config: Config, action: Action, status: dict, lock) -> None:
    started = time.monotonic()
    try:
        output = _execute(config, action)
    except Exception as error:  # recorded, not swallowed
        status.update(
            status="failed",
            finished=_now(),
            duration_s=round(time.monotonic() - started, 2),
            error=str(error),
        )
        _audit(
            config,
            status,
            "action.failed",
            f"Action {action.label} failed",
            _first_line(error),
        )
    else:
        status.update(
            status="ok",
            finished=_now(),
            duration_s=round(time.monotonic() - started, 2),
            output=_tail(output),
        )
        _audit(config, status, "action.ok", f"Action {action.label} finished")
    finally:
        try:
            _write_status(config, status)
        finally:
            lock.close()


def start(config: Config, name: str, trigger: str = "operator") -> dict:
    if name not in config.actions:
        raise KeyError(name)
    action = config.actions[name]
    path = _actions_dir(config) / f"{name}.lock"
    lock = open(path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
        lock.close()
        raise ActionBusy(f"action {name} is already running") from error

    status = {
        "name": name,
        "label": action.label,
        "type": action.type,
        "run_id": _run_id(),
        "status": "running",
        "trigger": trigger,
        "started": _now(),
        "finished": None,
        "duration_s": None,
        "output": "",
        "error": None,
    }
    try:
        _write_status(config, status)
        _audit(config, status, "action.started", f"Action {action.label} started")
        thread = threading.Thread(
            target=_run,
            args=(config, action, status, lock),
            name=f"action-{name}",
            daemon=True,
        )
        thread.start()
        return status
    except Exception:
        lock.close()
        raise


@bp.get("/actions")
def page():
    config = current_app.config["HUB"]
    return render_template(
        "activity.html",
        operations=collect_operations(config),
        actions=list(config.actions.values()),
        action_statuses=list_statuses(config),
        **feed.page_context(config),
    )


@bp.post("/actions/<name>/run")
@auth.operator_required
def run(name: str):
    config = current_app.config["HUB"]
    if name not in config.actions:
        abort(404)
    auth.require_csrf()
    try:
        status = start(config, name, trigger="operator")
    except ActionBusy as error:
        flash(str(error), "error")
    except Exception as error:  # keep the page usable
        flash(f"Could not start action: {error}", "error")
    else:
        flash(f"Started {status['label']}.", "ok")
    return redirect(safe_next(request.form.get("next"), url_for("actions.page")))


@bp.get("/actions/<name>/status")
def status(name: str):
    config = current_app.config["HUB"]
    if name not in config.actions:
        return jsonify({"error": "unknown action"}), 404
    current = read_status(config, name)
    if current is None:
        return jsonify({"error": "action has not run"}), 404
    return jsonify(current)
