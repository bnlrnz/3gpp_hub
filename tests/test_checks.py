import sqlite3
from pathlib import Path

from hub.checks import ais_info, scas_divergence, sqlite_counts, sqlite_doc_ids


def make_db(path: Path, docs: int) -> None:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE doc(doc_id PRIMARY KEY)")
    con.execute("CREATE TABLE test(test_id PRIMARY KEY)")
    con.execute("CREATE TABLE test_to_doc(doc_id, test_id)")
    for index in range(docs):
        con.execute("INSERT INTO doc VALUES(?)", (f"doc-{index}",))
    con.commit()
    con.close()


def test_counts_and_match(tmp_path):
    a = tmp_path / "a.db"
    b = tmp_path / "b.db"
    make_db(a, 2)
    make_db(b, 2)
    assert sqlite_counts(a) == {"doc": 2, "test": 0, "test_to_doc": 0}
    assert scas_divergence(a, b)["differ"] is False


def test_missing_viewer_is_divergent(tmp_path):
    a = tmp_path / "a.db"
    make_db(a, 1)
    result = scas_divergence(a, tmp_path / "missing.db")
    assert result["differ"] is True
    assert result["viewer"] is None


def test_no_viewer_configured_returns_none(tmp_path):
    a = tmp_path / "a.db"
    make_db(a, 1)
    assert scas_divergence(a, None) is None


def make_ais_db(path: Path, docs: int, sha: str, refs: int = 21) -> None:
    path.unlink(missing_ok=True)
    make_db(path, docs)
    con = sqlite3.connect(path)
    con.execute(
        "CREATE TABLE ais_doc(ais_version TEXT, ais_date TEXT, source_file TEXT, "
        "sha256 TEXT, ingested_at TEXT)")
    con.execute(
        "CREATE TABLE ais_refinement(ais_version TEXT, sha256 TEXT, refinement_id TEXT)")
    con.execute("INSERT INTO ais_doc VALUES('2.1.1', '01.09.2026', 'AIS_N2.pdf', ?, datetime('now'))", (sha,))
    for index in range(refs):
        con.execute("INSERT INTO ais_refinement VALUES('2.1.1', ?, ?)", (sha, f"R_{index}"))
    con.commit()
    con.close()


def test_ais_divergence_detected_and_cleared(tmp_path):
    a = tmp_path / "a.db"
    b = tmp_path / "b.db"
    make_ais_db(a, 1, "aaaa")
    make_ais_db(b, 1, "bbbb")
    result = scas_divergence(a, b)
    assert result["ais"]["canonical"]["sha256"] == "aaaa"
    assert result["ais"]["canonical"]["refinements"] == 21
    assert result["differ"] is True
    make_ais_db(b, 1, "aaaa")
    assert scas_divergence(a, b)["differ"] is False


def test_ais_info_absent_without_tables(tmp_path):
    a = tmp_path / "a.db"
    make_db(a, 1)
    assert ais_info(a) is None
    assert ais_info(tmp_path / "missing.db") is None
    # No ais key at all for pre-AIS databases (template/back-compat).
    assert "ais" not in scas_divergence(a, a)


def test_doc_ids_reads_doc_table(tmp_path):
    a = tmp_path / "a.db"
    make_db(a, 2)
    assert sqlite_doc_ids(a) == {"doc-0", "doc-1"}
    assert sqlite_doc_ids(tmp_path / "missing.db") is None
