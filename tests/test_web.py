import sys
from pathlib import Path

from hub import health
from hub.config import load
from hub.timefmt import format_timestamp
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
    marker = "<strong>Spec Butler</strong>"
    tile = body[body.find(marker) - 200:body.find(marker)]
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


def test_overview_tools_model_menu_and_cards(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 4.0, None))
    client = create_app(config).test_client()
    body = client.get("/").get_data(as_text=True)

    nav_start = body.index('<nav class="nav"')
    nav_end = body.index("</nav>", nav_start)
    nav = body[nav_start:nav_end]
    top_level = nav[: nav.index("<details")]
    assert 'href="/analytics"' not in top_level
    assert 'href="/ais-report"' not in top_level
    assert '<details class="nav-menu">' in nav
    assert "<summary" in nav and "Tools" in nav
    assert 'href="/analytics"' in nav
    assert 'href="/ais-report"' in nav
    assert 'href="https://butler.example" target="_blank" rel="noreferrer"' in nav
    assert "opens in new tab" in nav

    assert "<h2>Tools</h2>" in body
    assert 'class="app native-tool" href="/analytics"' in body
    assert 'class="app native-tool" href="/ais-report"' in body
    assert '<strong>Spec Butler</strong>' in body
    assert 'class="app linked-tool" href="https://butler.example" target="_blank"' in body
    assert '<span class="pill compact">Hub tool</span>' in body
    assert '<span class="pill ok compact">OK</span>' in body
    assert "4.0 ms" not in body

    analytics_body = client.get("/analytics").get_data(as_text=True)
    assert 'class="active" aria-current="page">Analytics</a>' in analytics_body
    assert 'href="https://butler.example" target="_blank" rel="noreferrer" class="external-link" aria-current' not in analytics_body


def test_overview_meeting_banner_only_when_active(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"

[[meetings]]
name = "Past Meeting"
start = "2000-01-01"
end = "2000-01-02"

[[meetings]]
name = "Active Meeting"
start = "2000-01-01"
end = "2099-12-31"
location = "Calgary"
url = "https://meeting.example"
description = "Meeting week"
""")
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 1.0, None))
    body = create_app(load(path)).test_client().get("/").get_data(as_text=True)
    assert "Active Meeting" in body
    assert "Calgary" in body
    assert "https://meeting.example" in body
    assert "Past Meeting" not in body
    # Other pages do not show the meeting banner.
    health_body = create_app(load(path)).test_client().get("/health").get_data(as_text=True)
    assert 'class="meeting-banner"' not in health_body


def test_overview_status_strip_health_warnings_and_daily_job(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[[apps]]
name = "Good"
url = "https://good.example"

[[apps]]
name = "Bad"
url = "https://bad.example"

[jobs.daily_refresh]
type = "command"
schedule = "daily"
command = ["true"]
""")
    config = load(path)
    jobs_dir = config.state_dir / "jobs"
    jobs_dir.mkdir(parents=True)
    finished = "2026-12-15T10:00:00+00:00"
    (jobs_dir / "daily_refresh.json").write_text(
        '{"status": "ok", "started": "2026-12-15T09:59:00+00:00", '
        f'"finished": "{finished}"}}'
    )

    def fake_probe(url, timeout=2.0):
        return (200, 2.0, None) if "good" in url else (500, 2.0, "down")

    monkeypatch.setattr(health, "_probe", fake_probe)
    body = create_app(config).test_client().get("/").get_data(as_text=True)
    assert 'class="status-strip"' in body
    assert "1 ok" in body
    assert "1 failed" in body
    assert " active</a>" in body
    assert 'href="/health"' in body
    assert "daily_refresh" in body
    assert format_timestamp(finished) in body
    assert ">ok</span>" in body


def test_shared_accessibility_nav_and_table_headers(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    monkeypatch.setattr(health, "_probe", lambda url, timeout=2.0: (200, 1.0, None))
    client = create_app(config).test_client()
    body = client.get("/").get_data(as_text=True)
    assert 'class="skip-link" href="#main-content"' in body
    assert '<main id="main-content"' in body
    assert 'aria-current="page">Overview</a>' in body
    assert '<th scope="col">Operation</th>' in body
    assert "/static/live.js" in body
    health_body = client.get("/health").get_data(as_text=True)
    assert 'aria-current="page">Health</a>' in health_body
    assert 'data-health-page' in health_body
    assert 'data-health-generated>' in health_body
    assert '<th scope="col">Job</th>' in health_body
