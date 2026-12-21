import json
import sys
import time
from pathlib import Path

import pytest

from hub import actions, feed
from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

[auth]
operator_token = "secret"

[jobs.ping]
type = "command"
command = ["{sys.executable}", "-c", "print('job output')"]

[actions.ping_job]
label = "Ping job"
type = "job"
job = "ping"

[actions.echo]
label = "Echo"
type = "command"
command = ["{sys.executable}", "-c", "print('hello action')"]

[actions.fail]
label = "Fail"
type = "command"
command = ["{sys.executable}", "-c", "import sys; sys.exit(3)"]

[actions.http]
label = "HTTP"
type = "http"
url = "https://example.invalid/run"
method = "POST"
json = {{ documents = ["33.128"] }}
""")
    return load(path)


def wait(config, name: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = actions.read_status(config, name)
        if status and status["status"] != "running":
            return status
        time.sleep(0.02)
    raise AssertionError(f"action {name} did not finish")


def test_command_action_tracks_status_and_audit(tmp_path):
    config = make_config(tmp_path)
    started = actions.start(config, "echo")
    assert started["status"] == "running"

    status = wait(config, "echo")
    assert status["status"] == "ok"
    assert "hello action" in status["output"]
    assert status["duration_s"] is not None

    events = feed.recent_events(config, source="actions")
    kinds = {event["kind"] for event in events}
    assert {"action.started", "action.ok"} <= kinds
    assert any("Echo" in event["title"] for event in events)


def test_command_output_is_flushed_while_running(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "PROGRESS_INTERVAL", 0.05)
    config = make_config(tmp_path)
    config.actions["echo"].command = [
        sys.executable,
        "-c",
        (
            "import time; print('first chunk', flush=True); "
            "time.sleep(0.4); print('second chunk')"
        ),
    ]

    actions.start(config, "echo")
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        status = actions.read_status(config, "echo")
        if (
            status
            and status["status"] == "running"
            and "first chunk" in status.get("output", "")
        ):
            break
        time.sleep(0.02)
    else:
        raise AssertionError("running action did not expose its output tail")

    status = wait(config, "echo")
    assert status["status"] == "ok"
    assert "first chunk" in status["output"]
    assert "second chunk" in status["output"]


def write_running_status(config, name: str) -> None:
    path = actions.status_path(config, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "name": name,
                "label": "Echo",
                "type": "command",
                "run_id": "20260101T000000000000Z",
                "status": "running",
                "trigger": "operator",
                "started": "2026-01-01T00:00:00+00:00",
                "finished": None,
                "duration_s": None,
                "output": "",
                "error": None,
            }
        )
    )


def test_create_app_reconciles_orphaned_running_action(tmp_path):
    config = make_config(tmp_path)
    write_running_status(config, "echo")

    create_app(config)

    status = actions.read_status(config, "echo")
    assert status["status"] == "failed"
    assert "restarted" in status["error"]
    assert status["finished"] is not None
    assert status["duration_s"] is not None
    events = feed.recent_events(config, source="actions")
    failed = [event for event in events if event["kind"] == "action.failed"]
    assert failed and "interrupted" in failed[0]["title"]


def test_reconcile_leaves_live_action_alone(tmp_path):
    config = make_config(tmp_path)
    config.actions["echo"].command = [
        sys.executable,
        "-c",
        "import time; time.sleep(0.4)",
    ]

    actions.start(config, "echo")
    assert actions.reconcile(config) == []
    assert actions.read_status(config, "echo")["status"] == "running"
    assert wait(config, "echo")["status"] == "ok"


def test_job_action_runs_existing_job(tmp_path):
    config = make_config(tmp_path)
    actions.start(config, "ping_job")
    status = wait(config, "ping_job")
    assert status["status"] == "ok"
    assert "job output" in status["output"]


def test_failed_action_records_error_and_event(tmp_path):
    config = make_config(tmp_path)
    actions.start(config, "fail")
    status = wait(config, "fail")
    assert status["status"] == "failed"
    assert "exited with 3" in status["error"]

    events = feed.recent_events(config, source="actions")
    failed = [event for event in events if event["kind"] == "action.failed"]
    assert failed and failed[0]["severity"] == "error"


def test_command_action_timeout_reports_tail(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "PROGRESS_INTERVAL", 0.05)
    config = make_config(tmp_path)
    config.actions["echo"].timeout = 1
    config.actions["echo"].command = [
        sys.executable,
        "-c",
        "import time; print('before timeout', flush=True); time.sleep(5)",
    ]
    actions.start(config, "echo")
    status = wait(config, "echo")
    assert status["status"] == "failed"
    assert "timed out after 1s" in status["error"]
    assert "before timeout" in status["error"]


def test_command_action_reports_signal_name(tmp_path):
    config = make_config(tmp_path)
    config.actions["echo"].command = [
        sys.executable,
        "-c",
        "import os, signal; os.kill(os.getpid(), signal.SIGTERM)",
    ]
    actions.start(config, "echo")
    status = wait(config, "echo")
    assert status["status"] == "failed"
    assert "was killed by SIGTERM (15)" in status["error"]
    assert "timeout: 3600s" in status["error"]


def _process_running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split()[2]
    except FileNotFoundError:
        return False
    return state != "Z"


def test_command_action_timeout_kills_child_process_group(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "PROGRESS_INTERVAL", 0.05)
    config = make_config(tmp_path)
    config.actions["echo"].timeout = 1
    pid_file = tmp_path / "child.pid"
    script = (
        "import pathlib, subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); "
        "print('spawned', flush=True); time.sleep(30)"
    )
    config.actions["echo"].command = [sys.executable, "-c", script]
    actions.start(config, "echo")
    status = wait(config, "echo")
    assert status["status"] == "failed"
    assert "timed out after 1s" in status["error"]
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _process_running(pid):
        time.sleep(0.05)
    assert not _process_running(pid)


def test_http_action_posts_json(tmp_path, monkeypatch):
    seen = {}

    class Response:
        status = 202

        def read(self, _limit=None):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout=None):
        seen["method"] = request.get_method()
        seen["body"] = request.data
        seen["content_type"] = request.headers.get("Content-type")
        seen["timeout"] = timeout
        return Response()

    monkeypatch.setattr(actions.urllib.request, "urlopen", fake_urlopen)
    config = make_config(tmp_path)
    actions.start(config, "http")
    status = wait(config, "http")
    assert status["status"] == "ok"
    assert "HTTP 202" in status["output"]
    assert seen["method"] == "POST"
    assert seen["body"] == b'{"documents": ["33.128"]}'
    assert seen["content_type"] == "application/json"


def test_action_busy(tmp_path):
    config = make_config(tmp_path)
    # Replace the action with a slow command.
    config.actions["echo"].command = [
        sys.executable,
        "-c",
        "import time; time.sleep(0.5)",
    ]
    actions.start(config, "echo")
    try:
        with pytest.raises(actions.ActionBusy):
            actions.start(config, "echo")
    finally:
        wait(config, "echo")


def test_unknown_action(tmp_path):
    config = make_config(tmp_path)
    with pytest.raises(KeyError):
        actions.start(config, "nope")


def test_actions_page_and_operator_gate(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()

    page = client.get("/actions").get_data(as_text=True)
    assert "Ping job" in page
    assert "Log in to run" in page

    response = client.post("/actions/echo/run", data={"_csrf": "x"})
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]

    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "csrf"
    response = client.post(
        "/actions/echo/run", data={"_csrf": "csrf"}, follow_redirects=False
    )
    assert response.status_code == 302
    status = wait(config, "echo")
    assert status["status"] == "ok"

    data = client.get("/actions/echo/status").get_json()
    assert data["status"] == "ok"


def test_actions_page_requires_csrf(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "csrf"
    assert client.post("/actions/echo/run", data={"_csrf": "bad"}).status_code == 400


def test_collect_operations_deduplicates_job_actions(tmp_path):
    config = make_config(tmp_path)
    ops = actions.collect_operations(config)
    job_rows = [op for op in ops if op["type"] == "job"]
    assert len(job_rows) == 1
    row = job_rows[0]
    assert row["label"] == "Ping job"
    assert row["wrapped"] is True
    assert row["job_name"] == "ping"
    assert row["endpoint"] == "actions.run"
    assert row["run_name"] == "ping_job"
    standalone = {op["name"]: op for op in ops if op["type"] != "job"}
    assert set(standalone) == {"echo", "fail", "http"}


def test_activity_page_shows_operations_and_changes(tmp_path):
    config = make_config(tmp_path)
    body = create_app(config).test_client().get("/actions").get_data(as_text=True)
    assert "<h1>Activity</h1>" in body
    assert "Operations" in body
    assert "Changes" in body
    assert "Watchlist" in body
    assert "Latest events" in body
    assert "Ping job" in body


def test_action_run_honours_safe_next(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "csrf"
    response = client.post(
        "/actions/echo/run", data={"_csrf": "csrf", "next": "/"}
    )
    assert response.headers["Location"] == "/"
    wait(config, "echo")
    response = client.post(
        "/actions/echo/run", data={"_csrf": "csrf", "next": "//evil.example"}
    )
    assert "/actions" in response.headers["Location"]
    wait(config, "echo")


def test_operations_status_endpoint_and_live_markup(tmp_path):
    config = make_config(tmp_path)
    # Add an unwrapped standalone job alongside the wrapped one.
    from hub.config import Job

    config.jobs["unwrapped"] = Job(name="unwrapped", type="command", command=["true"])
    client = create_app(config).test_client()
    actions.start(config, "echo")
    wait(config, "echo")

    payload = client.get("/operations/status").get_json()
    assert set(payload) == {"operations"}
    assert payload["operations"]["echo"]["status"] == "ok"
    assert payload["operations"]["ping_job"] is None
    assert payload["operations"]["unwrapped"] is None

    write_running_status(config, "echo")
    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "csrf"
    body = client.get("/actions").get_data(as_text=True)
    assert "data-live-operations" in body
    assert 'data-operation="echo"' in body
    assert 'data-op-run' in body
    assert 'data-op-status="running"' in body
    assert 'data-op-started="2026-01-01T00:00:00+00:00"' in body


def test_unwrapped_job_status_endpoint(tmp_path):
    config = make_config(tmp_path)
    from hub.config import Job

    config.jobs["plain"] = Job(name="plain", type="command", command=["true"])
    client = create_app(config).test_client()
    body = client.get("/actions").get_data(as_text=True)
    assert 'data-operation="plain"' in body
    payload = client.get("/operations/status").get_json()
    assert "plain" in payload["operations"]
