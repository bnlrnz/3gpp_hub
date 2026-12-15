import sys
from pathlib import Path

from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

[auth]
operator_token = "test-token"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
description = "Specs"
icon = "logos/spec-butler.svg"

[jobs.ping]
type = "command"
command = ["{sys.executable}", "-c", "print('ok')"]
""")
    return load(path)


def login(client):
    with client.session_transaction() as sess:
        sess["operator"] = True
        sess["csrf"] = "test-csrf"
    return "test-csrf"


def test_index_lists_apps_and_jobs(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Spec Butler" in body
    assert "/static/logos/spec-butler.svg" in body
    assert "/static/logos/hub.svg" in body  # brand icon + favicon
    assert "ping" in body
    assert "never run" in body
    assert "At a glance" in body
    assert "Recent changes" in body
    assert "Latest analytics" in body


def make_config_no_icons(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[auth]
operator_token = "test-token"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
description = "Specs"

[[apps]]
name = "SCAS Browser"
url = "https://scas.example"
description = "SCAS"

[[apps]]
name = "SA3 Document Manager"
url = "https://sa3.example"
description = "Meetings"

[[apps]]
name = "Unknown Tool"
url = "https://unknown.example"
description = "No logo"
""")
    return load(path)


def test_index_tile_icons_fallback_without_explicit_icon(tmp_path):
    app = create_app(make_config_no_icons(tmp_path))
    body = app.test_client().get("/").get_data(as_text=True)
    for icon, name in [
        ("logos/spec-butler.svg", "Spec Butler"),
        ("logos/scas-browser.svg", "SCAS Browser"),
        ("logos/sa3-doc-manager.svg", "SA3 Document Manager"),
    ]:
        src = f'/static/{icon}"'
        assert f'class="app-icon" src="{src}' in body or src in body
        assert body.find(src) < body.find(f"<strong>{name}</strong>")
    # Unknown app falls back to no icon img at all.
    assert '<strong>Unknown Tool</strong>' in body
    assert body.count('class="app-icon"') == 3


def test_index_tile_explicit_icon_takes_precedence(tmp_path):
    config = make_config(tmp_path)
    config.apps[0].icon = "logos/hub.svg"
    body = create_app(config).test_client().get("/").get_data(as_text=True)
    tile = body[body.find("Spec Butler") - 200:body.find("Spec Butler")]
    assert "/static/logos/hub.svg" in tile
    assert "/static/logos/spec-butler.svg" not in body


def test_index_shows_watched_change(tmp_path):
    from hub import feed

    config = make_config(tmp_path)
    config.watchlist.specs = ["33.511"]
    feed.record_job_results(
        config,
        [{"name": "scas", "status": "ok", "new_documents": ["33511-k00"]}],
    )
    app = create_app(config)
    body = app.test_client().get("/").get_data(as_text=True)
    assert "New SCAS document 33511-k00" in body
    assert "watched" in body


def test_unknown_job_is_404(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    csrf = login(client)
    assert client.post("/jobs/nope/run", data={"_csrf": csrf}).status_code == 404


def test_job_run_requires_operator(tmp_path):
    app = create_app(make_config(tmp_path))
    response = app.test_client().post("/jobs/ping/run", data={"_csrf": "x"})
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_healthz(tmp_path):
    app = create_app(make_config(tmp_path))
    response = app.test_client().get("/healthz")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_run_endpoint_starts_job(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    csrf = login(client)
    assert client.post("/jobs/ping/run", data={"_csrf": csrf}).status_code == 302


def test_run_endpoint_requires_csrf(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    login(client)
    assert client.post("/jobs/ping/run", data={"_csrf": "wrong"}).status_code == 400


def test_index_order_applications_first(tmp_path):
    app = create_app(make_config(tmp_path))
    body = app.test_client().get("/").get_data(as_text=True)
    assert body.find("Spec Butler") < body.find("At a glance")
    assert body.find("At a glance") < body.find("<h2>Operations</h2>")
    assert body.find("<h2>Operations</h2>") < body.find("Latest analytics")
    assert body.find("Latest analytics") < body.find("Recent changes")
    assert "<h2>Updates</h2>" not in body
    assert "<h2>Actions</h2>" not in body


def test_job_run_honours_next(tmp_path):
    app = create_app(make_config(tmp_path))
    client = app.test_client()
    csrf = login(client)
    response = client.post(
        "/jobs/ping/run", data={"_csrf": csrf, "next": "/actions"}
    )
    assert response.headers["Location"] == "/actions"
