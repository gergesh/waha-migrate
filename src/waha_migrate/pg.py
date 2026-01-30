"""PostgreSQL discovery, reading, and writing for WAHA databases."""

from __future__ import annotations

import json
from collections.abc import Iterator

import psycopg2
import psycopg2.extras

from .tables import ALL_SESSION_TABLES, ColumnInfo, SessionInfo


def connect(
    postgres_url: str,
    dbname: str | None = None,
    readonly: bool = True,
) -> psycopg2.extensions.connection:
    """Connect to a PostgreSQL database, optionally overriding the database name."""
    conn = psycopg2.connect(postgres_url, **({"dbname": dbname} if dbname else {}))
    if readonly:
        conn.set_session(readonly=True)
    return conn


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def discover_sessions(postgres_url: str) -> list[SessionInfo]:
    """Discover all WAHA sessions from the shared waha_gows database."""
    conn = connect(postgres_url, dbname="waha_gows")
    try:
        with conn.cursor() as cur:
            configs: dict[str, str] = {}
            cur.execute("SELECT id, data FROM session_config")
            for row in cur.fetchall():
                configs[row[0]] = row[1]

            me_data: dict[str, str] = {}
            cur.execute("SELECT id, data FROM me")
            for row in cur.fetchall():
                me_data[row[0]] = row[1]

            cur.execute(
                "SELECT datname FROM pg_database "
                "WHERE datname LIKE 'waha_gows_%' AND datname != 'waha_gows' "
                "ORDER BY datname"
            )
            sessions = []
            for (datname,) in cur.fetchall():
                session_name = datname[len("waha_gows_"):]
                sessions.append(
                    SessionInfo(
                        name=session_name,
                        config_json=configs.get(session_name),
                        me_json=me_data.get(session_name),
                        source_ref=datname,
                    )
                )
            return sessions
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def get_table_columns(conn: psycopg2.extensions.connection, table: str) -> list[ColumnInfo]:
    """Get column names and types for a table."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_name = %s ORDER BY ordinal_position",
            (table,),
        )
        return [ColumnInfo(name=row[0], pg_type=row[1]) for row in cur.fetchall()]


def iter_table_rows(
    conn: psycopg2.extensions.connection,
    table: str,
    columns: list[ColumnInfo],
    batch_size: int = 5000,
) -> Iterator[tuple]:
    """Iterate over all rows, converting memoryview (bytea) to bytes."""
    col_names = ", ".join(c.name for c in columns)
    cursor_name = f"migrate_{table}"
    with conn.cursor(name=cursor_name) as cur:
        cur.itersize = batch_size
        cur.execute(f"SELECT {col_names} FROM {table}")  # noqa: S608
        while True:
            rows = cur.fetchmany(batch_size)
            if not rows:
                break
            for row in rows:
                yield tuple(bytes(v) if isinstance(v, memoryview) else v for v in row)


def get_table_row_count(conn: psycopg2.extensions.connection, table: str) -> int:
    """Get the row count for a table."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {table}")  # noqa: S608
        return cur.fetchone()[0]


# ---------------------------------------------------------------------------
# Writing (for SQLite → PG direction)
# ---------------------------------------------------------------------------

# PostgreSQL schema for per-session databases.
# Mirrors the SQLite SESSION_SCHEMA but with PG-native types.
PG_SESSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS whatsmeow_version (version INTEGER, compat INTEGER);

CREATE TABLE IF NOT EXISTS whatsmeow_device (
    jid TEXT PRIMARY KEY,
    lid TEXT,
    facebook_uuid UUID,
    registration_id BIGINT NOT NULL CHECK (registration_id >= 0 AND registration_id < 4294967296),
    noise_key BYTEA NOT NULL CHECK (length(noise_key) = 32),
    identity_key BYTEA NOT NULL CHECK (length(identity_key) = 32),
    signed_pre_key BYTEA NOT NULL CHECK (length(signed_pre_key) = 32),
    signed_pre_key_id INTEGER NOT NULL CHECK (signed_pre_key_id >= 0 AND signed_pre_key_id < 16777216),
    signed_pre_key_sig BYTEA NOT NULL CHECK (length(signed_pre_key_sig) = 64),
    adv_key BYTEA NOT NULL,
    adv_details BYTEA NOT NULL,
    adv_account_sig BYTEA NOT NULL CHECK (length(adv_account_sig) = 64),
    adv_account_sig_key BYTEA NOT NULL CHECK (length(adv_account_sig_key) = 32),
    adv_device_sig BYTEA NOT NULL CHECK (length(adv_device_sig) = 64),
    platform TEXT NOT NULL DEFAULT '',
    business_name TEXT NOT NULL DEFAULT '',
    push_name TEXT NOT NULL DEFAULT '',
    lid_migration_ts BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS whatsmeow_sessions (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    their_id TEXT NOT NULL,
    session BYTEA,
    PRIMARY KEY (our_jid, their_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_pre_keys (
    jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    key_id INTEGER NOT NULL CHECK (key_id >= 0 AND key_id < 16777216),
    key BYTEA NOT NULL CHECK (length(key) = 32),
    uploaded BOOLEAN NOT NULL DEFAULT false,
    PRIMARY KEY (jid, key_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_sender_keys (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    chat_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    sender_key BYTEA NOT NULL,
    PRIMARY KEY (our_jid, chat_id, sender_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_identity_keys (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    their_id TEXT NOT NULL,
    identity BYTEA NOT NULL CHECK (length(identity) = 32),
    PRIMARY KEY (our_jid, their_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_privacy_tokens (
    our_jid TEXT NOT NULL,
    their_jid TEXT NOT NULL,
    token BYTEA NOT NULL,
    timestamp BIGINT NOT NULL,
    PRIMARY KEY (our_jid, their_jid)
);

CREATE TABLE IF NOT EXISTS whatsmeow_message_secrets (
    our_jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    chat_jid TEXT NOT NULL,
    sender_jid TEXT NOT NULL,
    message_id TEXT NOT NULL,
    key BYTEA NOT NULL,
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
    key_id BYTEA NOT NULL,
    key_data BYTEA NOT NULL,
    timestamp BIGINT NOT NULL,
    fingerprint BYTEA NOT NULL,
    PRIMARY KEY (jid, key_id)
);

CREATE TABLE IF NOT EXISTS whatsmeow_app_state_version (
    jid TEXT NOT NULL REFERENCES whatsmeow_device(jid) ON DELETE CASCADE ON UPDATE CASCADE,
    name TEXT NOT NULL,
    version BIGINT NOT NULL,
    hash BYTEA NOT NULL CHECK (length(hash) = 128),
    PRIMARY KEY (jid, name)
);

CREATE TABLE IF NOT EXISTS whatsmeow_app_state_mutation_macs (
    jid TEXT NOT NULL,
    name TEXT NOT NULL,
    version BIGINT NOT NULL,
    index_mac BYTEA NOT NULL CHECK (length(index_mac) = 32),
    value_mac BYTEA NOT NULL CHECK (length(value_mac) = 32),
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
    ciphertext_hash BYTEA NOT NULL CHECK (length(ciphertext_hash) = 32),
    plaintext BYTEA NOT NULL,
    server_timestamp BIGINT NOT NULL,
    insert_timestamp BIGINT NOT NULL,
    PRIMARY KEY (our_jid, ciphertext_hash)
);

CREATE TABLE IF NOT EXISTS whatsmeow_lid_map (
    lid TEXT PRIMARY KEY,
    pn TEXT NOT NULL UNIQUE
);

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

# Schema for the shared waha_gows database
PG_SHARED_SCHEMA = """
CREATE TABLE IF NOT EXISTS me (
    id TEXT PRIMARY KEY,
    data TEXT
);

CREATE TABLE IF NOT EXISTS session_config (
    id TEXT PRIMARY KEY,
    data TEXT
);

CREATE TABLE IF NOT EXISTS session_worker (
    id TEXT UNIQUE,
    worker TEXT,
    data TEXT
);

CREATE TABLE IF NOT EXISTS api_key (
    id TEXT PRIMARY KEY,
    key TEXT UNIQUE,
    "isActive" INTEGER,
    session TEXT,
    data TEXT
);
"""


def create_session_database(postgres_url: str, db_name: str) -> None:
    """Create a new PostgreSQL database for a session.

    Connects to the default database to issue CREATE DATABASE,
    then connects to the new database to create the schema.
    """
    # CREATE DATABASE cannot run inside a transaction
    conn = psycopg2.connect(postgres_url)
    conn.set_session(autocommit=True)
    try:
        with conn.cursor() as cur:
            # Check if database already exists
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db_name,))
            if cur.fetchone():
                return  # Already exists
            cur.execute(f'CREATE DATABASE "{db_name}"')  # noqa: S608
    finally:
        conn.close()

    # Create schema in the new database
    conn = connect(postgres_url, dbname=db_name, readonly=False)
    try:
        with conn.cursor() as cur:
            cur.execute(PG_SESSION_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def ensure_shared_database(postgres_url: str) -> None:
    """Ensure the shared waha_gows database and its tables exist."""
    conn = psycopg2.connect(postgres_url)
    conn.set_session(autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = 'waha_gows'")
            if not cur.fetchone():
                cur.execute('CREATE DATABASE "waha_gows"')
    finally:
        conn.close()

    conn = connect(postgres_url, dbname="waha_gows", readonly=False)
    try:
        with conn.cursor() as cur:
            cur.execute(PG_SHARED_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def insert_rows_pg(
    conn: psycopg2.extensions.connection,
    table: str,
    columns: list[ColumnInfo],
    rows: list[tuple],
) -> int:
    """Insert rows into a PostgreSQL table using ON CONFLICT DO NOTHING."""
    if not rows:
        return 0
    col_names = ", ".join(c.name for c in columns)
    placeholders = ", ".join("%s" for _ in columns)
    # Adapt Python/SQLite types for PostgreSQL
    adapted_rows = []
    for row in rows:
        adapted = []
        for val, col in zip(row, columns):
            if isinstance(val, (bytes, memoryview)) and col.pg_type == "bytea":
                adapted.append(psycopg2.Binary(bytes(val) if isinstance(val, memoryview) else val))
            elif col.pg_type == "boolean" and isinstance(val, int):
                adapted.append(bool(val))
            else:
                adapted.append(val)
        adapted_rows.append(tuple(adapted))
    psycopg2.extras.execute_batch(
        conn.cursor(),
        f"INSERT INTO {table} ({col_names}) VALUES ({placeholders}) ON CONFLICT DO NOTHING",  # noqa: S608
        adapted_rows,
    )
    return len(rows)


def upsert_shared_row(
    postgres_url: str,
    table: str,
    id_value: str,
    data_value: str,
    extra_cols: dict[str, str] | None = None,
) -> None:
    """Upsert a row into the shared waha_gows database."""
    conn = connect(postgres_url, dbname="waha_gows", readonly=False)
    try:
        with conn.cursor() as cur:
            if extra_cols:
                cols = ", ".join(["id", "data", *extra_cols.keys()])
                vals = [id_value, data_value, *extra_cols.values()]
                placeholders = ", ".join(["%s"] * len(vals))
                update_set = ", ".join(f"{k} = EXCLUDED.{k}" for k in ["data", *extra_cols.keys()])
            else:
                cols = "id, data"
                vals = [id_value, data_value]
                placeholders = "%s, %s"
                update_set = "data = EXCLUDED.data"
            cur.execute(
                f"INSERT INTO {table} ({cols}) VALUES ({placeholders}) "  # noqa: S608
                f"ON CONFLICT (id) DO UPDATE SET {update_set}",
                vals,
            )
        conn.commit()
    finally:
        conn.close()
