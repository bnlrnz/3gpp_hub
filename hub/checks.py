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


def scas_divergence(canonical: str | Path | None, viewer: str | Path | None) -> dict | None:
    """Compare the hub's canonical SCAS database with a viewer's copy.

    Returns None when no viewer copy is configured. A viewer database that does
    not exist counts as divergent, so a stale viewer is visible on the page.
    """
    if not viewer:
        return None
    canonical_counts = sqlite_counts(canonical)
    viewer_counts = sqlite_counts(viewer)
    if canonical_counts is None and viewer_counts is None:
        return None
    return {
        "canonical": canonical_counts,
        "viewer": viewer_counts,
        "differ": canonical_counts != viewer_counts,
    }
