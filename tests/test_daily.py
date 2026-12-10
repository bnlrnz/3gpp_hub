import fcntl
import json
import sys
from pathlib import Path

import pytest

import hub.daily
from hub.config import load
from hub.daily import run_daily
from hub.jobs import JobRunner


def make_config(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

[jobs.ping]
type = "command"
schedule = "daily"
command = ["{sys.executable}", "-c", "print('ok')"]
""")
    return load(path)


def test_daily_survives_a_busy_job(tmp_path):
    config = make_config(tmp_path)
    runner = JobRunner(config)
    lock_path = runner.jobs_dir / "ping.lock"

    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        results, failed = run_daily(config)

    assert results[0]["status"] == "busy"
    assert failed is False
    report = json.loads((config.state_dir / "daily.json").read_text())
    assert report["ran_at"]


def test_daily_runs_and_reports(tmp_path):
    config = make_config(tmp_path)
    results, failed = run_daily(config)
    assert results[0]["status"] == "ok"
    assert failed is False
    report = json.loads((config.state_dir / "daily.json").read_text())
    assert report["results"][0]["status"] == "ok"


DAILY_CONFIG = """
[state]
dir = "state"

[jobs.update]
type = "command"
schedule = "daily"
command = ["true"]

[jobs.other]
type = "command"
schedule = "daily"
command = ["true"]
"""


def make_daily_config(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(DAILY_CONFIG)
    return load(path)


def fake_runner(results):
    class FakeRunner:
        def __init__(self, config):
            self.pending = list(results)
            config.state_dir.mkdir(parents=True, exist_ok=True)

        def run(self, name):
            return self.pending.pop(0)

    return FakeRunner


@pytest.fixture
def sent(monkeypatch):
    calls = []

    def fake_send(notify, body, subject="daily update"):
        calls.append({"body": body, "subject": subject})
        return True

    monkeypatch.setattr(hub.daily, "send_digest", fake_send)
    return calls


def test_no_mail_when_nothing_changed(tmp_path, monkeypatch, sent):
    results = [
        {"name": "update", "status": "ok", "new_documents": []},
        {"name": "other", "status": "ok"},
    ]
    monkeypatch.setattr(hub.daily, "JobRunner", fake_runner(results))
    config = make_daily_config(tmp_path)

    run_results, failed = hub.daily.run_daily(config)

    assert failed is False
    assert sent == []
    report = json.loads((config.state_dir / "daily.json").read_text())
    assert report["notified"] is False
    assert [result["name"] for result in run_results] == ["update", "other"]


def test_mail_when_new_documents(tmp_path, monkeypatch, sent):
    results = [
        {"name": "update", "status": "ok", "new_documents": ["33511-k00"]},
        {"name": "other", "status": "ok"},
    ]
    monkeypatch.setattr(hub.daily, "JobRunner", fake_runner(results))
    config = make_daily_config(tmp_path)

    hub.daily.run_daily(config)

    assert len(sent) == 1
    assert sent[0]["subject"] == "new documents"
    assert "33511-k00" in sent[0]["body"]


def test_mail_when_job_failed(tmp_path, monkeypatch, sent):
    results = [
        {"name": "update", "status": "failed", "error": "boom"},
        {"name": "other", "status": "ok", "new_documents": []},
    ]
    monkeypatch.setattr(hub.daily, "JobRunner", fake_runner(results))
    config = make_daily_config(tmp_path)

    run_results, failed = hub.daily.run_daily(config)

    assert failed is True
    assert len(sent) == 1
    assert sent[0]["subject"] == "daily run failed"
