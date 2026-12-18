from pathlib import Path

from hub.config import App, default_app_icon, load, resolve_app_icon, slugify_app_name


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


def test_app_icon_fallback_by_slugified_name():
    assert slugify_app_name("Spec Butler") == "spec-butler"
    assert slugify_app_name("SCAS Browser") == "scas-browser"
    assert default_app_icon("Spec Butler") == "logos/spec-butler.svg"
    assert default_app_icon("SCAS Browser") == "logos/scas-browser.svg"
    assert default_app_icon("SA3 Document Manager") == "logos/sa3-doc-manager.svg"
    assert default_app_icon("No Such App") == ""
    assert App(name="Spec Butler", url="https://x.example").icon == (
        "logos/spec-butler.svg"
    )
    assert App(name="SA3 Document Manager", url="https://x.example").icon == (
        "logos/sa3-doc-manager.svg"
    )
    assert App(name="No Such App", url="https://x.example").icon == ""


def test_app_icon_explicit_takes_precedence(tmp_path):
    assert resolve_app_icon("Spec Butler", "logos/hub.svg") == "logos/hub.svg"
    assert App(
        name="Spec Butler", url="https://x.example", icon="logos/hub.svg"
    ).icon == "logos/hub.svg"
    path = write_config(tmp_path, """
[state]
dir = "data"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"

[[apps]]
name = "SCAS Browser"
url = "https://scas.example"
icon = "logos/hub.svg"

[[apps]]
name = "SA3 Document Manager"
url = "https://sa3.example"

[[apps]]
name = "Unknown Tool"
url = "https://unknown.example"
""")
    config = load(path)
    assert [app.icon for app in config.apps] == [
        "logos/spec-butler.svg",
        "logos/hub.svg",
        "logos/sa3-doc-manager.svg",
        "",
    ]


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


def test_rejects_scas_etsi_ingest_without_python(tmp_path):
    path = write_config(tmp_path, """
[jobs.scas]
type = "scas"
downloader = "/tmp/downloader.py"
processor = "/tmp/processor.py"
scas_list = "/tmp/scas_list.txt"
etsi_ingest = "/tmp/etsi_ingest.py"
""")
    try:
        load(path)
    except ValueError as error:
        assert "etsi_python" in str(error)
    else:
        raise AssertionError("expected ValueError")


def test_loads_scas_etsi_ingest_settings(tmp_path):
    path = write_config(tmp_path, """
[jobs.scas]
type = "scas"
downloader = "/tmp/downloader.py"
processor = "/tmp/processor.py"
scas_list = "/tmp/scas_list.txt"
etsi_ingest = "/tmp/etsi_ingest.py"
etsi_python = "/tmp/python3"
""")
    job = load(path).jobs["scas"]
    assert job.etsi_ingest == "/tmp/etsi_ingest.py"
    assert job.etsi_python == "/tmp/python3"


def test_loads_inventory_watchlist_and_app_details(tmp_path):
    path = write_config(tmp_path, """
[state]
dir = "data"

[[apps]]
name = "Butler"
url = "https://butler.example"
health_url = "https://butler.example/healthz"
category = "Specifications"

[inventory]
spec_archive = "archive"
spec_catalog = "catalog.json"
spec_expected = "docs.txt"
scas_expected = "/opt/scas.txt"

[watchlist]
specs = ["33.128"]
scas = ["33511", "33.514"]
kinds = ["scas.new_document"]
""")
    config = load(path)
    app = config.apps[0]
    assert app.health_url == "https://butler.example/healthz"
    assert app.category == "Specifications"
    assert config.inventory.spec_archive == (tmp_path / "archive").resolve()
    assert config.inventory.spec_catalog == (tmp_path / "catalog.json").resolve()
    assert config.inventory.spec_expected == (tmp_path / "docs.txt").resolve()
    assert config.inventory.scas_expected == Path("/opt/scas.txt")
    assert config.watchlist.specs == ["33.128"]
    assert config.watchlist.scas == ["33511", "33.514"]
    assert config.watchlist.kinds == ["scas.new_document"]


def test_analytics_defaults_to_state_cache(tmp_path):
    path = write_config(tmp_path, """
[state]
dir = "data"
""")
    config = load(path)
    assert config.analytics.enabled is False
    assert config.analytics.tools == []
    assert config.analytics.cache_dir == (tmp_path / "data" / "analytics").resolve()
    assert config.analytics.max_runs == 100


def test_loads_analytics_tools_with_relative_paths(tmp_path):
    path = write_config(tmp_path, """
[state]
dir = "data"

[analytics]
enabled = true
cache_dir = "analytics-cache"
max_runs = 20

[[analytics.tools]]
name = "SA3 contributions"
kind = "sa3_stats"
repo = "stats"
data_dir = "stats/data"
python = "venv/bin/python"
timeout = 120

[[analytics.tools]]
name = "Stats mirror"
kind = "sa3_stats"
repo = "/opt/stats-mirror"
""")
    config = load(path)
    assert config.analytics.enabled is True
    assert config.analytics.cache_dir == (tmp_path / "analytics-cache").resolve()
    assert config.analytics.max_runs == 20
    first, second = config.analytics.tools
    assert first.repo == (tmp_path / "stats").resolve()
    assert first.data_dir == (tmp_path / "stats" / "data").resolve()
    assert first.python == str((tmp_path / "venv" / "bin" / "python").resolve())
    assert first.timeout == 120
    assert second.repo == Path("/opt/stats-mirror")
    assert second.python  # defaults to the running interpreter


def test_rejects_unknown_analytics_kind(tmp_path):
    path = write_config(tmp_path, """
[[analytics.tools]]
name = "Other"
kind = "spreadsheet"
repo = "/opt/other"
""")
    try:
        load(path)
    except ValueError as error:
        assert "unknown kind" in str(error)
    else:
        raise AssertionError("expected ValueError")

    # The separate 3gpp_stats_countries tool (kind gpp_stats) was merged
    # into 3gpp_stats and is no longer a valid analytics tool kind.
    path = write_config(tmp_path, """
[[analytics.tools]]
name = "Countries"
kind = "gpp_stats"
repo = "/opt/countries"
""")
    try:
        load(path)
    except ValueError as error:
        assert "unknown kind" in str(error)
    else:
        raise AssertionError("expected ValueError")


def test_rejects_duplicate_analytics_tool(tmp_path):
    path = write_config(tmp_path, """
[[analytics.tools]]
name = "Stats"
kind = "sa3_stats"
repo = "/opt/stats"

[[analytics.tools]]
name = "Stats"
kind = "sa3_stats"
repo = "/opt/other"
""")
    try:
        load(path)
    except ValueError as error:
        assert "duplicate analytics tool" in str(error)
    else:
        raise AssertionError("expected ValueError")


def test_loads_auth_and_actions(tmp_path):
    path = write_config(tmp_path, """
[state]
dir = "state"

[auth]
operator_token_file = "token"
cookie_secure = true

[jobs.ping]
type = "command"
command = ["true"]

[actions.rebuild]
label = "Rebuild"
type = "job"
job = "ping"
confirm = true

[actions.refresh]
type = "command"
command = ["refresh", "--all"]
cwd = "work"
timeout = 60

[actions.fetch]
type = "http"
url = "https://butler.example/api/fetch"
method = "post"
json = { documents = ["33.128"] }
""")
    config = load(path)
    assert config.auth.operator_token_file == (tmp_path / "token").resolve()
    assert config.auth.cookie_secure is True
    assert config.actions["rebuild"].job == "ping"
    assert config.actions["rebuild"].confirm is True
    assert config.actions["refresh"].cwd == (tmp_path / "work").resolve()
    assert config.actions["refresh"].timeout == 60
    assert config.actions["fetch"].method == "POST"
    assert config.actions["fetch"].json_body == {"documents": ["33.128"]}


def test_rejects_invalid_actions(tmp_path):
    cases = [
        ("[actions.bad]\ntype = \"shell\"\n", "unknown type"),
        ("[actions.bad]\ntype = \"job\"\njob = \"missing\"\n", "configured job"),
        ("[actions.bad]\ntype = \"command\"\n", "needs a command"),
        ("[actions.bad]\ntype = \"http\"\n", "needs a url"),
        (
            "[actions.bad]\ntype = \"http\"\nurl = \"http://x\"\nmethod = \"TRACE\"\n",
            "unsupported HTTP method",
        ),
    ]
    for body, message in cases:
        path = write_config(tmp_path, body)
        try:
            load(path)
        except ValueError as error:
            assert message in str(error)
        else:
            raise AssertionError(f"expected ValueError for {body!r}")


def test_loads_meetings_and_search_url(tmp_path):
    path = write_config(tmp_path, """
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
search_url = "https://butler.example/custom"

[[meetings]]
name = "SA3#131 Calgary"
start = "2026-12-14"
end = "2026-12-18"
location = "Calgary"
url = "https://sa3.example/webui"
description = "Meeting week"
""")
    config = load(path)
    assert config.apps[0].search_url == "https://butler.example/custom"
    meeting = config.meetings[0]
    assert meeting.name == "SA3#131 Calgary"
    assert meeting.location == "Calgary"
    assert meeting.start.date().isoformat() == "2026-12-14"
    assert meeting.end.hour == 23 and meeting.end.minute == 59
    assert meeting.start.tzinfo is not None


def test_active_meetings_inclusive_and_timezone_aware(tmp_path):
    from datetime import datetime, timezone

    from hub.config import active_meetings

    path = write_config(tmp_path, """
[[meetings]]
name = "Window"
start = "2026-12-14T08:00:00+00:00"
end = "2026-12-14T10:00:00Z"

[[meetings]]
name = "Later"
start = "2026-12-15T08:00:00+00:00"
end = "2026-12-15T10:00:00+00:00"
""")
    config = load(path)
    at_start = datetime(2026, 12, 14, 8, 0, tzinfo=timezone.utc)
    at_end = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    assert [m.name for m in active_meetings(config, at_start)] == ["Window"]
    assert [m.name for m in active_meetings(config, at_end)] == ["Window"]
    assert active_meetings(config, datetime(2026, 12, 14, 10, 0, 1, tzinfo=timezone.utc)) == []


def test_rejects_invalid_meeting(tmp_path):
    cases = [
        ("[[meetings]]\nname = \"X\"\nstart = \"nope\"\nend = \"2026-01-01\"\n", "invalid ISO"),
        ("[[meetings]]\nname = \"X\"\nstart = \"2026-01-02\"\nend = \"2026-01-01\"\n", "before start"),
        ("[[meetings]]\nstart = \"2026-01-01\"\nend = \"2026-01-02\"\n", "needs a name"),
    ]
    for body, message in cases:
        path = write_config(tmp_path, body)
        try:
            load(path)
        except ValueError as error:
            assert message in str(error)
        else:
            raise AssertionError(f"expected ValueError for {body!r}")
