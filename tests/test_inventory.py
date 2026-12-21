import json
import sqlite3
from pathlib import Path

from hub.config import load
from hub.health import collect_inventory
from hub.web import create_app


def make_config(tmp_path: Path, body: str):
    path = tmp_path / "config.toml"
    path.write_text(body)
    return load(path)


def make_archive(tmp_path: Path) -> Path:
    archive = tmp_path / "archive"
    archive.mkdir()
    for name in (
        "33511-k00.pdf",
        "33116-j00.pdf",
        "33129-1-020.pdf",
        "33226-k10.pdf",
        "random.pdf",
    ):
        (archive / name).write_bytes(b"%PDF-1.4")
    (archive / "notes.txt").write_text("ignored")
    return archive


def make_catalog(tmp_path: Path) -> Path:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "generated_at": "2026-01-01T00:00:00Z",
        "specs": {
            "33.511": {"title": "Security"},
            "33116": {"title": "Mobility"},
            "33.226": {"title": "Signalling"},
        },
    }))
    return path


def make_scas_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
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
            INSERT INTO doc VALUES('33116-j00', '33.116', 'smf', '18', 2, 1);
            INSERT INTO doc VALUES('33226-k10', '33.226', 'upf', '20', 1, 0);
            INSERT INTO test VALUES('t1');
            INSERT INTO test VALUES('t2');
            INSERT INTO test_to_doc VALUES('33511-k00', 't1');
            INSERT INTO test_to_doc VALUES('33116-j00', 't2');
        """)
        con.commit()
    finally:
        con.close()


def inventory_config() -> str:
    return """
[state]
dir = "state"

[inventory]
spec_archive = "archive"
spec_catalog = "catalog.json"
spec_expected = "expected.txt"
scas_expected = "scas_expected.txt"
"""


def test_inventory_counts_and_matching(tmp_path):
    config = make_config(tmp_path, inventory_config())
    make_archive(tmp_path)
    make_catalog(tmp_path)
    (tmp_path / "expected.txt").write_text(
        "33.511\n33116\n# a comment\n\n33.999\n"
    )
    (tmp_path / "scas_expected.txt").write_text("33.511\n33116\n33.999\n")

    state_scas = config.state_dir / "scas"
    make_scas_db(state_scas / "scas.db")
    (state_scas / "33511-k00.zip").write_bytes(b"zip")
    (state_scas / "33999-x00.zip").write_bytes(b"zip")

    result = collect_inventory(config)
    assert set(result) == {"spec_archive", "scas", "summary", "warnings"}

    archive = result["spec_archive"]
    assert archive["exists"] is True
    assert archive["pdf_count"] == 5
    assert archive["doc_count"] == 4
    assert archive["release_count"] == 2
    assert archive["catalog"]["specs"] == 3
    assert archive["catalog"]["generated_at"] == "2026-01-01T00:00:00Z"
    assert archive["parse_failures"] == {"count": 1, "items": ["random.pdf"]}
    assert archive["missing_titles"] == {"count": 1, "items": ["33.129-1"]}
    assert archive["latest"][0] == "33.226 k10"
    assert archive["latest"][1] == "33.511 k00"
    assert archive["expected_count"] == 3
    assert archive["missing"] == {"count": 1, "items": ["33.999"]}
    assert archive["unexpected"] == {
        "count": 2, "items": ["33.129-1", "33.226"],
    }

    scas = result["scas"]
    assert scas["exists"] is True
    assert scas["docs"] == 3
    assert scas["tests"] == 2
    assert scas["links"] == 2
    assert scas["releases"] == [
        {"release": "20", "count": 1},
        {"release": "19", "count": 1},
        {"release": "18", "count": 1},
    ]
    assert len(scas["latest"]) == 3
    assert scas["zip_count"] == 2
    assert scas["unprocessed_zips"] == {
        "count": 1, "items": ["33999-x00.zip"],
    }
    assert scas["expected_count"] == 3
    assert scas["missing"] == {"count": 1, "items": ["33999"]}
    assert scas["unexpected"] == {"count": 1, "items": ["33226"]}
    assert scas["divergence"] is None

    assert result["warnings"] == []
    summary = {item["label"]: item["value"] for item in result["summary"]}
    assert len(result["summary"]) <= 8
    assert summary["Spec PDFs"] == 5
    assert summary["Unique specs"] == 4
    assert summary["SCAS docs"] == 3
    assert summary["SCAS tests"] == 2
    assert summary["Warnings"] == 0


def test_docx_fallback_is_reported(tmp_path):
    config = make_config(tmp_path, inventory_config())
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "33511-k00.pdf").write_bytes(b"%PDF-1.4")
    (archive / "23502-k40.docx").write_bytes(b"PK")
    (archive / "33511-k00.docx").write_bytes(b"PK")  # same stem as PDF: not fallback
    make_catalog(tmp_path)
    (tmp_path / "expected.txt").write_text("33.511\n23.502\n")
    (tmp_path / "scas_expected.txt").write_text("33.511\n")

    result = collect_inventory(config)
    spec_archive = result["spec_archive"]
    assert spec_archive["pdf_count"] == 1
    assert spec_archive["docx_count"] == 2
    assert spec_archive["conversion_failures"] == {
        "count": 1, "items": ["23.502 k40"],
    }
    assert "23.502 k40" in spec_archive["latest"]
    assert any(
        warning["source"] == "spec_archive" and "DOCX fallback" in warning["message"]
        for warning in result["warnings"]
    )
    summary = {item["label"]: item["value"] for item in result["summary"]}
    assert summary["DOCX fallbacks"] == 1

    body = create_app(config).test_client().get("/health").get_data(as_text=True)
    assert "23.502 k40" in body
    assert "DOCX fallback" in body


def test_health_page_renders_non_empty_inventory_lists(tmp_path):
    config = make_config(tmp_path, inventory_config())
    make_archive(tmp_path)
    make_catalog(tmp_path)
    (tmp_path / "expected.txt").write_text("33.511\n33.999\n")
    (tmp_path / "scas_expected.txt").write_text("33.511\n33.999\n")
    state_scas = config.state_dir / "scas"
    make_scas_db(state_scas / "scas.db")
    (state_scas / "33999-x00.zip").write_bytes(b"zip")

    response = create_app(config).test_client().get("/health")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "33999-x00.zip" in body
    assert "33.999" in body
    assert "random.pdf" in body


def test_missing_paths_become_warnings(tmp_path):
    config = make_config(tmp_path, """
[state]
dir = "state"

[inventory]
spec_archive = "no-archive"
spec_catalog = "no-catalog.json"
spec_expected = "no-expected.txt"
scas_expected = "no-scas-expected.txt"
""")

    result = collect_inventory(config)
    assert result["spec_archive"]["exists"] is False
    assert result["spec_archive"]["pdf_count"] == 0
    assert result["scas"]["exists"] is False
    assert result["scas"]["docs"] == 0

    sources = {warning["source"] for warning in result["warnings"]}
    assert {"spec_archive", "spec_catalog", "spec_expected", "scas"} <= sources
    assert all(warning["message"] for warning in result["warnings"])


def test_broken_scas_database_is_reported(tmp_path):
    config = make_config(tmp_path, """
[state]
dir = "state"
""")
    scas = config.state_dir / "scas"
    scas.mkdir(parents=True)
    (scas / "scas.db").write_bytes(b"not a database")

    result = collect_inventory(config)
    assert result["scas"]["exists"] is True
    assert result["scas"]["docs"] == 0
    assert result["scas"]["error"]
    assert any(w["source"] == "scas" for w in result["warnings"])


def test_viewer_divergence(tmp_path):
    viewer = tmp_path / "viewer.db"
    config = make_config(tmp_path, f"""
[state]
dir = "state"

[jobs.scas]
type = "scas"
downloader = "downloader.py"
scas_list = "scas_list.txt"
processor = "processor.py"
viewer_database = "{viewer}"
""")
    make_scas_db(config.state_dir / "scas" / "scas.db")

    con = sqlite3.connect(viewer)
    try:
        con.executescript("""
            CREATE TABLE doc(doc_id TEXT PRIMARY KEY);
            CREATE TABLE test(test_id TEXT PRIMARY KEY);
            CREATE TABLE test_to_doc(doc_id TEXT, test_id TEXT);
            INSERT INTO doc VALUES('33511-k00');
        """)
        con.commit()
    finally:
        con.close()

    result = collect_inventory(config)
    divergence = result["scas"]["divergence"]
    assert divergence is not None
    assert divergence["differ"] is True
    assert divergence["canonical"]["doc"] == 3
    assert divergence["viewer"]["doc"] == 1


def test_missing_scas_expected_and_bad_catalog(tmp_path):
    config = make_config(tmp_path, """
[state]
dir = "state"

[inventory]
spec_archive = "archive"
spec_catalog = "catalog.json"
scas_expected = "missing-scas.txt"
""")
    make_archive(tmp_path)
    (tmp_path / "catalog.json").write_text("{bad json")
    make_scas_db(config.state_dir / "scas" / "scas.db")

    result = collect_inventory(config)
    assert result["spec_archive"]["missing_titles"] == {"count": 0, "items": []}
    sources = {warning["source"] for warning in result["warnings"]}
    assert {"spec_catalog", "scas_expected"} <= sources
