"""The house database: where it is, how it opens, who may write, and which schema it holds."""

from __future__ import annotations

import importlib.util
import io
import itertools
import re
import sqlite3
import sys
import tokenize
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, func, insert, inspect, select, text, update
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.pool import QueuePool

from soundtouch_zonemaster.adapters.config.settings_map import SETTINGS
from soundtouch_zonemaster.adapters.files import house_db
from soundtouch_zonemaster.adapters.files.house_db import (
    MIGRATIONS,
    AdvisoryLock,
    FileLock,
    HouseDatabase,
    database_url,
    schema_exists,
)
from soundtouch_zonemaster.adapters.files.house_schema import MEMBER, METADATA
from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.adapters.files.house_switch import read_switch, write_switch
from soundtouch_zonemaster.application.errors import StoreBusyError, StoreError, StoreMissingError
from soundtouch_zonemaster.domain.channellist import reserved_for_the_library
from soundtouch_zonemaster.domain.database_url import masked
from soundtouch_zonemaster.domain.secret import Secret

if TYPE_CHECKING:
    from collections.abc import Callable
    from types import ModuleType

    from conftest import PostgresLogin
    from sqlalchemy.engine import Connection

HEAD = ScriptDirectory(str(MIGRATIONS)).get_current_head()


def _quiet(_kind: str, _text: str) -> None:
    return None


def _always_held(_key: int) -> int:
    """Stands in for ``pg_try_advisory_lock`` on a SQLite engine: always grants the lock."""
    return 1


class _ExplodingLock:
    """A writer lock stub whose release() fails the way a dead PostgreSQL session does."""

    def acquire(self) -> None:
        return

    def release(self) -> None:
        message = "boom"
        raise RuntimeError(message)


def _opened(setting: str, *, exclusive: bool = False, busy_timeout_s: float = 5.0) -> HouseDatabase:
    database = HouseDatabase(setting, busy_timeout_s=busy_timeout_s)
    database.open(exclusive=exclusive)
    return database


def test_a_new_database_holds_every_table_at_the_newest_schema(house_database: str) -> None:
    database = _opened(house_database)
    with database.reading() as connection:
        tables = set(inspect(connection).get_table_names())
        revision = MigrationContext.configure(connection).get_current_revision()
    database.close()
    assert tables == {table.name for table in METADATA.sorted_tables} | {"alembic_version"}
    assert revision == HEAD


def test_the_migrations_build_exactly_the_schema_the_rows_are_written_through(house_database: str) -> None:
    database = _opened(house_database)
    with database.reading() as connection:
        differences = compare_metadata(MigrationContext.configure(connection), METADATA)
    database.close()
    assert differences == []


def test_the_station_table_is_indexed_by_country(house_database: str) -> None:
    """A country shelf and the country numbering select stations by country, on tens of thousands of rows."""
    database = _opened(house_database)
    with database.reading() as connection:
        indexes = inspect(connection).get_indexes("station")
    database.close()
    assert [index["column_names"] for index in indexes] == [["country"]]


def test_the_statement_timeout_is_lifted_while_a_migration_runs(
    monkeypatch: pytest.MonkeyPatch, house_database: str
) -> None:
    """The connect-time ``statement_timeout`` bounds an ordinary query against a stopped server;
    a real migration may legitimately touch more rows than that allows and must not be cut off at
    5 seconds (OPEN-WORK rank 205). The upgrade is spied on rather than slowed down: what matters
    is the SETTING in force while it runs, not how long any one migration happens to take."""
    if not house_database.startswith("postgresql"):
        pytest.skip("SQLite's connect timeout is a busy_timeout, not a statement_timeout")
    seen: list[object] = []
    real_upgrade = command.upgrade

    def _spy(config: Config, revision: str) -> None:
        connection = config.attributes["connection"]
        seen.append(connection.execute(text("SHOW statement_timeout")).scalar())
        real_upgrade(config, revision)

    monkeypatch.setattr(house_db.command, "upgrade", _spy)
    database = _opened(house_database)
    database.close()
    assert seen == ["0"]


_DEAD_PEER_PARAMETERS = {
    "keepalives": "1",
    "keepalives_idle": "5",
    "keepalives_interval": "2",
    "keepalives_count": "3",
    "tcp_user_timeout": "10000",
}
"""What libpq must be told for a server that vanished to be noticed in seconds, as libpq reports it."""


def _libpq_parameters(connection: Connection) -> dict[str, str]:
    """The parameters libpq holds for this connection, from psycopg's own report; never the password."""
    info = getattr(connection.connection.dbapi_connection, "info", None)
    get_parameters = getattr(info, "get_parameters", None)
    assert callable(get_parameters), "the PostgreSQL arm runs on psycopg 3, whose connection reports its parameters"
    reported = cast("dict[str, str]", get_parameters())
    return {name: reported[name] for name in _DEAD_PEER_PARAMETERS if name in reported}


def test_a_postgresql_connection_notices_a_server_that_vanished_in_seconds(house_database: str) -> None:
    """A half-open connection - the server's host gone, no RST ever sent - must fail fast.

    ``statement_timeout`` is enforced by the SERVER, so its cancel never arrives from a server
    that is no longer there, and without keepalives libpq waits in ``recv`` for the kernel's
    retransmission limit, about fifteen minutes. A stop queues its last state write behind such a
    call, so that wait would be the stop's. Keepalives notice a silent peer while nothing is sent,
    and ``tcp_user_timeout`` bounds data sent and never acknowledged; both are connect parameters,
    so they are read back from the connection itself, for the store's engine and the probe's.
    """
    if not house_database.startswith("postgresql"):
        pytest.skip("a SQLite file has no peer to lose")
    database = _opened(house_database)
    try:
        with database.reading() as connection:
            store_side = _libpq_parameters(connection)
        with database.probe() as probed:
            assert probed is not None
            probe_side = _libpq_parameters(probed)
    finally:
        database.close()
    assert store_side == _DEAD_PEER_PARAMETERS
    assert probe_side == _DEAD_PEER_PARAMETERS


def test_a_keepalive_parameter_given_in_the_url_wins_over_the_default(house_database: str) -> None:
    """The dead-peer parameters are defaults, and an operator who tuned one in ``database.url`` meant it.

    SQLAlchemy lays ``connect_args`` over what the URL's query gives the driver, so a default put
    there unconditionally would silently replace a value the operator wrote - on a network where a
    link is slow to answer, say. The two named here keep the URL's values; the three not named keep
    the defaults, which is the control that the defaults still arrive beside them.
    """
    if not house_database.startswith("postgresql"):
        pytest.skip("a SQLite file has no peer to lose")
    tuned = make_url(house_database).update_query_dict({"keepalives_idle": "7", "tcp_user_timeout": "20000"})
    database = _opened(tuned.render_as_string(hide_password=True))
    try:
        with database.reading() as connection:
            store_side = _libpq_parameters(connection)
    finally:
        database.close()
    assert store_side == {**_DEAD_PEER_PARAMETERS, "keepalives_idle": "7", "tcp_user_timeout": "20000"}


def test_an_old_sqlite_is_refused_by_name_before_strict_tables_would_fail_confusingly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """STRICT tables need SQLite 3.37; nothing had ever driven this refusal (OPEN-WORK rank 205).
    The module attribute is qualified (``sqlite3.sqlite_version_info``), so patching it on the
    ``sqlite3`` module is seen at call time rather than at some earlier import."""
    monkeypatch.setattr("sqlite3.sqlite_version_info", (3, 36, 0))
    monkeypatch.setattr("sqlite3.sqlite_version", "3.36.0")
    with pytest.raises(StoreError, match=r"3\.36\.0 is older than 3\.37\.0"):
        HouseDatabase(str(tmp_path / "house.sqlite")).open(exclusive=True)


def test_every_sqlite_table_is_strict(tmp_path: Path) -> None:
    database = _opened(str(tmp_path / "house.sqlite"))
    with database.reading() as connection:
        rows = connection.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'table'")).all()
    database.close()
    ddl = {str(name): str(sql) for name, sql in rows}
    assert {table.name for table in METADATA.sorted_tables} <= set(ddl)
    assert all(ddl[table.name].rstrip().endswith("STRICT") for table in METADATA.sorted_tables)


def test_opening_twice_keeps_what_the_first_wrote(house_database: str) -> None:
    first = _opened(house_database)
    with first.writing() as connection:
        connection.execute(insert(MEMBER).values(device_id="AABBCC0000A1", position=0))
    first.close()
    second = _opened(house_database)
    with second.reading() as connection:
        members = list(connection.scalars(select(MEMBER.c.device_id)))
    second.close()
    assert members == ["AABBCC0000A1"]


def test_a_file_that_is_not_a_database_is_refused_by_name(tmp_path: Path) -> None:
    database = tmp_path / "house.sqlite"
    database.write_bytes(b"this is not a database, it is a sentence " * 100)
    with pytest.raises(StoreError, match=str(database)):
        _opened(str(database))


def test_a_database_from_a_newer_version_is_refused(house_database: str) -> None:
    database = _opened(house_database)
    with database.writing() as connection:
        connection.execute(text("UPDATE alembic_version SET version_num = 'ffffffffffff'"))
    database.close()
    with pytest.raises(StoreError, match="newer version"):
        _opened(house_database)


def test_a_directory_that_does_not_exist_is_refused_by_name(tmp_path: Path) -> None:
    database = tmp_path / "missing" / "house.sqlite"
    with pytest.raises(StoreError, match=str(database)):
        _opened(str(database))


@pytest.mark.parametrize("spelled", ["path", "url"])
def test_a_database_asked_not_to_be_created_is_refused_as_missing_and_nothing_is_written(
    tmp_path: Path, spelled: str
) -> None:
    """``create=False`` is for a caller that only reads - ``config`` - and must not leave an empty
    database behind at a mistyped path. Both spellings of a SQLite file are checked: the URL form
    reaches the same file through SQLAlchemy's own parse, not through the plain-path branch."""
    missing = tmp_path / "house.sqlite"
    setting = str(missing) if spelled == "path" else f"sqlite:///{missing}"
    store = SqlHouseStore(setting, log=_quiet)
    with pytest.raises(StoreMissingError, match=f"{re.escape(setting)}: does not exist"):
        store.open(exclusive=False, create=False)
    assert list(tmp_path.iterdir()) == []


def test_a_database_asked_not_to_be_created_opens_when_it_is_there(house_database: str) -> None:
    """The control: ``create=False`` refuses a missing file, not an existing one."""
    _opened(house_database).close()
    store = SqlHouseStore(house_database, log=_quiet)
    store.open(exclusive=False, create=False)
    try:
        assert store.load_preferences() == ()
    finally:
        store.close()


def test_probe_of_a_database_that_was_never_created_reports_no_schema(house_database: str) -> None:
    """A SQLite file not there yet, or the fixture's freshly emptied server database: a probe
    leaves either exactly as it found it, and answers that neither holds a house schema."""
    database = HouseDatabase(house_database)
    with database.probe() as connection:
        if database.url.get_backend_name() == "sqlite":
            assert connection is None
        else:
            assert connection is not None
            assert not schema_exists(connection)
    if database.url.get_backend_name() == "sqlite":
        assert not Path(str(database.url.database)).exists(), "a probe of a missing file must not create it"
    else:
        engine = create_engine(house_database)
        try:
            with engine.connect() as raw:
                assert not inspect(raw).has_table("alembic_version"), "a probe must not migrate an empty database"
        finally:
            engine.dispose()


def test_probe_of_a_migrated_database_reports_its_schema(house_database: str) -> None:
    _opened(house_database).close()
    database = HouseDatabase(house_database)
    with database.probe() as connection:
        assert connection is not None
        assert schema_exists(connection)


def test_probe_refuses_a_read_it_cannot_make_rather_than_reporting_no_schema(tmp_path: Path) -> None:
    """A read failure must be loud, never fold into "not there", which a caller would read as
    safe to create."""
    database = tmp_path / "house.sqlite"
    database.write_bytes(b"this is not a database, it is a sentence " * 100)
    with pytest.raises(StoreError, match=str(database)), HouseDatabase(str(database)).probe():
        pass


def _journal_mode_of(path: Path) -> str:
    """What the file itself says its journal mode is, read with nothing of the store in between."""
    raw = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return str(raw.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        raw.close()


def test_probe_leaves_a_sqlite_file_in_its_own_journal_mode_byte_for_byte(tmp_path: Path) -> None:
    """A probe is a question, so the file it asks must come back as it was.

    The store's own connections switch every file they open to WAL, which is right for the
    service and wrong for a read that exists to change nothing: a DELETE-mode file came back as a
    WAL one, with its header rewritten, from a deploy that only wanted to know what it held.
    """
    database = tmp_path / "house.sqlite"
    raw = sqlite3.connect(database)
    raw.execute("PRAGMA journal_mode = DELETE")
    raw.execute("CREATE TABLE kept (x INTEGER)")
    raw.commit()
    raw.close()
    before = database.read_bytes()
    with HouseDatabase(str(database)).probe() as connection:
        assert connection is not None
        assert not schema_exists(connection)
    assert database.read_bytes() == before, "the probe rewrote the file it was asked about"
    assert _journal_mode_of(database) == "delete"
    assert not (tmp_path / "house.sqlite-wal").exists(), "a DELETE-mode file needs no WAL beside it"


def test_probe_of_an_empty_file_leaves_it_empty(tmp_path: Path) -> None:
    """A zero-byte file is a database with nothing in it, and a probe must not make it one with a header."""
    database = tmp_path / "house.sqlite"
    database.write_bytes(b"")
    with HouseDatabase(str(database)).probe() as connection:
        assert connection is not None
        assert not schema_exists(connection)
    assert database.stat().st_size == 0


def test_probe_refuses_a_write_through_its_connection(tmp_path: Path) -> None:
    """Read-only is the connection's own property, not a promise the caller keeps."""
    database = tmp_path / "house.sqlite"
    _opened(str(database)).close()
    with (
        pytest.raises(StoreError, match="readonly"),
        HouseDatabase(str(database)).probe() as connection,
    ):
        assert connection is not None
        connection.exec_driver_sql("CREATE TABLE intruder (x INTEGER)")


@pytest.mark.parametrize(
    ("setting", "reason"),
    [
        ("postgresql+nosuchdriver://zonemaster@db.example/zonemaster", r"NoSuchModuleError: Can't load plugin"),
        ("postgresql+asyncpg://zonemaster@db.example/zonemaster", r"ModuleNotFoundError: No module named 'asyncpg'"),
    ],
    ids=["unknown-driver", "driver-not-installed"],
)
def test_probe_refuses_a_driver_it_cannot_load_as_a_store_error(setting: str, reason: str) -> None:
    """The same two failures ``open()`` wraps, met while the probe builds its engine.

    A caller of the probe catches one ``StoreError``, as a caller of ``open()`` does; a raw
    ``NoSuchModuleError`` or ``ImportError`` leaving here would reach it as a crash instead.
    """
    if "asyncpg" in setting and importlib.util.find_spec("asyncpg") is not None:
        pytest.skip("asyncpg is installed here, so its import cannot be made to fail")
    with pytest.raises(StoreError, match=rf"db\.example.*{reason}"), HouseDatabase(setting).probe():
        pass


def _schema_seen_from_outside(setting: str) -> bool:
    """Whether a connection of its own sees a house schema: only what is COMMITTED is visible to it."""
    with HouseDatabase(setting).probe() as outside:
        return outside is not None and schema_exists(outside)


def test_open_with_a_seed_writes_it_in_the_transaction_that_creates_the_schema(house_database: str) -> None:
    """The seed runs inside the migration that brings a schema-less database to head, on both backends.

    Inside the seed the schema is already there on the seed's own connection and not yet there for
    anybody else: that is what "the same transaction" means, and a seed run in a transaction of
    its own after the migration committed would find the schema visible from outside as well.
    """
    seen: list[tuple[bool, bool, bool]] = []

    def seed(connection: Connection) -> None:
        seen.append((connection.in_transaction(), schema_exists(connection), _schema_seen_from_outside(house_database)))
        write_switch(connection, on=False)

    database = HouseDatabase(house_database)
    database.open(exclusive=False, create=True, seed=seed)
    try:
        with database.reading() as connection:
            held = read_switch(connection)
    finally:
        database.close()
    assert seen == [(True, True, False)], "in a transaction, the schema its own, and nobody else's yet"
    assert held is False


def test_open_never_seeds_a_database_that_already_had_a_schema(house_database: str) -> None:
    """A seed is only ever owed to a database this call creates from nothing."""
    _opened(house_database).close()
    seen: list[str] = []

    def seed(connection: Connection) -> None:
        del connection
        seen.append("seeded")

    database = HouseDatabase(house_database)
    database.open(exclusive=False, create=True, seed=seed)
    database.close()
    assert seen == []


def test_seed_is_only_valid_together_with_create(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="create=True"):
        HouseDatabase(str(tmp_path / "house.sqlite")).open(exclusive=False, create=False, seed=lambda _c: None)


def test_a_seed_that_is_interrupted_leaves_no_schema_behind(house_database: str) -> None:
    """The schema and the seed commit together or not at all: an interrupt inside the seed rolls
    the whole migration back, so the next call still sees a database that was never created.

    On both backends, because they get there differently: SQLite rolls back a file it wrote in one
    ``BEGIN IMMEDIATE``, PostgreSQL rolls back DDL it keeps in the transaction's own catalog rows.
    """
    reached: list[bool] = []

    def cut_off(connection: Connection) -> None:
        reached.append(schema_exists(connection))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        HouseDatabase(house_database).open(exclusive=False, create=True, seed=cut_off)

    assert reached == [True], "the control: the seed ran with the schema already built around it"
    assert not _schema_seen_from_outside(house_database)


def test_a_failed_write_leaves_nothing_behind(house_database: str) -> None:
    database = _opened(house_database)
    with pytest.raises(RuntimeError), database.writing() as connection:
        connection.execute(insert(MEMBER).values(device_id="AABBCC0000A1", position=0))
        raise RuntimeError
    with database.reading() as connection:
        count = connection.scalar(select(func.count()).select_from(MEMBER))
    database.close()
    assert count == 0


def test_a_second_writer_is_refused_while_the_first_holds_the_lock_and_admitted_after(house_database: str) -> None:
    first = _opened(house_database, exclusive=True)
    second = HouseDatabase(house_database)
    with pytest.raises(StoreBusyError):
        second.open(exclusive=True)
    first.close()
    second.open(exclusive=True)
    second.close()


def test_a_reader_opens_while_the_writer_lock_is_held(house_database: str) -> None:
    writer = _opened(house_database, exclusive=True)
    reader = _opened(house_database)
    with reader.reading() as connection:
        assert connection.scalar(select(func.count()).select_from(MEMBER)) == 0
    reader.close()
    writer.close()


def test_a_database_behind_the_schema_is_not_migrated_while_another_process_holds_the_lock(tmp_path: Path) -> None:
    path = tmp_path / "house.sqlite"
    lock = FileLock(path)
    lock.acquire()
    try:
        with pytest.raises(StoreBusyError):
            _opened(str(path))
    finally:
        lock.release()


def test_a_postgresql_database_behind_the_schema_is_not_migrated_while_locked_by_advisory(
    house_database: str,
) -> None:
    """The SQLite arm of this rule is proven through the file lock above; the PostgreSQL arm goes
    through the advisory lock instead, and nothing had ever run it (OPEN-WORK rank 205)."""
    if not house_database.startswith("postgresql"):
        pytest.skip("only PostgreSQL takes an advisory lock; SQLite is proven through FileLock")
    engine = create_engine(house_database)
    holder = engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    key = house_db.ADVISORY_KEY
    held = holder.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}).scalar_one()
    assert held, "the control: the lock really was free to take"
    try:
        with pytest.raises(StoreBusyError):
            _opened(house_database)
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        holder.close()
        engine.dispose()


def test_a_read_does_not_block_a_writer_but_a_write_does(tmp_path: Path) -> None:
    setting = str(tmp_path / "house.sqlite")
    first = _opened(setting, busy_timeout_s=0.2)
    second = _opened(setting, busy_timeout_s=0.2)
    with first.reading() as reading:
        reading.execute(select(MEMBER.c.device_id)).all()
        with second.writing() as connection:
            connection.execute(insert(MEMBER).values(device_id="AABBCC0000A1", position=0))
    with first.writing() as writing:
        writing.execute(select(MEMBER.c.device_id)).all()
        with pytest.raises(OperationalError, match="locked"), second.writing() as connection:
            connection.execute(update(MEMBER).values(position=1))
    first.close()
    second.close()


def test_a_url_carrying_a_password_is_refused_without_repeating_it() -> None:
    with pytest.raises(StoreError) as caught:
        database_url("postgresql+psycopg://zonemaster:s3cret@db.example/zonemaster")
    assert "s3cret" not in str(caught.value)
    assert "pgpass" in str(caught.value)


def test_an_unsupported_backend_is_refused_by_name() -> None:
    with pytest.raises(StoreError, match="mysql"):
        database_url("mysql://zonemaster@db.example/zonemaster")


def test_a_plain_path_is_a_sqlite_file(tmp_path: Path) -> None:
    url = database_url(str(tmp_path / "house.sqlite"))
    assert url.get_backend_name() == "sqlite"
    assert url.database == str(tmp_path / "house.sqlite")


def test_an_in_memory_sqlite_database_is_refused() -> None:
    with pytest.raises(StoreError, match="in-memory"):
        database_url("sqlite://")


def test_releasing_a_lock_never_taken_is_harmless(tmp_path: Path) -> None:
    FileLock(tmp_path / "house.sqlite").release()


def test_a_lock_in_a_directory_that_does_not_exist_is_refused_by_name(tmp_path: Path) -> None:
    lock = FileLock(tmp_path / "missing" / "house.sqlite")
    with pytest.raises(StoreError, match="missing"):
        lock.acquire()


def test_a_url_carrying_a_password_in_the_query_is_refused_without_repeating_it() -> None:
    with pytest.raises(StoreError) as caught:
        database_url("postgresql+psycopg://zonemaster@db.example/zonemaster?password=s3cret")
    assert "s3cret" not in str(caught.value)


def test_a_url_carrying_sslpassword_in_the_query_is_refused_without_repeating_it() -> None:
    with pytest.raises(StoreError) as caught:
        database_url("postgresql+psycopg://zonemaster@db.example/zonemaster?sslpassword=s3cret")
    assert "s3cret" not in str(caught.value)


def test_a_url_carrying_a_passfile_in_the_query_is_accepted() -> None:
    url = database_url("postgresql+psycopg://zonemaster@db.example/zonemaster?passfile=/etc/pgpass")
    assert url.get_backend_name() == "postgresql"


def test_a_url_that_fails_to_parse_is_refused_without_echoing_the_setting() -> None:
    setting = "postgres ql://zonemaster:s3cret@db.example/zonemaster"
    with pytest.raises(StoreError) as caught:
        database_url(setting)
    message = str(caught.value)
    assert setting not in message
    assert "s3cret" not in message
    assert '"://"' in message


def test_a_bad_port_in_a_url_is_refused_as_a_store_error() -> None:
    with pytest.raises(StoreError) as caught:
        database_url("postgresql+psycopg://zonemaster@db.example:notaport/zonemaster")
    assert "notaport" not in str(caught.value)


def test_where_is_the_raw_setting_for_a_plain_path(tmp_path: Path) -> None:
    setting = str(tmp_path / "house.sqlite")
    database = HouseDatabase(setting)
    assert database.where == setting


def test_where_is_the_domain_mask_of_a_url_setting() -> None:
    """One display rule for a setting, the domain's: typed as it was, only secrets masked."""
    setting = "postgresql+psycopg://zonemaster@db.example/zonemaster?passfile=/x&options=-c%20x%3Dy"
    database = HouseDatabase(setting)
    assert database.where == masked(setting) == setting


def test_every_store_message_names_the_database_without_a_password_sqlalchemy_would_misplace() -> None:
    """SQLAlchemy ends a userinfo password at its FIRST ``@``, so its own rendering shows the rest
    of a password holding a raw ``@`` as the host. Every message the store writes before it has a
    parsed URL - "used before open()" here - names the database through the domain's mask."""
    store = SqlHouseStore("postgresql+psycopg://zonemaster:TOP@SECRET@db.example/zonemaster", log=_quiet)
    with pytest.raises(StoreError) as caught:
        store.load_state()
    assert "SECRET" not in str(caught.value)
    assert make_url(store.database).render_as_string(hide_password=True).count("SECRET") == 1, (
        "the control: SQLAlchemy's own rendering does show the rest of that password"
    )


def test_sqlite_reading_uses_wal_journal_mode_and_full_synchronous(tmp_path: Path) -> None:
    database = _opened(str(tmp_path / "house.sqlite"))
    with database.reading() as connection:
        journal_mode = connection.exec_driver_sql("PRAGMA journal_mode").scalar()
        synchronous = connection.exec_driver_sql("PRAGMA synchronous").scalar()
    database.close()
    assert journal_mode == "wal"
    assert synchronous == 2


def test_close_gives_back_the_engine_even_when_releasing_the_lock_raises(tmp_path: Path) -> None:
    """A lock injected through ``lock_factory`` at construction, rather than poked onto the
    private ``_lock``/``_locked`` attributes after the fact (OPEN-WORK rank 205)."""
    setting = str(tmp_path / "house.sqlite")
    database = HouseDatabase(setting, lock_factory=lambda _engine: _ExplodingLock())
    database.open(exclusive=True)
    with pytest.raises(RuntimeError):
        database.close()
    # Nothing is left held: a second HouseDatabase over the same file opens exclusively at once,
    # proven behaviourally rather than by reading the closed instance's private state.
    reopened = HouseDatabase(setting)
    reopened.open(exclusive=True)
    reopened.close()


def test_a_refusal_is_not_replaced_by_the_lock_release_that_cleans_up_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken migration must reach the caller as the ``StoreError`` it always did, not as
    whatever the writer lock's ``release()`` raises while ``open()`` cleans up after it - the
    ORIGINAL exception is what open() failed with, and a cleanup failure must not become the one
    the caller sees instead (OPEN-WORK rank 205)."""

    def _breaks(_config: Config, _revision: str) -> None:
        message = "a migration that cannot run"
        raise SQLAlchemyError(message)

    monkeypatch.setattr(house_db.command, "upgrade", _breaks)
    database = HouseDatabase(str(tmp_path / "house.sqlite"), lock_factory=lambda _engine: _ExplodingLock())
    with pytest.raises(StoreError) as caught:
        database.open(exclusive=True)
    assert "boom" not in str(caught.value), "the lock's own release failure must not surface here"
    assert "SQLAlchemyError" in str(caught.value)


def test_an_unknown_driver_refuses_as_a_store_error_naming_the_database() -> None:
    """``create_engine`` raises ``NoSuchModuleError`` for a dialect+driver combination it cannot load.

    That is a ``SQLAlchemyError`` subclass, so it is already close to being wrapped - the point of
    this test is that it happens while ``open()`` is building the engine, before the ``try`` that
    used to start only after ``_build_engine()`` returned.
    """
    with pytest.raises(StoreError, match=r"nosuchdriver.*NoSuchModuleError: Can't load plugin"):
        HouseDatabase("postgresql+nosuchdriver://zonemaster@db.example/zonemaster").open(exclusive=False)


def test_a_driver_that_cannot_be_imported_refuses_as_a_store_error() -> None:
    """A dialect naming a DBAPI module this environment never installed raises a plain ``ImportError``.

    ``asyncpg`` is never a project dependency, so it stands in for "driver not installed"; skip if
    something else on the machine happens to have pulled it in, since the point is the import
    failing. ``find_spec`` rather than a bare ``import`` so pyright never has to resolve a module
    this project deliberately never depends on.
    """
    if importlib.util.find_spec("asyncpg") is not None:
        pytest.skip("asyncpg is installed here, so its import cannot be made to fail")
    with pytest.raises(StoreError, match=r"asyncpg.*ModuleNotFoundError: No module named 'asyncpg'"):
        HouseDatabase("postgresql+asyncpg://zonemaster@db.example/zonemaster").open(exclusive=False)


def test_advisory_lock_acquire_closes_the_connection_when_the_query_fails() -> None:
    engine = create_engine("sqlite://", poolclass=QueuePool)
    lock = AdvisoryLock(engine, where="test")
    with pytest.raises(OperationalError):
        lock.acquire()
    pool = cast("QueuePool", engine.pool)
    assert pool.checkedout() == 0
    engine.dispose()


def test_advisory_lock_release_survives_an_unlock_that_fails_on_a_session_already_gone() -> None:
    """The PostgreSQL counterpart of a dropped ``flock``: a server restart or a killed session
    drops the advisory lock without notice, and the unlock statement then fails against a session
    that no longer holds it. That failure must not replace whatever the caller was already doing
    to end the run - a clean SIGINT stop, above all - so ``release`` must swallow it and still
    give the connection back.

    ``pg_try_advisory_lock`` is stood in for on this SQLite engine (a real acquire needs a real
    PostgreSQL server); ``pg_advisory_unlock`` is deliberately left undefined, so the unlock
    statement fails with ``OperationalError`` exactly the way it would against a session PostgreSQL
    has already dropped the lock from.
    """
    engine = create_engine("sqlite://", poolclass=QueuePool)

    @event.listens_for(engine, "connect")
    def _stand_in_for_try_lock(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        dbapi_connection.create_function("pg_try_advisory_lock", 1, _always_held)

    lock = AdvisoryLock(engine, where="test")
    lock.acquire()
    pool = cast("QueuePool", engine.pool)
    assert pool.checkedout() == 1, "the lock holds its own connection while acquired"

    lock.release()

    assert pool.checkedout() == 0, "the connection is given back although the unlock itself failed"
    engine.dispose()


def test_advisory_lock_release_forgets_the_connection_even_when_close_itself_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``release`` must reset its own state in a ``finally`` around the close, not only around the
    unlock statement: a connection whose ``close()`` itself raises (the pool reports the session
    already gone a different way than the unlock statement does) must still leave the lock ready
    to ``acquire()`` again, rather than stuck thinking it still holds a connection nothing can
    reach any more.
    """
    engine = create_engine("sqlite://", poolclass=QueuePool)

    @event.listens_for(engine, "connect")
    def _stand_in_for_try_lock(dbapi_connection: sqlite3.Connection, _record: object) -> None:
        dbapi_connection.create_function("pg_try_advisory_lock", 1, _always_held)

    lock = AdvisoryLock(engine, where="test")
    lock.acquire()
    connection = lock._connection  # pyright: ignore[reportPrivateUsage]
    assert connection is not None

    def _close_fails() -> None:
        message = "simulated: the connection could not be closed"
        raise RuntimeError(message)

    monkeypatch.setattr(connection, "close", _close_fails)

    with pytest.raises(RuntimeError):
        lock.release()

    held = lock._connection  # pyright: ignore[reportPrivateUsage]
    assert held is None, "the state is reset even though close() itself raised"
    engine.dispose()


FAKE_PASSWORD = "TOPSECRET"


class _StopBeforeConnectingError(Exception):
    """Raised by the ``do_connect`` listener once it has seen what the driver would be handed."""


def _driver_arguments(setting: str, *, password: Secret | None) -> dict[str, object]:
    """What the driver's ``connect()`` would receive when the store opens ``setting``.

    Read at SQLAlchemy's own ``do_connect`` event, the last point before the driver is called,
    registered on the ``Engine`` class for the length of the call because the engine is the
    store's own; the listener stops the connect there, so no server is needed.
    """
    seen: dict[str, object] = {}

    def capture(_dialect: object, _record: object, _args: object, params: dict[str, object]) -> None:
        seen.update(params)
        raise _StopBeforeConnectingError

    event.listen(Engine, "do_connect", capture)
    try:
        with pytest.raises(_StopBeforeConnectingError):
            HouseDatabase(setting, password=password).open(exclusive=False)
    finally:
        event.remove(Engine, "do_connect", capture)
    return seen


def test_the_password_reaches_the_driver_as_a_connect_argument_and_never_the_url() -> None:
    setting = "postgresql+psycopg://zonemaster@db.example/zonemaster"
    house = HouseDatabase(setting, password=Secret(FAKE_PASSWORD))
    assert house.url.password is None
    assert FAKE_PASSWORD not in house.url.render_as_string(hide_password=False)
    assert FAKE_PASSWORD not in house.where

    params = _driver_arguments(setting, password=Secret(FAKE_PASSWORD))
    assert params["password"] == FAKE_PASSWORD
    assert params["user"] == "zonemaster", "the control: the URL's own parts arrive beside it"


def test_no_password_passes_none_to_the_driver_so_libpq_finds_its_own() -> None:
    params = _driver_arguments("postgresql+psycopg://zonemaster@db.example/zonemaster", password=None)
    assert params["user"] == "zonemaster", "the control: the listener saw this connect"
    assert "password" not in params


@pytest.mark.parametrize("setting", ["house.sqlite", "sqlite:///house.sqlite"], ids=["path", "url"])
def test_a_password_for_a_sqlite_database_is_refused_by_name_without_its_value(tmp_path: Path, setting: str) -> None:
    """SQLite has no password; one given for it would otherwise be ignored without a word."""
    where = str(tmp_path / setting) if "://" not in setting else f"sqlite:///{tmp_path / 'house.sqlite'}"
    with pytest.raises(StoreError) as caught:
        HouseDatabase(where, password=Secret(FAKE_PASSWORD))
    message = str(caught.value)
    assert "database.password" in message
    assert "SQLite" in message
    assert FAKE_PASSWORD not in message


def test_the_password_refusal_for_a_url_says_where_the_password_goes() -> None:
    with pytest.raises(StoreError) as caught:
        database_url("postgresql+psycopg://zonemaster:s3cret@db.example/zonemaster")
    assert "database.password" in str(caught.value)


def _without_libpq_s_own_password(monkeypatch: pytest.MonkeyPatch) -> None:
    """Take away every other way libpq finds a password, so only the connect argument can log in."""
    monkeypatch.delenv("PGPASSWORD", raising=False)
    monkeypatch.setenv("PGPASSFILE", "/dev/null")


def test_the_password_setting_logs_in_on_postgresql(
    monkeypatch: pytest.MonkeyPatch, postgres_login: PostgresLogin
) -> None:
    _without_libpq_s_own_password(monkeypatch)
    database = HouseDatabase(postgres_login.url, password=postgres_login.password)
    database.open(exclusive=True)
    try:
        with database.reading() as connection:
            assert connection.execute(text("SELECT 1")).scalar_one() == 1
    finally:
        database.close()


def test_without_the_password_setting_postgresql_refuses_the_login(
    monkeypatch: pytest.MonkeyPatch, postgres_login: PostgresLogin
) -> None:
    """The control for the test above: with libpq's own sources gone, no connect argument means no
    login - so the one above logged in through the setting and nothing else."""
    _without_libpq_s_own_password(monkeypatch)
    with pytest.raises(StoreError) as caught:
        HouseDatabase(postgres_login.url, password=None).open(exclusive=False)
    assert "password" in str(caught.value), "refused for the login, not for anything else"


def test_a_wrong_password_on_postgresql_is_refused_without_repeating_it(
    monkeypatch: pytest.MonkeyPatch, postgres_login: PostgresLogin
) -> None:
    _without_libpq_s_own_password(monkeypatch)
    wrong = "WRONG-TOPSECRET"
    with pytest.raises(StoreError) as caught:
        HouseDatabase(postgres_login.url, password=Secret(wrong)).open(exclusive=False)
    message = str(caught.value)
    assert "password" in message, "refused for the login, not for anything else"
    assert wrong not in message
    leaked = postgres_login.password.reveal() in message
    assert not leaked, "the real password appears in the refusal"


_TEXT_TOKENS = frozenset({tokenize.STRING, tokenize.FSTRING_MIDDLE})
"""Where a setting's name can be written in a module: a string, a docstring, or the text of an
f-string, which tokenizes into pieces of its own since Python 3.12."""

_A_DATABASE_SETTING = re.compile(r"\bdatabase\.\w+")


def _database_settings_named_in(source: str) -> list[str]:
    """Every ``database.<key>`` written inside a string of ``source``, code outside strings aside."""
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return [
        found for token in tokens if token.type in _TEXT_TOKENS for found in _A_DATABASE_SETTING.findall(token.string)
    ]


def test_every_database_setting_the_store_names_is_one_the_settings_map_reads() -> None:
    """``adapters/files`` may not import the config adapter, so the store spells the settings out in
    its refusals and its docstring. Each such spelling is read from the module's own text and held
    to the config paths the settings map actually reads, so a misspelling fails while a correct
    mention of another setting of the section (``database.url``) passes, and one added later is
    covered without this test being edited."""
    named = _database_settings_named_in(Path(house_db.__file__).read_text(encoding="utf-8"))
    assert named, "the control: the store names a setting somewhere"
    assert set(named) <= set(SETTINGS), f"not a setting the service reads: {sorted(set(named) - set(SETTINGS))}"


_ZoneRow = tuple[str | None, float | None, float | None]
"""The 0001 zone row's channel, calibrated window and calibrated hold."""


def _database_at_0001(setting: str, *, zone: _ZoneRow | None) -> None:
    """A database exactly as rank 19 part 1 left it: migrated to 0001, with ``zone`` as its one row.

    ``zone`` is that row, or nothing for a database never given a state. The
    engine is a plain one, not the store's: the store migrates to head as it opens, and the point
    is a database that has not seen 0002 yet."""
    engine = create_engine(database_url(setting))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0001")
        if zone is not None:
            channel, window, hold = zone
            connection.execute(
                text("INSERT INTO zone (id, channel, dial_window_s, hold_threshold_s) VALUES (1, :c, :w, :h)"),
                {"c": channel, "w": window, "h": hold},
            )
    engine.dispose()


def _after_the_migration(setting: str) -> tuple[list[tuple[str, str, str, str]], str | None, set[str]]:
    """Open the store as the service does, which migrates: the rows, the channel and the zone's columns."""
    store = SqlHouseStore(setting, log=_quiet)
    store.open(exclusive=True)
    try:
        rows = [(row.name, row.text, row.source, row.changed_at) for row in store.load_preferences()]
        channel = store.load_state().channel
    finally:
        store.close()
    database = _opened(setting)
    with database.reading() as connection:
        columns = {str(column["name"]) for column in inspect(connection).get_columns("zone")}
    database.close()
    return rows, channel, columns


def test_a_database_at_0001_carries_its_calibration_into_the_preference_table(house_database: str) -> None:
    _database_at_0001(house_database, zone=("3", 0.7, None))

    rows, channel, columns = _after_the_migration(house_database)

    assert rows == [("dialling.window_s", "0.7", "calibration", "")]
    assert channel == "3"
    assert columns == {"id", "channel"}


def test_a_database_at_0001_carries_both_calibrated_numbers(house_database: str) -> None:
    _database_at_0001(house_database, zone=(None, 0.6, 1.4))

    rows, _channel, _columns = _after_the_migration(house_database)

    assert rows == [
        ("dialling.hold_threshold_s", "1.4", "calibration", ""),
        ("dialling.window_s", "0.6", "calibration", ""),
    ]


@pytest.mark.parametrize(
    "zone", [None, ("3", None, None)], ids=["never-given-a-state", "a-state-with-nothing-calibrated"]
)
def test_a_database_at_0001_with_nothing_calibrated_migrates_to_an_empty_preference_table(
    house_database: str, zone: _ZoneRow | None
) -> None:
    _database_at_0001(house_database, zone=zone)

    rows, _channel, columns = _after_the_migration(house_database)

    assert rows == []
    assert columns == {"id", "channel"}


def test_a_downgrade_to_0001_puts_the_calibration_back_on_the_zone_row(house_database: str) -> None:
    """The way back: what 0002 moved into the preference table returns to the columns it came from."""
    _database_at_0001(house_database, zone=("3", 0.7, 1.4))
    _after_the_migration(house_database)
    engine = create_engine(database_url(house_database))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
        zone = connection.execute(text("SELECT channel, dial_window_s, hold_threshold_s FROM zone")).one()
        tables = set(inspect(connection).get_table_names())
    engine.dispose()
    assert tuple(zone) == ("3", 0.7, 1.4)
    assert "preference" not in tables


@pytest.mark.parametrize(
    "bad_value",
    ["not json at all", '"0.7"', "true"],
    ids=["not-json", "json-string", "json-boolean"],
)
def test_a_downgrade_refuses_a_window_row_that_is_not_a_json_number(house_database: str, bad_value: str) -> None:
    """Drives the downgrade the way the alembic CLI does: a plain ``engine.begin()``, the same
    mechanism ``test_a_downgrade_to_0001_puts_the_calibration_back_on_the_zone_row`` uses. A window
    row that is not a JSON number must refuse the downgrade before any DDL runs, leaving the
    database exactly as it was - a valid 0002 database - so a second attempt after fixing the row
    succeeds instead of hitting a duplicate column from a half-applied downgrade.

    The move to ``0002`` happens first, in its own transaction: a single ``command.downgrade``
    call that spans more than one revision runs every step on the SAME connection the caller
    opened, so a failure in the LAST step would roll back every step before it too, and the
    database would land back at head rather than at ``0002``. Isolating the move to ``0002`` is
    what keeps this a test of the ``0002`` -> ``0001`` step alone, whatever the head revision is."""
    _database_at_0001(house_database, zone=("3", 0.7, 1.4))
    _after_the_migration(house_database)
    engine = create_engine(database_url(house_database))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0002")
    with engine.begin() as connection:
        connection.execute(text("UPDATE preference SET value = :v WHERE name = 'dialling.window_s'"), {"v": bad_value})

    with pytest.raises(Exception), engine.begin() as connection:  # noqa: B017 - json.loads or _number's ValueError
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")

    with engine.begin() as connection:
        columns = {str(column["name"]) for column in inspect(connection).get_columns("zone")}
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert columns == {"id", "channel"}, "the two columns must not have been added by the refused downgrade"
    assert version == "0002"

    with engine.begin() as connection:
        connection.execute(text("UPDATE preference SET value = '0.7' WHERE name = 'dialling.window_s'"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0001")
        zone = connection.execute(text("SELECT channel, dial_window_s, hold_threshold_s FROM zone")).one()
        tables = set(inspect(connection).get_table_names())
    engine.dispose()
    assert tuple(zone) == ("3", 0.7, 1.4)
    assert "preference" not in tables


def test_dropping_the_calibrated_columns_keeps_zone_strict(tmp_path: Path) -> None:
    """SQLite only: STRICT is a SQLite table option. 0002 drops the two columns with SQLite's own
    ``ALTER TABLE ... DROP COLUMN``, which alters ``zone`` in place rather than rebuilding it, so
    this guards that the in-place drop keeps the table STRICT - and catches a future revision that
    swaps it for a rebuild (Alembic's batch mode) which stops carrying STRICT forward."""
    path = str(tmp_path / "house.sqlite")
    _database_at_0001(path, zone=("3", 0.7, None))
    _after_the_migration(path)
    database = _opened(path)
    with database.reading() as connection:
        ddl = str(connection.execute(text("SELECT sql FROM sqlite_master WHERE name = 'zone'")).scalar_one())
    database.close()
    assert ddl.rstrip().endswith("STRICT"), "the rebuilt zone table must still be STRICT"


_LIBRARY_TABLES = {"station", "station_style", "style", "country_number", "library_number", "library_meta"}


def _database_at_0003(setting: str, *, numbers: tuple[str, ...]) -> None:
    """A database as the version before the library left it: at 0003, holding channels on ``numbers``."""
    engine = create_engine(database_url(setting))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "0003")
        for position, number in enumerate(numbers):
            connection.execute(
                text(
                    "INSERT INTO channel (position, number, name, kind, url, mpd_entry, mpd_directory, "
                    "in_rotation, at_end) VALUES (:p, :n, :n, 'radio', 'http://radio.example/', '', '', 1, 'wrap')"
                ),
                {"p": position, "n": number},
            )
    engine.dispose()


def _revision_and_tables(setting: str) -> tuple[str, set[str]]:
    engine = create_engine(database_url(setting))
    with engine.connect() as connection:
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        tables = set(inspect(connection).get_table_names())
    engine.dispose()
    return str(version), tables


def test_a_database_at_0003_gains_the_library_tables_and_keeps_its_channels(house_database: str) -> None:
    """One to three digits starting with 2 or 3 are house numbers: the library takes four or more."""
    _database_at_0003(house_database, numbers=("1", "2", "3", "11", "21", "36", "211", "366", "41", "411"))

    store = SqlHouseStore(house_database, log=_quiet)
    store.open(exclusive=True)
    numbers = [channel.number for channel in store.load_channels().channels]
    store.close()

    version, tables = _revision_and_tables(house_database)
    assert numbers == ["1", "2", "3", "11", "21", "36", "211", "366", "41", "411"]
    assert (version, tables >= _LIBRARY_TABLES) == (HEAD, True)


def test_the_library_migration_refuses_a_house_channel_on_a_library_number_by_name(house_database: str) -> None:
    _database_at_0003(house_database, numbers=("1", "21", "3", "2111", "211", "31111"))

    store = SqlHouseStore(house_database, log=_quiet)
    with pytest.raises(StoreError, match=r"station library takes \(2111, 31111\);"):
        store.open(exclusive=True)

    version, tables = _revision_and_tables(house_database)
    assert version == "0003", "the refused upgrade left the database where it was"
    assert not (_LIBRARY_TABLES & tables)


def _migration_0004() -> ModuleType:
    """The library migration, loaded from its file: its revision module is not importable by name."""
    path = MIGRATIONS / "versions" / "0004_library.py"
    spec = importlib.util.spec_from_file_location("zonemaster_migration_0004_library", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_library_migration_refuses_exactly_the_numbers_the_domain_reserves() -> None:
    """0004 introduces the library, so its frozen copy of the rule is the domain's rule today.

    A later change to the domain's rule needs a migration of its own; this test is what says so,
    rather than the two copies drifting apart while each still reads correctly on its own.
    """
    taken_by_the_library = cast("Callable[[str], bool]", _migration_0004()._taken_by_the_library)
    numbers = ["".join(p) for n in range(1, 6) for p in itertools.product("123456", repeat=n)]
    for number in [*numbers, "", "2a11", "2011", "2111 "]:
        assert taken_by_the_library(number) is reserved_for_the_library(number), number


def test_a_downgrade_to_0003_drops_the_library_and_nothing_else(house_database: str) -> None:
    _database_at_0003(house_database, numbers=("1",))
    _opened(house_database).close()
    assert _revision_and_tables(house_database)[1] >= _LIBRARY_TABLES, "the control: head has the library"
    engine = create_engine(database_url(house_database))
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, "0003")
        channels = connection.execute(text("SELECT number FROM channel")).scalars().all()
    engine.dispose()
    version, tables = _revision_and_tables(house_database)
    assert (version, channels, _LIBRARY_TABLES & tables) == ("0003", ["1"], set())


def test_a_permanent_rank_below_seven_is_refused_by_the_table_itself(house_database: str) -> None:
    insert_rank = text(
        "INSERT INTO library_number (shelf_kind, shelf_key, rank_index, station, given_at) "
        "VALUES ('2', '11', :rank, :station, '')"
    )
    database = _opened(house_database)
    with database.writing() as connection:
        connection.execute(insert_rank, {"rank": 7, "station": "a"})
    with pytest.raises(SQLAlchemyError, match=r"(?i)check"), database.writing() as connection:
        connection.execute(insert_rank, {"rank": 6, "station": "b"})
    database.close()
