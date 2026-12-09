from pathlib import Path

from hub.config import load


def write_config(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(body)
    return path


def test_loads_apps_jobs_and_relative_state(tmp_path):
    path = write_config(tmp_path, """
[server]
host = "0.0.0.0"
port = 9000

[state]
dir = "data"

[[apps]]
name = "Butler"
url = "https://butler.example"

[jobs.ping]
type = "command"
command = ["true"]
""")
    config = load(path)
    assert config.server_host == "0.0.0.0"
    assert config.server_port == 9000
    assert config.state_dir == (tmp_path / "data").resolve()
    assert [app.name for app in config.apps] == ["Butler"]
    assert config.jobs["ping"].command == ["true"]
    assert config.jobs["ping"].schedule == "manual"


def test_rejects_command_job_without_command(tmp_path):
    path = write_config(tmp_path, """
[jobs.broken]
type = "command"
""")
    try:
        load(path)
    except ValueError as error:
        assert "needs a non-empty command" in str(error)
    else:
        raise AssertionError("expected ValueError")


def test_rejects_incomplete_scas_job(tmp_path):
    path = write_config(tmp_path, """
[jobs.scas]
type = "scas"
downloader = "/tmp/downloader.py"
""")
    try:
        load(path)
    except ValueError as error:
        assert "scas job needs" in str(error)
    else:
        raise AssertionError("expected ValueError")
