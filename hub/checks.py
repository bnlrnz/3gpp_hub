"""Read-only divergence checks between the hub's data and the apps' data."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCAS_TABLES = ("doc", "test", "test_to_doc")


def sqlite_counts(path: str | Path | None) -> dict[str, int] | None:
    if not path:
        return None
    db = Path(path)
    if not db.is_file():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        names = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        return {
            table: con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in SCAS_TABLES
            if table in names
        }
    finally:
        con.close()


def sqlite_doc_ids(path: str | Path | None) -> set[str] | None:
    """Return the doc IDs in a SCAS database, or None if it cannot be read."""
    if not path:
        return None
    db = Path(path)
    if not db.is_file():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        tables = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "doc" not in tables:
            return None
        return {row[0] for row in con.execute("SELECT doc_id FROM doc")}
    except sqlite3.DatabaseError:
        return None
    finally:
        con.close()


def ais_info(path: str | Path | None) -> dict | None:
    """Latest ingested AIS N2 version in a SCAS database, or None.

    Returns None when the file or the ais_doc table is absent, so older
    databases without AIS tables keep working.
    """
    if not path:
        return None
    db = Path(path)
    if not db.is_file():
        return None
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        names = {row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if "ais_doc" not in names:
            return None
        order = "ingested_at DESC" if "ingested_at" in {
            row[1] for row in con.execute("PRAGMA table_info(ais_doc)")
        } else "ais_version DESC"
        row = con.execute(
            f"SELECT ais_version, sha256 FROM ais_doc ORDER BY {order} LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        count = 0
        if "ais_refinement" in names:
            count = con.execute(
                "SELECT count(*) FROM ais_refinement WHERE ais_version=? AND sha256=?",
                row,
            ).fetchone()[0]
        return {"ais_version": row[0], "sha256": (row[1] or "")[:12], "refinements": count}
    except sqlite3.DatabaseError:
        return None
    finally:
        con.close()


def scas_divergence(canonical: str | Path | None, viewer: str | Path | None) -> dict | None:
    """Compare the hub's canonical SCAS database with a viewer's copy.

    Returns None when no viewer copy is configured. A viewer database that does
    not exist counts as divergent, so a stale viewer is visible on the page.
    When either database carries AIS N2 tables, their latest ingested AIS
    version is compared too and folded into ``differ``.
    """
    if not viewer:
        return None
    canonical_counts = sqlite_counts(canonical)
    viewer_counts = sqlite_counts(viewer)
    if canonical_counts is None and viewer_counts is None:
        return None
    result = {
        "canonical": canonical_counts,
        "viewer": viewer_counts,
        "differ": canonical_counts != viewer_counts,
    }
    canonical_ais = ais_info(canonical)
    viewer_ais = ais_info(viewer)
    if canonical_ais is not None or viewer_ais is not None:
        result["ais"] = {"canonical": canonical_ais, "viewer": viewer_ais}
        result["differ"] = bool(result["differ"] or canonical_ais != viewer_ais)
    return result
