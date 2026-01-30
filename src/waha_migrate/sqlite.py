"""SQLite reading and writing for WAHA session databases."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path

from .tables import ColumnInfo, SessionInfo

# Schema for per-session SQLite databases.
# Taken from an actual WAHA-created SQLite database to ensure compatibility.
SESSION_SCHEMA = """
-- whatsmeow tables
CREATE TABLE IF NOT EXISTS whatsmeow_version (version INTEGER, compat INTEGER);

CREATE TABLE IF NOT EXISTS whatsmeow_device (
    jid TEXT PRIMARY KEY,
    lid TEXT,
    facebook_uuid TEXT,
    registration_id BIGINT NOT NULL CHECK (registration_id >= 0 AND registration_id < 4294967296),
    noise_key BLOB NOT NULL CHECK (length(noise_key) = 32),
    identity_key BLOB NOT NULL CHECK (length(identity_key) = 32),
    signed_pre_key BLOB NOT NULL CHECK (length(signed_pre_key) = 32),
    signed_pre_key_id INTEGER NOT NULL CHECK (signed_pre_key_id >= 0 AND signed_pre_key_id < 16777216),
    signed_pre_key_sig BLOB NOT NULL CHECK (length(signed_pre_key_sig) = 64),
    adv_key BLOB NOT NULL,
    adv_details BLOB NOT NULL,
    adv_account_sig BLOB NOT NULL CHECK (length(adv_account_sig) = 64),
    adv_account_sig_key BLOB NOT NULL CHECK (length(adv_account_sig_key) = 32),
    adv_device_sig BLOB NOT NULL CHECK (length(adv_device_sig) = 64),
    platform TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    push_name TEXT NOT NULL DEFAULT '',
    lid_migration_ts BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS whatsmeow_sessions (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    their_id TEXT NOT NULL,
    session BLOB,
    PRIMARY KEY (our_jid, their_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_pre_keys (
    jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    key_id INTEGER NOT NULL CHECK (key_id >= 0 AND key_id < 16777216),
    key BLOB NOT NULL CHECK (length(key) = 32),
    uploaded BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (jid, key_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_sender_keys (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    chat_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_key BLOB NOT NULL,
    PRIMARY KEY (our_jid, chat_id, sender_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_identity_keys (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    their_id TEXT NOT NULL,
    identity BLOB NOT NULL CHECK (length(identity) = 32),
    PRIMARY KEY (our_jid, their_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_privacy_tokens (
    our_jid TEXT NOT NULL,
    their_jid TEXT NOT NULL,
    token BLOB NOT NULL,
    timestamp BIGINT NOT NULL,
    PRIMARY KEY (our_jid, their_jid)
);

CREATE TABLE IF NOT EXISTS whatsmeow_message_secrets (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    chat_jid TEXT NOT NULL,
    sender_jid TEXT NOT NULL,
    message_id TEXT NOT NULL,
    key BLOB NOT NULL,
    PRIMARY KEY (our_jid, chat_jid, sender_jid, message_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_contacts (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    their_jid TEXT NOT NULL,
    first_name TEXT NOT NULL DEFAULT '',
    full_name TEXT NOT NULL DEFAULT '',
    push_name TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    redacted_phone TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (our_jid, their_jid)
);

CREATE TABLE IF NOT EXISTS whatsmeow_app_state_sync_keys (
    jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    key_id BLOB NOT NULL,
    key_data BLOB NOT NULL,
    timestamp BIGINT NOT NULL,
    fingerprint BLOB NOT NULL,
    PRIMARY KEY (jid, key_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_app_state_version (
    jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    name TEXT NOT NULL,
    version BIGINT NOT NULL,
    hash BLOB NOT NULL CHECK (length(hash) = 128),
    PRIMARY KEY (jid, name)
);

CREATE TABLE IF NOT EXISTS whatsmeow_app_state_mutation_macs (
    jid TEXT NOT NULL,
    name TEXT NOT NULL,
    version BIGINT NOT NULL,
    index_mac BLOB NOT NULL CHECK (length(index_mac) = 32),
    value_mac BLOB NOT NULL CHECK (length(value_mac) = 32),
    PRIMARY KEY (jid, name, version, index_mac),
    FOREIGN KEY (jid, name) REFERENCES whatsmeow_app_state_version(jid, name) ON DELETE CASCADE ON UPDATE CASCADE
);

CREATE TABLE IF NOT EXISTS whatsmeow_chat_settings (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    chat_jid TEXT NOT NULL,
    muted_until BIGINT NOT NULL DEFAULT 0,
    pinned BOOLEAN NOT NULL DEFAULT false,
    archived BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (our_jid, chat_jid)
);

CREATE TABLE IF NOT EXISTS whatsmeow_event_buffer (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    ciphertext_hash BLOB NOT NULL CHECK (length(ciphertext_hash) = 32),
    plaintext BLOB NOT NULL,
    server_timestamp BIGINT NOT NULL,
    insert_timestamp BIGINT NOT NULL,
    PRIMARY KEY (our_jid, ciphertext_hash)
);

CREATE TABLE IF NOT EXISTS whatsmeow_lid_map (
    lid TEXT PRIMARY KEY,
    pn TEXT NOT NULL UNIQUE
);

-- GOWS tables
CREATE TABLE IF NOT EXISTS gows_migrations (
    version BIGINT PRIMARY KEY,
    dirty BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS gows_messages (
    jid VARCHAR(100),
    id VARCHAR(100) PRIMARY KEY,
    timestamp TIMESTAMP NOT NULL,
    from_me BOOLEAN NOT NULL,
    data TEXT NOT NULL,
    is_real BOOLEAN DEFAULT true
);
CREATE INDEX IF NOT EXISTS idx_gows_messages_id ON gows_messages(id);
CREATE INDEX IF NOT EXISTS idx_gows_messages_jid_id ON gows_messages(jid, id);
CREATE INDEX IF NOT EXISTS idx_gows_messages_jid_timestamp ON gows_messages(jid, timestamp);
CREATE INDEX IF NOT EXISTS idx_gows_messages_timestamp ON gows_messages(timestamp);

CREATE TABLE IF NOT EXISTS gows_groups (
    id VARCHAR(100) PRIMARY KEY,
    name VARCHAR(100),
    data TEXT
);
CREATE INDEX IF NOT EXISTS idx_gows_groups_id ON gows_groups(id);
CREATE INDEX IF NOT EXISTS idx_gows_groups_name ON gows_groups(name);

CREATE TABLE IF NOT EXISTS gows_labels (
    id VARCHAR(100) PRIMARY KEY,
    data TEXT
);

CREATE TABLE IF NOT EXISTS gows_label_associations (
    jid VARCHAR(100) NOT NULL,
    label_id VARCHAR(100) NOT NULL REFERENCES gows_labels(id) ON DELETE CASCADE,
    data TEXT,
    PRIMARY KEY (jid, label_id)
);

CREATE TABLE IF NOT EXISTS gows_chat_ephemeral_setting (
    id VARCHAR(100) PRIMARY KEY,
    data TEXT
);
"""

# SQLite column type → PostgreSQL type mapping (for reading SQLite and writing to PG)
SQLITE_TO_PG_TYPE = {
    "TEXT": "text",
    "VARCHAR": "character varying",
    "INTEGER": "integer",
    "BIGINT": "bigint",
    "BOOLEAN": "boolean",
    "BLOB": "bytea",
    "TIMESTAMP": "timestamp without time zone",
}


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover_sessions(gows_dir: Path) -> list[SessionInfo]:
    """Discover WAHA sessions from a SQLite-based sessions directory.

    Expects the layout: <gows_dir>/<session_name>/gows.db
    """
    sessions = []
    if not gows_dir.exists():
        return sessions

    for session_dir in sorted(gows_dir.iterdir()):
        if not session_dir.is_dir():
            continue
        db_path = session_dir / "gows.db"
        if not db_path.exists():
            continue

        # Read config JSON if present
        config_path = session_dir / ".waha.session.config.json"
        config_json = None
        if config_path.exists():
            config_json = config_path.read_text()

        sessions.append(
            SessionInfo(
                name=session_dir.name,
                config_json=config_json,
                me_json=None,  # SQLite mode doesn't store me data in a shared DB
                source_ref=str(session_dir),
            )
        )

    return sessions


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def open_session_db(session_dir: Path) -> sqlite3.Connection:
    """Open an existing per-session SQLite database for reading."""
    db_path = session_dir / "gows.db"
    conn = sqlite3.connect(str(db_path))
    return conn


def get_table_columns_sqlite(conn: sqlite3.Connection, table: str) -> list[ColumnInfo]:
    """Get column names and infer PG types from a SQLite table."""
    cur = conn.execute(f"PRAGMA table_info({table})")  # noqa: S608
    columns = []
    for row in cur.fetchall():
        # row: (cid, name, type, notnull, default_value, pk)
        sqlite_type = row[2].upper().split("(")[0]  # Strip e.g. VARCHAR(100) → VARCHAR
        pg_type = SQLITE_TO_PG_TYPE.get(sqlite_type, "text")
        columns.append(ColumnInfo(name=row[1], pg_type=pg_type))
    return columns


def get_table_row_count_sqlite(conn: sqlite3.Connection, table: str) -> int:
    """Get the row count for a SQLite table."""
    cur = conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
    return cur.fetchone()[0]


def iter_table_rows_sqlite(
    conn: sqlite3.Connection,
    table: str,
    columns: list[ColumnInfo],
    batch_size: int = 5000,
) -> Iterator[tuple]:
    """Iterate over all rows in a SQLite table."""
    col_names = ", ".join(c.name for c in columns)
    cur = conn.execute(f"SELECT {col_names} FROM {table}")  # noqa: S608
    while True:
        rows = cur.fetchmany(batch_size)
        if not rows:
            break
        yield from rows


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def create_session_db(path: Path) -> sqlite3.Connection:
    """Create a new per-session SQLite database with the full WAHA schema."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=OFF")  # Disable during migration for insert order flexibility
    conn.executescript(SESSION_SCHEMA)
    return conn


def insert_rows(
    conn: sqlite3.Connection,
    table: str,
    columns: list[ColumnInfo],
    rows: list[tuple],
) -> int:
    """Insert rows into a SQLite table. Returns the number of rows inserted."""
    if not rows:
        return 0
    col_names = ", ".join(c.name for c in columns)
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(
        f"INSERT OR REPLACE INTO {table} ({col_names}) VALUES ({placeholders})",
        rows,
    )
    return len(rows)


def write_session_config(session_dir: Path, config_json: str | None) -> None:
    """Write the .waha.session.config.json file for a session."""
    if config_json is not None:
        data = json.loads(config_json)
    else:
        data = {"id": session_dir.name, "config": {"metadata": {}, "webhooks": [], "client": None}}

    config_path = session_dir / ".waha.session.config.json"
    config_path.write_text(json.dumps(data, indent=2))


def finalize_db(conn: sqlite3.Connection) -> None:
    """Re-enable foreign keys and close the connection."""
    conn.execute("PRAGMA foreign_keys=ON")
    conn.commit()
    conn.close()
