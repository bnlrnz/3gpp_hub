import json
import sys
from pathlib import Path

import pytest

from hub import publications
from hub.config import load
from hub.web import create_app

PNG_A = b"\x89PNG\r\n\x1a\n" + b"chart-a"
PNG_B = b"\x89PNG\r\n\x1a\n" + b"chart-b"


def make_config(tmp_path: Path, *, public: bool = True):
    path = tmp_path / "config.toml"
    path.write_text(f"""
[state]
dir = "state"

[auth]
operator_token = "secret"

[access]
public = {"true" if public else "false"}

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
health_url = "https://butler.example/healthz"
status_url = "https://butler.example/api/status"
description = "Specs"
public = true

[[apps]]
name = "Internal Console"
url = "https://internal.example"
health_url = "https://internal.example/health"
description = "Not for visitors"
""")
    config = load(path)
    config.state_dir.mkdir(parents=True, exist_ok=True)
    return config


def login(client):
    with client.session_transaction() as session:
        session["operator"] = True
        session["csrf"] = "test-csrf"


def write_run(config, *, run_id="run1", image=PNG_A, status="ok"):
    run_dir = Path(config.analytics.cache_dir) / "sa3" / "runs" / run_id
    artifacts_dir = run_dir / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    (artifacts_dir / "chart.png").write_bytes(image)
    (artifacts_dir / "chart.txt").write_text("delegate,secret\nAda,42\n")
    (artifacts_dir / "data.csv").write_text("delegate,secret\nAda,42\n")
    manifest = {
        "id": run_id,
        "tool_slug": "sa3",
        "status": status,
        "recipe": "sa3.plot",
        "params": {"source": "login-gated-cache"},
        "command": ["stats.py", "plot", "--secret-input"],
        "artifacts": [
            {"name": "chart.png", "path": "chart.png", "kind": "image"},
            {
                "name": "chart.txt",
                "path": "chart.txt",
                "kind": "text",
                "sidecar": {"path": "chart.txt"},
            },
            {"name": "data.csv", "path": "data.csv", "kind": "table"},
        ],
    }
    (run_dir / "manifest.json").write_text(json.dumps(manifest))
    return run_dir


def publish_chart(config, **overrides):
    options = {
        "tool_slug": "sa3",
        "run_id": "run1",
        "artifact_path": "chart.png",
        "title": "Country attendance",
        "description": "Aggregate attendance by country.",
        "release_id": "country-attendance",
    }
    options.update(overrides)
    return publications.publish(config, **options)


def test_public_landing_is_a_reduced_projection(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()

    response = client.get("/")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Spec Butler" in body
    assert "https://butler.example" in body
    assert "Internal Console" not in body
    assert "internal.example" not in body
    assert "butler.example/healthz" not in body
    assert "butler.example/api/status" not in body
    for private_text in (
        "At a glance",
        "Operations",
        "Recent changes",
        "Open health",
        "Operator login",
    ):
        assert private_text not in body
    assert 'href="/health"' not in body
    assert 'href="/actions"' not in body
    assert response.headers["Cache-Control"] == "private, no-store"


def test_private_reads_are_hidden_from_public_visitors(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()

    for url in (
        "/health",
        "/health/data",
        "/actions",
        "/actions/scas/status",
        "/changes",
        "/changes/data",
        "/analytics/runs",
        "/analytics/status/sa3/run1",
        "/analytics/artifact/sa3/run1/chart.png",
        "/analytics/artifact/sa3/imported/chart.png",
    ):
        assert client.get(url).status_code == 404, url

    assert client.get("/healthz").status_code == 200


def test_operator_still_sees_the_full_hub(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()
    login(client)

    home = client.get("/").get_data(as_text=True)
    assert "Internal Console" in home
    assert "At a glance" in home
    assert "Operations" in home
    assert "Recent changes" in home
    assert 'href="/health"' in home
    assert 'href="/actions"' in home
    assert client.get("/health").status_code == 200
    assert client.get("/actions").status_code == 200
    assert client.get("/changes").status_code == 200
    assert client.get("/analytics/runs").status_code == 200


def test_mutations_do_not_run_for_public_visitors(tmp_path):
    config = make_config(tmp_path)
    client = create_app(config).test_client()

    for url in (
        "/changes/refresh",
        "/analytics/import",
        "/analytics/download-visible",
    ):
        response = client.post(url)
        assert response.status_code == 302, url
        assert "/login" in response.headers["Location"]
    assert client.post("/analytics/generate").status_code == 403
    assert client.post("/jobs/ping/run").status_code == 302
    assert not (config.state_dir / "feed.sqlite").exists()


def test_publish_exposes_only_the_image_and_reviewed_metadata(tmp_path):
    config = make_config(tmp_path)
    write_run(config)
    entry = publish_chart(config)

    client = create_app(config).test_client()
    page = client.get("/analytics")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "Country attendance" in body
    assert "Aggregate attendance by country." in body
    assert entry["digest"] in body
    assert 'id="analytics-data"' not in body
    assert 'id="generate-button"' not in body
    for private in (
        "run1",
        "sa3.plot",
        "login-gated-cache",
        "--secret-input",
        "chart.txt",
        "data.csv",
        "Ada",
        "Delegate share",
    ):
        assert private not in body

    url = (
        f"/analytics/public/{entry['id']}/{entry['digest']}/{entry['filename']}"
    )
    image = client.get(url)
    assert image.status_code == 200
    assert image.data == PNG_A
    assert image.mimetype == "image/png"
    assert image.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert image.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in image.headers["Content-Security-Policy"]

    assert client.get(url.replace(entry["digest"], "0" * 16)).status_code == 404
    assert client.get(url.replace(entry["filename"], "other.png")).status_code == 404

    catalog = (config.state_dir / "public" / "analytics" / "catalog.json").read_text()
    assert "run1" not in catalog
    assert "chart.png" not in catalog
    assert "login-gated-cache" not in catalog


def test_public_landing_and_public_analytics_link_to_release(tmp_path):
    config = make_config(tmp_path)
    write_run(config)
    entry = publish_chart(config)
    client = create_app(config).test_client()

    for url in ("/", "/analytics"):
        body = client.get(url).get_data(as_text=True)
        assert "Country attendance" in body
        assert entry["digest"] in body
        assert "Internal Console" not in body


def test_republication_is_pinned_and_unpublish_removes_bytes(tmp_path):
    config = make_config(tmp_path)
    run_dir = write_run(config)
    first = publish_chart(config)
    old_url = (
        f"/analytics/public/{first['id']}/{first['digest']}/{first['filename']}"
    )
    old_path = config.state_dir / "public" / "analytics" / "files" / first["file"]
    assert old_path.is_file()

    # Regenerating or rewriting the private run does not change public content.
    (run_dir / "artifacts" / "chart.png").write_bytes(PNG_B)
    client = create_app(config).test_client()
    assert client.get(old_url).data == PNG_A
    assert publications.public_releases(config)[0]["sha256"] == first["sha256"]

    second = publish_chart(config)
    assert second["digest"] != first["digest"]
    assert client.get(old_url).status_code == 404
    new_url = (
        f"/analytics/public/{second['id']}/{second['digest']}/{second['filename']}"
    )
    assert client.get(new_url).data == PNG_B
    assert not old_path.exists()

    assert publications.unpublish(config, second["id"]) is True
    assert client.get(new_url).status_code == 404
    assert not (
        config.state_dir / "public" / "analytics" / "files" / second["file"]
    ).exists()
    assert "No public analytics" in client.get("/analytics").get_data(as_text=True)


@pytest.mark.parametrize(
    ("artifact", "title", "message"),
    [
        ("chart.txt", "Chart", "only image artifacts"),
        ("data.csv", "Chart", "only image artifacts"),
        ("chart.png", "", "title is required"),
    ],
)
def test_publish_rejects_non_images_and_missing_metadata(
    tmp_path, artifact, title, message
):
    config = make_config(tmp_path)
    write_run(config)
    with pytest.raises(ValueError, match=message):
        publish_chart(config, artifact_path=artifact, title=title)


def test_publish_rejects_svg_and_disguised_files(tmp_path):
    config = make_config(tmp_path)
    run_dir = write_run(config)
    artifacts = run_dir / "artifacts"
    (artifacts / "chart.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    (artifacts / "fake.png").write_text("<html><script>alert(1)</script></html>")
    manifest = json.loads((run_dir / "manifest.json").read_text())
    manifest["artifacts"].extend(
        [
            {"name": "chart.svg", "path": "chart.svg", "kind": "image"},
            {"name": "fake.png", "path": "fake.png", "kind": "image"},
        ]
    )
    (run_dir / "manifest.json").write_text(json.dumps(manifest))

    with pytest.raises(ValueError, match="raster"):
        publish_chart(config, artifact_path="chart.svg", title="Vector")
    with pytest.raises(ValueError, match="PNG, JPEG, GIF or WebP"):
        publish_chart(config, artifact_path="fake.png", title="Fake")
    assert publications.public_releases(config) == []


def test_cli_publish_list_and_unpublish(tmp_path, monkeypatch, capsys):
    from hub.__main__ import main

    config = make_config(tmp_path)
    write_run(config)
    base = ["3gpp-hub", "-c", str(tmp_path / "config.toml")]

    monkeypatch.setattr(
        sys,
        "argv",
        base
        + [
            "publish",
            "--tool",
            "sa3",
            "--run",
            "run1",
            "--artifact",
            "chart.png",
            "--title",
            "Country attendance",
        ],
    )
    assert main() == 0
    assert "country-attendance" in capsys.readouterr().out

    monkeypatch.setattr(sys, "argv", base + ["publications"])
    assert main() == 0
    listed = capsys.readouterr().out
    assert "country-attendance" in listed
    assert "Country attendance" in listed

    monkeypatch.setattr(sys, "argv", base + ["unpublish", "country-attendance"])
    assert main() == 0
    assert publications.public_releases(config) == []


def test_public_off_keeps_existing_reverse_proxy_mode(tmp_path):
    config = make_config(tmp_path, public=False)
    client = create_app(config).test_client()

    home = client.get("/").get_data(as_text=True)
    assert "Internal Console" in home
    assert "At a glance" in home
    assert "Operations" in home
    for url in ("/health", "/actions", "/changes", "/analytics/runs"):
        assert client.get(url).status_code == 200, url
    # Analytics is disabled in this fixture, but the old operator page is
    # rendered rather than the separate public gallery.
    analytics_page = client.get("/analytics").get_data(as_text=True)
    assert "Analytics disabled" in analytics_page
    assert "No public analytics have been published" not in analytics_page
