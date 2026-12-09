import sys
from pathlib import Path

from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
description = "Specs"

[jobs.ping]
type = "command"
command = ["{sys.executable}", "-c", "print('ok')"]
""")
    return load(path)


def test_index_lists_apps_and_jobs(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Spec Butler" in body
    assert "ping" in body
    assert "never run" in body


def test_unknown_job_is_404(tmp_path):
    app = create_app(make_config(tmp_path))
    assert app.test_client().post("/jobs/nope/run").status_code == 404


def test_healthz(tmp_path):
    app = create_app(make_config(tmp_path))
    response = app.test_client().get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_run_endpoint_starts_job(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    assert client.post("/jobs/ping/run").status_code == 302
