import sys
from pathlib import Path

from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path, auth: str = '[auth]\noperator_token = "secret"\n'):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

{auth}

[jobs.ping]
type = "command"
command = ["{sys.executable}", "-c", "print('ok')"]
""")
    return load(path)


def csrf(client) -> str:
    with client.session_transaction() as session:
        return session.get("csrf", "")


def test_without_token_mutating_routes_are_disabled(tmp_path):
    config = make_config(tmp_path, '')
    client = create_app(config).test_client()

    page = client.get("/login").get_data(as_text=True)
    assert "not configured" in page

    response = client.post("/jobs/ping/run")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert client.get("/actions").status_code == 200


def test_login_logout_flow(tmp_path):
    client = create_app(make_config(tmp_path)).test_client()

    page = client.get("/login").get_data(as_text=True)
    assert "Operator token" in page
    token = csrf(client)
    assert token

    bad = client.post("/login", data={"token": "wrong", "_csrf": token})
    assert bad.status_code == 200
    assert "Invalid operator token" in bad.get_data(as_text=True)
    with client.session_transaction() as session:
        assert not session.get("operator")

    good = client.post("/login", data={"token": "secret", "_csrf": token})
    assert good.status_code == 302
    with client.session_transaction() as session:
        assert session["operator"] is True
        assert session["csrf"] and session["csrf"] != token

    assert "operator" in client.get("/").get_data(as_text=True)

    logout = client.post("/logout", data={"_csrf": csrf(client)})
    assert logout.status_code == 302
    with client.session_transaction() as session:
        assert not session.get("operator")


def test_login_requires_csrf(tmp_path):
    client = create_app(make_config(tmp_path)).test_client()
    client.get("/login")
    response = client.post("/login", data={"token": "secret", "_csrf": "wrong"})
    assert response.status_code == 200
    assert "session expired" in response.get_data(as_text=True)


def test_session_key_is_created(tmp_path):
    config = make_config(tmp_path)
    create_app(config)
    key = config.state_dir / "session.key"
    assert key.is_file()
    assert len(key.read_text().strip()) >= 32
    assert (key.stat().st_mode & 0o777) == 0o600
