"""The house store: the one object the service and the CLI reach the database through.

The CLI calls it directly, one verb per process. The service calls it only through a
``StoreWorker`` (``store_worker.py``), which runs every call on a thread of its own, because the
service's event loop also times the zone; nothing here knows or needs to know which thread it is on.

It opens nothing until :meth:`open`, so building one costs nothing and a service can be
constructed in a test without touching a disk. Every other method refuses with ``StoreError``
before ``open`` and after ``close``, because a silent no-op there would let a test pass while the
thing it meant to exercise was never written.

Nothing the database library raises leaves this class: every error becomes a ``StoreError``
naming the database, which is the one type the service and the CLI are written to refuse on. The
switch is the exception by design - a read that fails is ON (``house_switch.py`` says why).
"""

from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy.exc import SQLAlchemyError

from ...application.errors import StoreError
from ...application.options import ChannelsExport
from ...domain.database_url import masked
from ...domain.state import ZoneState
from .atomicfile import write_atomic
from .channel_file import ChannelFileError, channels_json, parse_channels
from .house_alarms import delete_alarm, read_alarm_book, write_alarm, write_alarm_day, write_alarm_pause
from .house_browse import ShelfWindow, countries_without_a_shelf, library_shelves, search_library
from .house_browse import shelf_page as browse_shelf_page
from .house_channels import read_channels, write_channels
from .house_db import HouseDatabase, reason_for
from .house_favourites import delete_favourite, read_favourites, write_favourite
from .house_library import candidates, replace_library, resolve, step
from .house_library import status as library_status
from .house_preferences import delete_preference, read_preferences, write_preference
from .house_state import read_state, write_state
from .house_switch import read_switch, write_switch

if TYPE_CHECKING:
    from collections.abc import Generator, Mapping
    from datetime import date
    from pathlib import Path

    from ...application.options import ChannelsText
    from ...domain.alarm import Alarm, AlarmBook, AlarmDay
    from ...domain.browse import SearchHit, ShelfFilter, ShelfPage, ShelfSummary
    from ...domain.channellist import ChannelList
    from ...domain.favourites import Favourite, FavouriteRow
    from ...domain.library import LibraryPick, LibraryReport, LibraryStatus, Shelf, ShelfOrder
    from ...domain.logfn import LogFn
    from ...domain.preferences import PreferenceName, PreferenceRow, PreferenceSource, PreferenceValue
    from ...domain.secret import Secret

__all__ = ["SqlHouseStore"]


class SqlHouseStore:
    """The state, the channel list, the switch, the preferences, the alarms, the station library and
    its favourites, in one SQLite file or PostgreSQL database."""

    def __init__(self, database: str, *, password: Secret | None = None, log: LogFn) -> None:
        self.database = database
        self._password = password
        """Handed to the database at ``open``, which refuses one for SQLite and passes it to the
        PostgreSQL driver as a connect argument. Never part of ``where`` or any message."""
        self.where = masked(database)
        """The database, safe to put in any message: the domain's mask of the setting, which can carry a password."""
        self.log = log
        self._house: HouseDatabase | None = None
        self._exclusive = False

    def open(self, *, exclusive: bool, create: bool = True) -> None:
        """Connect, taking the writer lock first when asked. Nothing is left held on a refusal.

        Refuses by name when the store is already open, rather than silently replacing the
        connection it holds: every method after it would quietly talk to a different one.
        ``create=False`` refuses a SQLite file that is not there (:class:`StoreMissingError`).
        """
        if self._house is not None:
            message = f"{self.where}: the house store is already open"
            raise StoreError(message)
        house = HouseDatabase(self.database, password=self._password)
        house.open(exclusive=exclusive, create=create)
        self._house = house
        self._exclusive = exclusive

    def close(self) -> None:
        """Close the database, resetting this store's own state even when that raises.

        ``HouseDatabase.close()`` re-raises whatever its lock release raises, after disposing the
        engine in its own ``finally``; only ``AdvisoryLock.release`` suppresses a failed unlock
        statement on a session already gone. A database-library error then leaves here as a
        ``StoreError`` through ``_guarded``, anything else (an ``OSError`` closing a ``FileLock``)
        as it was raised, and either way this store is reset in ``finally`` before the caller sees
        it: a store left thinking it was still open would refuse the next ``open()`` as "already
        open", unable to reconnect until the process restarts.
        """
        if self._house is None:
            return
        house = self._house
        try:
            with self._guarded():
                house.close()
        finally:
            self._house = None
            self._exclusive = False

    def load_state(self) -> ZoneState:
        with self._guarded(), self._db.reading() as connection:
            return read_state(connection) or ZoneState()

    def save_state(self, state: ZoneState) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_state(connection, state)

    def load_channels(self) -> ChannelList:
        with self._guarded(), self._db.reading() as connection:
            channels = read_channels(connection, where=self.where)
        self.log("channels", f"{self.where}: {len(channels.channels)} channel(s)")
        return channels

    def save_channels(self, channels: ChannelList) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_channels(connection, channels, where=self.where)

    def export_channels(self, path: Path | None) -> ChannelsExport:
        """Read the list ONCE and write it atomically; the count reported is from that same read.

        A second store read for the count could disagree with the text already on its way to
        disk if a writer changed the store in between; there is only one read here, so it cannot.
        With no ``path`` nothing is written: the caller has the document in ``text``, which is how
        ``channels export --output -`` reaches stdout.
        """
        with self._guarded(), self._db.reading() as connection:
            channels = read_channels(connection, where=self.where)
        text = channels_json(channels)
        if path is not None:
            write_atomic(path, text)
        return ChannelsExport(text=text, count=len(channels.channels))

    def import_channels(self, source: ChannelsText) -> ChannelList:
        """Replace the list with a document's, under the writer lock, or refuse naming what is wrong."""
        self._require_exclusive(what="an import")
        try:
            channels = parse_channels(source.data, origin=source.origin, log=self.log)
        except ChannelFileError as exc:
            raise StoreError(str(exc)) from exc
        self.save_channels(channels)
        return channels

    def is_on(self) -> bool:
        """Off only when the database says so; a read that fails is ON, as it was for the file."""
        house = self._db
        try:
            with house.reading() as connection:
                held = read_switch(connection)
        except SQLAlchemyError:
            return True
        return True if held is None else held

    def set_switch(self, *, on: bool) -> bool:
        with self._guarded(), self._db.writing() as connection:
            return write_switch(connection, on=on)

    def load_preferences(self) -> tuple[PreferenceRow, ...]:
        with self._guarded(), self._db.reading() as connection:
            return read_preferences(connection)

    def set_preference(
        self, name: PreferenceName, value: PreferenceValue, *, source: PreferenceSource
    ) -> PreferenceRow | None:
        with self._guarded(), self._db.writing() as connection:
            return write_preference(connection, name, value, source=source, changed_at=datetime.now(UTC).isoformat())

    def set_preferences(self, values: Mapping[PreferenceName, PreferenceValue], *, source: PreferenceSource) -> None:
        """All of ``values`` in the one transaction :meth:`HouseDatabase.writing` holds, under one time.

        A row the database refuses rolls back every row written before it in the same call, which
        is the whole point: a calibration is stored whole or not at all.
        """
        changed_at = datetime.now(UTC).isoformat()
        with self._guarded(), self._db.writing() as connection:
            for name, value in values.items():
                write_preference(connection, name, value, source=source, changed_at=changed_at)

    def unset_preference(self, name: PreferenceName) -> PreferenceRow | None:
        with self._guarded(), self._db.writing() as connection:
            return delete_preference(connection, name)

    def load_alarm_book(self, *, since: date) -> AlarmBook:
        with self._guarded(), self._db.reading() as connection:
            return read_alarm_book(connection, since=since)

    def save_alarm(self, alarm: Alarm) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_alarm(connection, alarm)

    def remove_alarm(self, name: str) -> bool:
        with self._guarded(), self._db.writing() as connection:
            return delete_alarm(connection, name)

    def save_alarm_day(self, day: AlarmDay) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_alarm_day(connection, day)

    def set_alarm_pause(self, through: date | None) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_alarm_pause(connection, through)

    def replace_library(
        self, archive: Path, *, sha: str, order: ShelfOrder, max_bad_fraction: float, max_unpacked_bytes: int
    ) -> LibraryReport:
        self._require_exclusive(what="a library update")
        with self._guarded(), self._db.writing() as connection:
            return replace_library(
                connection,
                archive,
                sha=sha,
                order=order,
                max_bad_fraction=max_bad_fraction,
                max_unpacked_bytes=max_unpacked_bytes,
                where=self.where,
                now=datetime.now(UTC),
            )

    def library_status(self) -> LibraryStatus | None:
        with self._guarded(), self._db.reading() as connection:
            return library_status(connection)

    def resolve_library(self, number: str, *, order: ShelfOrder) -> LibraryPick | None:
        with self._guarded(), self._db.reading() as connection:
            return resolve(connection, number, order=order)

    def shelf_step(
        self, shelf: Shelf, *, from_station: str | None, steps: int, order: ShelfOrder
    ) -> LibraryPick | None:
        with self._guarded(), self._db.reading() as connection:
            return step(connection, shelf, from_station=from_station, steps=steps, order=order)

    def shelf_candidates(self, shelf: Shelf, *, after: int, limit: int, order: ShelfOrder) -> tuple[LibraryPick, ...]:
        with self._guarded(), self._db.reading() as connection:
            return candidates(connection, shelf, after=after, limit=limit, order=order)

    def favourites(self) -> tuple[FavouriteRow, ...]:
        with self._guarded(), self._db.reading() as connection:
            return read_favourites(connection)

    def add_favourite(self, favourite: Favourite, *, now: datetime) -> None:
        with self._guarded(), self._db.writing() as connection:
            write_favourite(connection, favourite, now=now)

    def remove_favourite(self, favourite: Favourite) -> None:
        with self._guarded(), self._db.writing() as connection:
            delete_favourite(connection, favourite)

    def library_shelves(self, *, order: ShelfOrder) -> tuple[ShelfSummary, ...]:
        with self._guarded(), self._db.reading() as connection:
            return library_shelves(connection, order=order)

    def countries_without_a_shelf(self, *, order: ShelfOrder) -> int:
        with self._guarded(), self._db.reading() as connection:
            return countries_without_a_shelf(connection, order=order)

    def shelf_page(
        self, shelf: Shelf, *, only: ShelfFilter, after: int, limit: int, order: ShelfOrder
    ) -> ShelfPage | None:
        window = ShelfWindow(only=only, after=after, limit=limit)
        with self._guarded(), self._db.reading() as connection:
            return browse_shelf_page(connection, shelf, window=window, order=order)

    def search_library(self, folded: str, *, limit: int, order: ShelfOrder) -> tuple[SearchHit, ...]:
        with self._guarded(), self._db.reading() as connection:
            return search_library(connection, folded, limit=limit, order=order)

    def _require_exclusive(self, *, what: str) -> None:
        """Refuse an action that writes over what an unrelated reader might be reading right now."""
        if not self._exclusive:
            message = f"{self.where}: {what} needs the store opened exclusive"
            raise StoreError(message)

    @contextmanager
    def _guarded(self) -> Generator[None]:
        """Turn anything the database library raises into the one refusal type, naming the database.

        A value a driver cannot bind can raise past SQLAlchemy's own errors: SQLite's driver gives a
        bare ``OverflowError`` for an int past 64 bits, which is a value the database cannot take and
        the same refusal. ``ValueError`` is NOT caught: the domain's own refusals raised inside a
        write (``AlarmRefusedError`` among them) are ValueErrors their callers catch by type, and
        widening this would turn each into a StoreError. A ``TypeError`` is a defect in this
        program, not a value.
        """
        try:
            yield
        except SQLAlchemyError as exc:
            message = f"{self.where}: {reason_for(exc)}"
            raise StoreError(message) from exc
        except OverflowError as exc:
            message = f"{self.where}: a value the database cannot take ({type(exc).__name__}: {exc})"
            raise StoreError(message) from exc

    @property
    def _db(self) -> HouseDatabase:
        if self._house is None:
            message = f"{self.where}: the house store was used before open()"
            raise StoreError(message)
        return self._house
