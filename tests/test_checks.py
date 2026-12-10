import sqlite3
from pathlib import Path

from hub.checks import scas_divergence, sqlite_counts, sqlite_doc_ids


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


def test_doc_ids_reads_doc_table(tmp_path):
    a = tmp_path / "a.db"
    make_db(a, 2)
    assert sqlite_doc_ids(a) == {"doc-0", "doc-1"}
    assert sqlite_doc_ids(tmp_path / "missing.db") is None
