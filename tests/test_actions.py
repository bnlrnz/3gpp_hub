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
