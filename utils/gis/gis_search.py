"""
gis_search.py
-------------
Name search over alternate_names with SQLite FTS5 (unicode61 tokenizer, diacritics removed).
User input is never passed to FTS5 as query syntax: each word is quoted and used as a prefix.
Only names belonging to ACTIVE runs are returned.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, List

_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str) -> str:
    """'Lajpat nagar-II' -> '"Lajpat"* "nagar"* "II"*' (all words, prefix match). '' if no words."""
    words = _WORD.findall(text or "")
    return " ".join('"' + w.replace('"', '""') + '"*' for w in words)


def search_names(conn: sqlite3.Connection, text: str, limit: int = 50) -> List[Dict[str, Any]]:
    q = fts_query(text)
    if not q:
        return []
    sql = """
        SELECT a.entity_table, a.entity_feature_id, a.name, a.name_type, a.lang,
               a.run_id, bm25(names_fts) AS score
        FROM names_fts
        JOIN alternate_names a     ON a.name_id = names_fts.rowid
        JOIN dataset_import_runs r ON r.run_id = a.run_id
        WHERE names_fts MATCH ? AND r.status = 'ACTIVE'
        ORDER BY score
        LIMIT ?"""
    return [dict(r) for r in conn.execute(sql, (q, int(limit)))]
