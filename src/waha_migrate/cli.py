"""CLI entry point for WAHA PostgreSQL ↔ SQLite migration."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from . import pg, sqlite
from .tables import ALL_SESSION_TABLES, TIER1_TABLES, TIER2_TABLES, SessionInfo

app = typer.Typer(
    name="waha-migrate",
    help="Migrate WAHA sessions between PostgreSQL and SQLite.",
    no_args_is_help=True,
)
console = Console()


def _tier_label(include_messages: bool) -> str:
    return "Tier 1+2+3 (session + metadata + messages)" if include_messages else "Tier 1+2 (session + metadata)"


def _tables_to_migrate(include_messages: bool) -> list[str]:
    return ALL_SESSION_TABLES if include_messages else TIER1_TABLES + TIER2_TABLES


def _filter_sessions(all_sessions: list[SessionInfo], names: list[str] | None) -> list[SessionInfo]:
    if not names:
        return all_sessions
    name_set = set(names)
    selected = [s for s in all_sessions if s.name in name_set]
    missing = name_set - {s.name for s in selected}
    if missing:
        console.print(f"[red]Sessions not found: {', '.join(missing)}[/red]")
        raise typer.Exit(1)
    return selected


def _session_table_row(s: SessionInfo) -> tuple[str, str, str]:
    """Return (name, source_ref, identity) for display."""
    identity = "no"
    if s.me_json:
        me = json.loads(s.me_json)
        jid = me.get("me", {}).get("jid", "")
        push = me.get("me", {}).get("pushName", "")
        identity = f"{push} ({jid})" if push else jid
    return s.name, s.source_ref, identity


# ---------------------------------------------------------------------------
# discover
# ---------------------------------------------------------------------------


@app.command()
def discover(
    postgres_url: str | None = typer.Option(None, "--postgres-url", "-p", help="PostgreSQL connection URL"),
    sqlite_dir: Path | None = typer.Option(None, "--sqlite-dir", "-d", help="SQLite sessions directory (the gows/ dir)"),
) -> None:
    """Discover WAHA sessions from PostgreSQL or SQLite."""
    if not postgres_url and not sqlite_dir:
        console.print("[red]Provide --postgres-url or --sqlite-dir[/red]")
        raise typer.Exit(1)

    if postgres_url:
        sessions = pg.discover_sessions(postgres_url)
        source = "PostgreSQL"
    else:
        assert sqlite_dir is not None
        sessions = sqlite.discover_sessions(sqlite_dir)
        source = "SQLite"

    if not sessions:
        console.print(f"[yellow]No sessions found in {source}.[/yellow]")
        raise typer.Exit()

    table = Table(title=f"{source}: {len(sessions)} session(s)")
    table.add_column("Session Name", style="bold")
    table.add_column("Source")
    table.add_column("Identity")

    for s in sessions:
        name, ref, identity = _session_table_row(s)
        table.add_row(name, ref, identity)

    console.print(table)


# ---------------------------------------------------------------------------
# pg-to-sqlite
# ---------------------------------------------------------------------------


@app.command("pg-to-sqlite")
def pg_to_sqlite(
    postgres_url: str = typer.Option(..., "--postgres-url", "-p", help="PostgreSQL connection URL"),
    output_dir: Path = typer.Option(..., "--output-dir", "-o", help="Output directory for SQLite files"),
    include_messages: bool = typer.Option(False, "--include-messages", help="Include Tier 3 (messages, groups, labels)"),
    sessions: list[str] | None = typer.Option(None, "--session", "-s", help="Specific session(s) to migrate"),
) -> None:
    """Migrate WAHA sessions from PostgreSQL to SQLite."""
    all_sessions = pg.discover_sessions(postgres_url)
    if not all_sessions:
        console.print("[red]No sessions found in PostgreSQL.[/red]")
        raise typer.Exit(1)

    selected = _filter_sessions(all_sessions, sessions)
    tables = _tables_to_migrate(include_messages)

    console.print(f"[bold]PG → SQLite: {len(selected)} session(s) — {_tier_label(include_messages)}[/bold]\n")

    gows_dir = output_dir / "gows"
    gows_dir.mkdir(parents=True, exist_ok=True)

    errors = 0
    for session in selected:
        console.rule(f"[bold blue]{session.name}[/bold blue]")

        session_dir = gows_dir / session.name
        session_dir.mkdir(parents=True, exist_ok=True)

        sqlite.write_session_config(session_dir, session.config_json)
        console.print("  [dim]wrote .waha.session.config.json[/dim]")

        try:
            pg_conn = pg.connect(postgres_url, dbname=session.source_ref)
        except Exception as e:
            console.print(f"  [red]Failed to connect to {session.source_ref}: {e}[/red]")
            errors += 1
            continue

        db_path = session_dir / "gows.db"
        if db_path.exists():
            console.print(f"  [yellow]Warning: {db_path} exists, overwriting[/yellow]")
            db_path.unlink()

        sqlite_conn = sqlite.create_session_db(db_path)

        try:
            total_rows = _copy_tables(
                tables=tables,
                read_columns=lambda t: pg.get_table_columns(pg_conn, t),
                read_count=lambda t: pg.get_table_row_count(pg_conn, t),
                read_rows=lambda t, cols: pg.iter_table_rows(pg_conn, t, cols),
                write_batch=lambda t, cols, batch: sqlite.insert_rows(sqlite_conn, t, cols, batch),
                commit=sqlite_conn.commit,
            )
            sqlite.finalize_db(sqlite_conn)
            size_mb = db_path.stat().st_size / (1024 * 1024)
            console.print(f"  [bold green]Done — {total_rows:,} total rows, {size_mb:.1f} MB[/bold green]")
        except Exception as e:
            console.print(f"  [red]Error: {e}[/red]")
            sqlite_conn.close()
            errors += 1
        finally:
            pg_conn.close()

    _print_summary(len(selected), errors)


# ---------------------------------------------------------------------------
# sqlite-to-pg
# ---------------------------------------------------------------------------


@app.command("sqlite-to-pg")
def sqlite_to_pg(
    sqlite_dir: Path = typer.Option(..., "--sqlite-dir", "-d", help="SQLite sessions directory (the gows/ dir)"),
    postgres_url: str = typer.Option(..., "--postgres-url", "-p", help="PostgreSQL connection URL"),
    include_messages: bool = typer.Option(False, "--include-messages", help="Include Tier 3 (messages, groups, labels)"),
    sessions: list[str] | None = typer.Option(None, "--session", "-s", help="Specific session(s) to migrate"),
) -> None:
    """Migrate WAHA sessions from SQLite to PostgreSQL."""
    all_sessions = sqlite.discover_sessions(sqlite_dir)
    if not all_sessions:
        console.print("[red]No sessions found in SQLite directory.[/red]")
        raise typer.Exit(1)

    selected = _filter_sessions(all_sessions, sessions)
    tables = _tables_to_migrate(include_messages)

    console.print(f"[bold]SQLite → PG: {len(selected)} session(s) — {_tier_label(include_messages)}[/bold]\n")

    # Ensure shared database exists
    pg.ensure_shared_database(postgres_url)

    errors = 0
    for session in selected:
        console.rule(f"[bold blue]{session.name}[/bold blue]")

        db_name = f"waha_gows_{session.name}"
        session_dir = Path(session.source_ref)

        # Write session config to shared PG database
        if session.config_json:
            pg.upsert_shared_row(postgres_url, "session_config", session.name, session.config_json)
            console.print("  [dim]wrote session_config to waha_gows[/dim]")

        # Create per-session PG database
        try:
            pg.create_session_database(postgres_url, db_name)
        except Exception as e:
            console.print(f"  [red]Failed to create database {db_name}: {e}[/red]")
            errors += 1
            continue

        # Open source SQLite
        sqlite_conn = sqlite.open_session_db(session_dir)

        # Open target PG
        try:
            pg_conn = pg.connect(postgres_url, dbname=db_name, readonly=False)
        except Exception as e:
            console.print(f"  [red]Failed to connect to {db_name}: {e}[/red]")
            sqlite_conn.close()
            errors += 1
            continue

        try:
            total_rows = _copy_tables(
                tables=tables,
                read_columns=lambda t: sqlite.get_table_columns_sqlite(sqlite_conn, t),
                read_count=lambda t: sqlite.get_table_row_count_sqlite(sqlite_conn, t),
                read_rows=lambda t, cols: sqlite.iter_table_rows_sqlite(sqlite_conn, t, cols),
                write_batch=lambda t, cols, batch: pg.insert_rows_pg(pg_conn, t, cols, batch),
                commit=pg_conn.commit,
            )
            pg_conn.commit()
            console.print(f"  [bold green]Done — {total_rows:,} total rows[/bold green]")
        except Exception as e:
            console.print(f"  [red]Error: {e}[/red]")
            pg_conn.rollback()
            errors += 1
        finally:
            sqlite_conn.close()
            pg_conn.close()

    _print_summary(len(selected), errors)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _copy_tables(
    *,
    tables: list[str],
    read_columns,
    read_count,
    read_rows,
    write_batch,
    commit,
) -> int:
    """Copy tables from source to destination. Returns total rows copied."""
    total_rows = 0
    for table in tables:
        columns = read_columns(table)
        if not columns:
            console.print(f"  [yellow]  {table}: not found, skipping[/yellow]")
            continue

        row_count = read_count(table)
        if row_count == 0:
            console.print(f"  [dim]  {table}: 0 rows[/dim]")
            continue

        migrated = 0
        batch: list[tuple] = []
        for row in read_rows(table, columns):
            batch.append(row)
            if len(batch) >= 5000:
                write_batch(table, columns, batch)
                migrated += len(batch)
                batch = []

        if batch:
            write_batch(table, columns, batch)
            migrated += len(batch)

        commit()
        total_rows += migrated
        console.print(f"  [green]  {table}: {migrated:,} rows[/green]")

    return total_rows


def _print_summary(total: int, errors: int) -> None:
    console.print()
    if errors:
        console.print(f"[red]Completed with {errors} error(s).[/red]")
        raise typer.Exit(1)
    console.print(f"[bold green]All {total} session(s) migrated successfully.[/bold green]")


def main() -> None:
    app()
