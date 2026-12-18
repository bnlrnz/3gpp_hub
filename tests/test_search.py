from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from hub import search
from hub.config import load
from hub.web import create_app


def make_config(tmp_path: Path, extra_app: str = ""):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
category = "Specifications"

[[apps]]
name = "SCAS Browser"
url = "https://scas.example"
category = "SCAS"

[[apps]]
name = "SA3 Document Manager"
url = "https://sa3.example"
category = "Meetings"

[[apps]]
name = "Unknown Tool"
url = "https://unknown.example"
""" + extra_app)
    return load(path)


def test_search_provider_discovery_and_kinds(tmp_path):
    config = make_config(tmp_path)
    providers = search.discover_providers(config)
    assert [p["kind"] for p in providers] == [
        "spec_butler", "scas_browser", "sa3_documents",
    ]
    assert providers[0]["endpoint"] == "https://butler.example/api/search"
    assert providers[1]["endpoint"] == "https://scas.example/search"
    assert providers[2]["endpoint"] == "https://sa3.example/meetings"


def test_search_fans_out_groups_results_and_isolates_errors(tmp_path, monkeypatch):
    config = make_config(tmp_path)
    calls = {}

    def fake_fetch(url, timeout=2.5):
        calls[url] = timeout
        if "butler" in url:
            return {
                "specs": [
                    {
                        "display_title": "Security architecture <b>",
                        "doc_number": "33.501",
                        "version_label": "18.4.0",
                        "release_label": "Rel-18",
                        "filename": "33501-i40.pdf",
                        "url": "/static/33501-i40.pdf",
                    }
                ]
            }
        if "scas" in url:
            return {
                "results": [
                    {
                        "nf_name": "AMF",
                        "version": "18.4.0",
                        "doc_number": "33.501",
                        "doc_id": "33501-i40",
                        "section_nr": "5.1",
                        "section_title": "Integrity",
                        "test_name": "TC_01",
                        "url": "/33.501/33501-i40#5.1",
                    }
                ]
            }
        if "sa3" in url:
            return {"success": True, "meetings": ["TSGS3_131_Calgary", "TSGS3_130_Prague"]}
        raise AssertionError(url)

    monkeypatch.setattr(search, "_fetch_json", fake_fetch)
    client = create_app(config).test_client()
    response = client.get("/search?q=33.501")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Spec Butler" in body
    assert "Security architecture &lt;b&gt;" in body
    assert "https://butler.example/static/33501-i40.pdf" in body
    assert "https://scas.example/33.501/33501-i40#5.1" in body
    assert "AMF" in body and "Integrity" in body
    assert "TSGS3_131_Calgary" not in body  # SA3 meetings are filtered by query
    assert "Search failed" not in body

    scas_url = next(url for url in calls if "scas" in url)
    scas_query = parse_qs(urlsplit(scas_url).query)
    assert scas_query["q"] == ["33.501"]
    assert scas_query["format"] == ["json"]

    # SA3 meeting name matches are exposed with a link to its web UI.
    body = client.get("/search?q=Calgary").get_data(as_text=True)
    assert "TSGS3_131_Calgary" in body
    assert "https://sa3.example/webui" in body


def test_search_provider_errors_do_not_fail_page(tmp_path, monkeypatch):
    config = make_config(tmp_path)

    def fake_fetch(url, timeout=2.5):
        if "butler" in url:
            raise TimeoutError("timed out")
        if "scas" in url:
            return {"results": []}
        return {"success": True, "meetings": ["TSGS3_131_Calgary"]}

    monkeypatch.setattr(search, "_fetch_json", fake_fetch)
    body = create_app(config).test_client().get("/search?q=Calgary").get_data(as_text=True)
    assert "Search failed: timed out" in body
    assert "No matches." in body
    assert "TSGS3_131_Calgary" in body


def test_search_url_override_and_open_no_query(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text("""
[state]
dir = "state"

[[apps]]
name = "Spec Butler"
url = "https://butler.example"
search_url = "https://custom.example/find"

[[apps]]
name = "SCAS Browser"
url = "https://scas.example"
""")
    config = load(path)
    called = []

    def fake_fetch(url, timeout=2.5):
        called.append(url)
        if "custom.example" in url:
            return {"specs": []}
        if "scas" in url:
            return {"results": []}
        return {"success": True, "meetings": []}

    monkeypatch.setattr(search, "_fetch_json", fake_fetch)
    client = create_app(config).test_client()
    # No query performs no upstream calls and lists providers.
    body = client.get("/search").get_data(as_text=True)
    assert called == []
    assert "Spec Butler" in body and "SCAS Browser" in body

    body = client.get("/search?q=33.501").get_data(as_text=True)
    assert any(url.startswith("https://custom.example/find?q=33.501") for url in called)
    assert "No matches." in body


def test_search_skips_when_no_providers(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[state]\ndir = "state"\n')
    config = load(path)
    body = create_app(config).test_client().get("/search?q=x").get_data(as_text=True)
    assert "No search providers are configured" in body
