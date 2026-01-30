"""Shared table definitions and types for WAHA migration."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ColumnInfo:
    """Column metadata."""

    name: str
    pg_type: str


# Tables that belong to a per-session database, grouped by tier.
# Tier 1: Session identity & crypto (required for reconnection)
TIER1_TABLES = [
    "whatsmeow_version",
    "whatsmeow_device",
    "whatsmeow_sessions",
    "whatsmeow_pre_keys",
    "whatsmeow_sender_keys",
    "whatsmeow_identity_keys",
    "whatsmeow_app_state_sync_keys",
    "whatsmeow_app_state_version",
    "whatsmeow_app_state_mutation_macs",
]

# Tier 2: Metadata (contacts, settings, mappings)
TIER2_TABLES = [
    "whatsmeow_contacts",
    "whatsmeow_chat_settings",
    "whatsmeow_privacy_tokens",
    "whatsmeow_lid_map",
    "whatsmeow_message_secrets",
    "whatsmeow_event_buffer",
]

# Tier 3: Application data (messages, groups, labels)
TIER3_TABLES = [
    "gows_migrations",
    "gows_messages",
    "gows_groups",
    "gows_labels",
    "gows_label_associations",
    "gows_chat_ephemeral_setting",
]

ALL_SESSION_TABLES = TIER1_TABLES + TIER2_TABLES + TIER3_TABLES


@dataclass
class SessionInfo:
    """A discovered WAHA session."""

    name: str
    config_json: str | None  # Raw JSON from session_config table or .json file
    me_json: str | None  # Raw JSON from me table (PG only)
    source_ref: str  # PG database name or SQLite directory path
