import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hub import health
from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    return load(path)


def test_collect_health_probes_services(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Good"
url = "http://good.example"
health_url = "http://good.example/healthz"
category = "Specifications"

[[apps]]
name = "Bad"
url = "http://bad.example"
category = "SCAS"

[[apps]]
name = "Offline"
url = ""
""")

    def fake_probe(url, timeout=2.0):
        if "good" in url:
            return 200, 12.5, None
        return 500, 3.2, "server exploded"

    monkeypatch.setattr(health, "_probe", fake_probe)
    result = health.collect_health(config)

    assert set(result) == {"services", "jobs", "warnings", "generated_at"}
    services = {service["name"]: service for service in result["services"]}
    assert services["Good"]["ok"] is True
    assert services["Good"]["status_code"] == 200
    assert services["Good"]["latency_ms"] == 12.5
    assert services["Good"]["category"] == "Specifications"
    assert services["Bad"]["ok"] is False
    assert services["Bad"]["status_code"] == 500
    assert services["Bad"]["error"] == "server exploded"
    assert services["Offline"]["ok"] is None
    assert services["Offline"]["error"] is None
    assert [w["source"] for w in result["warnings"]] == ["service:Bad"]


def test_collect_health_uses_status_manifest(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Butler"
url = "http://butler.example"
health_url = "http://butler.example/healthz"
status_url = "http://butler.example/api/status"
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 4.0, None))
    monkeypatch.setattr(
        health,
        "_fetch_manifest",
        lambda url, timeout=2.0: (
            {
                "name": "Spec Butler",
                "version": "0.1.0",
                "health": {"ok": True, "detail": "Index is healthy"},
                "data": {
                    "updated_at": "2026-01-01T00:00:00+00:00",
                    "counts": {"pdfs": 3, "specs": 2},
                },
                "capabilities": [],
                "links": {"home": "/"},
            },
            None,
        ),
    )
    result = health.collect_health(config)
    service = result["services"][0]
    assert service["ok"] is True
    assert service["manifest"]["version"] == "0.1.0"
    assert service["manifest"]["data"]["counts"]["pdfs"] == 3
    assert result["warnings"] == []


def test_manifest_unhealthy_marks_service_down(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Butler"
url = "http://butler.example"
status_url = "http://butler.example/api/status"
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 4.0, None))
    monkeypatch.setattr(
        health,
        "_fetch_manifest",
        lambda url, timeout=2.0: (
            {"health": {"ok": False, "detail": "index broken"}},
            None,
        ),
    )
    result = health.collect_health(config)
    service = result["services"][0]
    assert service["ok"] is False
    assert service["error"] == "index broken"
    assert any("index broken" in warning["message"] for warning in result["warnings"])


def test_collect_health_classifies_jobs(tmp_path):
    config = make_config(tmp_path, """
[state]
dir = "state"

[jobs.fresh]
type = "command"
command = ["true"]
schedule = "daily"

[jobs.stale]
type = "command"
command = ["true"]
schedule = "daily"

[jobs.never]
type = "command"
command = ["true"]
schedule = "daily"

[jobs.failed]
type = "command"
command = ["true"]
schedule = "manual"

[jobs.badstamp]
type = "command"
command = ["true"]
schedule = "daily"

[jobs.broken]
type = "command"
command = ["true"]
schedule = "daily"
""")
    jobs_dir = config.state_dir / "jobs"
    jobs_dir.mkdir(parents=True)
    now = datetime.now(timezone.utc)
    (jobs_dir / "fresh.json").write_text(json.dumps({
        "status": "ok", "finished": now.isoformat(),
    }))
    (jobs_dir / "stale.json").write_text(json.dumps({
        "status": "ok", "finished": (now - timedelta(hours=48)).isoformat(),
    }))
    (jobs_dir / "failed.json").write_text(json.dumps({
        "status": "failed", "finished": now.isoformat(), "error": "boom",
    }))
    (jobs_dir / "badstamp.json").write_text(json.dumps({
        "status": "ok", "finished": "not-a-date",
    }))
    (jobs_dir / "broken.json").write_text("{not json")

    result = health.collect_health(config)
    jobs = {job["name"]: job for job in result["jobs"]}

    assert jobs["fresh"]["stale"] is False
    assert jobs["fresh"]["status"] == "ok"
    assert jobs["fresh"]["age_s"] is not None
    assert jobs["stale"]["stale"] is True
    assert jobs["stale"]["age_s"] >= 36 * 3600
    assert jobs["never"]["status"] == "never run"
    assert jobs["never"]["finished"] is None
    assert jobs["never"]["stale"] is True
    assert jobs["failed"]["status"] == "failed"
    assert jobs["failed"]["stale"] is False
    assert jobs["badstamp"]["age_s"] is None
    assert jobs["badstamp"]["stale"] is True
    assert jobs["broken"]["status"] == "never run"
    assert jobs["broken"]["stale"] is True

    warnings = {warning["source"]: warning["message"]
                for warning in result["warnings"]}
    assert warnings["job:failed"] == "job failed: boom"


def test_health_page_and_data(tmp_path):
    config = make_config(tmp_path, """
[state]
dir = "state"
""")
    app = create_app(config)
    client = app.test_client()

    response = client.get("/health")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Health" in body
    assert "No apps configured" in body
    assert "No jobs configured" in body
    assert "Spec archive" in body
    assert "SCAS" in body

    response = client.get("/health/data")
    assert response.status_code == 200
    payload = response.get_json()
    assert set(payload) == {"health", "inventory"}
    assert payload["health"]["services"] == []
    assert payload["health"]["jobs"] == []
    assert set(payload["inventory"]) == {
        "spec_archive", "scas", "summary", "warnings",
    }


def test_health_page_renders_inventory(tmp_path, monkeypatch):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "33511-k00.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "catalog.json").write_text(json.dumps({
        "generated_at": "2026-01-01T00:00:00Z",
        "specs": {"33.511": {"title": "Security"}},
    }))
    (tmp_path / "expected.txt").write_text("33.511\n")
    (tmp_path / "scas_expected.txt").write_text("33.511\n")
    config = make_config(tmp_path, """
[state]
dir = "state"

[inventory]
spec_archive = "archive"
spec_catalog = "catalog.json"
spec_expected = "expected.txt"
scas_expected = "scas_expected.txt"

[[apps]]
name = "Butler"
url = "http://butler.example"
health_url = "http://butler.example/healthz"
category = "Specifications"
""")
    scas_dir = config.state_dir / "scas"
    scas_dir.mkdir(parents=True)
    con = sqlite3.connect(scas_dir / "scas.db")
    try:
        con.executescript("""
            CREATE TABLE doc(
                doc_id TEXT PRIMARY KEY,
                doc_number TEXT,
                nf_name TEXT,
                release TEXT,
                mid_v INTEGER,
                min_v INTEGER
            );
            CREATE TABLE test(test_id TEXT PRIMARY KEY);
            CREATE TABLE test_to_doc(doc_id TEXT, test_id TEXT);
            INSERT INTO doc VALUES('33511-k00', '33.511', 'amf', '19', 1, 0);
        """)
        con.commit()
    finally:
        con.close()

    monkeypatch.setattr(
        health, "_probe", lambda url, timeout=2.0: (200, 5.0, None)
    )
    response = create_app(config).test_client().get("/health")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Butler" in body
    assert "ok 200" in body
    assert "5.0 ms" in body
    assert "33.511" in body
    assert "amf" in body


def test_health_services_carry_resolved_icons(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "http://butler.example"
health_url = "http://butler.example/healthz"

[[apps]]
name = "SCAS Browser"
url = "http://scas.example"
health_url = "http://scas.example/healthz"
icon = "logos/hub.svg"

[[apps]]
name = "Unknown Tool"
url = ""
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 1.0, None))
    result = health.collect_health(config)
    icons = {service["name"]: service["icon"] for service in result["services"]}
    assert icons == {
        "Spec Butler": "logos/spec-butler.svg",
        "SCAS Browser": "logos/hub.svg",
        "Unknown Tool": "",
    }


def test_health_page_service_rows_show_icons(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "http://butler.example"
health_url = "http://butler.example/healthz"

[[apps]]
name = "SA3 Document Manager"
url = "http://sa3.example"
health_url = "http://sa3.example/health"
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 5.0, None))
    response = create_app(config).test_client().get("/health")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    for icon, name in [
        ("logos/spec-butler.svg", "Spec Butler"),
        ("logos/sa3-doc-manager.svg", "SA3 Document Manager"),
    ]:
        src = f'/static/{icon}"'
        assert src in body
        assert body.find(src) < body.find(f"<strong>{name}</strong>")
    assert body.count('class="app-icon"') == 2


def test_health_page_live_refresh_markup(tmp_path, monkeypatch):
    config = make_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Butler"
url = "http://butler.example"
health_url = "http://butler.example/healthz"

[jobs.ping]
type = "command"
command = ["true"]
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 5.0, None))
    from hub.timefmt import format_timestamp

    page = create_app(config).test_client().get("/health").get_data(as_text=True)
    assert "data-health-page" in page
    assert "data-health-generated" in page
    assert "data-health-warnings" in page
    assert "data-health-summary" in page
    assert "data-health-jobs" in page
    assert 'data-service-card="Butler"' in page
    assert "data-service-status" in page
    assert "data-service-latency" in page
    assert format_timestamp.__name__  # filter is registered
    assert "<th scope=\"col\">Job</th>" in page
