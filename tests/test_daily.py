import fcntl
import json
import sys
from pathlib import Path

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
