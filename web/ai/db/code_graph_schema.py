"""SQLite schema definition and migration for per-shard `code_graph.db`."""

from __future__ import annotations

import sqlite3

_SCHEMA_VERSION = 12

_DROP_SQL = (
    "DROP TABLE IF EXISTS edges",
    "DROP TABLE IF EXISTS nodes",
    "DROP TABLE IF EXISTS files",
)

_CREATE_SQL = (
    """
    CREATE TABLE IF NOT EXISTS files (
        source_id TEXT NOT NULL DEFAULT '',
        path      TEXT NOT NULL,
        mtime     REAL NOT NULL,
        size      INTEGER NOT NULL,
        sha256    TEXT NOT NULL,
        PRIMARY KEY (source_id, path)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS nodes (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        source_id TEXT NOT NULL DEFAULT '',
        name      TEXT NOT NULL,
        qname     TEXT NOT NULL,
        kind      TEXT NOT NULL,
        file      TEXT NOT NULL,
        line      INTEGER NOT NULL,
        end_line  INTEGER NOT NULL,
        sig       TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS edges (
        source_id TEXT NOT NULL DEFAULT '',
        src_id    INTEGER NOT NULL,
        dst_name  TEXT NOT NULL,
        dst_short TEXT NOT NULL DEFAULT '',
        kind      TEXT NOT NULL,
        file      TEXT NOT NULL,
        line      INTEGER NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_nodes_name      ON nodes(name)",
    "CREATE INDEX IF NOT EXISTS idx_nodes_qname     ON nodes(qname)",
    "CREATE INDEX IF NOT EXISTS idx_nodes_file      ON nodes(source_id, file)",
    "CREATE INDEX IF NOT EXISTS idx_edges_src       ON edges(src_id)",
    "CREATE INDEX IF NOT EXISTS idx_edges_dst       ON edges(dst_name)",
    "CREATE INDEX IF NOT EXISTS idx_edges_dst_short ON edges(kind, dst_short)",
    "CREATE INDEX IF NOT EXISTS idx_edges_file      ON edges(source_id, file)",
)


def _needs_migration(conn: sqlite3.Connection) -> bool:
    """Return True if an existing schema is outdated and must be recreated."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(files)")}
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    return bool(cols) and ("source_id" not in cols or ver < _SCHEMA_VERSION)


def _init_schema(conn: sqlite3.Connection) -> bool:
    """Create or migrate the per-shard `code_graph.db` schema atomically.

    Returns True if an existing schema was dropped and recreated due to a version bump.
    """
    # These pragmas cannot be changed inside a transaction.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    # `with conn` commits on success and rolls back on error. executescript() is
    # avoided because it commits implicitly.
    with conn:
        # Take the write lock before checking, so only one process migrates.
        conn.execute("BEGIN IMMEDIATE")
        migrated = _needs_migration(conn)
        for statement in (_DROP_SQL if migrated else ()) + _CREATE_SQL:
            conn.execute(statement)
        conn.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
    return migrated
