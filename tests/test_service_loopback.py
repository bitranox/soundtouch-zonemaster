"""The service end to end on loopback: the contract M1 is accepted against.

No speaker in the flat and nothing audible. Three boxes on three loopback addresses, each serving
the two faces a real one has - the HTTP API the master calls and the notification WebSocket the
service listens to - plus AfterTouch's device list on a fourth port and a station on a fifth.
Nothing is monkeypatched: the service is handed addresses, and everything it reaches is a real
server answering real bytes.

What is asserted is what a box RECEIVED, because that is what a person in the room hears. A
``/setZone`` naming members is a box being taken into the zone; one naming none is the zone being
dissolved, which puts a real box into standby (E6); and no request at all is a box being left
alone. That last one is the assertion this house cares most about: a speaker somebody is using on
AUX must be dropped from the zone WITHOUT being sent anything.

The frames the boxes send are the ones the M0 run recorded, with the device ids substituted
(``speaker_double``). The wake is the design's POWER-on rule, and it only reads as a wake because
the service asks every box what it is playing before it does anything else - a box that was
already in standby when the service started has never sent us a frame, and its wake frame says
"playing its own radio", which on its own is a reason to stay OUT.
"""

import asyncio
import base64
import contextlib
import gc
import html
import itertools
import json
import os
import re
import signal
import socket
import sqlite3
import threading
import time
import urllib.parse
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Final

import anyio
import httpx
import pytest
from fake_stations import LOOPBACK, loopback_resolver, serve_stations
from lib_cli_exit_tools import CliSignalError, SigIntInterrupt, SigTermInterrupt, install_signal_handlers
from library_archive import UNPACKED_CAP, Archive, Line, library_of, write_archive
from mpdfake import HOST as MPD_HOST
from mpdfake import FakeMpd
from registry_double import FakeRegistry, devices_at
from service_log import recording_into
from slow_store import SlowStore
from speaker_double import (
    FakeSpeaker,
    key_body,
    now_playing_document,
    now_playing_frame,
    open_transport,
    presets_frame,
    read_frames_but_not_pings,
    selection_frame,
    user_activity_frame,
    volume_frame,
)

from soundtouch_zonemaster.adapters.aftertouch.registry import DEVICES_PATH
from soundtouch_zonemaster.adapters.cli.stopping import run_until_stopped
from soundtouch_zonemaster.adapters.files.house_store import SqlHouseStore
from soundtouch_zonemaster.adapters.files.store_worker import StoreWorker
from soundtouch_zonemaster.adapters.netguard import AddressGuard
from soundtouch_zonemaster.adapters.soundtouch.orion import ORION_FALLBACK_PATH, OrionBase
from soundtouch_zonemaster.adapters.soundtouch.pb import audio
from soundtouch_zonemaster.adapters.soundtouch.probe import AudioProbe
from soundtouch_zonemaster.adapters.soundtouch.reports import SlaveState
from soundtouch_zonemaster.adapters.soundtouch.speaker_http import SPEAKER_HTTP_TIMEOUT_S, http_get
from soundtouch_zonemaster.adapters.soundtouch.zone_master import FIRST_BYTES_TIMEOUT_S, ZoneMaster
from soundtouch_zonemaster.adapters.web import open_page_server
from soundtouch_zonemaster.application.errors import DialsBusyError, DialsStoppedError, PageServerError, StoreError
from soundtouch_zonemaster.application.options import ChannelPolicy, ServiceOptions
from soundtouch_zonemaster.application.ports import ProbeVerdict
from soundtouch_zonemaster.application.zone_service.constants import (
    JOIN_RETRY_S,
    MUTE_HOLD_S,
    PORTS_BUSY_RETRY_S,
)
from soundtouch_zonemaster.application.zone_service.mpdlock import MPD_LOCK_WAIT_S
from soundtouch_zonemaster.application.zone_service.page import MAX_PAGE_DIALS, PAGE_READ_BOUND_S
from soundtouch_zonemaster.application.zone_service.pause import IDLE_LOOK_FLOOR_S
from soundtouch_zonemaster.application.zone_service.service import ZoneService
from soundtouch_zonemaster.application.zone_service.speakers import PAGE_ASK_BOUND_S
from soundtouch_zonemaster.application.zone_service.zone import MPD_TIMEOUT_S, POWER_ON_CHECK_S, STAND_DOWN_SAVE_S
from soundtouch_zonemaster.composition import build_production, hold_the_zone, open_house_store
from soundtouch_zonemaster.domain.browse import (
    PlayAnswer,
    PlayOutcome,
    SpeakerMode,
    SpeakerPower,
    SpeakerRefusal,
    SpeakerRefusedError,
    WaitReason,
)
from soundtouch_zonemaster.domain.channellist import Channel, ChannelList, reserved_for_the_library
from soundtouch_zonemaster.domain.dialling import WINDOW_DEFAULT_S, WINDOW_FLOOR_S
from soundtouch_zonemaster.domain.enums import ChannelEnd, ChannelKind, FrameKind, KeyName, KeyState, SourceName
from soundtouch_zonemaster.domain.events import SpeakerEvent
from soundtouch_zonemaster.domain.housevolume import OWN_REPORT_S
from soundtouch_zonemaster.domain.library import MAX_BAD_FRACTION
from soundtouch_zonemaster.domain.logfn import ERROR_KIND
from soundtouch_zonemaster.domain.longpress import HOLD_THRESHOLD_DEFAULT_S
from soundtouch_zonemaster.domain.membership import UNREACHABLE_TIMEOUT_S, WAKE_WINDOW_S
from soundtouch_zonemaster.domain.preferences import (
    FADE_DEFAULT_S,
    PreferenceName,
    PreferenceRefusedError,
    PreferenceSource,
)
from soundtouch_zonemaster.domain.presses import CONFIRM_BACK_WINDOW_S
from soundtouch_zonemaster.domain.state import Place, ZoneState
from soundtouch_zonemaster.domain.webaccess import PageAddress
from soundtouch_zonemaster.domain.zonexml import station_content_item

if TYPE_CHECKING:
    import ipaddress
    from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Coroutine, Mapping, Sequence
    from datetime import date, datetime
    from pathlib import Path
    from typing import Any

    from fake_stations import Stations

    from soundtouch_zonemaster.application.options import ChannelsExport, ChannelsText
    from soundtouch_zonemaster.application.ports import (
        AddressOf,
        HouseFace,
        HouseStore,
        PageServer,
        ProbeStation,
        ServiceStore,
        SpeakerWatch,
        ZoneMasterPort,
        ZoneServicePorts,
    )
    from soundtouch_zonemaster.domain.alarm import Alarm, AlarmBook, AlarmDay
    from soundtouch_zonemaster.domain.browse import SearchHit, ShelfFilter, ShelfPage, ShelfSummary
    from soundtouch_zonemaster.domain.favourites import Favourite, FavouriteRow
    from soundtouch_zonemaster.domain.housesettings import HouseSetting, HouseSettings
    from soundtouch_zonemaster.domain.library import LibraryPick, LibraryReport, LibraryStatus, Shelf, ShelfOrder
    from soundtouch_zonemaster.domain.logfn import LogFn
    from soundtouch_zonemaster.domain.preferences import PreferenceRow, PreferenceValue
    from soundtouch_zonemaster.domain.secret import Secret
    from soundtouch_zonemaster.domain.station import Station, StationRequest
    from soundtouch_zonemaster.domain.webaccess import AllowedSubnets

# The master's and the speaker doubles' ports are fixed (udp/40005, tcp/40002, tcp/40003, tcp/40030, tcp/8090),
# so every test that binds them runs on one xdist worker, one after another.
pytestmark = pytest.mark.xdist_group("fixed-loopback-ports")

MASTER = "127.0.0.10"
"""An address of the master's own, which nothing else in this file binds or connects from.

The master's ports are fixed and 40002, 40003 and 40030 lie inside the kernel's ephemeral range, so any
socket that takes an ephemeral port ON THE MASTER'S ADDRESS can be sitting on one when the master
starts: a fake server bound to port 0 there, or a client connection, whose source address is
127.0.0.1 for every destination in 127/8. The master then finds a port busy for the whole test
(OPEN-WORK rank 176, reproduced by narrowing the ephemeral range in a private network namespace).
"""
STATION_IP = "127.0.0.1"
"""The fake radio station, beside the registry and MPD fakes and away from :data:`MASTER`."""
MASTER_ID = "5EB0CE000001"

STUDIO_ID, STUDIO_IP = "AABBCC000010", "127.0.0.2"
HALLWAY_ID, HALLWAY_IP = "AABBCC000011", "127.0.0.3"
CONSOLE_ID, CONSOLE_IP = "AABBCC000012", "127.0.0.4"
"""The three devices of the shipped fixture, moved onto addresses a test can reach. The third is
the Lifestyle console, and the service must leave it alone without being told its address."""
CONSOLE_NAME = "Bose Cinema"
"""What the registry fixture calls the console, which is how the probe line names it."""

MOVED_IP = "127.0.0.5"
"""Where the studio turns up after a reboot onto a new lease, in the one test that moves it."""

AUX = "AUX"
"""What a box reports with somebody listening on the aux input. Never measured here, and nothing
in the policy matches on it - that is the point: anything that is not our stream keeps a box out."""

RADIO = SourceName.LOCAL_INTERNET_RADIO


def free_port() -> int:
    """A port nothing is using, taken once and then bound on each speaker's own address.

    The observers all reach for the same port because a real box has one; two boxes can only share
    it here because they are on different addresses, which is true of the flat too.
    """
    with socket.socket() as probe:
        probe.bind((STUDIO_IP, 0))
        return int(probe.getsockname()[1])


@dataclass
class World:
    """The house as this test builds it: a registry, three boxes, and a station to play."""

    registry: FakeRegistry
    studio: FakeSpeaker
    hallway: FakeSpeaker
    console: FakeSpeaker
    station_url: str
    notify_port: int
    fetches: list[str]
    """One entry per HTTP request that reached the station. A stream nobody hears still costs a
    fetch, so counting them is how a test sees the master start the same channel twice."""
    fetched_at: list[float]
    """``time.monotonic()`` per entry above, on the clock ``mpdfake`` stamps itself from.

    An MPD channel has to be LOADED before the master is pointed at the stream, and no count of
    either side can say which happened first."""


async def _station(
    payload: bytes,
    *,
    first_byte_delay: float = 0.0,
    fetches: list[str] | None = None,
    fetched_at: list[float] | None = None,
) -> tuple[asyncio.AbstractServer, str]:
    """A station on loopback that keeps sending, the way somebody else's server would.

    ``first_byte_delay`` holds the BODY back while the headers go out, which is what a slow station
    really looks like and the only way to keep the service inside its wait for the first bytes.
    """

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        if fetches is not None:
            fetches.append(head.split(b"\r\n", 1)[0].decode("utf-8", "replace"))
        if fetched_at is not None:
            fetched_at.append(time.monotonic())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n")
        await writer.drain()
        if first_byte_delay:
            await asyncio.sleep(first_byte_delay)
        # The master dropping the connection mid-write is what a live station sees every time a
        # zone ends, and drain() raises ConnectionResetError for it. Unsuppressed, asyncio logs
        # every teardown as "Unhandled exception in client_connected_cb", which is noise standing
        # in the report of whatever test happens to fail next.
        with contextlib.suppress(OSError):
            for start in range(0, len(payload), 4096):
                writer.write(payload[start : start + 4096])
                await writer.drain()
                await asyncio.sleep(0.005)
        # A live station does not end, so this holds the connection open - but it holds it only
        # while somebody is LISTENING. read() returns b"" at EOF, which is the master closing.
        # It used to be a flat 30 s sleep, and that outlived the test: pytest-asyncio's loop
        # finalizer waits for pending tasks, so a handler still sleeping made the whole suite hang
        # for up to half a minute per test, intermittently, depending on whether the master's
        # disconnect happened to raise inside drain() first (measured 2026-09-07).
        with contextlib.suppress(OSError):
            await reader.read()
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

    server = await asyncio.start_server(handle, STATION_IP, 0)
    return server, f"http://{STATION_IP}:{server.sockets[0].getsockname()[1]}/live"


@asynccontextmanager
async def _a_world() -> AsyncGenerator[World]:
    """The house's registry, three boxes and a station, started, and stopped on the way out."""
    notify_port = free_port()
    boxes = {
        "studio": FakeSpeaker({}, host=STUDIO_IP, device_id=STUDIO_ID, notify_port=notify_port),
        "hallway": FakeSpeaker({}, host=HALLWAY_IP, device_id=HALLWAY_ID, notify_port=notify_port),
        "console": FakeSpeaker({}, host=CONSOLE_IP, device_id=CONSOLE_ID, notify_port=notify_port),
    }
    registry = FakeRegistry(devices_at({STUDIO_ID: STUDIO_IP, HALLWAY_ID: HALLWAY_IP, CONSOLE_ID: CONSOLE_IP}))
    fetches: list[str] = []
    fetched_at: list[float] = []
    station, url = await _station(os.urandom(400_000), fetches=fetches, fetched_at=fetched_at)
    await registry.start()
    for box in boxes.values():
        await box.start()
    try:
        yield World(
            registry=registry,
            station_url=url,
            notify_port=notify_port,
            fetches=fetches,
            fetched_at=fetched_at,
            **boxes,
        )
    finally:
        for box in boxes.values():
            await box.stop()
        await registry.stop()
        station.close()


@pytest.fixture
async def world() -> AsyncIterator[World]:
    async with _a_world() as built:
        yield built


def _options(
    world: World,
    tmp_path: Path,
    *,
    station_url: str | None = None,
    unreachable_timeout_s: float | None = None,
    seed: bool = False,
    dial_window_s: float = WINDOW_DEFAULT_S,
) -> ServiceOptions:
    """The real record, with only the waits shortened; nothing else is substituted.

    ``station_url`` is no longer an option of the service - M2 gave it a channel list - so it is
    written into the house database here as channel 1, which is exactly what the seeding would
    otherwise have put there. Pass ``seed=True`` to leave the list empty and let the service seed
    itself from the named speaker, which only the seeding tests want.

    The database is where the service keeps everything, so a list, a state or a switch a test
    needs before its first start is written there (``_save_channels``, ``_save_state``,
    ``_flip``), through the same store a restart reads it back with.
    """
    options = ServiceOptions(
        bind_ip=MASTER,
        device_id=MASTER_ID,
        database=str(tmp_path / "zonemaster.sqlite"),
        registry_url=world.registry.base_url,
        dial_window_s=dial_window_s,
        registry_poll_s=0.2,
        switch_poll_s=0.05,
        unreachable_timeout_s=unreachable_timeout_s if unreachable_timeout_s is not None else UNREACHABLE_TIMEOUT_S,
        channel_policy=ChannelPolicy(port=world.notify_port, backoff_s=(0.2,)),
    )
    if not seed:
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(
                        number="1",
                        name="Channel 1",
                        kind=ChannelKind.RADIO,
                        url=station_url if station_url is not None else world.station_url,
                    ),
                )
            ),
        )
    return options


def _preset(url: str, name: str) -> str:
    """One preset as a speaker stores it: the ContentItem the master already knows how to read."""
    return station_content_item(url=url, name=name)


def _stream_of(location: str) -> str:
    """The stream a location a box was handed names: read out of a ``/station?data=`` document.

    A box is never handed a stream itself (``domain.station.speaker_location``): it fetches the
    location as a station document, and a stream read that way never ends. So a test asking WHICH
    station a box got reads the stream out of the document, the way the box's service does.
    """
    query = urllib.parse.urlsplit(location).query
    blob = urllib.parse.parse_qs(query).get("data", [""])[0]
    if not blob:
        return location
    return str(json.loads(base64.b64decode(blob, validate=True))["streamUrl"])


def _stream_in(body: str) -> str:
    """The stream named by the ``location`` of the ContentItem in one ``/select`` body."""
    found = re.search(r'location="([^"]*)"', body)
    assert found is not None, f"no location in {body[:120]}"
    return _stream_of(html.unescape(found.group(1)))


def _store_of(options: ServiceOptions) -> SqlHouseStore:
    """A READER on the service's database, which the service's writer lock does not block."""
    store = SqlHouseStore(options.database, log=lambda _kind, _text: None)
    store.open(exclusive=False)
    return store


def _state_of(options: ServiceOptions) -> ZoneState:
    """What a restart starts from, read out of the database the way a restart reads it."""
    store = _store_of(options)
    try:
        return store.load_state()
    finally:
        store.close()


def _preferences_of(options: ServiceOptions) -> dict[str, str]:
    """The stored preferences as name -> JSON text, read the way a restart reads them."""
    store = _store_of(options)
    try:
        return {row.name: row.text for row in store.load_preferences()}
    finally:
        store.close()


def _channels_of(options: ServiceOptions) -> ChannelList:
    """The channel list as the service left it, read the way a restart reads it."""
    store = _store_of(options)
    try:
        return store.load_channels()
    finally:
        store.close()


def _save_channels(options: ServiceOptions, channels: ChannelList) -> None:
    """The house's list, written before a start the way ``channels import`` leaves it."""
    store = _store_of(options)
    try:
        store.save_channels(channels)
    finally:
        store.close()


def _save_state(options: ServiceOptions, state: ZoneState) -> None:
    """What a previous run left behind, written where the next start reads it."""
    store = _store_of(options)
    try:
        store.save_state(state)
    finally:
        store.close()


def _calibrated(options: ServiceOptions, values: Mapping[PreferenceName, PreferenceValue]) -> None:
    """What a calibration stores, in one transaction, as a calibration does."""
    store = _store_of(options)
    try:
        store.set_preferences(values, source=PreferenceSource.CALIBRATION)
    finally:
        store.close()


def _flip(options: ServiceOptions, *, on: bool) -> None:
    """What the service's switch command does, on the database a service may be running on."""
    store = _store_of(options)
    try:
        store.set_switch(on=on)
    finally:
        store.close()


def _is_on(options: ServiceOptions) -> bool:
    """The switch row, read the way the service's switch command reads it."""
    store = _store_of(options)
    try:
        return store.is_on()
    finally:
        store.close()


def _set_preference(options: ServiceOptions, name: PreferenceName, value: PreferenceValue) -> None:
    """What `prefs set` does, on the database a service may be running on."""
    store = _store_of(options)
    try:
        store.set_preference(name, value, source=PreferenceSource.CLI)
    finally:
        store.close()


def _unset_preference(options: ServiceOptions, name: PreferenceName) -> None:
    """What `prefs unset` does."""
    store = _store_of(options)
    try:
        store.unset_preference(name)
    finally:
        store.close()


@asynccontextmanager
async def _running(
    options: ServiceOptions,
    logs: list[str],
    *,
    ports: ZoneServicePorts | None = None,
    idle_minute_s: float = 60.0,
) -> AsyncGenerator[ZoneService]:
    """The service as the unit runs it, ended the way SIGINT ends it: cancelled, then cleaned up.

    ``ports`` is the production wiring unless a test hands in its own, built from that wiring with
    one port replaced at the seam (:func:`_relaying`, for instance). ``idle_minute_s`` shortens a
    minute of the idle time, which is never less than one, for the tests of the idle switch-off.
    """
    service = ZoneService(
        options,
        log=recording_into(logs),
        ports=ports if ports is not None else build_production().zone_ports,
        idle_minute_s=idle_minute_s,
    )
    task = asyncio.create_task(service.run())
    try:
        yield service
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _Frames:
    """Every frame the observers put on the reader's queue, and a clock step applied on the way.

    A plain class rather than a dataclass, so the list is typed without a factory pyright reads
    as a list of nothing in particular.
    """

    def __init__(self) -> None:
        self.put: list[SpeakerEvent] = []
        """Each event as it went onto the queue, re-stamped. Appended in the same step as the put."""
        self.clock_step_s = 0.0
        """Added to ``received_at`` of every frame put while it is set: the wall clock stepped by it."""


class _Relay(asyncio.Queue[SpeakerEvent]):
    """One observer's view of the reader's queue: each frame re-stamped, written down, and passed on.

    Both ways of adding an item are overridden, ``put`` (what the observer calls today) and
    ``put_nowait``, so the relay's own queue never holds anything: a frame that stayed in it would
    be a frame nothing reads, and a test waiting for it would time out naming nothing about why.
    The put into the real queue never suspends (the queue is unbounded), so a test that sees a
    frame in :attr:`_Frames.put` and the reader's queue empty knows the reader has taken it - and
    read it to the end, because the reader does nothing between two ``get`` calls that could let
    another task run.
    """

    def __init__(self, into: asyncio.Queue[SpeakerEvent], frames: _Frames) -> None:
        super().__init__()
        self._into = into
        self._frames = frames

    async def put(self, item: SpeakerEvent) -> None:
        self.put_nowait(item)

    def put_nowait(self, item: SpeakerEvent) -> None:
        stamped = replace(item, received_at=item.received_at + self._frames.clock_step_s)
        self._frames.put.append(stamped)
        self._into.put_nowait(stamped)


def _relaying(frames: _Frames) -> ZoneServicePorts:
    """The production wiring with every observer putting its frames through a :class:`_Relay`.

    The seam is the ``watch_speaker`` port, which is handed the reader's queue: nothing inside the
    service is replaced, and the observer is the real one reading a real WebSocket.
    """
    production = build_production().zone_ports

    def watch(
        device_id: str,
        /,
        *,
        address_of: AddressOf,
        events: asyncio.Queue[SpeakerEvent],
        log: LogFn,
        policy: ChannelPolicy,
    ) -> SpeakerWatch:
        return production.watch_speaker(
            device_id, address_of=address_of, events=_Relay(events, frames), log=log, policy=policy
        )

    return replace(production, watch_speaker=watch)


async def test_the_relay_passes_on_a_frame_put_without_waiting_as_well() -> None:
    """Either way of putting reaches the reader, re-stamped and written down.

    The observer awaits ``put`` today. Were it to switch to ``put_nowait``, a relay that overrode
    only ``put`` would keep the frame in its OWN queue, which nothing reads: every test built on it
    would time out waiting for a frame the service never saw, and name nothing about why.
    """
    into: asyncio.Queue[SpeakerEvent] = asyncio.Queue()
    frames = _Frames()
    frames.clock_step_s = 5.0
    relay = _Relay(into, frames)
    event = SpeakerEvent(received_at=1.0, speaker=STUDIO_IP, device_id=STUDIO_ID, kind="nowPlayingUpdated", frame="")

    relay.put_nowait(event)
    await relay.put(event)

    expected = replace(event, received_at=6.0)
    assert frames.put == [expected, expected], "both puts were written down, re-stamped"
    assert [into.get_nowait(), into.get_nowait()] == [expected, expected], "and both reached the reader's queue"
    assert relay.empty(), "nothing stayed behind in the relay's own queue"


def _read_to_the_end(service: ZoneService, frames: _Frames, device_id: str, kind: str) -> bool:
    """Whether the reader has taken a frame of ``kind`` from ``device_id`` and done with it."""
    put = any(event.device_id == device_id and event.kind == kind for event in frames.put)
    return put and service.events.empty()


def the_master(service: ZoneService) -> ZoneMaster:
    """The real master the production ports built, named as what it is.

    ``service.master`` is typed as ``ZoneMasterPort``, which is everything the SERVICE does
    to a zone and no more. The two assertions that use this read the adapter's own state,
    which only an end-to-end file wired with the production ports may do.
    """
    master = service.master
    assert isinstance(master, ZoneMaster)
    return master


async def eventually(check: Callable[[], bool], what: str, *, timeout: float = 10.0) -> None:
    """Wait for something the service does on its own, or fail naming what never happened."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not check():
        assert loop.time() < deadline, f"timed out waiting for: {what}"
        await asyncio.sleep(0.02)


async def nothing_answers_on(host: str, port: int, *, timeout: float = 10.0) -> None:
    """Wait for a port to stop answering, rather than reading it the moment something else changed.

    A connection attempt is a coroutine, so it cannot be a predicate for :func:`eventually`, and
    the version of this that read the port ONCE was a race: the service clears ``self.master``
    before it stops the master, so the socket outlives the attribute and a run slow enough to
    notice connects to a server that is on its way out.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            _reader, writer = await asyncio.open_connection(host, port)
        except OSError:
            return
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
        assert loop.time() < deadline, f"timed out waiting for: nothing answers on {host}:{port}"
        await asyncio.sleep(0.02)


def joins(box: FakeSpeaker) -> list[str]:
    """Every ``/setZone`` that took this box INTO a zone; a member list is what makes it a join."""
    return [body for body in box.bodies_for("/setZone") if "<member" in body]


def dissolves(box: FakeSpeaker) -> list[str]:
    """Every ``/setZone`` with no members: the zone is over, and a real box goes to standby."""
    return [body for body in box.bodies_for("/setZone") if "<member" not in body]


def believed(options: ServiceOptions) -> tuple[str, ...]:
    """Who the database says the zone belongs to, read the way a restart reads it."""
    return _state_of(options).members


def out_of_multiroom(options: ServiceOptions) -> tuple[str, ...]:
    """Which boxes the database says a person switched out, read the way a restart reads it."""
    return _state_of(options).out_of_multiroom


def _slaves(service: ZoneService) -> tuple[str, ...]:
    """The addresses the zone holds right now, and nothing at all while there is no zone."""
    return tuple(service.master.slaves) if service.master is not None else ()


async def _both_wake(world: World) -> None:
    """Both boxes leave standby, which is the design's POWER-on rule, and the zone takes them."""
    await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
    await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
    await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
    await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway was taken into the zone")


async def test_a_box_that_says_it_has_no_source_ends_no_zone(world: World, tmp_path: Path) -> None:
    """Backlog rank 318: the last box in the zone said INVALID_SOURCE while it played, and the house
    stopped the station under it. Then somebody puts that box on AUX, and it is let go."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _said(logs, "zone: Bose Studio joined;"), "the studio joined")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO, owner=options.device_id))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.INVALID_SOURCE))
        # The barrier: a second box is taken in, so a pass has decided on the report before it.
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _said(logs, "zone: Bose Hallway joined;"), "the hallway joined after it")
        assert set(_slaves(service)) == {STUDIO_IP, HALLWAY_IP}
        assert not _said(logs, "nothing left in the zone"), logs

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await eventually(lambda: _slaves(service) == (HALLWAY_IP,), "a box that names another source is let go")


async def test_a_box_that_says_it_has_no_source_before_it_names_our_stream_stays(world: World, tmp_path: Path) -> None:
    """The first box of the zone, joined and still to say whose stream it plays: the station was stopped under it."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _said(logs, "zone: Bose Studio joined; 1 in the zone"), "the studio joined")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.INVALID_SOURCE))
        # The barrier: a second box is taken in, so a pass has decided on the report before it.
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _said(logs, "zone: Bose Hallway joined;"), "the hallway joined after it")
        assert set(_slaves(service)) == {STUDIO_IP, HALLWAY_IP}
        assert not _said(logs, "nothing left in the zone"), logs

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO, owner=options.device_id))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await eventually(lambda: _slaves(service) == (HALLWAY_IP,), "a box that names another source is let go")


async def test_a_box_joins_when_it_wakes_and_is_let_go_untouched_when_somebody_takes_it(
    world: World, tmp_path: Path
) -> None:
    """The whole membership rule, from the outside: who is taken, who is not, and who is left alone."""
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")

        assert joins(world.hallway) == [], "a box that has said nothing is not taken into the zone"
        assert service.master is not None and service.master.station is not None, "the zone is playing something"
        assert believed(options) == (STUDIO_ID,)

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway was taken into the zone")
        assert "<member" in joins(world.hallway)[-1]
        assert believed(options) == (STUDIO_ID, HALLWAY_ID)

        # --- somebody switches the hallway to its aux input --------------------------------------
        untouched = len(world.hallway.requests)
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=AUX))
        await eventually(lambda: believed(options) == (STUDIO_ID,), "the hallway left the zone")
        assert len(world.hallway.requests) == untouched, "a box somebody is listening to is not sent anything"
        assert dissolves(world.hallway) == [], "and it is certainly never told the zone is over"

        # --- and it comes back the way it left, by being switched off and on again ----------------
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 2, "the hallway was taken back into the zone")
        assert believed(options) == (STUDIO_ID, HALLWAY_ID)

        # The studio played through all of it - a box leaving AND that box coming back - and was
        # handed exactly one zone document, its own, at its own join. Asserted here rather than
        # right after the leave because a negative needs a later anchor than the thing it denies:
        # the pass writes the state file before it would send a document, so waiting on the file
        # and then reading the count would pass even if the document were still on its way. The
        # hallway's second join is that later anchor. A slave stops and re-buffers for about four
        # seconds on any /setZone, so a second entry here is four seconds of silence in a room
        # nobody touched (measured on the hardware 2026-09-08; master.slave_left).
        assert len(joins(world.studio)) == 1, "the box that stayed must never be handed a second zone document"

        assert world.console.requests == [], "the Lifestyle console is never called"
        assert world.console.connections == 0, "and nothing even watches it"


async def test_every_report_of_what_a_box_plays_is_said_with_whose_stream_it_names(
    world: World, tmp_path: Path
) -> None:
    """Membership is decided from these reports, so the log carries each one and its owner.

    A member once left the zone with no line saying why: it had named ITSELF as the owner of what
    it played (2026-12-21). The three owners a report can name are each said in their own words.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO, owner=options.device_id))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO, owner="AABBCC0000A5"))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await eventually(lambda: _said(logs, f"said: Bose Studio: {AUX}"), "the last report was said")

    said = [line for line in logs if line.startswith("said: Bose Studio: ")]
    assert said == [
        f"said: Bose Studio: {RADIO}, its own",
        f"said: Bose Studio: {RADIO}, the house's stream",
        f"said: Bose Studio: {RADIO}, owned by AABBCC0000A5",
        f"said: Bose Studio: {AUX}, its own",
    ], "each report once, in the order the box sent it, with whose stream it names"


async def test_a_box_that_wakes_and_dials_is_taken_in_on_the_number_it_dialled(world: World, tmp_path: Path) -> None:
    """Rank 16 from the outside, and the reason the wake is marked when the NUMBER is complete.

    The box presses and never leaves standby, which is what a real one does for 0.17 to 4.45 s
    after somebody switches it on (three wakes, 2026-09-08). It is taken in on the press: waiting
    for its own ``nowPlayingUpdated`` is waiting for it to start its OWN station, which is exactly
    the sound the person did not ask for - measured at 03:00, a box pressed at 03:00:42.99 was not
    a member until 03:00:46.472 and did not join until 03:00:47.480.

    What the channel assertion is for: the mark sits at the dial completion rather than at the
    press, so the house starts on the number that was dialled. Marked at the press, a pass would
    take the box in while the number was still being typed and start the REMEMBERED channel, and
    the dial completing would move every box to the dialled one - a stop and a re-buffer of 3.5 to
    4 s in each room (``master.slave_left``).

    The count is of what the STATION saw, because a log line cannot show a stream that was started
    twice. One stream costs two requests here, a peek for the content type and the fetch itself
    (``source._peek``).
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="1", members=()))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: len(joins(world.studio)) == 1, "the box that dialled was taken into the zone")
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes the count below mean something.
        await asyncio.sleep(0.5)

        assert _playing(service).endswith("?c=12"), "the house started on the remembered channel, not the dialled one"
        assert len(world.fetches) == 2, f"one stream is one peek and one fetch, got {world.fetches}"
        assert believed(options) == (STUDIO_ID,)


async def test_a_second_box_pressed_while_the_house_plays_is_taken_in_on_the_press(
    world: World, tmp_path: Path
) -> None:
    """The other half of rank 16: the house is already playing, so the press is not a choice.

    ``_may_choose_the_channel`` sends this box down the joining branch rather than the dialling
    one - a POWER-on in one room must not move the others to whatever that room last had - and
    that branch is where the press marks the wake. The box says nothing else at all, which is a
    real box for the 0.17 to 4.45 s before its first ``nowPlayingUpdated``.

    It must also not restart the stream the other box is listening to: a ``/setZone`` or a new
    station costs a playing slave 3.5 to 4 s of silence (``master.slave_left``, 2026-09-08).
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
        await eventually(lambda: _station_url(service) is not None, "the house is playing")
        playing, fetched = _playing(service), len(world.fetches)

        await _press_preset(world.hallway, HALLWAY_ID, 1)

        await eventually(lambda: len(joins(world.hallway)) == 1, "the box that was pressed was taken into the zone")
        assert believed(options) == (STUDIO_ID, HALLWAY_ID)
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes the two unchanged readings below mean something.
        await asyncio.sleep(0.5)
        assert _playing(service) == playing, "the zone left the channel it was on"
        assert len(world.fetches) == fetched, "the station the other room was listening to was fetched again"
        assert len(joins(world.studio)) == 1, "the box that stayed must never be handed a second zone document"


async def test_a_box_arriving_while_a_number_is_still_open_waits_for_the_number(world: World, tmp_path: Path) -> None:
    """One press names one channel, so the house must fetch one station and not two.

    Measured in the fifth live run, 2026-09-08 (OPEN-WORK rank 31). Room2 was pressed, named its
    own source 0.19 s later and so became a member the ORDINARY way, and the pass that took it in
    started the REMEMBERED channel at 03:39:14.902. Its number completed 0.4 s after that naming a
    different one, and ``_dialled_number`` then had to wait for the lock the pass was holding - by
    the time it got it the zone was no longer empty, so it played the dialled station and switched
    the box over at 03:39:18.193. Two stations fetched, and every room already playing pays a stop
    and a re-buffer of 3.5 to 4 s for it.

    The box here reports its own source between its two digits, which is what makes it a member
    while the window is still open. It is the ordering that fixes this and not another guard: while
    a number is in flight the channel is not decided yet, so there is nothing correct to start.

    The count is of what the STATION saw. One stream costs two requests here, a peek for the content
    type and the fetch itself (``source._peek``), so four is two stations.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=1.0)
    _save_state(options, ZoneState(channel="1", members=()))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        await _press_preset(world.studio, STUDIO_ID, 1)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        # Waited on rather than slept through, and it is the state file because that is written at
        # the TOP of a pass, before anything would be started: reaching it proves a pass has seen
        # the box as a member, which is the moment the old code started the remembered channel.
        await eventually(lambda: believed(options) == (STUDIO_ID,), "a pass has seen the box as a member")

        await _press_preset(world.studio, STUDIO_ID, 2)
        # The number FIRST and the join after it. Waiting on the join alone would be satisfied
        # before the window had even closed - which is exactly the defect - and the count would
        # then be read while the second fetch was still on its way.
        await eventually(lambda: [line for line in logs if "dialled 12" in line] != [], "the number completed")
        await eventually(lambda: len(joins(world.studio)) == 1, "the box was taken into the zone")
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes the count below mean something.
        await asyncio.sleep(0.5)

        assert _playing(service).endswith("?c=12"), "the zone is not on the number that was dialled"
        assert len(world.fetches) == 2, f"one press named one channel and fetched {world.fetches}"


async def test_with_the_house_switched_off_a_press_changes_nothing_the_house_comes_back_to(
    world: World, tmp_path: Path
) -> None:
    """Off is hands-off: the house comes back exactly as it was switched off (user, 2026-10-01).

    A box still plays its own preset while the house is off - that is the speaker, not us - but
    nothing a person presses then is booked for later. Before this, a number dialled while the
    house was off became the channel every room started on at the next switch-on, and a box that
    had been taken out of multiroom was let back in by being switched on, so an update, a test or a
    press an hour ago decided what the whole house played. Both are pinned here: the dial and the
    wake are read, said to be ignored, and leave the channel and the out-of-multiroom flag as they
    were.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="12", out_of_multiroom=(HALLWAY_ID,)))
    _flip(options, on=False)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=SourceName.STANDBY)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.hallway, HALLWAY_ID, 0)
        await eventually(
            lambda: sum("the house is switched off" in line for line in logs) == 2, "both presses were read"
        )
        # Past the dial window: a digit that had been booked would have completed by now.
        await asyncio.sleep(1.0)
        assert not any(" dialled " in line or " woke on " in line for line in logs), "nothing was booked"
        assert _state_of(options).channel == "12", "the channel the house comes back to is the one it left"
        assert out_of_multiroom(options) == (HALLWAY_ID,), "a box switched on while off stays out"
        assert service.master is None
        assert joins(world.studio) == []
        assert joins(world.hallway) == []


async def test_a_number_begun_before_the_switch_went_off_is_not_booked_when_it_completes(
    world: World, tmp_path: Path
) -> None:
    """The other half of off being hands-off: a gesture that straddles the switch.

    A digit pressed while the house was on completes into a number one dial window later. If the
    switch went off in between, that number arrives at a house that is off, and it is dropped like a
    press made then - otherwise the last thing somebody typed before an update would still choose
    the channel the house comes back on.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="12"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        await _press_preset(world.studio, STUDIO_ID, 1)
        _flip(options, on=False)
        await eventually(lambda: any("the number 1 ignored" in line for line in logs), "the number completed")
        assert not any(" dialled 1: " in line for line in logs)
        assert _state_of(options).channel == "12", "the channel the house comes back to is the one it left"


async def test_a_dial_from_an_awake_box_starts_exactly_one_stream(world: World, tmp_path: Path) -> None:
    """The anti-churn rule, re-recorded after rank 34 changed who gets taken in (user, 2026-09-20).

    What this test has always really been about is CHURN, and that part is unchanged and still
    asserted: measured in the flat 2026-09-08 at 02:09 with two boxes switched on three seconds
    apart, a wake dialled and started the station before any pass had taken it in, the next pass
    saw an empty zone and stopped it again, and one station was fetched three times in 3.7 s. The
    damage was what the churn enabled - ``_may_choose_the_channel`` lets a WAKING box pick the
    channel only while ``master.station is None``, so every stop reopened that door and a box
    already in the zone was stopped on one stream and re-buffered onto the next.

    What CHANGED is the membership half. This used to assert that an awake box which dials is left
    out of the zone entirely, on the reasoning that it is choosing a channel for a house it is not
    part of. Rank 34 measured what that costs: the box is already playing that station on its own
    by the time the dial reaches us, so leaving it out does not spare it anything - it just puts
    that room seconds out of step with every other one. It is now taken in.

    The zone is therefore no longer empty when the station starts, so a fetch here is correct. The
    count is what proves no churn came back: ONE stream is one peek for the content type and one
    fetch (``source._peek``), so two requests and no more.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await _press_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: [line for line in logs if "dialled 1" in line] != [], "the number was dialled")
        await eventually(lambda: joins(world.studio) != [], "the box that dialled was taken into the zone")
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes the COUNT below mean something. The pass loop is
        # event-driven, so there is no interval to wait out - only a quiet window.
        await asyncio.sleep(0.5)

        assert len(world.fetches) == 2, f"one stream is one peek and one fetch, got {world.fetches}"
        assert believed(options) == (STUDIO_ID,)


async def test_an_awake_box_that_dials_is_taken_into_the_zone(world: World, tmp_path: Path) -> None:
    """Rank 34. A box already awake that picks a channel joins the house rather than playing alone.

    Measured in the flat 2026-09-20 with a finger on the speaker, twice. At 02:13 the zone was
    empty and an awake box dialled 2: nothing started and nobody was in. At 02:21, with one box
    already in the zone, the same awake box dialled 3 - the HOUSE moved to OE3, the box in the
    zone followed cleanly, and the box that was PRESSED stayed outside on its own copy of the
    station. That is the ordinary gesture, pressing the station in the room you are standing in,
    and it put that room seconds out of step with the next one.

    The dial reaches us from the box's own ``nowSelectionUpdated``, so by then it IS playing that
    preset. The choice is therefore never "play or stay silent" - it is "in sync with the house,
    or alone and adrift", and the second is what a listener hears as an echo between rooms.

    This does not reopen the churn the empty-zone rule was written for (one station fetched three
    times in 3.7 s, 2026-09-08). The box is marked a member BEFORE the pass runs, so the pass
    takes it in and starts the station once, instead of a station being started into an empty
    zone and stopped again.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        # AUX first, then its own radio. The AUX frame is what makes this box AWAKE rather than
        # WAKING: observe() clears the wake on any source that is not internet radio, and only a
        # standby-to-radio transition sets one. Going straight to RADIO from the start-up probe's
        # STANDBY would mark a wake, and the box would then join because it woke - which is the
        # case the test above already covers, and would make this one pass without the fix.
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "the box is awake, not in standby")
        assert joins(world.studio) == [], "precondition: an awake box on its own station is not in the zone yet"

        await _press_preset(world.studio, STUDIO_ID, 1)

        await eventually(lambda: joins(world.studio) != [], "the awake box that dialled was taken into the zone")
        assert believed(options) == (STUDIO_ID,)


async def test_a_wake_whose_number_names_the_channel_already_playing_starts_no_second_stream(
    world: World, tmp_path: Path
) -> None:
    """The wake and the pass race, and the wake must lose gracefully rather than re-start the house.

    A box coming out of standby says two things: the preset it woke on, and that it has left
    standby. The second makes a pass take it in, and that pass starts the channel; the first is a
    dialled number that completes a dial window LATER and used to call ``play()`` again, for the
    station already playing. Every start costs each box in the zone a STOP and a re-buffer - 3.5 to
    4 s, measured on the hardware 2026-09-08 - so the second start is silence in every room in
    exchange for nothing, and in the flat at 02:09 it was the middle link of a chain that fetched
    one station three times.

    The count is of what the STATION saw, because that is what cannot be satisfied by a log line.
    One stream costs two requests here, a peek for the content type and the fetch itself
    (``source._peek``), so the assertion is that the number does not MOVE, not what it is.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
        await eventually(lambda: _station_url(service) is not None, "the house is playing")
        playing, before = _playing(service), len(world.fetches)

        await eventually(
            lambda: [line for line in logs if "dialled 1" in line] != [], "the wake's own number completed"
        )
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes an unchanged count below mean something.
        await asyncio.sleep(0.5)

        assert len(world.fetches) == before, "the channel already playing was fetched a second time"
        assert _playing(service) == playing, "and the zone is on the same stream it was on"


async def test_dialling_the_channel_the_zone_is_already_on_starts_no_second_stream(
    world: World, tmp_path: Path
) -> None:
    """The same refusal as the one above, but reached from the other side, which is the side a
    person uses: a box that is ALREADY a slave presses the preset it is already listening to.

    The one above never gets here. Its dial completes before the pass has taken the box in, so the
    zone is still empty and an earlier branch answers - which left the branch that says "already
    playing it" with nothing holding it at all, and that is how it came to compare the wrong thing
    for a fortnight (see the MPD test further down).

    The count is of what the STATION saw, for the reason the test above gives: a log line cannot
    say whether a stream was fetched again, and one start costs every room 3.5 to 4 s of silence.
    """
    options = _options(world, tmp_path, seed=True, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="2", name="Two", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=2"),
            )
        ),
    )
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=2"), "the zone moved to channel 2")
        fetched = len(world.fetches)

        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: any("already playing it" in line for line in logs), "it said the channel was on")
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes an unchanged count below mean something.
        await asyncio.sleep(0.5)

        assert len(world.fetches) == fetched, "the channel already playing was fetched a second time"
        assert _playing(service).endswith("?c=2"), "and the zone is on the same stream it was on"


def _volume_writes(box: FakeSpeaker) -> list[int]:
    """Every level this box was set to, in order, read off what actually arrived at it."""
    return box.volumes


async def test_a_box_is_at_zero_when_the_zone_document_reaches_it(world: World, tmp_path: Path) -> None:
    """The whole point of the mute, and the ORDER is the assertion.

    A box that has just been switched on plays its own last station until the zone takes it over -
    4.7 s of it, measured in the flat on 2026-09-08 and heard by the user. Turning it down AFTER the
    join would hide nothing, so the test does not ask whether the volume was touched but WHEN: the
    zero has to arrive before the document, and the box has to end back where it was.
    """
    options = _options(world, tmp_path)
    world.studio.volume = 27

    async with _running(options, []):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")

        paths = [(method, path, body) for method, path, body in world.studio.requests if method == "POST"]
        muted_at = next(i for i, (_m, path, body) in enumerate(paths) if path == "/volume" and "<volume>0<" in body)
        joined_at = next(i for i, (_m, path, _b) in enumerate(paths) if path == "/setZone")
        assert muted_at < joined_at, f"the box heard its own station: {paths}"

        await eventually(lambda: world.studio.volume == 27, "the box was put back where it was")
        assert _volume_writes(world.studio)[0] == 0
        assert _volume_writes(world.studio)[-1] == 27
        assert len(_volume_writes(world.studio)) > 2, "and it climbed rather than jumping"


async def test_a_join_that_finished_is_never_reported_as_one_that_did_not(world: World, tmp_path: Path) -> None:
    """The rescue is the only signal a service ever died mid-join, so it must not fire on a join.

    ``_put_back_any_volume_we_took_away`` covers the two ways a mute can outlive its join, and the
    line it logs is the only place either is ever said out loud. A pass that reaches it while a
    fade is still putting its box back turns the box up itself and says so - about a join that
    finished - and from then on the journal reports a service that died where nothing died. That
    line is what made the eighth listening run of 2026-09-08 first read as "the fade never ran at
    all"; the journal showed all seven of its steps.

    The sound is what hides it. By then the climb has made every step but the last, so the rescue
    writes exactly the level the fade was about to write, which is why the assertion is on the LINE
    and not on the levels: ``len(writes) > 2`` is satisfied by seven steps and a rescue as readily
    as by a fade that finished its own.

    The box is slowed so the wait the fade opens is one a pass can land in. Nothing here arranges a
    pass; what is arranged is that the ordinary ones - the registry poll's, every
    ``registry_poll_s`` - have somewhere to land.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    slow_s = 0.3
    world.studio.volume = 27
    world.studio.slow = {"POST /volume": slow_s}

    async with _running(options, logs):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
        # The note coming out is the last thing the fade does, and no sweep that STARTS after it
        # can say anything - but one that started before it is still inside its own slow POST and
        # logs when that returns. So the wait is the note, and then longer than one of those.
        await eventually(
            lambda: _state_of(options).muted == {},
            "the box was put back and its note came out",
            timeout=20.0,
        )
        await asyncio.sleep(slow_s * 3)

        # The fade's own steps, which the rescue never writes: without them the box was never
        # climbed and the absence below would prove nothing.
        climbed = [level for level in _volume_writes(world.studio) if 0 < level < 27]
        assert climbed == [3, 7, 10, 14, 17, 20, 24], f"the fade did not run: {_volume_writes(world.studio)}"
        assert _volume_writes(world.studio)[-1] == 27
        rescued = [line for line in logs if "after a join that did not finish" in line]
        assert rescued == [], f"a join that finished was reported as one that did not: {rescued}"


async def test_a_box_that_will_not_say_its_volume_is_joined_at_its_own(world: World, tmp_path: Path) -> None:
    """A level that cannot be read is a level that cannot be put back, so the box is not touched.

    The alternative - mute anyway and hope - risks the one failure this feature can cause, which is
    a speaker left silently at zero. That reads as broken hardware, and it is worse than the few
    seconds of its own station that the mute exists to hide.
    """
    options = _options(world, tmp_path)
    world.studio.refuse = frozenset({"/volume"})

    async with _running(options, []):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone anyway")
        assert _volume_writes(world.studio) == [], "a box whose volume could not be read must not be moved"


async def test_a_box_that_cannot_be_turned_down_keeps_no_note_that_would_move_it_later(
    world: World, tmp_path: Path
) -> None:
    """The other half of the mute's failure, and the one where a leftover note does harm.

    A level that cannot be READ leaves nothing behind (tested above). A level read fine and then
    NOT taken away is different: the note is written before the box is muted, so a service that
    stops here has recorded a level it never took. A later pass would then "put back" a box that
    was never turned down, moving a speaker somebody had set by hand.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.studio.volume = 19
    world.studio.refuse = frozenset({"POST /volume"})  # answers the read, drops the write

    async with _running(options, logs):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: [line for line in logs if "could not be turned down" in line] != [], "the mute failed")
        await eventually(lambda: len(joins(world.studio)) == 1, "and the box was taken in anyway")
        assert _volume_writes(world.studio) == [], "a box that dropped the write was never moved"
        muted = _state_of(options).muted
        assert STUDIO_ID not in muted, f"the note must come back out, or a later pass moves the box: {muted}"


async def test_a_box_that_stops_answering_mid_fade_is_reported_and_left_to_the_next_pass(
    world: World, tmp_path: Path
) -> None:
    """The climb is the one call to a speaker this module used to make unguarded.

    Every other one logs and lets the next pass be the retry; this one raised out of a task nobody
    retrieves - its ``finally`` has already taken it out of ``_fading``, so not even the stand-down
    waits on it - and asyncio printed a traceback of its own to a logger that is not the service's.
    A traceback in the journal is where somebody looking for a real fault starts reading, and the
    fault here is a radio that went quiet for a moment.

    The mute note has to survive: it is the only thing that brings the box back up on a later pass.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.studio.volume = 24

    async with _running(options, logs):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: _volume_writes(world.studio) == [0], "the box was muted for its join")
        # Inside MUTE_HOLD_S, so the box goes quiet before the climb's first step rather than
        # during the read that decides the level - which is a different, already-tested path.
        world.studio.refuse = frozenset({"/volume"})

        await eventually(lambda: [line for line in logs if "fade stopped at step" in line] != [], "the fade gave up")
        # Read from the state FILE rather than the service's own map: that file is what a restart
        # has, so it is the thing that actually has to still name the box and its level.
        muted = _state_of(options).muted
        assert muted.get(STUDIO_ID) == 24, f"the note must survive, or nothing ever puts the box back: {muted}"


async def test_a_box_that_refuses_to_join_is_turned_straight_back_up(world: World, tmp_path: Path) -> None:
    """It is still playing its own station, so every step of a fade is a step somebody is missing.

    This is also the path where leaving the mute in place would be worst: the box was never taken
    over, so nothing else would ever give it its volume back.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.studio.volume = 31
    world.studio.refuse = frozenset({"/setZone"})

    async with _running(options, logs):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        # On the refusal, not on the volume: the box is ALREADY at 31, so a wait for that would be
        # satisfied before anything had happened and would assert nothing.
        await eventually(lambda: [line for line in logs if "did not join" in line] != [], "the box refused")
        await eventually(lambda: _volume_writes(world.studio) == [0, 31], "it was muted and put straight back")
        assert world.studio.volume == 31
        # Not `joins(...) == []`: the double records a request before it refuses it, so the document
        # is in its list although the box never answered. What decides is whether the SERVICE took
        # it in.
        assert [line for line in logs if "joined;" in line] == []


def test_a_refused_join_is_tried_again_while_the_box_still_counts_as_awake() -> None:
    """Three numbers in three layers that are one rule, and nothing connected them.

    A box that refuses is left alone for ``JOIN_RETRY_S``; a box that was switched on counts as
    belonging for ``WAKE_WINDOW_S`` after the press, and the refusal itself can take a whole
    ``SPEAKER_HTTP_TIMEOUT_S`` to arrive. Set so that the first two are equal, the retry window
    always opened at or after the wake had expired: the box had stopped belonging, so nothing
    asked for it again and no line said so. One transient failure and the room was out until
    somebody switched the box off and on.

    The rule cannot be written where any one of the three lives - they are a domain window, an
    application interval and an adapter's timeout - so it is written here, where all three are in
    scope. It bounds what the numbers can promise rather than what they can do: a refusal that
    takes longer than one nominal timeout still loses the window, and no value of the interval
    changes that.
    """
    assert JOIN_RETRY_S + SPEAKER_HTTP_TIMEOUT_S < WAKE_WINDOW_S


async def test_a_box_that_refused_once_is_taken_in_without_being_switched_on_again(
    world: World, tmp_path: Path
) -> None:
    """The retry has to happen by itself, on a box that has done nothing since it failed.

    A refusal is the ordinary case - the box is still starting up, the network blinked - and the
    only thing that used to clear it was a second wake, which means a person walking over to the
    speaker. Nothing here presses anything after the refusal.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.studio.refuse = frozenset({"/setZone"})

    async with _running(options, logs):
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: [line for line in logs if "did not join" in line] != [], "the box refused once")
        world.studio.refuse = frozenset()

        await eventually(
            lambda: [line for line in logs if "joined;" in line] != [],
            "it was tried again and taken in",
            timeout=JOIN_RETRY_S + 10.0,
        )


async def test_a_service_that_died_mid_join_puts_the_volume_back_when_it_starts(world: World, tmp_path: Path) -> None:
    """The failure this feature can cause, and the thing that undoes it.

    The level is written to the state file BEFORE the box is muted, so a service killed in between
    still finds it. Nothing else would: the box itself reports zero, which is a level rather than a
    complaint, and a person walking up to a silent speaker has no way to tell the difference from
    broken hardware.
    """
    options = _options(world, tmp_path)
    _save_state(options, ZoneState(muted={STUDIO_ID: 22}))
    world.studio.volume = 0

    async with _running(options, []):
        await eventually(lambda: world.studio.volume == 22, "the box was turned back up on start-up")
        await eventually(
            lambda: _state_of(options).muted == {},
            "and the note was cleared once it was there",
        )


async def test_a_box_left_at_zero_is_turned_back_up_even_when_the_switch_is_off(world: World, tmp_path: Path) -> None:
    """The start-up restore is the one that has to work, because it is the one that always runs.

    Its sibling call inside the pass is not reached in two ordinary situations: the switch off,
    which is how the deployed service sits most of the time, and the ports briefly busy - both
    return from the pass above it. So this is not the same test one step earlier. A box a killed
    service left at zero would otherwise wait for somebody to turn the house on before it got its
    volume back, and a silent speaker nobody can explain is the one failure this feature can cause.
    """
    options = _options(world, tmp_path)
    _flip(options, on=False)
    _save_state(options, ZoneState(muted={STUDIO_ID: 22}))
    world.studio.volume = 0

    async with _running(options, []):
        await eventually(lambda: world.studio.volume == 22, "the box was turned back up with the house off")
        await eventually(
            lambda: _state_of(options).muted == {},
            "and the note was cleared once it was there",
        )


async def test_a_note_the_start_up_could_not_clear_is_cleared_by_a_pass_with_the_switch_off(
    world: World, tmp_path: Path
) -> None:
    """The start-up restore runs once, and a note that outlives it has only the pass left.

    The test above proves that one call, and it was the whole cover a switched-off house had: the
    pass gives up at the switch ABOVE its own sweep, so from the first pass onwards a note nothing
    cleared is a speaker sitting at zero until somebody switches the house on or restarts the
    service. A silent speaker nobody can explain is the one failure this feature can cause.

    The note is made to outlive the start-up by letting the box drop the write, which is what a box
    briefly off the air does; a fade whose own last step failed leaves exactly the same thing
    behind, a note in the state file with no fade running under it.

    What is asserted is the level the BOX is on, because that is what a person in the room hears.
    """
    options = _options(world, tmp_path)
    _flip(options, on=False)
    _save_state(options, ZoneState(muted={STUDIO_ID: 22}))
    world.studio.volume = 0
    world.studio.refuse = frozenset({"POST /volume"})
    logs: list[str] = []

    async with _running(options, logs):
        await eventually(
            lambda: [line for line in logs if "volume still not put back" in line] != [],
            "the start-up restore tried and the box dropped it",
        )
        assert world.studio.volume == 0, "the box is where a service killed mid-join left it"
        world.studio.refuse = frozenset()

        await eventually(lambda: world.studio.volume == 22, "a pass turned the box back up with the house off")
        await eventually(
            lambda: _state_of(options).muted == {},
            "and the note came out",
        )


async def test_a_note_the_start_up_could_not_clear_is_cleared_by_a_pass_that_gives_up_on_a_busy_port(
    world: World, tmp_path: Path
) -> None:
    """The second way a pass returns above its own sweep, and it needs no switch at all.

    A listening port held by somebody else costs the pass and nothing more, which is the whole
    point of that branch - but it used to cost the volumes too, because it returns before the
    sweep as well. Here the house is ON and every pass gives up on the port, so the box would wait
    for a stranger's connection to end before it was audible again.

    The port is taken by a real socket, which is what took it in the flat on 2026-09-07.
    """
    options = _options(world, tmp_path)
    _save_state(options, ZoneState(muted={STUDIO_ID: 22}))
    world.studio.volume = 0
    world.studio.refuse = frozenset({"POST /volume"})
    logs: list[str] = []
    held = socket.socket()
    # SO_REUSEADDR for the reason the sibling test names: a slave connection leaves 40002 in
    # TIME-WAIT for about a minute and a plain bind over that fails in setup, which is not this.
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind((MASTER, 40002))
    held.listen(1)
    try:
        async with _running(options, logs):
            await eventually(
                lambda: [line for line in logs if "volume still not put back" in line] != [],
                "the start-up restore tried and the box dropped it",
            )
            await eventually(lambda: any("a port is busy" in line for line in logs), "and the pass gave up on the port")
            assert world.studio.volume == 0, "the box is where a service killed mid-join left it"
            world.studio.refuse = frozenset()

            await eventually(lambda: world.studio.volume == 22, "a pass turned the box back up with the port held")
            await eventually(
                lambda: _state_of(options).muted == {},
                "and the note came out",
            )
            assert joins(world.studio) == [], "and no box was taken into a zone while the port was held"
    finally:
        with contextlib.suppress(OSError):
            held.close()


async def test_a_port_held_by_something_else_costs_one_pass_and_not_the_service(world: World, tmp_path: Path) -> None:
    """A busy port must not take the house down with it.

    Measured in the flat on 2026-09-07 22:07: switching the service on killed it three times with
    ``address already in use`` on 40002, because the protocol's fixed ports sit inside the kernel's
    ephemeral range and an outbound connection was holding one. Dying there costs the observers,
    the registry and everything the membership rule has learned, and the boxes get probed again on
    every restart - so the pass gives up and the next one tries again.

    The port is taken by a real socket, which is what took it in the flat.
    """
    # The registry poll is pushed out of the way so it is not what drives the recovery, and the
    # port is freed only after a quiet window, so nothing else can be.
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    logs: list[str] = []
    held = socket.socket()
    # SO_REUSEADDR because the port is the protocol's own and the suite has just used it: a slave's
    # connection to 40002 leaves a TIME-WAIT socket whose LOCAL port is 40002 for about a minute,
    # and a plain bind over that raises EADDRINUSE (measured 2026-09-08). That failure lands in
    # setup, reads as "address already in use" from whatever was last changed, and is not the
    # condition this simulates. Holding a LIVE listener still refuses the master's own bind, which
    # asyncio also makes with SO_REUSEADDR - measured the same way.
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    held.bind((MASTER, 40002))
    held.listen(1)
    try:
        async with _running(options, logs):
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: any("a port is busy" in line for line in logs), "the busy port was reported")
            # Not `service.master is None`: a pass runs every 50 ms here and sets the attribute
            # before it binds, so it is transiently set while the short retry runs. What a person
            # observes is that no box was taken in.
            assert joins(world.studio) == [], "no box was taken into a zone while the port was held"

            # Now let the house go quiet. This is not waiting for anything to happen - it is
            # establishing that nothing is pending, which is what makes the join below attributable
            # to the self-retry and to nothing else. Without it this test proved less than it read
            # as proving: measured by mutation on 2026-09-08, freeing the port while a pass driven
            # by the studio's own wake frame was still inside its three bind attempts let THAT pass
            # take the zone, so removing the self-retry entirely left every assertion here green.
            # Instrumented in the same run, no waker fires during the window - the observers stay
            # connected, the doubles push nothing on connect, and the switch yields only on change.
            await asyncio.sleep(2 * PORTS_BUSY_RETRY_S)
            assert joins(world.studio) == [], "and still none while the port stayed held"
            assert len([line for line in logs if "a port is busy" in line]) == 1, "and it is said once, not per pass"

            # The service is still ALIVE and still watching: this is the half the crash destroyed.
            # Nobody asks for the pass that follows, so the pass that takes the zone is the one the
            # loop brought back by itself.
            held.close()
            await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken in once the port freed")
            assert believed(options) == (STUDIO_ID,)
            assert any("the ports are free again" in line for line in logs), "the recovery was not reported"
            busy_lines = [line for line in logs if "a port is busy" in line]
            assert len(busy_lines) == 1, f"the busy port was reported once per pass: {len(busy_lines)} lines"
    finally:
        with contextlib.suppress(OSError):
            held.close()


async def test_a_box_that_goes_off_the_air_keeps_its_place_while_the_others_go_on(world: World, tmp_path: Path) -> None:
    """Room2 drops off the radio for minutes at a time; that must cost nobody their music.

    Both halves are in the one assertion at the end: the studio is still a member although nothing
    can reach it, and the hallway's departure was noticed while it was unreachable - so one box
    failing is that box's failure and not the service's.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert service.master is not None

        await world.studio.stop()
        await eventually(
            lambda: any(line.startswith("observer") and STUDIO_ID in line for line in logs),
            "the observer says out loud that it lost the studio",
        )

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=AUX))
        await eventually(lambda: believed(options) == (STUDIO_ID,), "the hallway left while the studio was down")


async def test_the_switch_dissolves_the_zone_and_a_restart_takes_back_only_what_is_still_ours(
    world: World, tmp_path: Path
) -> None:
    """The switch, and what a restart is allowed to assume about a house it was not watching.

    The state file is what a restart starts from, and it is deliberately not the whole answer: each
    remembered box is asked what it is playing before it is taken back. Here the studio was never
    told the zone ended and is still on our stream, while the hallway went to standby - so exactly
    one of them comes back, and the file is corrected to say so.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)

        _flip(options, on=False)
        await eventually(
            lambda: len(dissolves(world.studio)) == 1 and len(dissolves(world.hallway)) == 1,
            "both boxes were told the zone is over",
        )
        await eventually(lambda: service.master is None, "the master is gone, not merely idle")
        # _stand_down clears service.master BEFORE it stops the master, so the port outlives the
        # attribute; reading it once, right here, connected to a server on its way out.
        await nothing_answers_on(MASTER, 8090)
        assert believed(options) == (STUDIO_ID, HALLWAY_ID), "the switch says nothing about who the zone belongs to"

    # --- the house while the service is down ----------------------------------------------------
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO, owner=MASTER_ID)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=SourceName.STANDBY)
    _flip(options, on=True)
    studio_joins, hallway_joins = len(joins(world.studio)), len(joins(world.hallway))

    async with _running(options, logs):
        await eventually(lambda: len(joins(world.studio)) > studio_joins, "the studio was taken back into the zone")
        await eventually(lambda: believed(options) == (STUDIO_ID,), "the file was corrected to what is true now")
        assert len(joins(world.hallway)) == hallway_joins, "a box that went to standby is not taken back"


async def test_a_stop_in_the_turn_after_a_connect_still_stops_the_service(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop that lands right after one of the service's own connects must still stop it.

    ``anyio.connect_tcp`` cancels its own scope on every successful connect, and that scope is
    hosted by the task that asked for the connection - here the service, reading the registry in
    its start-up. An anyio before the fix folds a native cancel landing in that same loop turn into
    its own CancelledError and swallows both, so the service runs on with ``cancelling() == 1`` and
    a ``systemctl stop`` waits for it until it is killed, leaving the zone behind. That is how
    ``make test-all`` hung for two hours on 2026-10-02.

    The race is one loop turn wide, so it is staged rather than waited for: anyio's own
    ``cancel`` is wrapped, at the edge of a library nothing here can inject, to stop the service in
    the same turn as the first scope cancel the service task hosts. The bound turns a regression
    into a failure instead of a hang, and the second cancel after it leaves no service running
    into the next test.
    """
    options = _options(world, tmp_path, seed=True)
    service = ZoneService(options, log=recording_into([]), ports=build_production().zone_ports)
    backend_scope = type(anyio.CancelScope())
    anyio_cancel = backend_scope.cancel
    stopped_at_a_connect: list[bool] = []
    task: asyncio.Task[None] | None = None

    def cancel_then_stop(scope: anyio.CancelScope, reason: str | None = None) -> None:
        anyio_cancel(scope, reason)
        if task is not None and not stopped_at_a_connect and getattr(scope, "_host_task", None) is task:
            stopped_at_a_connect.append(True)
            task.cancel()

    monkeypatch.setattr(backend_scope, "cancel", cancel_then_stop)
    task = asyncio.create_task(service.run())
    done, _ = await asyncio.wait({task}, timeout=10.0)
    still_asked = task.cancelling()
    if not done:
        task.cancel()
        await asyncio.wait({task}, timeout=10.0)

    assert stopped_at_a_connect, "no scope the service hosts was cancelled, so the stop was never staged"
    assert done, f"one stop did not end the service: still running with cancelling() == {still_asked}"
    assert task.cancelled(), "the service ended some other way than by the stop"


async def test_the_last_box_leaving_stops_the_stream_nobody_is_listening_to(world: World, tmp_path: Path) -> None:
    """An empty zone must stop costing bandwidth, not keep a radio station running for nobody.

    The zone emptying is not the switch going off: the service stays up, keeps watching, and takes
    the boxes back the moment one of them wakes. What it stops is the fetch, which is the only part
    of an empty zone that costs anything.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert service.master is not None and service.master.station is not None

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=AUX))

        await eventually(lambda: believed(options) == (), "both boxes left the zone")
        await eventually(lambda: service.master is not None and service.master.station is None, "the stream stopped")


async def test_a_restart_keeps_the_member_it_cannot_ask(world: World, tmp_path: Path) -> None:
    """A box off the air when the service comes back is still ours until the membership times out.

    Nothing but the state file knows that. The box cannot answer, and the registry cannot tell a
    speaker that has dropped off the radio from one that is playing - so forgetting it here would
    mean a dead spot during a restart quietly costs somebody their music, which is the failure the
    fifteen-minute timeout exists to prevent.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await eventually(lambda: believed(options) == (STUDIO_ID, HALLWAY_ID), "both boxes are in the zone")

    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO, owner=MASTER_ID)
    await world.hallway.stop()

    async with _running(options, logs) as service:
        await eventually(lambda: any("did not join" in line for line in logs), "the hallway was tried and could not")
        assert any("did not answer" in line for line in logs), "and it was asked what it is playing first"
        # The file already said this before the restart, so it is asserted together with what THIS
        # run derived: the hallway is still a member (it was tried) and only the studio is in the
        # zone (it answered). Either one alone could pass on bytes the previous run left behind.
        assert believed(options) == (STUDIO_ID, HALLWAY_ID), "the box that could not answer keeps its place"
        assert service.master is not None
        master = service.master
        # Waited for rather than read: the box that CANNOT answer fails its join in a millisecond
        # while the one that can is still being talked to, so the log line above says nothing about
        # whether the studio is in yet. Read straight after it, this asserted an empty zone about
        # one run in ten (measured 2026-09-07).
        await eventually(lambda: set(master.slaves) == {STUDIO_IP}, "only the box that answered ended up in the zone")


async def test_a_key_a_member_forwards_is_read_as_the_box_that_pressed_it(world: World, tmp_path: Path) -> None:
    """The other half of the one event stream, and the half that arrives with no id in it.

    A forwarded key reaches the master's own HTTP face carrying no device id anywhere - the body
    has none - so the box is known only by the address it connected from, and the registry is what
    turns that into a speaker. M0 measured that the preset NUMBER never comes this way and a key
    with no content never comes the other, so a service that could not name this speaker would
    have two half-streams to join later.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)

        body = key_body(KeyName.NEXT_TRACK, KeyState.PRESS)
        reader, writer = await asyncio.open_connection(MASTER, 8090, local_addr=(STUDIO_IP, 0))
        writer.write(f"POST /slaveMsg HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
        assert b"<status>/slaveMsg</status>" in await asyncio.wait_for(reader.read(), 5.0)
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

        await eventually(
            lambda: any(line.startswith("key") and "Bose Studio" in line for line in logs),
            "the press was read as the studio's, by the address it came from",
        )
        assert any(KeyName.NEXT_TRACK in line and KeyState.PRESS in line for line in logs if line.startswith("key"))


async def test_the_registry_going_quiet_does_not_empty_the_zone(world: World, tmp_path: Path) -> None:
    """AfterTouch restarting must cost nobody their music.

    The device list freezes rather than empties when it cannot be read: a speaker missing from a
    later read is a gap in ITS view of the house and not evidence that a box has gone, and
    membership has its own reachability timeout for the real thing. With AfterTouch down the house
    has no radio and no presets anyway, so the zone service is not the part that is broken.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await world.registry.stop()

        await eventually(
            lambda: any("keeping the 2 speaker(s) already known" in line for line in logs),
            "the service said what it is keeping",
        )
        assert believed(options) == (STUDIO_ID, HALLWAY_ID), "a list that cannot be read drops nobody"


async def test_the_command_runs_the_service_the_unit_will_run(world: World, tmp_path: Path) -> None:
    """The seam every other test substitutes has to be the thing the systemd unit actually runs.

    Nothing else here goes through the command's own run function, so without this the wiring
    between the two - which options record, which log, which class - is the one piece of the
    service that reaches the flat unproven.
    """
    task = asyncio.create_task(hold_the_zone(_options(world, tmp_path)))
    try:
        await eventually(lambda: world.studio.connections >= 1, "the service the command built is watching")
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_box_that_changes_its_mind_while_the_station_starts_is_not_taken_after_all(
    world: World, tmp_path: Path
) -> None:
    """The window a station's first bytes open, and what would otherwise walk through it.

    Starting a station waits up to ten seconds for somebody else's server to answer, and the house
    can change its mind inside that wait. A box that goes to AUX in those seconds and is taken in
    anyway is dropped again on the next pass WITHOUT being sent anything - which is right for a box
    that left by itself and leaves THIS one playing our stream for good, with the aux input somebody
    just selected gone. So the decision is asked again after the wait, on what the house says now.
    """
    slow, slow_url = await _station(os.urandom(200_000), first_byte_delay=1.5)
    options = _options(world, tmp_path, station_url=slow_url)
    logs: list[str] = []

    try:
        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(
                lambda: service.master is not None and bool(the_master(service).sources),
                "the station was started for the box that woke",
            )
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))

            await eventually(
                lambda: any("changed its mind" in line for line in logs),
                "the service noticed before it sent anything",
            )
            assert joins(world.studio) == [], "a box that changed its mind must not be taken in afterwards"
    finally:
        slow.close()


async def test_a_member_that_only_reports_on_its_transport_channel_is_not_dropped(world: World, tmp_path: Path) -> None:
    """A zone nobody touches must not empty itself, and the report that proves it is not a frame.

    A box playing our stream has nothing to say on its notification channel and says nothing, so
    the only thing that keeps it alive is the state report it sends on the transport channel about
    once a second. Here the hallway goes quiet in both ways and ages out, while the studio keeps
    reporting - through the seam the real transport channel calls - and stays.
    """
    options = _options(world, tmp_path, unreachable_timeout_s=1.0)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert service.master is not None

        # The studio reports for as long as it takes, not for a fixed count: the hallway is only
        # silent once its fade has finished, because a real box answers every volume write with a
        # frame and that frame proves it alive. A fixed 1.8 s of reports ended before the hallway
        # could age out, and the studio then aged out beside it.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 10.0
        while believed(options) != (STUDIO_ID,):
            assert loop.time() < deadline, "the box that kept reporting stayed and the silent one aged out"
            the_master(service).on_slave_state(
                SlaveState(
                    peer=STUDIO_IP,
                    url_id=1,
                    state=audio.AudioServerMsgServerState.PLAYING,
                    milliseconds=0,
                    byte_offset=0,
                )
            )
            await asyncio.sleep(0.15)


async def test_an_unusable_registry_entry_is_said_once_and_not_on_every_poll(world: World, tmp_path: Path) -> None:
    """A placeholder in the device list stays there as long as its device is on the network.

    So a line per poll is the same sentence every 30 s for as long as that lasts - measured, about
    120 an hour in the house. The skip is news when the set of skipped entries changes, and when
    it empties again; the polls in between say nothing.
    """
    entries = json.loads(devices_at({STUDIO_ID: STUDIO_IP, HALLWAY_ID: HALLWAY_IP, CONSOLE_ID: CONSOLE_IP}))
    placeholder = {"ip_address": "192.0.2.9", "name": "upnp placeholder"}
    world.registry.body = json.dumps([*entries, placeholder])
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await asyncio.sleep(options.registry_poll_s * 6)
        skipped = [line for line in logs if "skipping a device entry" in line]
        assert len(skipped) == 1, f"the same skip was said on every poll: {skipped}"

        world.registry.body = json.dumps(entries)
        await eventually(lambda: any("no unusable entry" in line for line in logs), "the skip ending was said")
        await asyncio.sleep(options.registry_poll_s * 3)
        assert len([line for line in logs if "no unusable entry" in line]) == 1


async def test_a_registry_that_cannot_be_read_at_start_does_not_forget_the_house(world: World, tmp_path: Path) -> None:
    """The state file is the only memory a restart has, and a slow neighbour must not erase it.

    AfterTouch is a container that can still be starting while this one is already up. The device
    list is then unreadable, the service knows no speakers at all - and writing that answer into
    the file would forget the house permanently, one restart later.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await eventually(lambda: believed(options) == (STUDIO_ID, HALLWAY_ID), "both boxes are in the zone")

    await world.registry.stop()

    async with _running(options, logs):
        await eventually(
            lambda: any("keeping the 0 speaker(s) already known" in line for line in logs),
            "the service could not read the device list at all",
        )
        assert believed(options) == (STUDIO_ID, HALLWAY_ID), "what the last run knew is still in the file"


async def test_a_box_that_moves_is_taken_back_at_the_address_it_moved_to(world: World, tmp_path: Path) -> None:
    """A box on a new lease must be re-joined there, or every later document goes to nobody.

    The zone holds a box by the address it joined at. When the registry reports a new one, the
    observer follows by itself and the zone does not: the member list the others hold names an
    address that is gone, and the dissolve at the end of the day goes there too - so the box that
    moved is left in a zone whose master has gone, which is the one outcome that needs a person.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    moved = FakeSpeaker({}, host=MOVED_IP, device_id=STUDIO_ID, notify_port=world.notify_port)
    await moved.start()

    try:
        async with _running(options, logs) as service:
            await _both_wake(world)

            world.registry.body = devices_at({STUDIO_ID: MOVED_IP, HALLWAY_ID: HALLWAY_IP, CONSOLE_ID: CONSOLE_IP})
            await eventually(lambda: bool(joins(moved)), "the box was taken back at its new address")
            assert service.master is not None
            assert STUDIO_IP not in service.master.slaves, "and let go of at the old one"
    finally:
        await moved.stop()


# --- M2: the channel list the service owns ------------------------------------------------------


async def test_an_empty_channel_list_is_seeded_from_the_box_that_is_switched_on_first(
    world: World, tmp_path: Path
) -> None:
    """First start: there is no list, so it comes from the presets of the box somebody switches on.

    The user's rule of 2026-09-07, replacing a box named in the unit file: the house should not
    have to carry a name that nobody can later explain, and the box a person switches on is the
    box they are standing at.

    Presets 1 and 3 are set on it and 2 is not, which is the rule worth driving end to end: the
    seeded list holds channels 1 and 3, because the key on the box is the number in the room. The
    other box has a different preset, so a list that took ITS presets would be visible.
    """
    world.studio.presets = {
        1: _preset(f"{world.station_url}?c=1", "Superfly"),
        3: _preset(f"{world.station_url}?c=3", "Technikum"),
    }
    world.hallway.presets = {2: _preset(f"{world.station_url}?c=2", "The other box")}
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        await eventually(lambda: _channels_of(options).channels == (), "nothing is seeded before anybody wakes")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _channels_of(options).numbers_in_order() == ("1", "3"), "the list was seeded")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await asyncio.sleep(0.5)  # two registry polls: long enough for a second seeding to show

    seeded = _channels_of(options)
    assert seeded.numbers_in_order() == ("1", "3"), "the box that woke second did not re-seed"
    found = seeded.by_number("3")
    assert found is not None
    assert found.name == "Technikum"


async def test_relative_orion_presets_seed_the_list_and_play_through_the_registry_s_base(
    world: World, tmp_path: Path
) -> None:
    """The form AfterTouch now writes presets in, from the preset key to the station's socket.

    ``/station?data=...`` is relative: a speaker completes it with the LOCAL_INTERNET_RADIO base
    its service registry names, and the master has to do the same before it can fetch a byte. The
    list keeps the location as the box stored it, because that is what a box is handed again.
    """
    relative = "/station?data=eyJuYW1lIjoiT3Jpb24ifQ%3D%3D"
    station_base = world.station_url.removesuffix("/live")
    world.registry.bodies["/bmx/registry/v1/services"] = json.dumps(
        {"bmx_services": [{"id": {"name": "LOCAL_INTERNET_RADIO"}, "baseUrl": f"{station_base}/orion"}]}
    )
    world.studio.presets = {1: _preset(relative, "Orion")}
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await eventually(lambda: _channels_of(options).numbers_in_order() == ("1",), "the list was seeded")
        await eventually(
            lambda: any(f"GET /orion{relative} " in fetch for fetch in world.fetches),
            "the station was fetched at the registry's base plus the relative location",
        )

    seeded = _channels_of(options).by_number("1")
    assert seeded is not None
    assert seeded.url == relative, "the channel keeps the location exactly as the preset stored it"
    assert "/bmx/registry/v1/services" in world.registry.paths


async def test_a_box_with_no_presets_leaves_the_seeding_to_the_next_one_switched_on(
    world: World, tmp_path: Path
) -> None:
    """A box with nothing on its keys cannot seed anything, so it must not consume the chance."""
    world.studio.presets = {}
    world.hallway.presets = {2: _preset(f"{world.station_url}?c=2", "Technikum")}
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: any("seeded 0" in line for line in logs), "the first box had nothing to give")
        assert _channels_of(options).channels == (), "and nothing was written"

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _channels_of(options).numbers_in_order() == ("2",), "the next one seeded it")


async def test_a_seeded_channel_is_named_without_the_control_characters_of_its_preset(
    world: World, tmp_path: Path
) -> None:
    """XML lets a C1 control through, and the name is logged at every press. Read from the service, not
    from the database, whose reader mends a name as well."""
    options = _options(world, tmp_path, seed=True)
    world.studio.presets = {1: _preset(f"{world.station_url}?c=1", f"Jazz{chr(0x9B)}FM")}
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: service.house_channels() != (), "the list was seeded")
        assert [channel.name for channel in service.house_channels()] == ["Jazz FM"]


async def test_a_channel_list_that_exists_is_not_re_seeded(world: World, tmp_path: Path) -> None:
    """A change on one speaker must not silently rewrite the house's list."""
    options = _options(world, tmp_path, station_url=f"{world.station_url}?kept")
    world.studio.presets = {1: _preset(f"{world.station_url}?c=1", "Superfly")}
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)

    kept = _channels_of(options)
    assert kept.numbers_in_order() == ("1",)
    found = kept.by_number("1")
    assert found is not None
    assert found.url.endswith("?kept"), "the existing list stands, presets or no presets"


async def test_the_remembered_channel_is_what_gets_played(world: World, tmp_path: Path) -> None:
    """A restart resumes the channel it was on, not the first one in the list."""
    options = _options(world, tmp_path, seed=True)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="3", name="Three", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=3"),
            )
        ),
    )
    _save_state(options, ZoneState(channel="3", members=()))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert service.master is not None and service.master.station is not None
        assert service.master.station.playback_url.endswith("?c=3")


async def test_a_remembered_channel_that_is_gone_falls_back_to_the_lowest_and_says_so(
    world: World, tmp_path: Path
) -> None:
    """Somebody edits the file and deletes what was playing. The house must not go silent."""
    options = _options(world, tmp_path, seed=True)
    _save_channels(
        options,
        ChannelList(
            channels=(Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),)
        ),
    )
    _save_state(options, ZoneState(channel="3", members=()))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert service.master is not None and service.master.station is not None
        assert service.master.station.playback_url.endswith("?c=1")

    assert any("3" in line and "channel" in line for line in logs), "and it says which channel was gone"


async def test_a_box_that_appears_later_can_still_seed_the_list(world: World, tmp_path: Path) -> None:
    """A box that was off at start must not need a restart of the service to be able to seed."""
    world.registry.body = devices_at({HALLWAY_ID: HALLWAY_IP})
    world.studio.presets = {1: _preset(f"{world.station_url}?c=1", "Superfly")}
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        await eventually(lambda: _channels_of(options).channels == (), "nothing was seeded while it was absent")
        world.registry.body = devices_at({STUDIO_ID: STUDIO_IP, HALLWAY_ID: HALLWAY_IP})
        # notify() waits for the service's observer to connect rather than racing it, so this
        # also waits out the registry poll that has to name the box before it is watched at all.
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _channels_of(options).numbers_in_order() == ("1",), "and seeded once it woke")


@pytest.mark.parametrize(
    "first_listed_answers_last",
    [pytest.param(True, id="first-listed-answers-last"), pytest.param(False, id="first-listed-answers-first")],
)
@pytest.mark.parametrize("listed_mid_run", [pytest.param(False, id="at-start"), pytest.param(True, id="mid-run")])
async def test_the_list_is_seeded_from_the_box_listed_first_whichever_answered_first(
    world: World, tmp_path: Path, listed_mid_run: bool, first_listed_answers_last: bool
) -> None:
    """Two boxes already on, asked together: the one the registry lists first seeds, whoever replies first.

    Neither was switched on in front of the service, so which of them was on "first" is not
    something either answer can say; the registry's order decides, as it did before each answer
    was taken as it arrived. When the first-listed box answers LAST, a list that follows the
    replies would come from the other box - the "which radio replied fastest" the seeding's own
    docstring names as the defect. When it answers FIRST, the later answer must not be put ahead
    of it: a rule that sends every answer to the front of what its round has placed so far agrees
    with the registry only while the replies come in reverse order.

    At start nothing seeds before every answer is in anyway, so that arm pins the ORDER the
    answers are written down in. Mid-run - a first registry read that failed, say - each answer
    asks for a pass the moment it lands, so that arm pins that no pass seeds while a box asked in
    the same round has still to answer.
    """
    entries = _listed_mid_run(world, STUDIO_ID, HALLWAY_ID) if listed_mid_run else None
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=RADIO)
    world.studio.presets = {
        1: _preset(f"{world.station_url}?c=1", "Superfly"),
        3: _preset(f"{world.station_url}?c=3", "Technikum"),
    }
    world.hallway.presets = {2: _preset(f"{world.station_url}?c=2", "The other box")}
    slow, fast = (world.studio, "Bose Hallway") if first_listed_answers_last else (world.hallway, "Bose Studio")
    released = asyncio.Event()
    slow.held["/now_playing"] = released
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        try:
            if entries is not None:
                await eventually(lambda: DEVICES_PATH in world.registry.paths, "the start read the registry")
                world.registry.body = json.dumps(entries)
            await eventually(lambda: "/now_playing" in slow.paths(), "the slow box was asked what it plays")
            await eventually(lambda: _said(logs, f"probe: {fast}: {RADIO}"), "the other box answered first")
            registry_lines = [line for line in logs if line.startswith("registry: Bose ")]
            assert registry_lines[0].startswith("registry: Bose Studio"), f"the control: listed first {registry_lines}"
            # A seeding that was going to run on the first answer runs within a loop turn or two
            # on loopback; this is margin over it.
            await asyncio.sleep(0.5)
            assert _channels_of(options).channels == (), "seeded while a box of the same round had still to answer"
        finally:
            released.set()
        await eventually(lambda: _channels_of(options).numbers_in_order() == ("1", "3"), "the studio seeded it")


class _AsksASecondRound(ZoneService):
    """The service, with a way for a test to start a second round of "what are you playing".

    Nothing in the service can do that today - the start asks one round and the registry poll,
    which only runs after the start, asks the next - so this is the one way to reach the guard
    that keeps it so, and it goes through the same method both of them call.
    """

    async def ask_a_second_round(self, *, with_unasked: str) -> None:
        """Ask a round with ``with_unasked`` waiting to be asked, as a box the registry just listed would be."""
        self._not_asked_yet.add(with_unasked)
        await self._ask_the_speakers_what_they_are_playing()

    def still_to_ask(self) -> frozenset[str]:
        return frozenset(self._not_asked_yet)


async def test_a_second_round_while_one_is_out_is_refused_out_loud(world: World, tmp_path: Path) -> None:
    """Two rounds out at once would silently misplace each other's boxes, so a second is refused.

    A round's boxes keep the place in ``_switched_on`` the list had reached when the round opened,
    as a POSITION. A second round opening while the first is out would insert ahead of it and move
    it, and the channel list would then be seeded from the wrong box with nothing to show why. Only
    the order of the two callers keeps them apart today, so the rule is enforced where a round
    opens: said at ERROR, nobody asked, the round that is out undisturbed.

    The second round has a box waiting to be asked. Without one, a refusal that went on to ask
    anyway would ask nobody too - the start's round has already taken every box - and the test
    could not tell it from one that returned.
    """
    released = asyncio.Event()
    world.studio.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    service = _AsksASecondRound(options, log=recording_into(logs), ports=build_production().zone_ports)
    task = asyncio.create_task(service.run())
    try:
        await eventually(lambda: "/now_playing" in world.studio.paths(), "the start's round is out")
        await eventually(lambda: "/now_playing" in world.hallway.paths(), "and asked the hallway too")
        asked_before = world.hallway.paths().count("/now_playing")
        assert asked_before == 1, "the control: the start's round asked the hallway once"
        await asyncio.wait_for(service.ask_a_second_round(with_unasked=HALLWAY_ID), timeout=2.0)

        refused = [line for line in logs if line.startswith(f"{ERROR_KIND}: ") and "second round" in line]
        assert len(refused) == 1, logs
        assert world.hallway.paths().count("/now_playing") == asked_before, "the refused round asked nobody"
        assert HALLWAY_ID in service.still_to_ask(), "the box it did not ask waits for the next round"
        released.set()
        await eventually(lambda: _said(logs, "probe: Bose Studio: "), "the round that was out still finished")
    finally:
        released.set()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


@pytest.mark.parametrize(
    "frame_before_second_answer",
    [
        pytest.param(False, id="second-answer-then-frame"),
        pytest.param(True, id="frame-then-second-answer"),
    ],
)
async def test_a_box_switched_on_while_a_round_is_out_comes_after_that_round_s_boxes(
    world: World, tmp_path: Path, frame_before_second_answer: bool
) -> None:
    """A round's boxes stand together where the round opened; a frame during it goes after them.

    The hallway and the console are listed mid-run, both already on, and asked together; the
    studio, known and asleep since the start, is switched on by a person while their answers are
    on the wire. The channel list is empty, so whichever box stands first seeds it. The round's
    boxes were on before the question went out, which is before the studio's frame, so the
    hallway - listed first of its round - must seed in both arms.

    What differs between the arms is only which the reader took first, the console's answer or
    the studio's frame, and that is reply speed. A rule that places each answer relative to the
    answers already taken, and a frame at the end, gave [hallway, console, studio] when the
    console's answer came first and [studio, hallway, console] when the frame did, so the studio
    seeded in exactly the arm where the console was slow. The hallway's answer is held until both
    others are in, in both arms.
    """
    entries = _listed_mid_run(world, HALLWAY_ID, CONSOLE_ID)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=RADIO)
    world.console.now_playing = now_playing_document(device_id=CONSOLE_ID, source=RADIO)
    world.hallway.presets = {
        1: _preset(f"{world.station_url}?c=1", "Superfly"),
        3: _preset(f"{world.station_url}?c=3", "Technikum"),
    }
    world.console.presets = {2: _preset(f"{world.station_url}?c=2", "The console")}
    world.studio.presets = {4: _preset(f"{world.station_url}?c=4", "The studio")}
    hallway_released, console_released = asyncio.Event(), asyncio.Event()
    world.hallway.held["/now_playing"] = hallway_released
    world.console.held["/now_playing"] = console_released
    options = replace(_options(world, tmp_path, seed=True), consoles_allowed=(CONSOLE_ID,))
    logs: list[str] = []
    frames = _Frames()

    async def the_console_answers() -> None:
        console_released.set()
        await eventually(lambda: _said(logs, f"probe: Bose Cinema: {RADIO}"), "the console's answer was taken")

    async with _running(options, logs, ports=_relaying(frames)) as service:
        try:
            await eventually(lambda: _said(logs, f"probe: Bose Studio: {SourceName.STANDBY}"), "the studio was asleep")
            world.registry.body = json.dumps(entries)
            await eventually(lambda: "/now_playing" in world.hallway.paths(), "the hallway was asked what it plays")
            await eventually(lambda: "/now_playing" in world.console.paths(), "the console was asked what it plays")
            if not frame_before_second_answer:
                await the_console_answers()
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(
                lambda: _read_to_the_end(service, frames, STUDIO_ID, "nowPlayingUpdated"),
                "the reader read the studio switching on while the round was out",
            )
            if frame_before_second_answer:
                await the_console_answers()
            assert not hallway_released.is_set(), "the control: the hallway's answer was still on the wire"
            assert _channels_of(options).channels == (), "seeded while a box of the round had still to answer"
        finally:
            hallway_released.set()
            console_released.set()
        await eventually(lambda: _said(logs, f"probe: Bose Hallway: {RADIO}"), "the hallway's answer was taken")
        await eventually(lambda: _channels_of(options).channels != (), "the list was seeded once the round was over")
        assert _channels_of(options).numbers_in_order() == ("1", "3"), "the hallway, first of its round, seeded it"


async def test_a_box_is_asked_for_its_presets_only_once(world: World, tmp_path: Path) -> None:
    """A box that answered with nothing must not be asked again on every frame it sends."""
    world.studio.presets = {}
    options = _options(world, tmp_path, seed=True)
    logs: list[str] = []

    async with _running(options, logs):
        for _ in range(3):
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: any("seeded 0" in line for line in logs), "it said the box had no presets")
        await asyncio.sleep(0.8)  # several registry polls at 0.2 s

    assert len([line for line in logs if "seeded 0" in line]) == 1, "asked once, not once per frame"


# --- M2: dialling a channel from the room -------------------------------------------------------


def _dialable_world(world: World, tmp_path: Path, *, dial_window_s: float) -> ServiceOptions:
    """Two channels to dial between, and a window short enough for a test to wait out."""
    options = _options(world, tmp_path, seed=True, dial_window_s=dial_window_s)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="12", name="Twelve", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=12"),
            )
        ),
    )
    return options


async def _forward_key(from_ip: str, key: str, state: str) -> None:
    """One key press as a member forwards it: a POST to the master's own face, from the box's
    address, carrying no device id at all - which is why the registry has to name the sender."""
    body = key_body(key, state)
    reader, writer = await asyncio.open_connection(MASTER, 8090, local_addr=(from_ip, 0))
    writer.write(f"POST /slaveMsg HTTP/1.1\r\nHost: x\r\nContent-Length: {len(body)}\r\n\r\n{body}".encode())
    assert b"<status>/slaveMsg</status>" in await asyncio.wait_for(reader.read(), 5.0)
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def _tap_key(from_ip: str, key: str) -> None:
    """A key pressed and let go, which is the only way a real box ever reports one.

    A thumb acts on the RELEASE, because the same key carries the rotation when it is tapped and
    multiroom for that box when it is held, and only the time between the two tells them apart
    (``soundtouch_zonemaster.longpress``). On real hardware the pair is 291 to 444 ms apart; back to back
    here is a tap by any threshold.
    """
    await _forward_key(from_ip, key, KeyState.PRESS)
    await _forward_key(from_ip, key, KeyState.RELEASE)


async def _double_tap_key(from_ip: str, key: str) -> None:
    """Two taps of one key, the second pressed at once: a double tap by any dialling window.

    A thumb's single tap and its double tap mean two things (user, 2026-09-25): the single one hands
    the box the house volume, the double one changes the rotation.
    """
    await _tap_key(from_ip, key)
    await _tap_key(from_ip, key)


async def _hold_key(from_ip: str, key: str, *, threshold_s: float = HOLD_THRESHOLD_DEFAULT_S) -> None:
    """A key held past the hold threshold and then let go, in real time.

    Real time on purpose: the threshold is the one the service is RUNNING with, and reaching in to
    shorten it would be testing something other than what the house does. The release is sent
    because a real box sends one - the action has already happened by then, which is a thing worth
    having under test rather than assumed.
    """
    await _forward_key(from_ip, key, KeyState.PRESS)
    await asyncio.sleep(threshold_s + 0.2)
    await _forward_key(from_ip, key, KeyState.RELEASE)


async def _press_preset(speaker: FakeSpeaker, device_id: str, preset_id: int, *, hold_s: float = 0.2) -> None:
    """One preset press as a real box reports it: the selection, and the key going down and up.

    THREE frames, and each is there for a measured reason. The selection alone is not a press -
    that is exactly what the master's own station change looks like coming back from every slave,
    and reading it as one ran the flat's first zone into 28 station changes in 45 seconds
    (``soundtouch_zonemaster.presses``). And the touch is not one frame but two, 0.23 to 0.447 s
    apart on real hardware, because the window for the NEXT key is armed at the second of them.

    ``hold_s`` is shorter than any hold measured in the flat, to keep the suite quick; it only has
    to be above ``HOLD_FLOOR_S`` for the pair to read as one key action.
    """
    await speaker.notify(selection_frame(device_id=device_id, preset_id=preset_id))
    await speaker.notify(user_activity_frame(device_id=device_id))
    await asyncio.sleep(hold_s)
    await speaker.notify(user_activity_frame(device_id=device_id))


async def _wake_on_preset(speaker: FakeSpeaker, device_id: str, preset_id: int) -> None:
    """A box coming out of standby, in the order a real one does it.

    Measured 2026-09-07 over four wakes: the box names its preset 101 to 199 ms BEFORE it says it
    has left standby, and the user activity lands between the two. That order is what lets the
    service still know the box was asleep at the moment it has to decide what the selection meant.
    """
    await _press_preset(speaker, device_id, preset_id)
    await speaker.notify(now_playing_frame(device_id=device_id, source=RADIO))


def _playing(service: ZoneService) -> str:
    url = _station_url(service)
    assert url is not None, "the zone is playing nothing"
    return url


def _station_url(service: ZoneService) -> str | None:
    """What the zone is playing, or ``None`` while it plays nothing.

    The tolerant form, for the tests that watch a house come UP: a predicate that asserts cannot
    be waited on, it raises out of the wait instead of reporting not-yet.
    """
    master = service.master
    if master is None or master.station is None:
        return None
    return master.station.playback_url


async def test_a_two_digit_number_changes_the_channel_for_the_whole_zone(world: World, tmp_path: Path) -> None:
    """Two presses inside the window are ONE number, and the whole zone follows it."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")


async def test_an_intermediate_digit_touches_nothing(world: World, tmp_path: Path) -> None:
    """While the window is open the master does nothing at all - no source, no speaker touched.

    Measured 2026-09-06: twenty-two unacted presses left every slave on the master's stream, which
    is what multi-digit dialling rests on.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=2.0)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        untouched = len(world.hallway.requests)

        await _press_preset(world.studio, STUDIO_ID, 1)
        await asyncio.sleep(0.4)

        assert _playing(service).endswith("?c=1"), "the station has not changed while the window is open"
        assert len(world.hallway.requests) == untouched, "and no speaker has been sent anything"


async def test_an_undefined_number_does_nothing_at_all(world: World, tmp_path: Path) -> None:
    """A mistyped sequence is harmless: wait a second, nothing happened, start again."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        untouched = len(world.hallway.requests)

        await _press_preset(world.studio, STUDIO_ID, 6)
        await _press_preset(world.studio, STUDIO_ID, 6)
        await eventually(lambda: any("66" in line for line in logs), "it said the number was not there")
        await asyncio.sleep(0.3)

        assert _playing(service).endswith("?c=1"), "and it is still on the channel it was on"
        assert len(world.hallway.requests) == untouched, "and touched nobody"


async def test_a_selection_no_box_confirmed_is_our_own_voice_and_never_becomes_a_digit(
    world: World, tmp_path: Path
) -> None:
    """The defect the first live run found, from the outside: an echo must reach no dialler.

    A box reports what it is playing in exactly the frame a pressed preset produces, so the
    master's own station change comes back from every slave looking like a press. On 2026-09-07
    that answered itself 28 times in 45 seconds.

    The echo here is a bare selection of 1, and the press that follows it is a real 2. Read as a
    press, the echo makes the number 12, which is a channel this house HAS - so the defect moves
    the whole zone rather than saying anything. Dropped, the number is 2, which is not a channel,
    and the service says so and touches nothing.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        await world.studio.notify(selection_frame(device_id=STUDIO_ID, preset_id=1))
        await _press_preset(world.studio, STUDIO_ID, 2)

        await eventually(lambda: any("dialled 2: no such channel" in line for line in logs), "the press was read as 2")
        assert _playing(service).endswith("?c=1"), "and the zone never moved to the 12 the echo would have made"


async def test_a_stored_preset_list_is_no_selection_and_never_becomes_a_digit(world: World, tmp_path: Path) -> None:
    """A held preset makes the box send its WHOLE preset list, and that list begins at preset 1.

    Backlog rank 174: read as a selection, the list's first entry plus the touches of the hold make
    a digit 1 nobody pressed. Followed by a real press of 2 it makes 12, which is a channel this
    house HAS - so the defect moves the whole zone. Read correctly the list names no selection,
    the number is 2, which is no channel, and the service says so and touches nothing.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        await world.studio.notify(user_activity_frame(device_id=STUDIO_ID))
        await world.studio.notify(presets_frame(device_id=STUDIO_ID))
        await world.studio.notify(user_activity_frame(device_id=STUDIO_ID))
        await _press_preset(world.studio, STUDIO_ID, 2)

        await eventually(lambda: any("dialled 2: no such channel" in line for line in logs), "the press was read as 2")
        assert sum("preset list changed" in line for line in logs) == 1, "the stored list is said once"
        assert _playing(service).endswith("?c=1"), "and the zone never moved to the 12 the list would have made"


async def test_a_touch_stops_being_available_once_the_back_window_has_passed(world: World, tmp_path: Path) -> None:
    """The bound that keeps our own echo out, wired end to end.

    A touch may confirm the selection that follows it, because that is the order a SLAVE reports a
    press in (``soundtouch_zonemaster.presses``). What it may NOT do is still be lying there when our own
    station change comes back, which happens 0.7 to 1.4 s after the press that caused it - the
    dialling window plus the box's own delay. So a touch older than ``CONFIRM_BACK_WINDOW_S``
    confirms nothing, and the echo behind it is dropped rather than dialled.

    The stale touch here stands for the release of a press, and the selection behind it for the
    echo that press caused. If the two were paired, the house would read 1 and then the real press
    of 2 as the number 12 and change station to nothing at all.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        await world.studio.notify(user_activity_frame(device_id=STUDIO_ID))
        await asyncio.sleep(CONFIRM_BACK_WINDOW_S + 0.05)
        await world.studio.notify(selection_frame(device_id=STUDIO_ID, preset_id=1))
        await _press_preset(world.studio, STUDIO_ID, 2)

        await eventually(lambda: any("dialled 2: no such channel" in line for line in logs), "only the 2 was read")
        assert _playing(service).endswith("?c=1"), "the stale touch never adopted the echo into a 12"


async def test_a_touch_confirms_the_selection_that_follows_it(world: World, tmp_path: Path) -> None:
    """The order a box reports a press in while it is a SLAVE, which is the room this is for.

    Measured 2026-09-07 on four presses made inside a playing zone: the touch arrives first and the
    preset 21 to 37 ms behind it, with nothing following. Reading only the confirmation behind a
    selection lost every one of them silently - no log line, no dial, a room whose buttons were
    dead while every other room worked.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")

        await world.studio.notify(user_activity_frame(device_id=STUDIO_ID))
        await world.studio.notify(selection_frame(device_id=STUDIO_ID, preset_id=2))

        await eventually(lambda: any("dialled 2: no such channel" in line for line in logs), "the press was read")


async def test_our_own_fade_is_not_a_person_touching_the_box(world: World, tmp_path: Path) -> None:
    """The touches a box reports for OUR volume writes confirm nothing.

    A real box answers every volume write with a ``userActivityUpdate``, the one frame that tells a
    press from our own station change coming back. Measured 2026-09-21: during the fade after a join
    Room1 sent eight of them, and one confirmed a selection nobody had made, so the house
    dialled a number from a press that never happened.

    The bare selection here is that echo, sent in the middle of the fade. Paired with a fade touch it
    reads as a press of 2, which this house has no channel for, and the service says so; left alone,
    as it must be, nothing is dialled at all.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    world.studio.volume = 27

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(_volume_writes(world.studio)) >= 3, "the fade was climbing", timeout=15.0)
        await world.studio.notify(selection_frame(device_id=STUDIO_ID, preset_id=2))
        await eventually(lambda: world.studio.volume == 27, "the box was put back where it was")
        # A deliberate bare sleep past the window: it establishes that nothing further is pending,
        # which is what makes the absence below mean something.
        await asyncio.sleep(1.5)

        dialled = [line for line in logs if "dialled" in line]
        assert dialled == [], f"a touch of our own fade was read as a person pressing: {dialled}"


async def test_a_person_pressing_during_our_fade_is_still_heard(world: World, tmp_path: Path) -> None:
    """The other half: our echoes are dropped ONE per write, never by the time they arrive in.

    A box that has just been taken in is the box somebody just switched on, and that person may
    press again while it is still climbing back to its volume. A window that dropped every touch
    near our writes swallowed exactly that press, and seven of the suite's press tests with it.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    world.studio.volume = 27

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(_volume_writes(world.studio)) >= 3, "the fade was climbing", timeout=15.0)
        await _press_preset(world.studio, STUDIO_ID, 2)

        await eventually(lambda: any("dialled 2: no such channel" in line for line in logs), "the press was read")


async def test_a_box_waiting_for_a_number_is_said_once_and_not_on_every_pass(world: World, tmp_path: Path) -> None:
    """A pass runs for every frame, so a line per pass is a wall of the same sentence.

    Measured 2026-09-20 at 17:11:08: eleven times "waiting, because a number is still being
    dialled" in 0.9 s, in exactly the moment a channel change can go wrong and its own lines are
    the ones worth reading. The wait is news when it starts, and not again until it changes.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=1.0)
    logs: list[str] = []

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")

        await _press_preset(world.studio, STUDIO_ID, 1)
        for _ in range(4):
            await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
            await asyncio.sleep(0.05)
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway was taken in once the number was done")

        waiting = [line for line in logs if "a number is still being dialled" in line]
        assert len(waiting) == 1, f"the wait was said on every pass: {waiting}"


async def _press_preset_as_a_slave(
    speaker: FakeSpeaker, device_id: str, preset_id: int, *, hold_s: float = 0.35
) -> None:
    """One preset press as a box that is a SLAVE reports it, which is the other way round.

    Measured over the ten presses made from inside a playing zone in the second live run: both
    touches arrive FIRST, 0.312 to 0.498 s apart, and the selection follows the second of them by
    21 to 37 ms. A box outside the zone does the opposite (``_press_preset``), and the room this
    feature exists for is the one that is playing.
    """
    await speaker.notify(user_activity_frame(device_id=device_id))
    await asyncio.sleep(hold_s)
    await speaker.notify(user_activity_frame(device_id=device_id))
    await speaker.notify(selection_frame(device_id=device_id, preset_id=preset_id))


async def test_a_four_digit_number_survives_a_thumb_slower_than_the_window(world: World, tmp_path: Path) -> None:
    """The defect the user reported in the flat on 2026-09-21, at the timing that produced it.

    Two of five four-digit numbers pressed that night came out as `111` and then a bare `3`. On the
    box's own forwarded channel the move from the `1` key to the `3` key measured 0.645 and 0.623 s
    against a 0.6 s window - so the window closed 17 ms and 28 ms before the last digit, the house
    dialled a number that is no channel, and the stray `3` moved every room.

    Nothing was lost and nothing was slow: the window was armed at the PRESS, so it charged a
    person for however long their thumb rested on the key. Held 0.35 s, a 0.65 s press-to-press gap
    is 0.3 s of idle time. Armed at the RELEASE, as it is now (user, 2026-09-21), the same pressing
    is comfortably one number at a 0.5 s window - and this test uses exactly that timing, so it
    fails the moment the window goes back to being armed at the press.
    """
    options = _options(world, tmp_path, seed=True, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="1113", name="Book Three", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1113"),
            )
        ),
    )
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        for preset_id in (1, 1, 1, 3):
            await _press_preset_as_a_slave(world.studio, STUDIO_ID, preset_id)
            # 0.3 s of thinking between one key coming up and the next going down, which with the
            # 0.35 s hold above is the 0.65 s between presses that the flat measured.
            await asyncio.sleep(0.3)

        await eventually(lambda: any("dialled 1113" in line for line in logs), "the four presses were one number")
        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=1113"), "and the house moved to that channel"
        )
        assert not [line for line in logs if "dialled 111:" in line], "it was never read as a three-digit number"


async def test_a_box_waking_into_a_playing_zone_joins_it_rather_than_choosing_for_the_house(
    world: World, tmp_path: Path
) -> None:
    """A wake and a press are the same frames, so the house decides which by what it is doing.

    The design says a waking box joins the running channel (Phase 1, Membership), and the user
    settled the rest on 2026-09-07: a box out of standby chooses only while nothing is playing.
    Otherwise POWER in one room would move every other room to whatever that box last had.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=1"), "the house is playing the lowest channel"
        )

        await _wake_on_preset(world.hallway, HALLWAY_ID, 2)

        await eventually(lambda: any("woke on 2" in line for line in logs), "it read the wake as a wake")
        await eventually(lambda: len(joins(world.hallway)) == 1, "and took the box into the zone anyway")
        assert _playing(service).endswith("?c=1"), "and left the channel where the house had it"


async def test_a_box_waking_into_a_quiet_house_chooses_the_channel_it_names(world: World, tmp_path: Path) -> None:
    """The other half of that rule: with nothing playing, the box somebody switched on decides.

    It is the box they are standing at, and it is the only one saying anything, so what it names
    is what the house should come up on - the same reason the channel list is seeded from it.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _wake_on_preset(world.studio, STUDIO_ID, 12)

        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=12"), "the house came up on what the box named"
        )
    assert not any("woke on" in line for line in logs), "and nothing was refused as a wake"


async def test_a_dialled_channel_survives_a_restart(world: World, tmp_path: Path) -> None:
    """What was dialled is what a restart comes back on, which is what the state file is for."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")

    await eventually(lambda: _state_of(options).channel == "12", "it was written down")

    async with _running(options, logs) as second:
        # NOT _both_wake: the boxes already carry a join from the first run, so a check that only
        # counts joins is already satisfied and would assert on the run that has just ended.
        before = len(joins(world.studio))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) > before, "the studio was taken in by the NEW run")
        assert _playing(second).endswith("?c=12"), "and it comes back on it"


async def test_a_press_on_one_box_does_not_join_the_number_another_box_is_dialling(
    world: World, tmp_path: Path
) -> None:
    """Two people at two boxes are two numbers, not one interleaved one."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)

        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.hallway, HALLWAY_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the studio dialled 12")

    assert not any("11" in line and "dial" in line for line in logs), "the two boxes never merged into 11"


async def test_next_steps_one_channel_and_counts_only_the_press(world: World, tmp_path: Path) -> None:
    """One press of next is ONE step, although the key arrives twice.

    Measured 2026-09-06: every key arrives as press AND release, 365 to 444 ms apart. That gap is
    INSIDE the dialling window, so a release counted as a press is not one step too many - it is a
    second step collected into the same jump, and one press would move two channels.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")

        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.RELEASE)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "one press stepped one channel")

        assert not any("+2" in line for line in logs), "the release was not counted as a second press"


async def test_next_wraps_round_the_end_of_the_list(world: World, tmp_path: Path) -> None:
    """A listener can never get stuck at an end, so the two-channel list wraps back to the first."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "it stepped to the second channel")
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "and wrapped back to the first")


# --- M2: a held thumb steers the rotation ---------------------------------------------------------


def _rotation_world(world: World, tmp_path: Path, *, numbers: tuple[str, ...]) -> ServiceOptions:
    """A list of dialable channels, so a skip has something to skip over."""
    options = _options(world, tmp_path, seed=True, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=tuple(
                Channel(number=number, name=f"C{number}", kind=ChannelKind.RADIO, url=f"{world.station_url}?c={number}")
                for number in numbers
            )
        ),
    )
    return options


async def test_thumbs_down_takes_the_playing_channel_out_of_the_rotation(world: World, tmp_path: Path) -> None:
    """It is written into the channel file, and nothing in the house sounds different for it."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")

        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: _channels_of(options).rotation_numbers() == ("12", "13"), "it was taken out")

        assert _playing(service).endswith("?c=1"), "and the zone is still on it"


async def test_a_single_thumbs_down_leaves_the_rotation_alone(world: World, tmp_path: Path) -> None:
    """The user's reason for the new gestures (2026-09-25): one stray touch took a channel out of what
    next and previous walk through, and nothing audible said so. A single tap now changes neither
    the rotation nor the group. Waited out past two windows, so a tap the service meant to read late
    would have acted by now."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: any("thumbed down once" in line for line in logs), "the tap was read")
        # A deliberate bare sleep: two windows, so a change read at the window has landed.
        await asyncio.sleep(2 * options.dial_window_s)

        assert _channels_of(options).rotation_numbers() == ("1", "12", "13"), "the rotation is as it was"
        assert STUDIO_IP in _slaves(service), "and the box is still in the zone"
    assert out_of_multiroom(options) == ()


async def test_a_double_thumb_acts_once_at_its_second_release(world: World, tmp_path: Path) -> None:
    """Every key arrives twice, 291 to 444 ms apart, and a double tap is two such pairs.

    The second RELEASE is what acts, so the second press alone must do nothing; setting a flag twice
    would hide either mistake, and the log does not, so the count of what it said is what this
    asserts."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await _tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await _forward_key(STUDIO_IP, KeyName.THUMBS_DOWN, KeyState.PRESS)
        await asyncio.sleep(0.2)
        assert out_of_multiroom(options) == (), "the second press changed nothing"

        await _forward_key(STUDIO_IP, KeyName.THUMBS_DOWN, KeyState.RELEASE)
        await eventually(lambda: out_of_multiroom(options) == (STUDIO_ID,), "and its release took the box out")
        await asyncio.sleep(0.2)

    assert len([line for line in logs if "out of multiroom, on its own" in line]) == 1, "exactly once"
    assert _channels_of(options).rotation_numbers() == ("1", "12", "13"), "and the rotation was left alone"


async def test_next_skips_a_channel_a_thumbs_down_took_out(world: World, tmp_path: Path) -> None:
    """The listener is ON the channel they took out, which is where a thumbs down leaves them."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "it stepped to the second channel")

        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: _channels_of(options).rotation_numbers() == ("1", "13"), "12 was taken out")

        await _forward_key(STUDIO_IP, KeyName.PREV_TRACK, KeyState.PRESS)
        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=1"), "previous from it went to the one before"
        )
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=13"), "and next skipped over it")


async def test_thumbs_up_puts_the_channel_back_into_the_rotation(world: World, tmp_path: Path) -> None:
    """Dialling the number and thumbing up is the way back, with no editor and no restart."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: _channels_of(options).rotation_numbers() == ("12", "13"), "it was taken out")

        await _hold_key(STUDIO_IP, KeyName.THUMBS_UP)
        await eventually(lambda: _channels_of(options).rotation_numbers() == ("1", "12", "13"), "and put back")


async def test_thumbs_down_on_the_last_channel_in_the_rotation_is_refused(world: World, tmp_path: Path) -> None:
    """An empty rotation would leave next and previous dead from every channel, which reads as
    the buttons being broken rather than as something somebody did."""
    options = _rotation_world(world, tmp_path, numbers=("1",))
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: any("last channel" in line for line in logs), "it said why it would not")

        assert _channels_of(options).rotation_numbers() == ("1",), "and left the list alone"


# --- M2: one room out of the group, by double-tapping a thumb on it -------------------------------


async def test_double_tapping_thumbs_down_takes_that_box_out_and_leaves_it_playing(
    world: World, tmp_path: Path
) -> None:
    """The room steps out of the group and keeps its music.

    Both halves matter and neither is enough. It is let go of the zone, which is what was asked
    for, AND it is handed the channel it was hearing on its own face - because a gesture that
    takes a room out of the group and silences it would read as having broken the speaker.

    What is asserted is what the BOX did, because that is what was wrong in the flat on 2026-09-24:
    the service dropped the box from its books and sent it nothing, so it stayed our slave and
    forwarded the ``/select`` back to us instead of playing it - the room kept the group's stream
    while every line in the journal said it had left (docs/measurements/2026-09-24-releasing-one-
    slave.md). A box is free only once it has been sent ``/removeZoneSlave``, and that has to
    reach it BEFORE the ``/select``.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert STUDIO_IP in _slaves(service), "it starts in the zone"
        assert world.studio.zone_master == MASTER_ID, "and the box itself says whose slave it is"

        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)

        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
        await eventually(lambda: world.studio.played != [], "and played a station of its own")
        assert _stream_of(world.studio.played[0]) == f"{world.station_url}?c=1", "the one it was on"
        assert world.studio.forwarded == [], "not one selection went back to the master"
        assert world.studio.zone_master is None, "it is nobody's slave any more"
        paths = world.studio.paths()
        assert paths.index("/removeZoneSlave") < paths.index("/select"), "released first, then given its station"
        released = world.studio.bodies_for("/removeZoneSlave")[0]
        assert f'master="{MASTER_ID}"' in released, "the release names our master"
        assert 'senderIsMaster="true"' in released
        assert f'<member ipaddress="{STUDIO_IP}">{STUDIO_ID}</member>' in released, "and the box it releases"
        assert HALLWAY_IP in _slaves(service), "and the rest of the house is untouched"
        assert world.hallway.bodies_for("/removeZoneSlave") == [], "which is sent nothing"
        assert _channels_of(options).rotation_numbers() == ("1", "12", "13"), "the rotation is not a hold's business"

    assert out_of_multiroom(options) == (STUDIO_ID,), "written down, so a restart cannot take it back"


async def test_our_own_select_coming_back_from_a_box_on_its_own_is_neither_a_press_nor_a_wake(
    world: World, tmp_path: Path
) -> None:
    """The ``/select`` that gives a released box its channel comes back as a press, and is not one.

    Measured 2026-09-24: a box outside the zone answers an API ``/select`` by naming the preset
    slot that holds the station and sending one touch - the shape of a person pressing that
    preset. Read as one, it dialled the same channel again, which sent the same ``/select`` again,
    every 0.65 s for 50 s in the flat. And because the release leaves the box asleep, that same
    echo is also the shape of a person SWITCHING IT ON, which is the way back into multiroom - so
    read as a press it would also undo the thumbs down that caused it.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    # As in the house, where channels 1 to 6 were seeded from the boxes' own presets: the channel
    # the box is handed IS one of its presets, so its echo names a dialable slot. With the slot
    # empty the echo names preset 0, which no number is made of, and the loop cannot happen.
    world.studio.presets[1] = _preset(f"{world.station_url}?c=1", "C1")
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: world.studio.echoes >= 1, "the studio echoed the station it was given")

        # The echo is a whole press only once the dialling window after it has passed, and the loop
        # needed one window more to send the next /select - so three windows is past both.
        await asyncio.sleep(3 * options.dial_window_s)

        assert len(world.studio.bodies_for("/select")) == 1, "one /select, not a loop of them"
        assert world.studio.echoes == 1
        assert STUDIO_IP not in _slaves(service), "and the echo did not take the box back in"
        assert len(joins(world.studio)) == 1

    assert out_of_multiroom(options) == (STUDIO_ID,), "nor count as the box being switched on again"


async def test_a_box_on_its_own_that_dials_one_of_its_presets_is_sent_that_channel_once(
    world: World, tmp_path: Path
) -> None:
    """A preset dialled at a box outside the zone is one ``/select``, not a loop of them.

    The flat's loop exactly (2026-09-24 14:05:57 to 14:06:48): an awake box outside the zone dials
    2, the service sends it channel 2, the box echoes that as preset 2 with one touch, the echo
    completes to 2 one window later, and the service sends channel 2 again - every 0.65 s until
    somebody pressed another digit into a number no channel has.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "2", "12"))
    world.studio.presets[1] = _preset(f"{world.station_url}?c=1", "C1")
    world.studio.presets[2] = _preset(f"{world.station_url}?c=2", "C2")
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: world.studio.echoes >= 1, "the studio is out and playing on its own")
        # Past the window its own echo would complete in, so the press below is the only one open.
        await asyncio.sleep(2 * options.dial_window_s)
        before = world.studio.echoes

        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: world.studio.echoes > before, "it was sent channel 2 and echoed it")
        await asyncio.sleep(3 * options.dial_window_s)

        channel_2 = [
            body for body in world.studio.bodies_for("/select") if _stream_in(body) == f"{world.station_url}?c=2"
        ]
        assert len(channel_2) == 1, f"one /select of channel 2, not {len(channel_2)}"
        assert _playing(service).endswith("?c=1"), "and the house stayed where it was"


async def test_an_mpd_channel_dialled_at_a_box_out_of_multiroom_is_refused(world: World, tmp_path: Path) -> None:
    """Backlog rank 183 (decision of the main session): refused, said, and nothing sent to the box.

    MPD has one output, which every MPD channel names: the box would get whatever the HOUSE hears
    under the dialled channel's name, and loading the dialled one would move the whole house.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _both_wake(world)
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: world.studio.echoes >= 1, "the studio is out and playing on its own")
            await asyncio.sleep(2 * options.dial_window_s)
            selects = len(world.studio.bodies_for("/select"))

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _said(logs, "an MPD channel plays for the whole house"), "the refusal")

            assert len(world.studio.bodies_for("/select")) == selects, "nothing was sent to the box"
            assert not [line for line in fake.seen if line.startswith("load ")], "and mpd was not loaded"
            assert _playing(service).endswith("?c=1"), "and the house stayed where it was"


async def test_an_mpd_number_refused_at_a_box_out_of_multiroom_leaves_its_pending_station_be(
    world: World, tmp_path: Path
) -> None:
    """Refused is no wish: one line, and the library station the box is still asking for plays."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []
        with serve_stations() as stations:
            stations.late_s = 4.0
            _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
            async with _running(options, logs, ports=_library_ports()) as service:
                await _both_wake(world)
                await _studio_out_of_multiroom(world, service)
                for digit in "2111":
                    await _press_preset(world.studio, STUDIO_ID, int(digit))
                    await asyncio.sleep(0.1)
                await eventually(lambda: "/late-mp3" in stations.asked, "the studio's library station is being asked")
                mark = len(logs)
                for digit in "12":
                    await _press_preset(world.studio, STUDIO_ID, int(digit))
                    await asyncio.sleep(0.1)
                await eventually(lambda: _said(logs, "an MPD channel plays for the whole house"), "the refusal")
                assert not _said(logs[mark:], "on its own"), "the control: the station was still being asked"
                assert len([line for line in logs[mark:] if "Hoerbuecher" in line]) == 1, logs[mark:]
                await eventually(lambda: _said(logs[mark:], "playing Station 1 on its own"), "2111 plays on the box")
                assert not _said(logs, "a later number came first")


async def test_a_box_that_was_switched_out_is_still_out_after_a_restart(world: World, tmp_path: Path) -> None:
    """A decision somebody made standing in the room, and nothing they can see records it.

    A restart that quietly took the box back would undo it without anybody pressing anything, and
    the room would start playing the house's channel again on its own.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")

    await eventually(lambda: out_of_multiroom(options) == (STUDIO_ID,), "it was written down")

    async with _running(options, logs) as second:
        # NOT _both_wake: the boxes carry a join from the first run, so a check that only counts
        # joins is already satisfied and would assert on the run that has just ended. Both are
        # woken, because a box left in STANDBY does not belong to a zone whatever the file says,
        # and a studio that was never awake would pass this test without the exclusion doing
        # anything at all.
        studio_joins, hallway_joins = len(joins(world.studio)), len(joins(world.hallway))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))

        # The studio's frame is queued FIRST and the queue is read by one worker, so the pass that
        # takes the hallway in has already seen the studio wake. Waiting on the hallway is
        # therefore a real barrier and not just a pause.
        await eventually(lambda: len(joins(world.hallway)) > hallway_joins, "the new run took the hallway in")
        assert believed(options) == (HALLWAY_ID,), "the studio is no part of the zone it rebuilt"
        assert len(joins(world.studio)) == studio_joins, "and it was never taken back in"
        assert STUDIO_IP not in _slaves(second)


async def test_a_box_that_is_out_of_multiroom_dials_for_itself_and_leaves_the_house_alone(
    world: World, tmp_path: Path
) -> None:
    """The point of stepping out: the room still reaches every channel in the list.

    Including the ones past the six a box can hold in its own presets, which is why the list is not
    six long. It arrives over the box's OWN notification socket - a preset press names its number
    there, which is how a waking box dials before it is in any zone - so this path does not depend
    on the box still forwarding anything to us.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
        await eventually(lambda: world.studio.bodies_for("/select") != [], "and got the house's channel")
        # Waited on what lands LAST: the release puts the box into standby and the /select wakes
        # it, and a press read before the box has said it is playing is a press at a box that is
        # asleep - which is the way back into multiroom, not a number dialled on its own.
        await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "and said it is playing again")
        on_its_own = len(world.studio.bodies_for("/select"))

        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 3)

        await eventually(lambda: len(world.studio.bodies_for("/select")) > on_its_own, "it dialled 13 for itself")
        assert _stream_in(world.studio.bodies_for("/select")[-1]) == f"{world.station_url}?c=13"
        assert _playing(service).endswith("?c=1"), "and the house is still on the channel it was on"

    assert _state_of(options).channel != "13", (
        "a box that is not in the zone must not move the number the zone comes back on"
    )


ORION_RELATIVE = "/station?data=eyJuYW1lIjoiT3Jpb24ifQ%3D%3D"
"""A channel as AfterTouch writes a preset: the base is left to whoever plays it."""


def _patient_locations(service_url: str, /, *, log: LogFn) -> OrionBase:
    """The production resolver with a registry deadline no test waits out: a held read stays held."""
    return OrionBase(service_url, log=log, timeout_s=60.0)


def _registry_reads_running() -> bool:
    """Whether a read of the bmx registry is still running anywhere on this loop."""
    return any(
        getattr(task.get_coro(), "__qualname__", "") == "OrionBase._base"
        for task in asyncio.all_tasks()
        if not task.done()
    )


def _orion_world(world: World, tmp_path: Path, *, relative: tuple[str, ...]) -> ServiceOptions:
    """Channels 1, 12 and 13, the ones named in ``relative`` written as a RELATIVE Orion location."""
    options = _options(world, tmp_path, seed=True, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=tuple(
                Channel(
                    number=number,
                    name=f"C{number}",
                    kind=ChannelKind.RADIO,
                    url=ORION_RELATIVE if number in relative else f"{world.station_url}?c={number}",
                )
                for number in ("1", "12", "13")
            )
        ),
    )
    return options


async def _out_of_multiroom_and_awake(world: World, service: ZoneService) -> None:
    """The studio double-tapped out of the group, released, handed its channel, and playing again."""
    await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
    await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
    await eventually(lambda: world.studio.bodies_for("/select") != [], "and got the house's channel")
    await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "and said it is playing again")


def _station_name(service: ZoneService) -> str | None:
    """The NAME of what the zone plays: a relative channel's playback url is the same for all of them."""
    master = service.master
    return master.station.name if master is not None and master.station is not None else None


async def test_a_relative_channel_reaches_every_box_absolute_from_the_run_s_first_station(
    world: World, tmp_path: Path
) -> None:
    """What a speaker is SENT is absolute only against a base the registry has already named.

    The service reads the registry in the background as it starts, so by the time a box is
    switched on the base is known, and the run's FIRST station already shows its slaves the
    absolute location. Before that read existed, building that first item was what started it,
    and every run began with its slaves shown the location as stored. The barrier is the read's
    own log line, never a station: that is the precondition the rule states, and in the house a
    person switches a box on seconds or hours after the start, not milliseconds.

    From then on each document a box is sent carries the absolute location too: the item of the
    next channel the zone plays, the ``/select`` that hands a released box its channel, and the
    ``/select`` of a number dialled on a box out of multiroom. One registry read serves the whole
    run, the zone's own fetch included.
    """
    station_base = world.station_url.removesuffix("/live")
    world.registry.bodies["/bmx/registry/v1/services"] = json.dumps(
        {"bmx_services": [{"id": {"name": "LOCAL_INTERNET_RADIO"}, "baseUrl": f"{station_base}/orion"}]}
    )
    absolute = f"{station_base}/orion{ORION_RELATIVE}"
    options = _orion_world(world, tmp_path, relative=("1", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(
            lambda: _said(logs, f"bmx registry names {RADIO} at {station_base}/orion"),
            "the start read the bmx registry without a station asking for it",
        )
        await _both_wake(world)
        await eventually(lambda: _station_name(service) == "C1", "the zone plays channel 1")
        # What a slave reads back from the master's own HTTP face: the item the zone is playing.
        first = await http_get(MASTER, "/now_playing")
        assert f'location="{absolute}"' in first, "the run's first station is shown to its slaves absolute"
        await eventually(
            lambda: any(f"GET /orion{ORION_RELATIVE} " in fetch for fetch in world.fetches),
            "the zone fetched it at the base the registry names",
        )

        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 3)
        await eventually(lambda: _station_name(service) == "C13", "the zone moved to channel 13")
        shown = await http_get(MASTER, "/now_playing")
        assert f'location="{absolute}"' in shown, "the next item the zone shows its slaves is absolute"

        await _out_of_multiroom_and_awake(world, service)
        assert world.studio.played[0] == absolute, "the released box was handed the absolute location"

        on_its_own = len(world.studio.bodies_for("/select"))
        await _press_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(world.studio.bodies_for("/select")) > on_its_own, "it dialled 1 for itself")
        assert world.studio.played[-1] == absolute, "and a number dialled on its own is sent absolute too"

    selections = [body for box in (world.studio, world.hallway) for body in box.bodies_for("/select")]
    assert selections, "the control: something was selected at all"
    assert not any(f'location="{ORION_RELATIVE}"' in body for body in selections), "no /select went out relative"
    stored = _channels_of(options).by_number("1")
    assert stored is not None
    assert stored.url == ORION_RELATIVE, "the channel list keeps the location as it was written"
    assert world.registry.paths.count("/bmx/registry/v1/services") == 1, "one registry read served them all"


async def test_a_relative_channel_is_sent_as_stored_when_the_registry_cannot_say(world: World, tmp_path: Path) -> None:
    """A box out of multiroom dials a relative channel while the registry names no Orion base.

    The ``/select`` carries the location exactly as the channel stores it, for the speaker to
    complete through its own registry. It must NOT carry the fallback base: that is a guess about
    the service's layout, built from ``[registry] url``, and the shipped value of that is the
    loopback - a box handed it asks ITSELF for the station, stays silent, and a box that stores
    it keeps it for good. Channel 1 is absolute so the zone itself needs no registry.
    """
    options = _orion_world(world, tmp_path, relative=("13",))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _out_of_multiroom_and_awake(world, service)
        on_its_own = len(world.studio.bodies_for("/select"))
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 3)
        await eventually(lambda: len(world.studio.bodies_for("/select")) > on_its_own, "it dialled 13 for itself")
        assert world.studio.played[-1] == ORION_RELATIVE, "sent as stored"
        await eventually(
            lambda: "/bmx/registry/v1/services" in world.registry.paths,
            "and the registry was asked, so a later document could be absolute had it answered",
        )

    selections = [body for box in (world.studio, world.hallway) for body in box.bodies_for("/select")]
    assert not any(ORION_FALLBACK_PATH in body for body in selections), "no box was handed the fallback base"
    assert any("as stored" in line for line in logs), "the log says the location went out as stored"


async def test_a_number_dialled_while_an_earlier_one_waits_on_the_registry_is_the_one_that_plays(
    world: World, tmp_path: Path
) -> None:
    """The later number wins, however long the registry keeps the earlier one's station waiting.

    Channel starts run as concurrent tasks and ``play`` takes its generation on entry, so a start
    that waited for anything BEFORE ``play`` - the registry, for the item the zone shows its slaves -
    let a number dialled after it reach ``play`` first and then lose to it: the house played 12
    while it recorded 13. The registry is held here from the start - the start's own read of it is
    what 12's fetch queues behind - until 13 plays, and released only then, which is exactly the
    order that inverted the two.
    """
    station_base = world.station_url.removesuffix("/live")
    world.registry.bodies["/bmx/registry/v1/services"] = json.dumps(
        {"bmx_services": [{"id": {"name": "LOCAL_INTERNET_RADIO"}, "baseUrl": f"{station_base}/orion"}]}
    )
    answer = asyncio.Event()
    world.registry.held["/bmx/registry/v1/services"] = answer
    options = _orion_world(world, tmp_path, relative=("12",))
    logs: list[str] = []
    # The read the start begins is the one 12's fetch queues behind, so it must outlast the whole
    # test rather than give up after the shipped two seconds and let 12 through on the fallback.
    ports = replace(build_production().zone_ports, open_locations=_patient_locations)

    try:
        async with _running(options, logs, ports=ports) as service:
            await _both_wake(world)
            await eventually(lambda: _station_name(service) == "C1", "the zone plays channel 1")

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _said(logs, "dialled 12: C12"), "12 was dialled")
            await eventually(
                lambda: "/bmx/registry/v1/services" in world.registry.paths, "and the registry is being read"
            )
            assert not _said(logs, "relative location ->"), "the control: 12's fetch is still waiting on it"
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 3)
            await eventually(lambda: _station_name(service) == "C13", "the later number plays")
            assert not answer.is_set(), "the control: 13 got there while the registry still held 12"

            answer.set()
            await eventually(
                lambda: _said(logs, "a newer select won, dropping C12"),
                "the earlier number gave up once the registry let it through",
                timeout=15.0,
            )
            assert _station_name(service) == "C13", "and the house still plays the later one"
    finally:
        answer.set()

    assert _state_of(options).channel == "13", "the number the house records is the one it plays"


async def test_stopping_the_service_ends_a_registry_read_still_waiting_on_an_answer(
    world: World, tmp_path: Path
) -> None:
    """A stop does not wait out the bmx registry, and leaves no read of it running behind it.

    The start reads the registry in the background, and a registry that took the connection and
    said nothing holds that read for as long as its deadline - which is stretched here past the
    test, so what ends the read can only be the stop. A read left behind would go on holding a
    connection to a neighbour after the service has gone.
    """
    answer = asyncio.Event()
    world.registry.held["/bmx/registry/v1/services"] = answer
    options = _options(world, tmp_path)
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_locations=_patient_locations)

    try:
        async with _running(options, logs, ports=ports):
            await eventually(
                lambda: "/bmx/registry/v1/services" in world.registry.paths, "the start is reading the registry"
            )
            assert _registry_reads_running(), "the control: the read is still waiting when the stop comes"
        assert not _registry_reads_running(), "a registry read outlived the service"
    finally:
        answer.set()


@pytest.mark.parametrize(
    "woken_on",
    [
        pytest.param(1, id="a-preset"),
        # The power key: a box switched on resumes whatever it had last and reports that as
        # preset 0, which is no digit - the second branch of the press, measured 2026-09-20.
        pytest.param(0, id="the-power-key"),
    ],
)
async def test_switching_a_box_that_is_out_back_on_brings_it_into_multiroom(
    world: World, tmp_path: Path, woken_on: int
) -> None:
    """The way back into multiroom is switching the box off and on again (user, 2026-09-24 14:20).

    Not the held thumbs up: a box that is really released reports a key only as an anonymous touch
    (measured 2026-09-24, Question 4), so it can never say which key was held. A wake it can say,
    and a box somebody switches on is a box somebody wants to hear the house.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: world.studio.echoes >= 1, "the studio is out and playing on its own")
        await asyncio.sleep(2 * options.dial_window_s)
        before = len(joins(world.studio))

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await _wake_on_preset(world.studio, STUDIO_ID, woken_on)

        await eventually(lambda: len(joins(world.studio)) > before, "switched on, it was taken back into the zone")
        assert STUDIO_IP in _slaves(service)

    assert out_of_multiroom(options) == (), "and the file does not hold it out any more"


async def test_double_tapping_thumbs_up_brings_back_a_box_the_release_did_not_reach(
    world: World, tmp_path: Path
) -> None:
    """A box the ``/removeZoneSlave`` never reached is still our slave, and still forwards its keys.

    That is the one case the held thumbs up still means anything for: a key reaches the master only
    as a ``/slaveMsg`` from a SLAVE, and a box that is really released sends none (measured
    2026-09-24). So the box here refuses the release, the way one dropping off the network does.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    world.studio.refuse = frozenset({"POST /removeZoneSlave"})
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: any("removeZoneSlave" in line and "failed" in line for line in logs), "the release")
        assert world.studio.zone_master == MASTER_ID, "so it is still our slave"
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
        before = len(joins(world.studio))

        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_UP)

        await eventually(lambda: len(joins(world.studio)) > before, "and was taken back into the zone")
        assert STUDIO_IP in _slaves(service)

    assert out_of_multiroom(options) == (), "and the file does not hold it out any more"


async def test_a_hold_is_the_rotation_and_a_double_tap_is_multiroom_on_the_same_key(
    world: World, tmp_path: Path
) -> None:
    """One key, several gestures, told apart by how long it is down and how soon it comes again.

    The pair that matters: a hold must not take the box out of the zone, and a double tap must not
    touch the rotation. Getting either wrong is invisible in a test that only ever sends one of them.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)

        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: _channels_of(options).rotation_numbers() == ("12", "13"), "the hold was the rotation")
        assert STUDIO_IP in _slaves(service), "and left the box in the zone"
        assert out_of_multiroom(options) == ()

        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the double tap was multiroom")
        assert _channels_of(options).rotation_numbers() == ("12", "13"), "and left the rotation alone"


# --- House volume: a thumb tapped once, then volume (OPEN-WORK rank 191, user 2026-09-25) -------


def _faded_back(box: FakeSpeaker, level: int) -> bool:
    """Whether a join turned this box down and has since put it back at ``level``."""
    return 0 in box.volumes and box.volumes[-1] == level


def _a_house_volume_write_is_running() -> bool:
    """While one runs, the next step starts from what it wrote whatever the box has reported."""
    return any(task.get_name().startswith("house volume ") for task in asyncio.all_tasks())


def owed_volume(options: ServiceOptions) -> dict[str, int]:
    """What the state file says each box is owed, read the way a restart reads it."""
    return _state_of(options).owed_volume


async def test_a_tapped_thumbs_up_then_volume_moves_every_box_in_the_zone_by_the_same_step(
    world: World, tmp_path: Path
) -> None:
    """The user's rule of 2026-09-24: +2 at the studio is +2 in the hallway, from the hallway's own
    level, so a quieter room stays quieter. The remote cannot send two keys at once (measured the same
    evening), so the thumb comes first and the studio's own volume REPORTS are the steps. Since
    2026-09-25 the thumb is TAPPED once; holding it is multiroom and nothing else.

    The first turn happens with no thumb held and must move nobody: it is the studio's own room. It
    is also the barrier for the rest - the reports that follow the thumb are read after it, in order,
    so a hallway that ends two steps up and not three proves the first one was left alone.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20

    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        studio_writes = len(world.studio.volumes)

        await world.studio.turn_the_knob(33)

        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(35)
        await world.studio.turn_the_knob(37)
        await eventually(lambda: world.hallway.volume == 24, "the hallway moved by the two steps after the thumb")

        assert world.hallway.volumes[-2:] == [22, 24], "one write per step, each from where the last one left it"
        assert len(world.studio.volumes) == studio_writes, "the box the person turned is never written"
        assert world.console.requests == [], "and the Lifestyle console is never called"
        assert STUDIO_IP in _slaves(service), "a tapped thumbs up on a box in the zone leaves it there"
        assert out_of_multiroom(options) == ()


async def _hallway_after(world: World, gesture: Callable[[], Awaitable[None]]) -> int:
    """Turn the studio 30 -> 35 right after ``gesture``, then 35 -> 37 after a single thumbs up tap,
    and answer where the hallway (at 20) ends up.

    The second turn is the barrier and the control at once: it IS a house step, so the hallway moves
    and the wait ends on something that happened rather than on a guessed sleep, and the reports are
    read in order, so a hallway at 22 says the first turn moved nobody while 27 says it moved the
    house. A turn BACK would be no barrier at all: inside the same window it would undo the step it
    was meant to reveal.
    """
    await gesture()
    await world.studio.turn_the_knob(35)
    await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
    await world.studio.turn_the_knob(37)
    await eventually(lambda: world.hallway.volume != 20, "the control turn after a single tap moved the hallway")
    return world.hallway.volume


async def test_a_tapped_thumbs_down_also_hands_the_box_the_house_volume(world: World, tmp_path: Path) -> None:
    """Either thumb, tapped once, is the house volume (user, 2026-09-25): a single tap no longer
    touches the rotation, so both keys are free for it. Only the first turn after it counts; the
    turn back is inside the renewed window and moves the hallway back with it."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20

    async with _running(options, logs):
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        await _tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await world.studio.turn_the_knob(35)
        await eventually(lambda: world.hallway.volume == 25, "the hallway moved with the studio")


async def test_a_held_thumbs_up_on_a_box_in_the_zone_hands_it_no_house_volume(world: World, tmp_path: Path) -> None:
    """A hold is the rotation and only the rotation (user, 2026-09-25), so the volume keys after it
    stay that room's own."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20

    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        hallway = await _hallway_after(world, lambda: _hold_key(STUDIO_IP, KeyName.THUMBS_UP))

        assert hallway == 22, "only the turn after the single tap moved the hallway"
        assert any("held THUMBS_UP" in line for line in logs), "and it was read as the hold it was"
        assert STUDIO_IP in _slaves(service)


async def test_a_double_tap_leaves_the_volume_keys_to_the_room(world: World, tmp_path: Path) -> None:
    """A double tap BEGINS as a single tap, which hands the box the house volume at once rather than
    after a wait. The second tap takes it back, so a room that changes the rotation and then turns
    its own knob moves nobody else."""
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []
    world.hallway.volume = 20

    async with _running(options, logs):
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        hallway = await _hallway_after(world, lambda: _double_tap_key(STUDIO_IP, KeyName.THUMBS_UP))

        assert hallway == 22, "only the turn after the single tap moved the hallway"
        assert any("thumbed up twice" in line for line in logs), "and the double tap was read as one"


async def test_a_box_that_was_off_takes_the_step_it_missed_when_it_joins(world: World, tmp_path: Path) -> None:
    """A box in standby is never written - that could wake it - so it is OWED the step, across a
    restart, and its join fades it back up to its own level plus what it missed."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")

        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(35)
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: 5}, "the hallway is owed the step")
        assert world.hallway.volumes == [], "a box that is off is never written"

    async with _running(options, logs):
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 25), "the hallway joined at its level plus the step")
        assert owed_volume(options) == {}, "and owes nothing any more"


async def test_a_box_that_was_off_takes_only_what_the_others_kept_of_the_steps(world: World, tmp_path: Path) -> None:
    """Backlog rank 319: the house up by 20 at the one box playing, then that box alone down by 14.

    The hallway missed 20 and joined 20 louder than before, at a level nobody had left the house at.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 14
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, 30) and _box_is_quiet(options, world.studio), "joined and quiet"
        )
        for level in (40, 50):
            assert service.turn(10, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the house at {level}")
        for level in (43, 36):
            service.speaker_turn(STUDIO_ID, -7, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the studio alone at {level}")
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: 20}, "what it missed is kept as it was")

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 20), "the six the studio kept")
        assert _said(logs, "missed +20 of house volume while it was off, of which the others kept +6: 14 to 20"), logs
        assert max(world.hallway.volumes) == 20, "and never louder on the way"


async def test_a_box_that_was_off_counts_the_step_the_turned_box_made_itself(world: World, tmp_path: Path) -> None:
    """The step came from the studio's own knob, so the studio stands five up when the step is booked."""
    options = _options(world, tmp_path)
    world.hallway.volume = 20
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, 30) and _box_is_quiet(options, world.studio), "joined and quiet"
        )
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(35)
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: 5}, "the hallway is owed the step")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 25), "all five of it")
        assert STUDIO_IP in _slaves(service)


async def test_steps_a_box_made_itself_are_taken_back_when_it_is_turned_back_alone(
    world: World, tmp_path: Path
) -> None:
    """Twice up by five at the studio's own knob, then down by ten on the page: nothing is left of it."""
    options = _options(world, tmp_path)
    world.hallway.volume = 20
    async with _running(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        for level, owed in ((35, 5), (40, 10)):
            await world.studio.turn_the_knob(level)
            await eventually(lambda owed=owed: owed_volume(options) == {HALLWAY_ID: owed}, f"{owed} owed")
        service.speaker_turn(STUDIO_ID, -10, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 30, "the studio alone back at 30")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 20


async def test_a_step_missed_after_a_box_took_its_others_is_measured_afresh(world: World, tmp_path: Path) -> None:
    """Owed again after a join, the hallway is compared with where the studio stood before THIS step."""
    options = _options(world, tmp_path)
    world.hallway.volume = 14
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, 30) and _box_is_quiet(options, world.studio), "joined and quiet"
        )
        assert service.turn(10, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 40, "the house is up")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.hallway, 24) and _box_is_quiet(options, world.hallway), "and the hallway with it"
        )
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: _slaves(service) == (STUDIO_IP,), "the hallway is off")
        for level in (33, 26):
            service.speaker_turn(STUDIO_ID, -7, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the studio alone at {level}")

        assert service.turn(10, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 36, "up again")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 34), "the studio kept all of this one")


async def _comes_in(options: ServiceOptions, box: FakeSpeaker, device_id: str) -> int:
    """Switch one box on, and answer the level it is left at once it is in and its fade has ended."""
    box.volumes.clear()
    await box.notify(now_playing_frame(device_id=device_id, source=RADIO))
    await eventually(
        lambda: 0 in box.volumes and box.volume > 0 and _box_is_quiet(options, box), f"{device_id} joined and quiet"
    )
    return box.volume


@pytest.mark.parametrize(("sign", "off_at", "joins_at"), [(+1, 14, 39), (-1, 50, 25)], ids=["up", "down"])
async def test_a_box_that_joined_after_the_first_missed_step_counts_too(
    world: World, tmp_path: Path, sign: int, off_at: int, joins_at: int
) -> None:
    """The studio heard the first five and went off; the console heard all 25 and kept them."""
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,))
    world.hallway.volume, world.console.volume = off_at, 50
    async with _running(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        assert service.turn(5 * sign, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 30 + 5 * sign, "the first step")
        assert await _comes_in(options, world.console, CONSOLE_ID) == 50 + 5 * sign
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await eventually(lambda: _slaves(service) == (CONSOLE_IP,), "the studio is off")
        for level in (50 + 15 * sign, 50 + 25 * sign):
            assert service.turn(10 * sign, asked_by=PEER)
            await eventually(lambda level=level: world.console.volume == level, f"the console at {level}")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == joins_at


async def test_steps_after_a_restart_are_compared_like_any_others(world: World, tmp_path: Path) -> None:
    """One step owed from before the restart counts in full; the fifty after it were all taken back."""
    options = _options(world, tmp_path)
    world.studio.volume, world.hallway.volume = 31, 14
    _save_state(options, ZoneState(owed_volume={HALLWAY_ID: 1}))
    async with _running(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 31
        for level in range(41, 82, 10):
            assert service.turn(10, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the house at {level}")
        for level in range(71, 30, -10):
            service.speaker_turn(STUDIO_ID, -10, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the studio alone at {level}")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 15


@pytest.mark.parametrize(("stands", "step", "stops"), [(5, -10, 0), (95, 10, 100)])
async def test_a_step_cut_off_at_the_end_of_the_scale_is_missed_whole(
    world: World, tmp_path: Path, stands: int, step: int, stops: int
) -> None:
    """The studio could go only half the way; nobody turned it back, so the hallway takes the whole step."""
    options = _options(world, tmp_path)
    world.studio.volume, world.hallway.volume = stands, 30
    async with _running(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == stands
        assert service.turn(step, asked_by=PEER)
        await eventually(lambda: world.studio.volume == stops, f"the studio at {stops}")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 30 + step


@pytest.mark.parametrize(("turned_back", "joins_at"), [(("studio",), 34), (("studio", "console"), 14)])
async def test_the_steps_are_taken_back_only_when_every_box_that_heard_them_was_turned_back(
    world: World, tmp_path: Path, turned_back: tuple[str, ...], joins_at: int
) -> None:
    """The console took the twenty as it joined, and no step was made after that."""
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,))
    world.hallway.volume, world.console.volume = 14, 50
    boxes = {"studio": (world.studio, STUDIO_ID), "console": (world.console, CONSOLE_ID)}
    async with _running(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        for level in (40, 50):
            assert service.turn(10, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"the house at {level}")
        assert await _comes_in(options, world.console, CONSOLE_ID) == 70
        for box, device_id in (boxes[name] for name in turned_back):
            alone = box.volume - 20
            service.speaker_turn(device_id, -20, asked_by=PEER)
            await eventually(lambda box=box, alone=alone: box.volume == alone, f"{device_id} alone at {alone}")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == joins_at


async def _up_with_the_house_and_down_alone(service: ZoneService, box: FakeSpeaker, device_id: str) -> None:
    """The house up by ten four times from the page, and this box alone down again as often."""
    stood = box.volume
    for level in range(stood + 10, stood + 41, 10):
        assert service.turn(10, asked_by=PEER)
        await eventually(lambda level=level: box.volume == level, f"the house at {level}")
    for level in range(stood + 30, stood - 1, -10):
        service.speaker_turn(device_id, -10, asked_by=PEER)
        await eventually(lambda level=level: box.volume == level, f"{device_id} alone at {level}")


@pytest.mark.parametrize("comes_back", [False, True], ids=["gone", "back"])
async def test_a_box_that_heard_the_steps_counts_though_its_channel_was_lost(
    world: World, tmp_path: Path, comes_back: bool
) -> None:
    """The studio took back all forty but the six its own knob gave it, and went off; then nobody could hear it."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 14
    async with _running_counted(options, logs) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await _up_with_the_house_and_down_alone(service, world.studio, STUDIO_ID)
        await eventually(lambda: _box_is_quiet(options, world.studio), "every write to the studio is done")
        await world.studio.turn_the_knob(36)
        await eventually(lambda: service.level_known(STUDIO_ID) == 36, "and somebody turned it up by six")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await eventually(lambda: _slaves(service) == (), "the studio is off")
        await world.studio.cut_the_channel()
        await eventually(lambda: not service.can_hear(STUDIO_ID), "nobody hears the studio")
        if comes_back:
            await world.studio.mend_the_channel()
            await eventually(lambda: service.can_hear(STUDIO_ID), "the studio is heard again")
        assert service.level_known(STUDIO_ID) is None, "and nobody knows its level now"

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 20
    assert _said(logs, "missed +40 of house volume while it was off, of which the others kept +6: 14 to 20"), logs


async def test_steps_made_while_a_playing_box_is_not_heard_are_compared_too(world: World, tmp_path: Path) -> None:
    """The page moves a box whose channel is down like any other: up by forty, and thirty of them back alone."""
    options = _options(world, tmp_path)
    world.hallway.volume = 14
    async with _running_counted(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await world.studio.cut_the_channel()
        await eventually(lambda: not service.can_hear(STUDIO_ID), "nobody hears the studio")
        await _up_with_the_house_and_down_alone(service, world.studio, STUDIO_ID)
        service.speaker_turn(STUDIO_ID, 10, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 40, "ten of the forty are left")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 24


async def test_a_step_never_starts_from_a_level_from_before_the_channel_was_lost(world: World, tmp_path: Path) -> None:
    """Turned by hand to 50 while nobody heard it: the house step asks the box, and goes on from there."""
    options = _options(world, tmp_path)
    async with _running_counted(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await world.studio.cut_the_channel()
        await eventually(lambda: not service.can_hear(STUDIO_ID), "nobody hears the studio")
        world.studio.volume = 50
        assert service.turn(10, asked_by=PEER)
        await eventually(lambda: world.studio.volume != 50, "the house stepped")
        assert world.studio.volume == 60


async def _up_back_alone_and_down(service: ZoneService, box: FakeSpeaker, device_id: str) -> None:
    """The house up by twenty, this box alone down again by as much, and the house down by twenty."""
    stood = box.volume
    assert service.turn(20, asked_by=PEER)
    await eventually(lambda: box.volume == stood + 20, "the house is up")
    service.speaker_turn(device_id, -20, asked_by=PEER)
    await eventually(lambda: box.volume == stood, "the box alone is back")
    assert service.turn(-20, asked_by=PEER)
    await eventually(lambda: box.volume == stood - 20, "the house is down")


@pytest.mark.parametrize("unheard", [False, True], ids=["heard", "channel lost"])
async def test_a_step_taken_back_by_hand_does_not_cancel_the_next_one_the_other_way(
    world: World, tmp_path: Path, unheard: bool
) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 40
    async with _running_counted(options, logs) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await _up_back_alone_and_down(service, world.studio, STUDIO_ID)
        if unheard:
            await world.studio.cut_the_channel()
            await eventually(lambda: not service.can_hear(STUDIO_ID), "nobody hears the studio")

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 20
    assert _said(logs, "missed +0 of house volume while it was off, and the others kept -20 of its steps: 40 to 20")


async def test_a_box_that_could_not_be_turned_down_takes_the_steps_at_its_next_join(
    world: World, tmp_path: Path
) -> None:
    """They add up to nothing, so what is owed does not say that there are any."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 40
    world.hallway.refuse = frozenset({"POST /volume"})
    async with _running(options, logs) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await _up_back_alone_and_down(service, world.studio, STUDIO_ID)
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _said(logs, "Bose Hallway: could not be turned down"), "the mute failed")
        await eventually(lambda: set(_slaves(service)) == {STUDIO_IP, HALLWAY_IP}, "and it joined as it is")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: _slaves(service) == (STUDIO_IP,), "the hallway is off again")
        world.hallway.refuse = frozenset()

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 20


async def test_of_two_boxes_joining_at_once_the_one_not_turned_down_is_not_owed_what_was_taken_back(
    world: World, tmp_path: Path
) -> None:
    """The console joins while the hallway's mute is still out, and then that mute fails."""
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,))
    logs: list[str] = []
    world.hallway.volume, world.console.volume = 14, 14
    async with _running_counted(options, logs) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await _up_with_the_house_and_down_alone(service, world.studio, STUDIO_ID)
        world.hallway.refuse = frozenset({"POST /volume"})
        world.hallway.slow["POST /volume"] = 0.5
        service.passes_held = asyncio.Event()
        for box, device_id in ((world.hallway, HALLWAY_ID), (world.console, CONSOLE_ID)):
            await box.notify(now_playing_frame(device_id=device_id, source=RADIO))
        await eventually(
            lambda: all(service.policy.last_source(box) == RADIO for box in (HALLWAY_ID, CONSOLE_ID)), "both are on"
        )
        service.passes_held.set()
        await eventually(lambda: _said(logs, "Bose Hallway: could not be turned down"), "the mute failed")
        assert world.console.volumes, "and the console was turned down before that"
        await eventually(lambda: set(_slaves(service)) == {STUDIO_IP, HALLWAY_IP, CONSOLE_IP}, "both joined")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: HALLWAY_IP not in _slaves(service), "the hallway is off again")
        world.hallway.refuse = frozenset()
        world.hallway.slow.clear()

        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 14


async def test_a_step_counts_for_a_box_that_joins_while_the_unheard_one_is_asked_its_level(
    world: World, tmp_path: Path
) -> None:
    """Nobody turned the studio back: its step is only waiting for the answer to where it stands."""
    options = _options(world, tmp_path)
    world.hallway.volume = 14
    async with _running_counted(options, []) as service:
        assert await _comes_in(options, world.studio, STUDIO_ID) == 30
        await world.studio.cut_the_channel()
        await eventually(lambda: not service.can_hear(STUDIO_ID), "nobody hears the studio")
        asked = _asked_its_volume(world.studio)
        answered = world.studio.held["/volume"] = asyncio.Event()
        assert service.turn(10, asked_by=PEER)
        await eventually(lambda: _asked_its_volume(world.studio) == asked + 1, "the studio is being asked")

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 24), "the hallway joined with the step it missed")
        assert world.studio.volume == 30, "and the studio had not answered until then"
        answered.set()
        await eventually(lambda: world.studio.volume == 40, "the studio takes the step as well")


async def test_steps_nobody_can_compare_count_in_full_and_the_log_says_so(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 14
    _save_state(options, ZoneState(owed_volume={HALLWAY_ID: 10}))
    async with _running(options, logs):
        assert await _comes_in(options, world.hallway, HALLWAY_ID) == 24
    assert _said(
        logs,
        "missed +10 of house volume while it was off, counted in full because it is not known "
        "what the others kept of it: 14 to 24",
    ), logs


async def test_a_box_owed_below_zero_joins_silent_and_is_not_faded(world: World, tmp_path: Path) -> None:
    """The house was turned right down while this box was off. It joins at zero, where the house is,
    rather than at a level it could not have been stepped to."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20
    _save_state(options, ZoneState(owed_volume={HALLWAY_ID: -30}))

    async with _running(options, logs):
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway joined")
        await eventually(lambda: owed_volume(options) == {}, "what it owed was taken")
        await asyncio.sleep(MUTE_HOLD_S + FADE_DEFAULT_S + 0.3)

        assert world.hallway.volumes == [0], "turned down once and never faded back up"


async def test_a_box_still_fading_in_ends_at_the_level_the_house_moved_it_to(world: World, tmp_path: Path) -> None:
    """A step that lands while a box is fading in moves the fade's TARGET rather than writing over
    the fade. The level it was fading to is then never written at all, which is what separates this
    from a fade that finished first and a write that followed it."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20
    world.hallway.slow["POST /volume"] = 0.15

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway joined and is fading in")

        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(35)
        await eventually(lambda: _faded_back(world.hallway, 25), "the fade ended at the moved level")

        assert 20 not in world.hallway.volumes, "the level it was fading to before the step was never written"
        assert world.hallway.volumes[-2] > 20, (
            "and the climb itself was aimed at the moved level, not a jump at the end"
        )


async def test_a_box_fading_in_does_not_step_the_house_with_the_levels_we_set_it_to(
    world: World, tmp_path: Path
) -> None:
    """A box somebody just switched on is faded up by US, and it reports every level we set. With
    its thumbs up tapped in that moment, those reports must not come back as steps nobody made."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.slow["POST /volume"] = 0.15

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        studio_writes = len(world.studio.volumes)
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway joined and is fading in")

        await _tap_key(HALLWAY_IP, KeyName.THUMBS_UP)
        await eventually(lambda: _faded_back(world.hallway, 30), "the hallway's fade finished")

        assert len(world.studio.volumes) == studio_writes, "the fade of one box moved no other box"


# --- M2: calibrating the dialling window on the person who dials ---------------------------------


async def _gesture(from_ip: str) -> None:
    """Next, previous, next, previous - the four presses that start a calibration.

    Alternating, so they sum to zero steps and nothing plays differently. Four TAPS rather than
    four presses: a person performing this lets go of each key, and since the gesture rule reads a
    key still down at the hold threshold as a HOLD, four presses with no releases are four held keys and
    not a gesture at all. That is not a quirk of the test - it is what the house would do to
    somebody who leant on the button - and the helper has to press the way a person does.
    """
    for key in (KeyName.NEXT_TRACK, KeyName.PREV_TRACK, KeyName.NEXT_TRACK, KeyName.PREV_TRACK):
        await _tap_key(from_ip, key)


async def test_the_gesture_starts_a_calibration_and_changes_no_channel(world: World, tmp_path: Path) -> None:
    """The whole point of this shape: it can be performed in the room without interrupting anyone."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")

        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration" in line for line in logs), "it said a calibration began")
        await asyncio.sleep(1.0)  # two dialling windows: long enough for a stray jump to have acted

        assert _playing(service).endswith("?c=1"), "and the zone is still where it was"


async def test_a_digit_during_a_calibration_is_a_sample_rather_than_a_channel(world: World, tmp_path: Path) -> None:
    """The presses being measured must not dial, or the measurement would change the house."""
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration" in line for line in logs), "the calibration began")

        for n in range(5):
            await _press_preset(world.studio, STUDIO_ID, 1 + n % 2)
            await asyncio.sleep(0.3)
        await eventually(
            lambda: any("the window becomes" in line for line in logs), "it read what was pressed", timeout=12.0
        )

        assert _playing(service).endswith("?c=1"), "and nothing was dialled"

    assert not any("dialled" in line for line in logs), "the digits never reached the dialler"
    # Compared with what the calibration SAID, not with a fixed number: the window is measured on
    # the real gaps between the presses, and a slow machine stretches them (0.6 s, not 0.5 s, on
    # one starved cpu). What this test claims is that the measurement is the value stored.
    said = next(line for line in logs if "the window becomes" in line)
    measured = float(said.rsplit("the window becomes ", 1)[1].split(" s")[0])
    written = float(_preferences_of(options)["dialling.window_s"])
    assert written == pytest.approx(measured, abs=0.05), "and what it measured was written down"


async def test_a_key_a_calibration_swallows_is_said_by_name(world: World, tmp_path: Path) -> None:
    """Silence is right for the calibration and wrong for the person pressing.

    Measured 2026-09-20 at 22:37: two held thumbs fell into a running calibration, did nothing and
    were mentioned nowhere, so whoever stood in the room had no way to know why and kept pressing.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration started" in line for line in logs), "the calibration began")

        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await eventually(
            lambda: any("THUMBS_UP does nothing while a calibration runs" in line for line in logs),
            "the swallowed key was said by name",
        )


async def test_a_calibrated_window_is_what_a_restart_dials_with(world: World, tmp_path: Path) -> None:
    """It outlives the run that measured it, which is the only reason to write it down.

    Proved by DIALLING with it rather than by the line the start writes. That line is written
    straight from the stored preference, so it says the window was read whether or not anything dials
    with it: the version of this that asserted the line alone stayed green with the assignment to
    the dialler deleted, and nothing else in the suite covered it.

    The two presses are 0.9 s apart, which is longer than the option this run was given and
    shorter than what the database remembers. On the calibrated 1.5 s they are one number, 12, which
    is a channel this house has; on the option's 0.5 s they are the numbers 1 and 2, and 2 is no
    channel at all, so the zone would sit where it started.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="1", members=()))
    _calibrated(options, {PreferenceName.WINDOW: 1.5})
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: any("1.5" in line and "window" in line for line in logs), "it started on 1.5 s")
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        await _press_preset(world.studio, STUDIO_ID, 1)
        await asyncio.sleep(0.9)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=12"),
            "the two presses were read as one number, which only the calibrated window makes them",
        )


async def _press_for(from_ip: str, key: str, *, seconds: float) -> None:
    """A key held down for exactly ``seconds`` and let go, in real time."""
    await _forward_key(from_ip, key, KeyState.PRESS)
    await asyncio.sleep(seconds)
    await _forward_key(from_ip, key, KeyState.RELEASE)


async def test_a_tap_slower_than_the_dialling_window_is_still_a_tap(world: World, tmp_path: Path) -> None:
    """OPEN-WORK rank 188: the window and the hold threshold are two numbers (user, 2026-09-24).

    The window measures the pause BETWEEN two keys and the threshold how long ONE key is down. With
    one number for both, the 685 ms this house's hand held an ordinary tap on 2026-09-21 was read as
    a hold against a 0.6 s window. Here the window is 0.5 s and the thumb is down 0.75 s, twice:
    under the old rule two holds, which take the playing channel out of the rotation; under the
    default threshold of 1.0 s a double tap, which takes the box out of multiroom. The box leaving
    is the positive half - asserting only that the rotation stayed put would pass for a press nobody
    read at all.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    assert options.dial_window_s == pytest.approx(0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")

        await _press_for(STUDIO_IP, KeyName.THUMBS_DOWN, seconds=0.75)
        await _press_for(STUDIO_IP, KeyName.THUMBS_DOWN, seconds=0.75)
        await eventually(lambda: out_of_multiroom(options) == (STUDIO_ID,), "it was read as a double tap")
        await eventually(lambda: STUDIO_IP not in _slaves(service), "and the box left the zone")

    assert _channels_of(options).rotation_numbers() == ("1", "12", "13"), "the rotation was left alone"


async def test_a_calibration_writes_the_hold_threshold_it_measured(world: World, tmp_path: Path) -> None:
    """The same presses give both numbers, and the hold is written down beside the window.

    Each digit is held 0.9 s, so the key-down time asks for 1.2 s, above the 1.0 s floor, while the
    pauses between them still ask for the window's floor - two different answers, which is the
    point: one number could not have been both. Not longer than 0.9 s: a preset's two touches are
    one press only up to ``presses.HOLD_CEILING_S`` apart, so a longer digit is no sample at all.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration" in line for line in logs), "the calibration began")

        for n in range(4):
            await _press_preset(world.studio, STUDIO_ID, 1 + n % 2, hold_s=0.9)
            await asyncio.sleep(0.3)
        await eventually(lambda: any("the hold becomes" in line for line in logs), "it read both", timeout=15.0)

    said = next(line for line in logs if "the hold becomes" in line)
    measured = float(said.rsplit("the hold becomes ", 1)[1].split(" s")[0])
    assert measured > HOLD_THRESHOLD_DEFAULT_S, "a hand that rests on its keys gets a longer threshold"
    written = float(_preferences_of(options)["dialling.hold_threshold_s"])
    assert written == pytest.approx(measured), "and what it measured was written down"


async def test_a_stop_that_lands_while_a_calibration_is_being_written_keeps_both_numbers(
    world: World, tmp_path: Path
) -> None:
    """A calibration decides two numbers at once, and a stop may not keep one and drop the other.

    The database is held on the calibration's write, so the stop lands while the calibration is
    still waiting for it - which is what a deploy's SIGINT, or ``switch off``, does when it comes
    right after the last press. The hold is released only once the stand-down has begun, and by
    then the worker that read the calibration has been cancelled: whatever it had not asked the
    store for by that moment is never asked for. Both rows must be there afterwards, because the
    person pressed once for both and has no way to tell that half of it was forgotten.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    gate = threading.Event()

    async def _release_once_the_workers_are_gone() -> None:
        await eventually(lambda: any("standing down" in line for line in logs), "the stop reached the stand-down")
        gate.set()

    try:
        async with _running_with_a_store_that_can_fail(options, logs) as (_service, store):
            store.preference_gate = gate
            await _both_wake(world)
            await _gesture(STUDIO_IP)
            await eventually(lambda: any("calibration" in line for line in logs), "the calibration began")
            for n in range(4):
                await _press_preset(world.studio, STUDIO_ID, 1 + n % 2, hold_s=0.9)
                await asyncio.sleep(0.3)
            await eventually(lambda: any("the hold becomes" in line for line in logs), "it read both", timeout=15.0)
            releaser = asyncio.create_task(_release_once_the_workers_are_gone())
        await releaser
    finally:
        gate.set()

    said = next(line for line in logs if "the hold becomes" in line)
    window = float(said.split("the window becomes ", 1)[1].split(" s")[0])
    hold = float(said.rsplit("the hold becomes ", 1)[1].split(" s")[0])
    stored = _preferences_of(options)
    assert float(stored["dialling.window_s"]) == pytest.approx(window), "the control: the held write landed"
    assert "dialling.hold_threshold_s" in stored, "the second number was decided with the first and must land too"
    assert float(stored["dialling.hold_threshold_s"]) == pytest.approx(hold)


async def test_a_calibration_the_database_refuses_is_said_once_and_the_house_goes_on(
    world: World, tmp_path: Path
) -> None:
    """A refused calibration costs the calibration, never the service.

    Its write is awaited on the dialling worker, and a :class:`StoreError` raised there used
    to leave that worker - which ends the whole service, since the workers are gathered together:
    the house stood down because somebody pressed four keys while the database was unwell. It is
    said once instead, and the numbers the house runs on stay what they were, because nothing was
    stored to read back. The dial afterwards is the proof the worker outlived it.

    The channel is put back on after the refusal as after a calibration that worked, because the
    person is standing there waiting to hear that it is over. Putting it back is a no-op while the
    stream runs, so the test holds the refused write on the store's thread, stops the stream while
    it is held, and requires the stream to be running again once the refusal has been said.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    gate = threading.Event()

    try:
        async with _running_with_a_store_that_can_fail(options, logs) as (service, store):
            store.preference_writes_fail = True
            store.preference_gate = gate
            await _both_wake(world)
            await _gesture(STUDIO_IP)
            await eventually(lambda: any("calibration" in line for line in logs), "the calibration began")
            for n in range(4):
                await _press_preset(world.studio, STUDIO_ID, 1 + n % 2, hold_s=0.9)
                await asyncio.sleep(0.3)
            await eventually(lambda: any("the hold becomes" in line for line in logs), "it read both", timeout=15.0)

            master = service.master
            assert master is not None
            await master.stop_station()
            assert _station_url(service) is None, "the stream is stopped while the write is held"
            gate.set()
            await eventually(lambda: store.refused_preference_writes == 1, "the one write was refused")
            await eventually(
                lambda: any(line.startswith(f"{ERROR_KIND}: ") and "calibration" in line for line in logs),
                "the refusal was said",
            )
            await eventually(lambda: _station_url(service) is not None, "the channel was put back on after the refusal")
            assert _playing(service).endswith("?c=1")

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the service still dials")
    finally:
        gate.set()

    refused = [line for line in logs if line.startswith(f"{ERROR_KIND}: ") and "calibration" in line]
    assert len(refused) == 1, refused
    assert not any("calibrated at" in line for line in logs), "nothing refused was taken in"
    assert "dialling.window_s" not in _preferences_of(options)
    stood_down = [line for line in logs if "standing down" in line]
    assert len(stood_down) == 1, "the only stand-down is the test's own stop at the end"


async def test_a_calibration_stored_but_not_read_back_says_it_was_stored_and_is_taken_in_later(
    world: World, tmp_path: Path
) -> None:
    """The line says what happened: the write landed and only the read-back failed.

    "Not stored, so the house keeps the numbers it had" was said for both failures once, and for
    this one it is false twice over: the database holds the calibration, and the preference watch
    takes it in at its next read that works, so the house does NOT keep the old numbers for long.
    The take-in afterwards is the proof that the second half of the sentence is true as well.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running_with_a_store_that_can_fail(options, logs) as (_service, store):
        await _both_wake(world)
        store.reading_preferences_fails = True
        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration started" in line for line in logs), "the calibration began")
        for n in range(4):
            await _press_preset(world.studio, STUDIO_ID, 1 + n % 2, hold_s=0.9)
            await asyncio.sleep(0.3)
        await eventually(lambda: any("the hold becomes" in line for line in logs), "it read both", timeout=15.0)
        await eventually(
            lambda: any(line.startswith(f"{ERROR_KIND}: ") and "calibration" in line for line in logs),
            "the failed read-back was said",
        )
        said = [line for line in logs if line.startswith(f"{ERROR_KIND}: ") and "calibration" in line]
        assert len(said) == 1, said
        assert "calibration: stored" in said[0], said[0]
        assert "not stored" not in said[0], said[0]
        assert set(_preferences_of(options)) == {"dialling.window_s", "dialling.hold_threshold_s"}

        store.reading_preferences_fails = False
        await eventually(
            lambda: any("calibrated at" in line for line in logs), "the watch took the stored calibration in"
        )


_REFUSE_THE_HOLD = """
CREATE TRIGGER refuse_the_hold BEFORE INSERT ON preference
WHEN NEW.name = 'dialling.hold_threshold_s'
BEGIN SELECT RAISE(ABORT, 'refused by the test'); END
"""
"""A real database refusal of the hold's row, raised inside whatever transaction writes it."""


def _the_database_refuses_the_hold(options: ServiceOptions) -> None:
    """Teach the service's own SQLite file to refuse the hold row, while the service holds it open.

    A trigger rather than a wrapped store: whether the window's row survives the refusal is a
    property of the REAL transaction, which a test double could only imitate.
    """
    with contextlib.closing(sqlite3.connect(options.database)) as raw, raw:
        raw.execute(_REFUSE_THE_HOLD)


async def test_a_calibration_whose_hold_the_database_refuses_stores_neither_number(
    world: World, tmp_path: Path
) -> None:
    """A calibration is ALL OR NOTHING: both numbers in one transaction, or neither.

    The person pressed once for both, and a window stored without the hold it was measured with
    is a calibration nobody made - the preference watch would take the half that landed at its
    next read, and ``prefs`` would show it as calibrated. The database here accepts the window's
    row and refuses the hold's, in the real file the service writes, so only one transaction for
    the two can leave nothing behind.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        _the_database_refuses_the_hold(options)
        await _gesture(STUDIO_IP)
        await eventually(lambda: any("calibration started" in line for line in logs), "the calibration began")
        for n in range(4):
            await _press_preset(world.studio, STUDIO_ID, 1 + n % 2, hold_s=0.9)
            await asyncio.sleep(0.3)
        await eventually(lambda: any("the hold becomes" in line for line in logs), "it read both", timeout=15.0)
        await eventually(
            lambda: any(line.startswith(f"{ERROR_KIND}: ") and "calibration" in line for line in logs),
            "the refusal was said",
        )
        # Past the preference watch's next read, which would take in a window row that landed.
        await asyncio.sleep(options.switch_poll_s * 2)

    assert _preferences_of(options) == {}, "the window must not be stored without its hold"
    refused = [line for line in logs if line.startswith(f"{ERROR_KIND}: ") and "calibration" in line]
    assert len(refused) == 1, refused
    assert not any("calibrated at" in line for line in logs), "nothing refused was taken in"


async def test_a_calibrated_hold_threshold_is_what_a_restart_holds_with(world: World, tmp_path: Path) -> None:
    """It outlives the run that measured it. Proved by PRESSING, not by the startup line.

    The thumb is down 1.3 s, twice: past the default threshold of 1.0 s, so without the remembered
    1.8 s it would be two holds and move the rotation; with it, it is a double tap and takes the box
    out of multiroom instead.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    _save_state(options, ZoneState(channel="1", members=()))
    _calibrated(options, {PreferenceName.WINDOW: 0.5, PreferenceName.HOLD: 1.8})
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: any("a key is held after 1.8 s" in line for line in logs), "it started on 1.8 s")
        await _both_wake(world)

        await _press_for(STUDIO_IP, KeyName.THUMBS_DOWN, seconds=1.3)
        await _press_for(STUDIO_IP, KeyName.THUMBS_DOWN, seconds=1.3)
        await eventually(lambda: out_of_multiroom(options) == (STUDIO_ID,), "it was read as a double tap")
        await eventually(lambda: STUDIO_IP not in _slaves(service), "and the box left the zone")

    assert _channels_of(options).rotation_numbers() == ("1", "12", "13"), "the rotation was left alone"


async def test_a_box_left_on_an_old_stream_is_put_back_by_the_next_pass(world: World, tmp_path: Path) -> None:
    """The safety net over rank 22, proved through the PASS rather than by calling the master.

    A station change is sent on ONE channel per box - twice would tell the box to stop the stream
    it has just been started on - so a superseded channel keeps the station it was told about. If
    the driven channel then ends, the box is driven on a channel the zone has left behind, and it
    plays that old stream until the stream stops: silence, with the new station's name on the
    display, which is what a person in the room notices first.

    The two channels are opened by the TEST and not by ``FakeSpeaker``, because a real box holds
    several at one address and the whole question is which of them the master drives.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1"), "it starts on the lowest channel"

        older_reader, older_writer = await open_transport(MASTER)
        _newer_reader, newer_writer = await open_transport(MASTER)

        # The zone moves. Only the driven channel - the newer one - is told.
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")

        # And now the driven channel ends, which leaves the box driven on the older one.
        newer_writer.close()
        with contextlib.suppress(ConnectionError):
            await newer_writer.wait_closed()
        await eventually(
            lambda: any("driven channel ended" in line for line in logs),
            "the master noticed which stream the box is left on",
        )

        # Nobody calls anything here. The pass finds it and puts it back: STOP for the stream it
        # was left on, then the sequence onto the one the zone is playing.
        await eventually(
            lambda: any("was left on an old stream and was put back" in line for line in logs),
            "the pass put it back",
        )
        frames = await read_frames_but_not_pings(older_reader, 4)
        assert [f.typename for f in frames] == [
            "AudioServerMsgTransportControl",
            "AudioServerMsgSetURL",
            "AudioServerMsgTransportControl",
            "AudioServerMsgTransportControl",
        ], "the switch sequence, on the channel that was left behind"
        play = frames[3].payload_as(audio.AudioServerMsgTransportControl)
        assert play.control == audio.AudioServerMsgTransportControl.PLAY
        assert service.master is not None and service.master.station is not None
        assert play.url_id == service.master.station.url_id, "and onto the stream the zone is playing"
        older_writer.close()


async def test_a_box_that_hangs_up_in_the_middle_of_being_put_back_costs_the_house_nothing(
    world: World, tmp_path: Path
) -> None:
    """A channel that closes inside the put-back's own pause ends that channel, not the service.

    The crash of 2026-09-24 14:05:26 (OPEN-WORK rank 171), exactly: the pass put a box that had been
    left on an old stream back on the station, the first three messages of the switch went out, the
    box closed its channel during the one-second pause before PLAY, and the PLAY's ``drain`` raised
    ``ConnectionResetError`` through the pass and out of the service. systemd restarted it, and the
    house had no zone for ten seconds because one box hung up at the wrong moment.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        older_reader, older_writer = await open_transport(MASTER)
        _newer_reader, newer_writer = await open_transport(MASTER)
        await _press_preset(world.studio, STUDIO_ID, 1)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")
        newer_writer.close()
        with contextlib.suppress(ConnectionError):
            await newer_writer.wait_closed()

        # The put-back starts: STOP, SetURL, PAUSE - and the box hangs up before the PLAY.
        started = await read_frames_but_not_pings(older_reader, 3)
        assert [f.typename for f in started][1] == "AudioServerMsgSetURL", "the put-back was under way"
        older_writer.close()
        with contextlib.suppress(ConnectionError):
            await older_writer.wait_closed()

        # The house is still held: a press after the hang-up still moves the whole zone.
        await asyncio.sleep(1.5)
        await _press_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "the zone still answers a press")
        # And the hang-up really landed inside the switch, rather than before it began or after
        # its PLAY - either of which would pass the press above without the defect ever arising.
        assert any("gone in the middle of a station change" in line for line in logs)


# --- M3a: a channel whose sound comes from a stored MPD playlist ---------------------------------


@asynccontextmanager
async def _mpd(
    *,
    refuse: dict[str, str] | None = None,
    status_lines: list[str] | None = None,
    directories: dict[str, list[str]] | None = None,
    playlists: dict[str, list[str]] | None = None,
) -> AsyncGenerator[FakeMpd]:
    """An MPD on loopback for the life of one test, stopped however the test leaves it.

    It answers the shapes measured on 2026-09-10 and records every command line, which is what
    these tests assert on: what the service ASKED MPD is the contract, and a fake that answers OK
    to anything would answer OK to a misspelled verb too.
    """
    fake = FakeMpd(refuse=refuse, status_lines=status_lines, directories=directories, playlists=playlists)
    await fake.start()
    try:
        yield fake
    finally:
        await fake.stop()


def _with_mpd(options: ServiceOptions, fake: FakeMpd) -> ServiceOptions:
    """The same service, told where its MPD is. In the house it is the loopback and the default."""
    return replace(options, mpd_host=MPD_HOST, mpd_port=fake.port)


async def test_an_mpd_channel_is_loaded_before_the_master_is_pointed_at_the_stream(
    world: World, tmp_path: Path
) -> None:
    """The order is measured, not tidy: MPD's ``httpd`` port does not listen at all until its
    output first opens, so a master pointed at the stream first is refused and backs off - the
    wait doubling to 30 s - and the flat is silent for as long as that lasts.

    The station here stands in for MPD's own ``httpd`` output, which is what lets a test see the
    two events on one clock. What is real is the order, and only a clock can report it: a count of
    either side alone is the same whichever way round they happened.
    """
    async with _mpd() as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True), fake)
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(
                        number="1",
                        name="Hoerbuecher",
                        kind=ChannelKind.MPD,
                        url=f"{world.station_url}?c=1",
                        mpd_entry="hoerbuecher",
                    ),
                )
            ),
        )
        logs: list[str] = []

        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")

            assert _playing(service).endswith("?c=1"), "the zone is on the MPD channel"
            assert fake.seen[:4] == ["clear", "repeat 1", 'load "hoerbuecher"', "play 0"], fake.seen
            assert fake.first_command_at is not None, "mpd was never asked for anything"
            assert world.fetched_at, "the master never fetched the stream"
            assert fake.first_command_at < world.fetched_at[0], (
                "the master was pointed at the stream before mpd had been told to open its output"
            )


def _one_mpd_channel(world: World, tmp_path: Path, fake: FakeMpd) -> ServiceOptions:
    """A seeded service whose only channel is a stored MPD playlist, told where its MPD is."""
    options = _with_mpd(_options(world, tmp_path, seed=True), fake)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(
                    number="1",
                    name="Hoerbuecher",
                    kind=ChannelKind.MPD,
                    url=f"{world.station_url}?c=1",
                    mpd_entry="hoerbuecher",
                ),
            )
        ),
    )
    return options


async def test_ending_the_service_closes_its_mpd_connection_rather_than_leaving_it_to_the_collector(
    world: World, tmp_path: Path
) -> None:
    """A connection the service lets go of without closing stays open at MPD until a garbage
    collection happens to reach it, which is a socket held for no one and a warning raised in
    whatever runs next (OPEN-WORK rank 240).

    The service is kept referenced until the end on purpose: dropping it would free the client,
    and a stream writer that is freed closes its own transport, which this fake would read as
    the service closing it.
    """
    async with _mpd() as fake:
        options = _one_mpd_channel(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
            assert fake.connections == 1, "the service never opened its connection to mpd"

        await eventually(lambda: fake.hung_up_by_client == fake.connections, "the service closed its mpd connection")
        assert service.master is None, "the service is still referenced, so nothing but the service closed it"


async def test_switching_the_house_off_closes_the_mpd_connection_with_the_zone(world: World, tmp_path: Path) -> None:
    """The stand-down is the same event whether the switch went off or the service is ending, so
    the connection goes with it in both. A house that stays off for an evening would otherwise
    hold a socket MPD closes after its own idle timeout, and the next channel opens a fresh one
    either way."""
    async with _mpd() as fake:
        options = _one_mpd_channel(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
            assert fake.connections == 1, "the service never opened its connection to mpd"

            _flip(options, on=False)
            await eventually(lambda: service.master is None, "the house stood down")
            await eventually(
                lambda: fake.hung_up_by_client == fake.connections, "the stand-down closed the mpd connection"
            )


async def test_a_dialled_mpd_channel_is_loaded_before_the_house_is_moved_onto_it(world: World, tmp_path: Path) -> None:
    """Dialling is how a person chooses a channel, and it does not go through the pass: it starts
    the stream from its own line. So the MPD half has to sit in the one method both of them end
    in, or the feature works when a box is taken in and not when somebody presses the number.

    Channel 1 is RADIO on purpose. It is the negative control: it proves that what MPD was told
    came from the dial rather than from the house starting up, and that a radio channel still
    asks MPD for nothing at all.
    """
    async with _mpd() as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(
                        number="12",
                        name="Hoerbuecher",
                        kind=ChannelKind.MPD,
                        url=f"{world.station_url}?c=12",
                        mpd_entry="hoerbuecher",
                    ),
                )
            ),
        )
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            assert _playing(service).endswith("?c=1"), "it starts on the lowest channel, which is radio"
            assert fake.seen == [], "a radio channel asks mpd for nothing"

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")

            assert fake.seen[:4] == ["clear", "repeat 1", 'load "hoerbuecher"', "play 0"], fake.seen
            assert fake.first_command_at is not None, "mpd was never asked for anything"
            assert fake.first_command_at < world.fetched_at[-1], (
                "the house was moved onto the stream before mpd had been told to open its output"
            )


async def test_a_channel_naming_a_playlist_mpd_does_not_have_is_said_by_name_and_costs_no_zone(
    world: World, tmp_path: Path
) -> None:
    """A name MPD does not know is somebody's typo in the channel file, not a fault to die of.

    So it is said by name - the number AND the playlist, which is what an operator needs to find
    the line to fix - and the zone is held all the same. The house then hears one silent channel
    and every other channel, radio included, keeps working.
    """
    async with _mpd(refuse={"load": "No such playlist"}) as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True), fake)
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(
                        number="1",
                        name="Hoerbuecher",
                        kind=ChannelKind.MPD,
                        url=f"{world.station_url}?c=1",
                        mpd_entry="gone",
                    ),
                )
            ),
        )
        logs: list[str] = []

        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")

            assert any("'gone', which mpd does not have" in line for line in logs), logs
            assert any("channel 1 names playlist" in line for line in logs), logs
            assert _playing(service).endswith("?c=1"), "the zone is held regardless"
            assert believed(options) == (STUDIO_ID,)


async def test_a_connection_mpd_closed_is_replaced_before_the_next_exchange_not_written_into(
    world: World, tmp_path: Path
) -> None:
    """A connection MPD closed costs NOTHING, because the next exchange notices before it writes.

    MPD closes an idle control connection after 60 s, and a restart looks the same from here, so
    this is the ordinary case rather than a rare one: the service speaks to MPD only when somebody
    presses something. The client asks whether the connection is still MPD's before sending, so
    the keypress lands on a fresh one and nothing is lost.

    Checking FIRST rather than repairing afterwards is what makes that safe. Once a command's
    bytes are out, one MPD never read is indistinguishable from one it read and ran, and `next` is
    not idempotent - so a version that recovered by retrying would have to choose between losing
    the press and stepping twice.

    The count of CONNECTIONS is the evidence: from inside the protocol the bytes of the second
    connection look exactly like the first.
    """
    async with _mpd() as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(
                        number="12",
                        name="Hoerbuecher",
                        kind=ChannelKind.MPD,
                        url=f"{world.station_url}?c=12",
                        mpd_entry="hoerbuecher",
                    ),
                    Channel(
                        number="13",
                        name="Kindermusik",
                        kind=ChannelKind.MPD,
                        url=f"{world.station_url}?c=13",
                        mpd_entry="kindermusik",
                    ),
                )
            ),
        )
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            assert _playing(service).endswith("?c=1"), "it starts on the lowest channel, which is radio"

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved to channel 12")
            assert fake.connections == 1, "one channel needed one connection"

            # The idle timeout, which from out here is indistinguishable from MPD restarting.
            # Nothing tells the service either way.
            fake.drop_connections()

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 3)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=13"), "the zone moved to channel 13")
            await eventually(lambda: fake.connections == 2, "a fresh connection was opened for it")
            assert fake.seen[-4:] == ["clear", "repeat 1", 'load "kindermusik"', "play 0"], fake.seen
            assert not any("did not take it" in line for line in logs), (
                "a connection mpd had already closed must be replaced before the exchange, not failed over"
            )


async def test_dialling_a_second_mpd_channel_moves_the_house_although_both_name_one_url(
    world: World, tmp_path: Path
) -> None:
    """Every MPD channel in the house names the SAME url, and it is not a mistake in the file.

    MPD has one ``httpd`` output, so what distinguishes two of its channels is the playlist they
    name and never the address the stream is fetched from. The channels above this one are
    written with an url apiece, which no real channel file has, and that is what let a guard
    comparing URLs pass every test while refusing the only move a person makes on an audiobook:
    measured in the flat 2026-09-21, eleven dials in a row, where going from one book to another
    answered "already playing it" and did nothing, and the only way through was a radio channel
    in between.

    What proves the house moved is what MPD was told and what the STATION saw. The url cannot
    say it - it is the same either way, which is the whole point.
    """
    async with _mpd() as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        one_output = f"{world.station_url}?c=mpd"
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(
                        number="12",
                        name="Hoerbuecher",
                        kind=ChannelKind.MPD,
                        url=one_output,
                        mpd_entry="hoerbuecher",
                    ),
                    Channel(
                        number="13",
                        name="Kindermusik",
                        kind=ChannelKind.MPD,
                        url=one_output,
                        mpd_entry="kindermusik",
                    ),
                )
            ),
        )
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            assert _playing(service).endswith("?c=1"), "it starts on the lowest channel, which is radio"

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(
                lambda: fake.seen[-4:] == ["clear", "repeat 1", 'load "hoerbuecher"', "play 0"], "the first book"
            )
            fetched = len(world.fetches)

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 3)
            await eventually(
                lambda: fake.seen[-4:] == ["clear", "repeat 1", 'load "kindermusik"', "play 0"],
                "the house moved to the other book",
            )
            await eventually(lambda: len(world.fetches) > fetched, "and the zone was moved onto it, not only mpd")
            assert not any("already playing it" in line for line in logs), (
                "two channels that share an url are still two channels"
            )


class _CountsItsStarts(ZoneService):
    """The service, saying which channel starts it has begun and how many still run on their own."""

    def __init__(self, options: ServiceOptions, *, log: LogFn, ports: ZoneServicePorts) -> None:
        super().__init__(options, log=log, ports=ports)
        self.begun: list[str] = []
        """The channel number of every start, appended in the step the start itself begins in."""

    async def _start_the_channel(self, master: ZoneMasterPort, channel: Channel, *, in_the_pass: bool = False) -> bool:
        self.begun.append(channel.number)
        return await super()._start_the_channel(master, channel, in_the_pass=in_the_pass)

    def starts_in_flight(self) -> int:
        return len(self._starting)


async def test_numbers_dialled_while_mpd_loads_the_first_end_on_the_last_in_mpd_and_on_the_zone(
    world: World, tmp_path: Path
) -> None:
    """MPD channels dialled close together end on the LAST of them, in MPD and on the zone.

    A dialled start awaits MPD before the master takes its generation, so a number dialled while
    MPD is still answering the one before can overtake it: the earlier press then won the zone
    while the house recorded the later one. And every start talks to MPD on its one control
    connection, so their loads could reach MPD in either order - every MPD channel names the same
    ``httpd`` url, so the zone would carry one playlist under another channel's name.

    MPD's answer to the first ``load`` is held until two more starts are in flight, so the middle
    one is overtaken while it still waits to talk to MPD and must not load anything at all. The
    end state is asserted on both sides, because either alone could be right while the other is
    wrong; single-digit numbers keep the hold well inside MPD's own timeout.
    """
    async with _mpd() as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        one_output = f"{world.station_url}?c=mpd"
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(number="2", name="Hoerbuecher", kind=ChannelKind.MPD, url=one_output, mpd_entry="books"),
                    Channel(number="3", name="Kindermusik", kind=ChannelKind.MPD, url=one_output, mpd_entry="kids"),
                    Channel(number="4", name="Krimis", kind=ChannelKind.MPD, url=one_output, mpd_entry="crime"),
                )
            ),
        )
        first_load = 'load "books"'
        released = asyncio.Event()
        fake.held[first_load] = released
        plays: list[str] = []

        class _RecordsItsPlays(ZoneMaster):
            """The real master, writing down the name of every station a start asked it to play."""

            async def play(
                self, request: StationRequest, *, first_bytes_timeout_s: float = FIRST_BYTES_TIMEOUT_S
            ) -> Station | None:
                plays.append(request.name)
                return await super().play(request, first_bytes_timeout_s=first_bytes_timeout_s)

        ports = replace(build_production().zone_ports, open_zone_master=_RecordsItsPlays)
        logs: list[str] = []
        service = _CountsItsStarts(options, log=recording_into(logs), ports=ports)
        task = asyncio.create_task(service.run())
        try:
            await _both_wake(world)
            assert _station_name(service) == "One", "the control: the house starts on the radio channel"

            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: first_load in fake.seen, "mpd was asked for the first book")
            for number in ("3", "4"):
                await _press_preset(world.studio, STUDIO_ID, int(number))
                await eventually(lambda n=number: n in service.begun, f"the start of {number} began behind it")
            assert not released.is_set(), "the control: mpd had not answered the first load yet"
            released.set()

            await eventually(lambda: service.starts_in_flight() == 0, "every start is over")
            loads = [line for line in fake.seen if line.startswith("load ")]
            assert loads == ['load "books"', 'load "crime"'], f"mpd was not left on the last channel alone: {loads}"
            assert fake.seen[-1] == "play 0", fake.seen
            assert _station_name(service) == "Krimis", "an earlier press won the zone"
            # An overtaken start gives up before play() as well: one that played anyway would switch
            # every room onto the earlier book for as long as the later start took, then re-buffer.
            assert plays == ["One", "Krimis"], f"an overtaken start still asked for its station: {plays}"
            assert _state_of(options).channel == "4"
            assert not any("starting a channel" in line for line in logs), logs
        finally:
            released.set()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def test_an_mpd_that_cannot_be_reached_at_all_is_said_by_name_and_costs_no_zone(
    world: World, tmp_path: Path
) -> None:
    """The other half of the one above, and the reason its assertion could be tightened.

    Replacing a closed connection removes the case where MPD is THERE and the socket is not. It
    does nothing for a daemon that is gone, which is a machine that needs attention rather than
    anything this service can mend - so that one is still said by name, once, and the stream is
    started anyway. The zone is holding every other room on every other channel and is not worth
    a daemon that this house may not even need.

    Without this test the only assertion that the failure path speaks at all would have gone when
    the one above stopped needing it.
    """
    async with _mpd() as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            assert _playing(service).endswith("?c=1"), "it starts on the radio channel"

            # Not a closed connection: no daemon at all, so reopening cannot help either.
            await fake.stop()

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(
                lambda: (_station_url(service) or "").endswith("?c=12"), "the zone moved onto it regardless"
            )
            await eventually(lambda: any("did not take it" in line for line in logs), "it said mpd could not be asked")


def _radio_and_mpd(world: World, tmp_path: Path, fake: FakeMpd, *, end: ChannelEnd = ChannelEnd.WRAP) -> ServiceOptions:
    """A list with one channel of each kind, which is what a step has to choose between."""
    options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(
                    number="12",
                    name="Hoerbuecher",
                    kind=ChannelKind.MPD,
                    url=f"{world.station_url}?c=12",
                    mpd_entry="hoerbuecher",
                    end=end,
                ),
            )
        ),
    )
    return options


async def test_next_inside_an_mpd_channel_steps_the_file_and_not_the_channel(world: World, tmp_path: Path) -> None:
    """The key stays in the world it is pressed in. On a radio channel next is the next CHANNEL,
    and on a channel that is a playlist it is the next FILE - which is what a person listening to
    an audiobook means by it, and the only reading under which the key is usable there at all.

    The stream does not restart, because it is the same stream: MPD is playing something else
    behind the same httpd URL, so no room pays the 3.5 to 4 s of silence a station change costs.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")
            fetched = len(world.fetches)

            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: "play 3" in fake.seen, "mpd was asked for the file after the third")

            assert _playing(service).endswith("?c=12"), "the channel did not move"
            assert len(world.fetches) == fetched, "and the stream was not fetched again"


async def test_previous_inside_an_mpd_channel_steps_the_file_backwards(world: World, tmp_path: Path) -> None:
    """The other direction, because a branch written on one key is a branch that reads the other
    one as a channel step and moves the whole house out of the book somebody is listening to."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            await _tap_key(STUDIO_IP, KeyName.PREV_TRACK)
            await eventually(lambda: "play 1" in fake.seen, "mpd was asked for the file before the third")

            assert _playing(service).endswith("?c=12"), "the channel did not move"


async def _on_the_mpd_channel(world: World, service: ZoneService) -> None:
    """Both boxes awake and the zone dialled onto channel 12, the MPD one."""
    await _both_wake(world)
    await _press_preset(world.studio, STUDIO_ID, 1)
    await _press_preset(world.studio, STUDIO_ID, 2)
    await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")


ON_THE_LAST_OF_5 = ["state: play", "song: 4", "elapsed: 10.000", "duration: 900.000", "playlistlength: 5"]
ON_THE_FIRST_OF_5 = ["state: play", "song: 0", "elapsed: 10.000", "duration: 900.000", "playlistlength: 5"]
RAN_OUT_WITH_5 = ["state: stop", "playlistlength: 5"]
"""What a real MPD 0.24.6 reports at the natural end with ``repeat`` off: stopped, queue kept
(``test_mpdclient.py``, against the binary)."""


@pytest.mark.parametrize("end", [ChannelEnd.WRAP, ChannelEnd.STOP])
async def test_next_on_the_last_file_goes_to_the_first(world: World, tmp_path: Path, end: ChannelEnd) -> None:
    """A press past the end wraps on EVERY channel (user, 2026-09-24). Before, it was a bare MPD
    ``next``, which stops at the end of the queue with ``repeat`` off, and the house went silent."""
    async with _mpd(status_lines=ON_THE_LAST_OF_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=end)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            loaded = len(fake.seen)
            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: "play 0" in fake.seen[loaded:], "mpd was asked for the first file")


@pytest.mark.parametrize("end", [ChannelEnd.WRAP, ChannelEnd.STOP])
async def test_previous_on_the_first_file_goes_to_the_last(world: World, tmp_path: Path, end: ChannelEnd) -> None:
    async with _mpd(status_lines=ON_THE_FIRST_OF_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=end)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await _tap_key(STUDIO_IP, KeyName.PREV_TRACK)
            await eventually(lambda: "play 4" in fake.seen, "mpd was asked for the last file")


async def test_next_after_a_stop_channel_ran_out_starts_it_again(world: World, tmp_path: Path) -> None:
    """Somebody still in the room after the book ended presses next: the first file, not silence."""
    async with _mpd(status_lines=RAN_OUT_WITH_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=ChannelEnd.STOP)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            loaded = len(fake.seen)
            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: "play 0" in fake.seen[loaded:], "mpd was asked for the first file")


@pytest.mark.parametrize(("end", "repeat"), [(ChannelEnd.WRAP, "repeat 1"), (ChannelEnd.STOP, "repeat 0")])
async def test_a_channel_is_loaded_with_the_repeat_its_end_asks_for(
    world: World, tmp_path: Path, end: ChannelEnd, repeat: str
) -> None:
    async with _mpd() as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=end)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            assert repeat in fake.seen


async def test_leaving_a_stop_channel_that_ran_out_forgets_the_place_so_it_starts_again(
    world: World, tmp_path: Path
) -> None:
    """The book played to its end. Coming back to the place written down BEFORE that would play a
    few seconds near the end and fall silent again, so the place is forgotten (user, 2026-09-24)."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=ChannelEnd.STOP)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "the house left the book")
            assert positions_of(options) == {"12": AT_61_5}, "precondition: a real place was written down"

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the house came back to the book")
            fake.status_lines = list(RAN_OUT_WITH_5)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "and left it after it ran out")
            await eventually(lambda: positions_of(options) == {}, "the place is forgotten")

            before = len(fake.seen)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the house came back again")
            assert "play 0" in fake.seen[before:], "and the book starts from the beginning"


async def test_leaving_a_wrap_channel_that_says_it_stopped_keeps_the_place(world: World, tmp_path: Path) -> None:
    """The control for the one above: only a ``stop`` channel forgets. A ``wrap`` channel never runs
    out, so a stopped MPD with a queue there is something else, and a real place is worth more."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake, end=ChannelEnd.WRAP)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "the house left the channel")
            assert positions_of(options) == {"12": AT_61_5}, "precondition: a real place was written down"

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the house came back")
            fake.status_lines = list(RAN_OUT_WITH_5)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "and left it again")

            assert positions_of(options) == {"12": AT_61_5}, "the real place is still there"


async def test_next_on_a_radio_channel_still_steps_the_channel(world: World, tmp_path: Path) -> None:
    """The control, and the one that matters: the list HOLDS an MPD channel, so a branch written
    too wide would swallow this step and the rotation would stop working for the radio channels
    as well. It passed before the branch existed and must go on passing after it."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            assert _playing(service).endswith("?c=1"), "it starts on the lowest channel, which is radio"

            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "one press stepped one channel")

            assert not [line for line in fake.seen if line.startswith("play ") and line != "play 0"], (
                "a step on a radio channel is a CHANNEL step, not a file one"
            )


PLAYING_AT_61_5 = ["state: play", "song: 2", "elapsed: 61.500", "duration: 900.000", "playlistlength: 5"]
"""An MPD an hour into a book, in the shape a real one answers ``status`` with."""


def positions_of(options: ServiceOptions) -> dict[str, Place]:
    """Where in each MPD channel the state file says the house got to, read as a restart reads it."""
    return _state_of(options).positions


AT_61_5 = Place(track=2, seconds=61.5)
"""The place :data:`PLAYING_AT_61_5` describes: its third file, a minute in."""


async def test_a_step_after_a_dropped_connection_reopens_instead_of_reporting_nothing_to_step(
    world: World, tmp_path: Path
) -> None:
    """A connection MPD closed must cost one keypress, never the feature.

    Measured in the flat on 2026-09-20, and this test is the one that was missing. MPD closes an
    idle control connection after 60 s and the service speaks to it only when somebody presses
    something, so the first step after a quiet minute failed - which is right, and the connection
    was thrown away, which is also right. What followed was not: every later step answered
    "nothing has reached mpd yet, so there is no file to step" and did nothing, because a
    connection thrown away and one never opened are the same ``None``. Three presses in a row
    changed nothing, the tracks that did change were MPD's queue running on by itself, and the
    sentence in the log was untrue.

    ``test_a_connection_mpd_dropped_is_thrown_away_rather_than_used_again`` does not cover this
    and its name does not say so: it recovers by DIALLING, which goes through ``_put_mpd_on``, the
    one path that reopens. The step path is reached only by a key.

    The count of CONNECTIONS is the evidence, as it is there: from inside the protocol the bytes
    of the second connection look exactly like the first.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: fake.seen.count("play 3") == 1, "the first step reached mpd")
            assert fake.connections == 1, "one channel and one step needed one connection"

            # The quiet minute, which from out here is MPD closing the connection under us.
            fake.drop_connections()

            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: fake.seen.count("play 3") == 2, "the step after it reached mpd too")
            await eventually(lambda: fake.connections == 2, "a fresh connection was opened for the step")

            assert _playing(service).endswith("?c=12"), "and the channel still did not move"
            assert not any("mpd holds no channel now" in line for line in logs), (
                "a channel whose playlist mpd is holding must never be reported as one it never got"
            )


async def test_leaving_an_mpd_channel_writes_down_how_far_into_it_the_house_got(world: World, tmp_path: Path) -> None:
    """MPD keeps no position per stored playlist - measured 2026-09-10, coming back to one gives
    song, elapsed and state as nothing, nothing and stop - so a book nobody writes down is a book
    that starts again from the beginning."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(
                lambda: (_station_url(service) or "").endswith("?c=1"), "the house left it for the radio one"
            )
            await eventually(lambda: positions_of(options) == {"12": AT_61_5}, "the position was written down")


class _StoreThatCanFail:
    """A real store, wrapped so ``save_state`` or ``load_preferences`` can be made to fail once armed.

    Everything else goes straight to the real store underneath. ``save_state`` is the one call
    ``_stand_down`` makes through ``_remember_where_mpd_is`` before it dissolves the zone;
    ``load_preferences`` is what the preference watch reads every switch poll.
    """

    def __init__(self, real: HouseStore) -> None:
        self._real = real
        self.saving_state_fails = False
        self.saves_to_fail = 0
        """How many of the NEXT saves fail, each once, before the store writes again."""
        self.reading_preferences_fails = False
        self.save_gate: threading.Event | None = None
        """When set, every save waits for this event first: a database that stopped answering."""
        self.preference_gate: threading.Event | None = None
        """When set, every preference write waits for this event first, on the store's own thread."""
        self.preference_writes_fail = False
        self.refused_preference_writes = 0
        self.refused_saves = 0
        """How many saves this store refused: each is one failed write, to be said exactly once."""
        self.closed = threading.Event()
        self.where = real.where

    def open(self, *, exclusive: bool, create: bool = True) -> None:
        self._real.open(exclusive=exclusive, create=create)

    def close(self) -> None:
        self._real.close()
        self.closed.set()

    def load_state(self) -> ZoneState:
        return self._real.load_state()

    def save_state(self, state: ZoneState) -> None:
        if self.save_gate is not None:
            self.save_gate.wait()
        if self.saving_state_fails or self.saves_to_fail > 0:
            self.saves_to_fail = max(0, self.saves_to_fail - 1)
            self.refused_saves += 1
            message = "simulated: the house database refused the write"
            raise StoreError(message)
        self._real.save_state(state)

    def load_channels(self) -> ChannelList:
        return self._real.load_channels()

    def save_channels(self, channels: ChannelList) -> None:
        self._real.save_channels(channels)

    def export_channels(self, path: Path | None) -> ChannelsExport:
        return self._real.export_channels(path)

    def import_channels(self, source: ChannelsText) -> ChannelList:
        return self._real.import_channels(source)

    def is_on(self) -> bool:
        return self._real.is_on()

    def set_switch(self, *, on: bool) -> bool:
        return self._real.set_switch(on=on)

    def load_preferences(self) -> tuple[PreferenceRow, ...]:
        if self.reading_preferences_fails:
            message = "simulated: the house database could not be read"
            raise StoreError(message)
        return self._real.load_preferences()

    def set_preference(
        self, name: PreferenceName, value: PreferenceValue, *, source: PreferenceSource
    ) -> PreferenceRow | None:
        return self._real.set_preference(name, value, source=source)

    def set_preferences(self, values: Mapping[PreferenceName, PreferenceValue], *, source: PreferenceSource) -> None:
        if self.preference_gate is not None:
            self.preference_gate.wait()
        if self.preference_writes_fail:
            self.refused_preference_writes += 1
            message = "simulated: the house database refused the preferences"
            raise StoreError(message)
        self._real.set_preferences(values, source=source)

    def unset_preference(self, name: PreferenceName) -> PreferenceRow | None:
        return self._real.unset_preference(name)

    def load_alarm_book(self, *, since: date) -> AlarmBook:
        return self._real.load_alarm_book(since=since)

    def save_alarm(self, alarm: Alarm) -> None:
        self._real.save_alarm(alarm)

    def remove_alarm(self, name: str) -> bool:
        return self._real.remove_alarm(name)

    def save_alarm_day(self, day: AlarmDay) -> None:
        self._real.save_alarm_day(day)

    def set_alarm_pause(self, through: date | None) -> None:
        self._real.set_alarm_pause(through)

    def replace_library(
        self, archive: Path, *, sha: str, order: ShelfOrder, max_bad_fraction: float, max_unpacked_bytes: int
    ) -> LibraryReport:
        return self._real.replace_library(
            archive, sha=sha, order=order, max_bad_fraction=max_bad_fraction, max_unpacked_bytes=max_unpacked_bytes
        )

    def library_status(self) -> LibraryStatus | None:
        return self._real.library_status()

    def resolve_library(self, number: str, *, order: ShelfOrder) -> LibraryPick | None:
        return self._real.resolve_library(number, order=order)

    def shelf_step(
        self, shelf: Shelf, *, from_station: str | None, steps: int, order: ShelfOrder
    ) -> LibraryPick | None:
        return self._real.shelf_step(shelf, from_station=from_station, steps=steps, order=order)

    def shelf_candidates(self, shelf: Shelf, *, after: int, limit: int, order: ShelfOrder) -> tuple[LibraryPick, ...]:
        return self._real.shelf_candidates(shelf, after=after, limit=limit, order=order)

    def favourites(self) -> tuple[FavouriteRow, ...]:
        return self._real.favourites()

    def add_favourite(self, favourite: Favourite, *, now: datetime) -> None:
        self._real.add_favourite(favourite, now=now)

    def remove_favourite(self, favourite: Favourite) -> None:
        self._real.remove_favourite(favourite)

    def library_shelves(self, *, order: ShelfOrder) -> tuple[ShelfSummary, ...]:
        return self._real.library_shelves(order=order)

    def countries_without_a_shelf(self, *, order: ShelfOrder) -> int:
        return self._real.countries_without_a_shelf(order=order)

    def shelf_page(
        self, shelf: Shelf, *, only: ShelfFilter, after: int, limit: int, order: ShelfOrder
    ) -> ShelfPage | None:
        return self._real.shelf_page(shelf, only=only, after=after, limit=limit, order=order)

    def search_library(self, folded: str, *, limit: int, order: ShelfOrder) -> tuple[SearchHit, ...]:
        return self._real.search_library(folded, limit=limit, order=order)


def _ports_with_a_store_that_can_fail(
    created: list[_StoreThatCanFail], *, stop_bound_s: float | None = None
) -> ZoneServicePorts:
    """The production ports, except that the store the service opens is the wrapper above.

    Injected at the ``open_store`` port, which is exactly the seam the service already takes a
    ``HouseStore`` through, never a monkeypatch of the store's own internals. ``stop_bound_s``
    shortens how long the worker's close waits for a call that never ends, through the worker's
    own constructor at the ``off_the_loop`` port.
    """

    def _open_store(database: str, *, password: Secret | None, log: LogFn) -> HouseStore:
        store = _StoreThatCanFail(open_house_store(database, password=password, log=log))
        created.append(store)
        return store

    production = build_production().zone_ports
    if stop_bound_s is None:
        return replace(production, open_store=_open_store)

    def _off_the_loop(store: HouseStore, /, *, log: LogFn) -> ServiceStore:
        return StoreWorker(store, log=log, stop_bound_s=stop_bound_s)

    return replace(production, open_store=_open_store, off_the_loop=_off_the_loop)


@asynccontextmanager
async def _running_with_a_store_that_can_fail(
    options: ServiceOptions, logs: list[str]
) -> AsyncGenerator[tuple[ZoneService, _StoreThatCanFail]]:
    """The real wiring, except the store the service opens is the wrapper above."""
    created: list[_StoreThatCanFail] = []
    ports = _ports_with_a_store_that_can_fail(created)
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await eventually(lambda: len(created) == 1, "the service opened its store")
        yield service, created[0]
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_stop_that_lands_inside_the_dissolve_still_dissolves_the_zone_and_frees_the_ports(
    world: World, tmp_path: Path
) -> None:
    """A stop that arrives while the switch-off is still telling the boxes must finish the job.

    The dissolve is one HTTP call per box, sent to every box at once, and a real box takes tens of
    milliseconds to answer - so a SIGINT right after ``switch off`` (which is how a deploy stops
    the unit) lands while the service waits for the answers. Whatever the stop interrupted, every
    box must still be told, and the master's five listeners must still be closed: a master nobody
    holds any more keeps its ports until the process exits, and the boxes it never reached stay in
    a zone whose master has gone.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        await _both_wake(world)
        for box in (world.studio, world.hallway):
            box.slow["POST /setZone"] = 1.0
        _flip(options, on=False)
        await eventually(
            lambda: len(dissolves(world.studio)) == 1 and len(dissolves(world.hallway)) == 1,
            "both boxes have the dissolve and the service is waiting for their answers",
        )
    # The stop has run to its end here: _running waited for the service task.
    assert len(dissolves(world.studio)) >= 1, "the studio was told the zone is over"
    assert len(dissolves(world.hallway)) >= 1, "the hallway was told the zone is over"
    await nothing_answers_on(MASTER, 8090, timeout=2.0)
    await nothing_answers_on(MASTER, 40002, timeout=2.0)
    await nothing_answers_on(MASTER, 40030, timeout=2.0)


async def test_a_store_that_cannot_save_state_does_not_stop_the_dissolve(world: World, tmp_path: Path) -> None:
    """A StoreError while remembering where MPD was must not abort the stand-down: the speakers
    still hear the zone dissolve, and the failure is logged rather than swallowed or left to leave
    the house bound to a master that is already gone."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running_with_a_store_that_can_fail(options, logs) as (service, store):
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            store.saving_state_fails = True
            _flip(options, on=False)

            await eventually(
                lambda: len(dissolves(world.studio)) == 1 and len(dissolves(world.hallway)) == 1,
                "both boxes were told the zone is over although the state write failed",
            )
            await eventually(lambda: service.master is None, "the master is gone, not merely idle")
            await eventually(
                lambda: any("could not remember where mpd was" in line for line in logs),
                "the failed write was logged rather than swallowed",
            )
        assert positions_of(options) == {}, "the position that failed to save is not there afterwards"
        # Every failed write said ONCE: by the one who knows what it was for when somebody awaited
        # it, and generically only when nobody did. A generic line as well would put two errors in
        # the log for one write, and the second tells the reader nothing.
        assert sum("could not remember where mpd was" in line for line in logs) == 1, logs
        assert len(_failed_saves_said(logs)) == store.refused_saves, logs


def _failed_saves_said(logs: list[str]) -> list[str]:
    """Every line saying a state save failed, whoever said it: the caller, the service, or the store."""
    saying = (
        "could not remember where mpd was, so the house dissolves without it",
        "the house state was not saved",
        "save_state failed after its caller had stopped waiting",
        "fading back up failed",
    )
    return [line for line in logs if any(said in line for said in saying)]


STAND_DOWN_WITHIN_S = STAND_DOWN_SAVE_S + 3.0
"""How long a stop may take while the house database hangs: the stand-down's bounded save, the
worker's shortened close bound below, and the dissolve itself, with room for a busy machine."""


async def test_a_database_that_hangs_at_the_stop_does_not_keep_the_zone_from_being_dissolved(
    world: World, tmp_path: Path
) -> None:
    """The stop is bounded however long the database takes: the speakers are waiting on it.

    A PostgreSQL host in a network black hole keeps a call in ``recv`` for minutes, and nothing on
    the loop can interrupt a call on the database thread. The stand-down's own save - where MPD had
    got to - queues behind it, and it came BEFORE the dissolve, so the dissolve waited too; then the
    close waited, and the process could not exit. Here the database stops answering just before the
    stop, and the stop must still tell both boxes, close the master's ports and end the run within
    a bound. A save is not lost by giving up on it: it stays queued, and here the database then
    refuses every one that was waiting, each of which is said exactly once - by the worker when
    whoever asked had already stopped waiting, as the stand-down has.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []
        created: list[_StoreThatCanFail] = []
        service = ZoneService(
            options, log=recording_into(logs), ports=_ports_with_a_store_that_can_fail(created, stop_bound_s=0.5)
        )
        task = asyncio.create_task(service.run())
        gate = threading.Event()
        try:
            await eventually(lambda: len(created) == 1, "the service opened its store")
            (store,) = created
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            store.save_gate = gate
            store.saving_state_fails = True
            started = time.monotonic()
            task.cancel()
            done, _pending = await asyncio.wait({task}, timeout=STAND_DOWN_WITHIN_S + 5.0)
            took = time.monotonic() - started
        finally:
            gate.set()
            if not task.done():
                task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        assert task in done, f"the stop was still waiting on the database after {took:.1f} s"
        assert took < STAND_DOWN_WITHIN_S, f"the stop took {took:.1f} s"
        assert len(dissolves(world.studio)) >= 1, "the studio was told the zone is over"
        assert len(dissolves(world.hallway)) >= 1, "the hallway was told the zone is over"
        await nothing_answers_on(MASTER, 8090, timeout=2.0)
        assert any("could not remember where mpd was" in line for line in logs), logs

        await eventually(store.closed.is_set, "the close queued behind the stuck save ran once it ended")
        assert store.refused_saves >= 1, "the control: the stuck saves really did fail once let through"
        # Waited for rather than read at once: the close is set on the store's thread, and each
        # failure reaches the log only a few turns of the loop LATER - one hop into the worker's
        # answer, one more to whoever asked for a save it did not await. Read the moment the close
        # is seen, the count was short by whichever lines had not landed yet.
        await eventually(
            lambda: len(_failed_saves_said(logs)) == store.refused_saves,
            f"each of the {store.refused_saves} refused saves said exactly once",
        )


async def test_a_save_that_fails_at_the_end_of_a_fade_is_said_once_in_the_house_log(
    world: World, tmp_path: Path
) -> None:
    """The fade runs on a task nobody awaits, so whatever its last save raises must be said by it.

    A fade that reaches the top writes the box's level down as put back, and that save is awaited:
    a store that refuses it raises into the fade task. Nothing retrieves that task - the stop only
    waits for fades still running - so the failure used to surface only as asyncio's own "Task
    exception was never retrieved", at whatever moment the task was collected, in a log that is not
    the house's. The box is at its level either way; what the house log needs is the one line.
    """
    complaints: list[dict[str, object]] = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: complaints.append(context))
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.studio.volume = 24
    try:
        async with _running_with_a_store_that_can_fail(options, logs) as (_service, store):
            await _wake_on_preset(world.studio, STUDIO_ID, 1)
            # Armed once the climb has begun: the join's own saves - the level before the mute, and
            # who the zone belongs to - are behind it by then, so the save refused is the fade's last.
            await eventually(lambda: len(_volume_writes(world.studio)) >= 2, "the climb has begun")
            store.saves_to_fail = 1
            await eventually(lambda: store.refused_saves == 1, "the fade's last save was refused")
            assert world.studio.volume == 24, "the control: the fade reached the top before its save failed"
            await eventually(lambda: _failed_saves_said(logs) != [], "the failed save was said")
            gc.collect()
            for _ in range(3):
                await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(previous)
    assert len(_failed_saves_said(logs)) == store.refused_saves == 1, logs
    assert complaints == [], f"asyncio had nothing of its own to report: {complaints}"


STALL_S = 0.2
"""How long every call to the slow store below sleeps: most of ten frame periods, so a loop that
waited for one would miss its clock and its frames by a margin no scheduler could explain."""


@asynccontextmanager
async def _running_on_a_slow_store(
    options: ServiceOptions, logs: list[str], *, stall_s: float
) -> AsyncGenerator[tuple[ZoneService, SlowStore]]:
    """The real wiring, except the store the service opens is a :class:`SlowStore` over the real one.

    Injected at the ``open_store`` port, the seam the service takes its store through, so what the
    service does with it - which thread, in which order, and whether the loop waits - is the
    production wiring's answer and not the test's.
    """
    created: list[SlowStore] = []

    def _open_store(database: str, *, password: Secret | None, log: LogFn) -> HouseStore:
        store = SlowStore(open_house_store(database, password=password, log=log), stall_s=stall_s)
        created.append(store)
        return store

    ports = replace(build_production().zone_ports, open_store=_open_store)
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await eventually(lambda: len(created) == 1, "the service opened its store")
        yield service, created[0]
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _beat(gaps: list[float]) -> None:
    """Turn on the loop every few milliseconds and write down how long each turn really took.

    A task of the service's own loop, so it can only run when nothing else holds that loop: a gap
    far longer than the sleep is the loop having been kept from turning, which is exactly what the
    zone's clock and frames would feel.
    """
    last = time.monotonic()
    while True:
        await asyncio.sleep(0.005)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


async def test_the_loop_keeps_turning_while_the_house_database_is_slow(world: World, tmp_path: Path) -> None:
    """No database call runs on the event loop, on either backend (backlog rank 199).

    The loop that serves the house also times the zone: the clock on UDP 40005 and the frames on
    TCP 40003 are answered from it. Measured 2026-09-29, a state save on PostgreSQL took up to
    10.75 ms and one on SQLite, with ``synchronous = FULL``, stalled for 20 to 24 ms - most of a
    frame period, on that loop. Every call here sleeps far longer than either, so the gap it would
    leave in the heartbeat cannot be mistaken for scheduling noise.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    gaps: list[float] = []
    beating = asyncio.create_task(_beat(gaps))
    try:
        async with _running_on_a_slow_store(options, logs, stall_s=STALL_S) as (_service, store):
            # One box waking is enough: the pass that takes it writes down who the zone belongs
            # to, which is a state save, and the switch and the preferences are polled throughout.
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(
                lambda: bool(store.named("save_state")) and len(store.named("is_on")) >= 2,
                "the service saved its state and polled the switch, both through the slow store",
            )
    finally:
        beating.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beating
    assert store.stalls >= 5, "the control: the database really was slow, call after call"
    assert gaps, "the control: the heartbeat ran"
    assert max(gaps) < STALL_S / 2, f"the loop stood still for {max(gaps) * 1000:.0f} ms while the database worked"


async def test_every_database_call_the_service_makes_runs_on_one_thread_that_ends_with_the_run(
    world: World, tmp_path: Path
) -> None:
    """One thread, and never the loop's: open first, every read and write, close last, all there.

    One, because a single worker is what keeps two saves in the order they were asked for and keeps
    a SQLite connection on the thread that made it; and it must be gone once the run has ended, or
    every restart in a long-lived process would leave one behind.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    loop_thread = threading.current_thread()

    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (_service, store):
        await _both_wake(world)
        await eventually(
            lambda: bool(store.named("save_state")) and len(store.named("is_on")) >= 2,
            "the service saved its state and polled the switch",
        )

    names = [call.name for call in store.calls]
    assert names[0] == "open", names[:3]
    assert names[-1] == "close", names[-3:]
    threads = {call.thread for call in store.calls}
    assert len(threads) == 1, sorted(thread.name for thread in threads)
    (worker,) = threads
    assert worker is not loop_thread, "a database call ran on the event loop"
    assert not worker.is_alive(), "the database thread outlived the run"


async def test_a_write_still_queued_when_the_service_stops_is_written_before_the_database_is_closed(
    world: World, tmp_path: Path
) -> None:
    """A stop must not lose what the house decided just before it.

    A double thumbs down is read on the reader, which may not wait, so its save is queued rather
    than awaited - and here that save is slow enough to still be running when the stop has done
    everything else and comes to close the database. The run ends only once it has landed, and
    every save queued behind it: a restart must find the box still out.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (_service, store):
        await _both_wake(world)
        # Both fades have put their boxes back and saved that, so the next save is the reader's.
        await eventually(lambda: not _state_of(options).muted, "the joins have finished writing")
        store.save_stalls = [1.5]
        readers_save = len(store.named("save_state"))
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
        await eventually(
            lambda: any("out of multiroom, on its own from here" in line for line in logs), "the double tap was read"
        )
        assert STUDIO_ID not in out_of_multiroom(options), "the control: the write is still on its way at the stop"

    assert out_of_multiroom(options) == (STUDIO_ID,), "the queued write reached the database before it was closed"
    assert store.calls[-1].name == "close", [call.name for call in store.calls[-3:]]
    # The READER's save, not a later one that happens to carry the same flag: it is the first save
    # asked for after the tap, and it was taken before the pass let the studio go, so the studio is
    # still one of the members it records. A pass's save after the release would not list it.
    first_after_the_tap = store.saved[readers_save]
    assert first_after_the_tap.out_of_multiroom == (STUDIO_ID,), first_after_the_tap
    assert STUDIO_ID in first_after_the_tap.members, "the first save after the tap was the reader's own"


async def test_a_save_the_reader_could_not_wait_for_is_said_when_it_fails_and_the_house_goes_on(
    world: World, tmp_path: Path
) -> None:
    """A double thumbs down is read on the reader, which queues its save and goes on.

    So a save that fails there has nobody to raise into. It must be said - a lost write is the one
    thing worth a line - and it must not take the service with it: the decision is still held,
    and the next save writes the whole state again.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running_with_a_store_that_can_fail(options, logs) as (service, store):
        await _both_wake(world)
        # Both fades have put their boxes back and saved that, so the next save is the reader's.
        await eventually(lambda: not _state_of(options).muted, "the joins have finished writing")
        store.saves_to_fail = 1
        await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)

        await eventually(
            lambda: any(line.startswith(f"{ERROR_KIND}: the house state was not saved") for line in logs),
            "the failed save was said",
        )
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the house went on and let the studio go")
        assert service.master is not None, "the zone is still held"
        await eventually(
            lambda: out_of_multiroom(options) == (STUDIO_ID,), "the next save wrote the decision the failed one lost"
        )


async def test_the_position_survives_a_restart_and_the_book_goes_on_where_it_stopped(
    world: World, tmp_path: Path
) -> None:
    """The whole of Task 5 from the outside: a run ends, another starts, and the book goes on.

    The resume is ONE ``seek``, naming the entry and the offset together. It was a command list
    of ``play`` then ``seekcur`` until 2026-09-21, when that sequence was measured segfaulting
    MPD 0.24.6 on a container host - see ``adapters/mpd/client.py`` and the upstream
    issue it names. A single ``seek`` cannot race the decoder, and it is still one exchange, so
    the flat never hears the top of the track.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as first:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(first) or "").endswith("?c=12"), "the zone is on the MPD channel")

        # The run has ended, so nothing is still on its way: the stand-down is in run()'s finally.
        assert positions_of(options) == {"12": AT_61_5}, "the stand-down wrote it down"
        before, joined = len(fake.seen), len(joins(world.studio))

        async with _running(options, logs) as second:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            # The JOIN is the later of the two: the pass asks MPD and then hands the box the zone
            # document, so a wait on what mpd was told would assert on something still on its way.
            await eventually(lambda: len(joins(world.studio)) > joined, "the studio was taken in by the NEW run")

            assert _playing(second).endswith("?c=12"), "the new run came back on the MPD channel"
            assert "seek 2 41.500" in fake.seen[before:], "and asked mpd for that file, a little before where it was"
            assert not [line for line in fake.seen[before:] if line.startswith("seekcur")], (
                "seekcur after a play is what segfaults mpd 0.24.6"
            )


async def test_a_stopped_mpd_does_not_overwrite_a_real_position_with_the_start_of_the_book(
    world: World, tmp_path: Path
) -> None:
    """A stopped MPD carries no ``elapsed`` key at all, and reading an absent key as 0.0 would
    write the start of the book over a real position with nothing to report - the channel would
    simply begin again next time, which is the one failure this feature can cause."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")
            await _press_preset(world.studio, STUDIO_ID, 1)
            # On the STATION rather than on the state file, because the file is written first: a
            # wait on it returns while the channel change is still on its way, and the presses
            # below then land inside the window still open here and become one long number.
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "the house left the book")
            assert positions_of(options) == {"12": AT_61_5}, "a real position was written down"

            # Now MPD is stopped, which is what it looks like after somebody restarted it.
            fake.status_lines = ["state: stop"]
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the house came back to the book")
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=1"), "and left it again")

            assert positions_of(options) == {"12": AT_61_5}, "the real position is still there"

            # And the house still works, which is the half the assertion above cannot see: a
            # position written as None rather than skipped leaves that same file untouched,
            # because the write raises on its way to disk and takes the dialling worker with it.
            # Measured: without this the guard could be deleted and this test still passed.
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the service is still dialling")


async def test_a_box_woken_onto_a_selection_that_is_no_preset_is_still_taken_in(world: World, tmp_path: Path) -> None:
    """PROBE (rank 19). A box switched on resumes whatever it last had, which need not be a preset.

    Measured in the flat 2026-09-20 at 08:10:05: Room1 was switched on and the only line the
    service wrote was ``ignoring '0', which no preset key can press``. A box reports a selection
    that is not in one of its six preset slots as ``<preset id="0">`` (four of them in
    ``research/captures/2026-09-07-live-run-2/observer.jsonl``), and what it had last was the
    zone's own stream from before the master let it go.

    The press is the proof that somebody is standing there. Here it is thrown away: the house is
    silent, so ``_may_choose_the_channel`` says yes and the press goes to the dialler, which
    cannot use the digit - and neither branch that marks a wake is reached.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        assert _station_url(service) is None, "precondition: the house is playing nothing"
        assert service.policy.is_asleep(STUDIO_ID), "precondition: the box is in standby"

        await _press_preset(world.studio, STUDIO_ID, 0)

        await eventually(lambda: len(joins(world.studio)) == 1, "the box that was switched on was taken in")


async def test_an_awake_box_selecting_something_that_is_no_preset_is_left_alone(world: World, tmp_path: Path) -> None:
    """The other side of the rule above, and the reason it asks whether the box was ASLEEP.

    A selection that is no preset is also what a box reports when somebody switches it to
    Bluetooth while it is awake (four such frames in
    ``research/captures/2026-09-07-live-run-2/observer.jsonl``, all of them
    ``<preset id="0"><ContentItem source="BLUETOOTH">``). Taking that box into the zone would be
    the one thing the membership rule exists to prevent: music taken away from somebody standing
    in the room.

    It is a control rather than a RED - it passes with the rule and without it - and it is here so
    that a later, wider reading of "a press is a wake" cannot be made without something failing.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: service.master is not None, "the switch is on and the master is up")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "the box is awake, not in standby")

        await _press_preset(world.studio, STUDIO_ID, 0)

        # A deliberate bare sleep, not a wait for an event: a negative needs a quiet window, and
        # the wake this denies would be acted on by the very next pass.
        await asyncio.sleep(0.5)
        assert joins(world.studio) == [], "a box somebody switched to something else is not taken into the zone"


async def test_the_house_comes_back_to_the_file_it_left_and_not_the_first_one(world: World, tmp_path: Path) -> None:
    """Heard in the flat 2026-09-20 at 15:43, and it is what the feature's headline promises.

    The house was on the fifth file of a channel; the state file recorded 1.539 seconds and
    nothing else, and dialling the channel again played the FIRST file 1.5 seconds in. MPD names
    the queue position in the same ``status`` the offset is read from (``song``), so the entry was
    read and then dropped.

    The resume stays ONE exchange; what this test is about is which ENTRY it names. Since
    2026-09-21 that exchange is a single ``seek <songpos> <time>`` rather than a command list of
    ``play`` and ``seekcur``, because the list segfaults MPD 0.24.6 - so the entry is now the
    first argument of the seek rather than the argument of a play.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []

        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on the MPD channel")

            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(
                lambda: (_station_url(service) or "").endswith("?c=1"), "the house left it for the radio one"
            )
            before = len(fake.seen)

            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(
                lambda: (_station_url(service) or "").endswith("?c=12"), "the house came back to the MPD channel"
            )
            await eventually(lambda: "seek 2 41.500" in fake.seen[before:], "the file and the offset were asked for")

            asked = [line for line in fake.seen[before:] if line.startswith(("seek ", "play "))]
            assert asked == ["seek 2 41.500"], "the file it left, the offset it left, and one exchange"
            assert "play 0" not in fake.seen[before:], "and never the first file"


async def test_a_held_step_key_acts_once_at_the_threshold_and_not_again_at_the_release(
    world: World, tmp_path: Path
) -> None:
    """The gesture rule from the outside, on the key that had no hold before it.

    Two things are asserted together because getting either wrong is invisible in the other. The
    hold ACTS - a key held past the threshold does something, rather than reading as a remote that
    missed the press - and it acts ONCE: the press collected a step on its way down, so a hold
    that did not drop it would move the house twice for one gesture. Since the threshold is longer
    than the dialling window, the step must also not act as a tap while the key is still down. The rotation here is two
    channels, so two steps would land back where it started and look exactly like nothing having
    happened at all.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(lambda: _station_url(service) is not None, "the house is playing")
        assert _playing(service).endswith("?c=1"), "precondition: the house is on the first channel"

        await _hold_key(STUDIO_IP, KeyName.NEXT_TRACK, threshold_s=options.hold_threshold_s)

        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the held key stepped the channel")
        assert [line for line in logs if "held NEXT_TRACK" in line] != [], (
            "a live run has to be able to see which gesture the house read"
        )
        # A deliberate bare sleep, not a wait for an event: it establishes that nothing further is
        # pending, which is what makes the reading below mean one step rather than two.
        await asyncio.sleep(0.5 + 0.3)
        assert _playing(service).endswith("?c=12"), "one gesture is one step; two would return to the first"


async def test_a_step_key_tapped_slower_than_the_window_steps_once(world: World, tmp_path: Path) -> None:
    """A step key down longer than the window and shorter than the hold threshold is ONE tap.

    Its step is collected at the press, and the window can now close while the key is still down.
    Acting then read the key as a tap and, had it stayed down to the threshold, as a hold as well.
    Here it comes up at 0.75 s against a 0.5 s window and a 1.0 s threshold: one step, onto the
    second of two channels. Two would land back on the first and look like nothing happened.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(lambda: _station_url(service) is not None, "the house is playing")
        assert _playing(service).endswith("?c=1")

        await _press_for(STUDIO_IP, KeyName.NEXT_TRACK, seconds=0.75)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the tap stepped the channel")
        # A deliberate bare sleep: past the threshold and a window after it, so a second step
        # would have acted by now.
        await asyncio.sleep(options.hold_threshold_s + 0.5)
        assert _playing(service).endswith("?c=12"), "one tap is one step"
    assert not any("held NEXT_TRACK" in line for line in logs), "and it was never read as a hold"


async def test_a_thumb_let_go_just_after_the_threshold_is_a_hold_and_not_a_tap(world: World, tmp_path: Path) -> None:
    """The gesture a person actually makes: held barely past the hold threshold, then let go at once.

    What this does NOT pin is the race between the loop and the release, although it was written
    for it: the loop re-checks every ``DIAL_TICK_S``, 50 ms, so it reports the hold before a
    release sent 50 ms after the threshold can arrive, and removing the guard that refuses a late
    release leaves this test green (mutation-verified 2026-09-20). The race is staged exactly in
    ``tests/test_longpress.py::TestWhoeverNoticesFirst``, where the clock is an argument; here the
    only honest claim is the end-to-end one - a thumb held just past the threshold takes a channel
    out of the rotation rather than reading as a tap.
    """
    options = _rotation_world(world, tmp_path, numbers=("1", "12", "13"))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(lambda: _station_url(service) is not None, "the house is playing")

        # Press, wait out the threshold, and release IMMEDIATELY - no pause for the loop to notice.
        await _forward_key(STUDIO_IP, KeyName.THUMBS_DOWN, KeyState.PRESS)
        await asyncio.sleep(options.hold_threshold_s + 0.05)
        await _forward_key(STUDIO_IP, KeyName.THUMBS_DOWN, KeyState.RELEASE)

        await eventually(
            lambda: _channels_of(options).rotation_numbers() == ("12", "13"), "the held thumb moved the rotation"
        )
        assert not any("thumbed down once" in line for line in logs), "and it was never read as a tap"


SLOW_START_S = 4.0
"""How long the slow station holds its body back, which is the wait a gesture must not sit behind.

Well inside ``FIRST_BYTES_TIMEOUT_S`` (10 s), so the station start is WAITING rather than giving
up, and long enough that half of it is still a generous ceiling for a gesture that acts at a
0.3 s window.
"""


async def test_a_gesture_acts_at_its_window_while_a_slow_station_is_still_starting(
    world: World, tmp_path: Path
) -> None:
    """A press must not wait for somebody else's server (OPEN-WORK rank 172).

    Measured in the flat 2026-09-20: a key held at 22:37:27.611 was due at its 0.6 s window and was
    acted on at 22:37:32.880, 4.67 s late, because a competing step five milliseconds earlier had
    put the loop inside a station start. In the room that is: hold a key, nothing happens, five
    seconds later the house jumps.

    Two constraints of ours caused it and BOTH have to go, which is why one test covers them: the
    pass lock was held across ``master.play``, so press N waited for press N-1; and the deadline
    loop awaited the action it dispatched, so press N was not even SEEN while N-1 was fetching.
    ``ZoneMaster.play`` was written for exactly this - it bumps a generation, takes its own lock
    AFTER the wait, and the older call gives up - and its docstring says so: "no press is made to
    wait ten seconds on another". We were re-imposing the wait it exists to avoid.

    The ceiling is half the slow station's delay: a run that acts at the window lands near 0.5 s,
    and one that sits behind the fetch cannot get in under 2.0 s however the machine is loaded. The
    window is the option's own FLOOR rather than a number typed here, which is as short as the
    record allows and keeps the margin at its widest.
    """
    slow, slow_url = await _station(os.urandom(200_000), first_byte_delay=SLOW_START_S)
    options = _options(world, tmp_path, seed=True, dial_window_s=WINDOW_FLOOR_S)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="Quick", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="2", name="Slow", kind=ChannelKind.RADIO, url=slow_url),
                Channel(number="3", name="Third", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=3"),
            )
        ),
    )
    _save_state(options, ZoneState(channel="1", members=()))
    logs: list[str] = []

    try:
        async with _running(options, logs) as service:
            await eventually(lambda: service.master is not None, "the switch is on and the master is up")
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 1, "the box is in the zone on the quick channel")

            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(
                lambda: any("dialled 2: Slow" in line for line in logs),
                "the slow channel was dialled, so the service is now inside its wait for first bytes",
            )

            await _press_preset(world.studio, STUDIO_ID, 3)
            await eventually(
                lambda: any("dialled 3: Third" in line for line in logs),
                "the next number acted at its own window rather than behind the slow station",
                timeout=SLOW_START_S / 2,
            )
    finally:
        slow.close()


# --- OPEN-WORK rank 11 step 3: a channel that plays a DIRECTORY ----------------------------------

BOOK_IN_DATABASE_ORDER = ["Buch/10.mp3", "Buch/2.mp3", "Buch/Bonus/01.mp3"]
"""What ``listall`` answers, in MPD's database order: 10 before 2, as measured."""
BOOK_IN_PLAY_ORDER = ["Buch/2.mp3", "Buch/10.mp3", "Buch/Bonus/01.mp3"]
PLAYING_THE_FIRST = ["state: play", "song: 0", "elapsed: 61.500", "duration: 900.000", "playlistlength: 3"]


def _radio_and_directory(world: World, tmp_path: Path, fake: FakeMpd, *, directory: str = "Buch") -> ServiceOptions:
    """Channel 1 a station, channel 12 a directory under MPD's music directory."""
    options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(
                    number="12",
                    name="Buch",
                    kind=ChannelKind.MPD,
                    url=f"{world.station_url}?c=12",
                    mpd_directory=directory,
                ),
            )
        ),
    )
    return options


def _from(seen: list[str], first: str) -> list[str]:
    """What mpd was told from ``first`` on, which is where one channel change begins."""
    assert first in seen, f"mpd was never told {first!r}: {seen}"
    return seen[seen.index(first) :]


async def test_a_directory_channel_is_queued_file_by_file_in_play_order(world: World, tmp_path: Path) -> None:
    """The order is ours (decision C): MPD lists 10 before 2, the channel plays 2 before 10."""
    async with _mpd(directories={"Buch": BOOK_IN_DATABASE_ORDER}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: "play 0" in fake.seen, "mpd was told to play")

            assert _from(fake.seen, 'listall "Buch"')[:8] == [
                'listall "Buch"',
                "clear",
                "repeat 1",
                "command_list_begin",
                'add "Buch/2.mp3"',
                'add "Buch/10.mp3"',
                'add "Buch/Bonus/01.mp3"',
                "command_list_end",
            ]
            assert fake.queue == BOOK_IN_PLAY_ORDER


async def test_a_directory_channel_queues_no_video_files(world: World, tmp_path: Path) -> None:
    """Backlog rank 178: MPD lists a video for its sound track; the channel's queue leaves it out."""
    album = ["Album/02.mp3", "Album/clip.mp4", "Album/01.mp3", "Album/live.MKV"]
    async with _mpd(directories={"Album": album}) as fake:
        options = _radio_and_directory(world, tmp_path, fake, directory="Album")
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: "play 0" in fake.seen, "mpd was told to play")
            assert fake.queue == ["Album/01.mp3", "Album/02.mp3"]
            said = [line for line in logs if "video files" in line]
            assert len(said) == 1, logs
            assert "channel 12: directory 'Album' holds video files (2), which are left out" in said[0]


async def test_a_directory_without_videos_says_nothing_of_videos(world: World, tmp_path: Path) -> None:
    async with _mpd(directories={"Album": ["Album/02.mp3", "Album/01.mp3"]}) as fake:
        options = _radio_and_directory(world, tmp_path, fake, directory="Album")
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: "play 0" in fake.seen, "mpd was told to play")
            assert not [line for line in logs if "video files" in line]


async def test_a_directory_of_videos_only_is_said_to_hold_only_videos(world: World, tmp_path: Path) -> None:
    async with _mpd(directories={"Clips": ["Clips/a.mp4", "Clips/b.webm"]}) as fake:
        options = _radio_and_directory(world, tmp_path, fake, directory="Clips")
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(
                lambda: _said(logs, "directory 'Clips' holds only video files (2), which are not played"),
                "what is there was said",
            )
        assert not _said(logs, "holds no files")
        assert "play 0" not in fake.seen


async def _first_line_starting(fake: FakeMpd, *verbs: str) -> str:
    """The first command mpd was sent with one of these verbs, waited for."""
    await eventually(lambda: any(line.startswith(verbs) for line in fake.seen), f"mpd was sent one of {verbs}")
    return next(line for line in fake.seen if line.startswith(verbs))


async def test_a_place_in_a_video_the_channel_leaves_out_goes_on_with_the_file_after_it(
    world: World, tmp_path: Path
) -> None:
    """Written while videos were queued; its index counts them, so it points past the file after it."""
    album = ["Album/01.mp3", "Album/02.mp4", "Album/03.mp4", "Album/04.mp3", "Album/05.mp3", "Album/06.mp3"]
    async with _mpd(directories={"Album": album}) as fake:
        options = _radio_and_directory(world, tmp_path, fake, directory="Album")
        _save_state(options, ZoneState(positions={"12": Place(track=2, seconds=61.5, file="Album/03.mp4")}))
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            started = await _first_line_starting(fake, "play ", "seek ")
            assert fake.queue[1] == "Album/04.mp3"
            assert started.split()[1] == "1", started


async def test_a_directory_mpd_does_not_have_is_said_by_name_and_costs_no_zone(world: World, tmp_path: Path) -> None:
    """A typo in the channel file, said as what it is - a DIRECTORY - and the zone still moves."""
    async with _mpd() as fake:
        options = _radio_and_directory(world, tmp_path, fake, directory="Bcuh")
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(
                lambda: any("names directory 'Bcuh', which mpd does not have" in line for line in logs),
                "the missing directory was said by name",
            )


async def test_an_empty_directory_is_said_by_name_and_takes_the_old_queue_off(world: World, tmp_path: Path) -> None:
    async with _mpd(directories={"Buch": []}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(
                lambda: any("directory 'Buch' holds no files mpd can play" in line for line in logs),
                "the empty directory was said by name",
            )
            assert _from(fake.seen, 'listall "Buch"')[1:3] == ["clear", "repeat 1"], "the old queue went"
            assert "play 0" not in fake.seen


async def test_leaving_a_directory_channel_remembers_the_file_by_name(world: World, tmp_path: Path) -> None:
    """The index alone would point at another chapter once somebody adds a file in front of it."""
    async with _mpd(status_lines=PLAYING_AT_61_5, directories={"Buch": BOOK_IN_DATABASE_ORDER}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(
                lambda: (_station_url(service) or "").endswith("?c=1"), "the house left it for the radio one"
            )
            await eventually(
                lambda: positions_of(options) == {"12": Place(track=2, seconds=61.5, file="Buch/Bonus/01.mp3")},
                "the place was written down with the file's name",
            )


async def test_coming_back_to_a_directory_finds_the_file_by_name_after_one_was_added(
    world: World, tmp_path: Path
) -> None:
    """Left in 10.mp3, the SECOND file then; a 3.mp3 added since makes it the third."""
    grown = ["Buch/10.mp3", "Buch/2.mp3", "Buch/3.mp3"]
    async with _mpd(directories={"Buch": grown}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        _save_state(options, ZoneState(positions={"12": Place(track=1, seconds=61.5, file="Buch/10.mp3")}))
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: "seek 2 41.500" in fake.seen, "the file was found where it is now")
            assert "seek 1 41.500" not in fake.seen, "and not at the index it had"


async def test_a_held_next_on_a_directory_channel_goes_to_the_next_directory(world: World, tmp_path: Path) -> None:
    """D: a held next is the first file of the next directory, here Buch/Bonus - not the next file."""
    async with _mpd(status_lines=PLAYING_THE_FIRST, directories={"Buch": BOOK_IN_DATABASE_ORDER}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            loaded = len(fake.seen)
            await _hold_key(STUDIO_IP, KeyName.NEXT_TRACK, threshold_s=options.hold_threshold_s)
            await eventually(lambda: "play 2" in fake.seen[loaded:], "mpd was asked for the next directory")
            assert "play 1" not in fake.seen[loaded:], "a held key is not a step to the next file"
            assert _playing(service).endswith("?c=12"), "and the channel did not move"


async def test_a_held_previous_from_inside_a_directory_goes_to_its_first_file(world: World, tmp_path: Path) -> None:
    """G: the CD player's back key. From the THIRD file of Buch a hold goes to its first, where a
    tap would go to the second - so the two gestures cannot be mistaken for each other here."""
    three = ["Buch/1.mp3", "Buch/2.mp3", "Buch/3.mp3", "Buch/Bonus/01.mp3"]
    async with _mpd(status_lines=PLAYING_AT_61_5, directories={"Buch": three}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            loaded = len(fake.seen)
            await _hold_key(STUDIO_IP, KeyName.PREV_TRACK, threshold_s=options.hold_threshold_s)
            await eventually(lambda: "play 0" in fake.seen[loaded:], "mpd was asked for the first file of Buch")
            assert "play 1" not in fake.seen[loaded:], "a held key is not a step to the previous file"


async def test_a_held_next_on_a_stored_playlist_steps_by_directory_too(world: World, tmp_path: Path) -> None:
    """D holds for a stored playlist as well: its entries come from directories too. From the
    first file of A a hold goes to B, where a tap would go to A's second file."""
    playlist = ["A/1.mp3", "A/2.mp3", "A/3.mp3", "B/1.mp3", "B/2.mp3"]
    async with _mpd(status_lines=PLAYING_THE_FIRST, playlists={"hoerbuecher": playlist}) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            loaded = len(fake.seen)
            await _hold_key(STUDIO_IP, KeyName.NEXT_TRACK, threshold_s=options.hold_threshold_s)
            await eventually(lambda: "play 3" in fake.seen[loaded:], "mpd was asked for B/1.mp3")
            assert "play 1" not in fake.seen[loaded:], "a held key is not a step to the next file"


async def test_a_console_allowed_in_the_house_database_is_taken_in_when_it_wakes(world: World, tmp_path: Path) -> None:
    """A stored preference decides from the first pass: the console joins, although no config file names it."""
    options = _options(world, tmp_path)
    assert options.consoles_allowed == (), "the control: nothing but the stored row allows it"
    store = _store_of(options)
    try:
        store.set_preference(PreferenceName.CONSOLES, (CONSOLE_ID,), source=PreferenceSource.CLI)
    finally:
        store.close()
    logs: list[str] = []

    async with _running(options, logs):
        await eventually(
            lambda: any(f"consoles allowed into the zone: {CONSOLE_ID}, set by cli" in line for line in logs),
            "it said so",
        )
        await world.console.notify(now_playing_frame(device_id=CONSOLE_ID, source=RADIO))
        await eventually(lambda: len(joins(world.console)) == 1, "the console was taken into the zone")


# --- Live preferences: the house database read again every switch poll --------------------------


def _said(logs: list[str], text: str) -> bool:
    return any(text in line for line in logs)


async def test_a_window_set_while_the_house_runs_decides_the_next_number(world: World, tmp_path: Path) -> None:
    """2.0 s from the options, 0.5 s from the house database a moment later: 1 then 2 a second apart
    are two numbers now, and 2 is no channel."""
    options = _dialable_world(world, tmp_path, dial_window_s=2.0)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        _set_preference(options, PreferenceName.WINDOW, 0.5)
        await eventually(lambda: _said(logs, "the dialling window is 0.5 s, set by cli"), "it took it")
        await _press_preset(world.studio, STUDIO_ID, 1)
        await asyncio.sleep(1.0)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: _said(logs, "dialled 2: no such channel"), "two numbers, not one")
        assert _playing(service).endswith("?c=1")


async def test_a_window_changed_mid_number_waits_until_that_number_is_read(world: World, tmp_path: Path) -> None:
    """The number somebody is typing is read on the window it began with.

    The change is taken in while the first digit is open - the line saying so is the barrier - and
    the second digit then lands a second later: inside the 2.0 s the number began with, outside the
    0.5 s it would have if the dialler had been handed the new window at once.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=2.0)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        await _press_preset(world.studio, STUDIO_ID, 1)
        _set_preference(options, PreferenceName.WINDOW, 0.5)
        await eventually(lambda: _said(logs, "the dialling window is 0.5 s, set by cli"), "it took it")
        await asyncio.sleep(1.0)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "still one number, 12")


async def test_a_hold_changed_while_a_key_is_down_decides_the_next_hold(world: World, tmp_path: Path) -> None:
    """The key somebody is holding is decided on the threshold it went down with.

    2.0 s from the options, 1.0 s from the house database while the first key is down - the line
    saying so is the barrier - and that key comes up at 1.5 s: a tap on the 2.0 s it began with,
    where the new 1.0 s would already have made it a hold. On a station a held step moves the
    channel as a tap does, so the "held" line is what tells the two apart, and the step is what
    shows the release was read at all. The next key, down for the same 1.5 s, is a hold.

    The step arriving also orders the second press after the hand-over: the dialling worker hands
    the numbers over on its very next turn after booking the step, and the channel only shows as
    playing once a separate start has reached the station.
    """
    options = replace(_dialable_world(world, tmp_path, dial_window_s=WINDOW_DEFAULT_S), hold_threshold_s=2.0)
    down_for_s = 1.5
    held = f"held {KeyName.NEXT_TRACK} for"
    logs: list[str] = []
    loop = asyncio.get_running_loop()

    async with _running(options, logs) as service:
        await _both_wake(world)
        assert _playing(service).endswith("?c=1")
        pressed_at = loop.time()
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        _set_preference(options, PreferenceName.HOLD, 1.0)
        await eventually(lambda: _said(logs, "a key is held after 1.0 s, set by cli"), "it took it")
        assert loop.time() < pressed_at + 1.0, "the control: taken in while the key could not yet be a hold"
        await asyncio.sleep(pressed_at + down_for_s - loop.time())
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.RELEASE)
        await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the key that was down stepped")
        assert not _said(logs, held), "and it was a tap, on the 2.0 s it went down with"

        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await asyncio.sleep(down_for_s)
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.RELEASE)
        await eventually(lambda: _said(logs, held), "the next key held as long is a hold, on the new 1.0 s")


async def test_a_console_taken_off_the_list_leaves_the_zone(world: World, tmp_path: Path) -> None:
    """Allowed only by a stored row, and let go once that row is gone: nothing else changed.

    Nothing else asks for a pass either, so the pass that lets it go is the one the preference
    asks for. The registry poll, which asks for one every time it runs, is pushed out past the
    wait. Every level the fade sets comes back as a ``volumeUpdated`` and, 50 ms after the answer,
    a touch, and each frame asks for a pass - so the row is removed only once the box has sent the
    last of them and the service has had a moment to read it. Waiting on the last LEVEL alone left
    the trailing touch in flight: it raced the preference poll, and when it landed second its pass
    let the console go on the preference's behalf, so the case passed without the take's request.
    """
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    left_within_s = 5.0
    assert left_within_s < options.registry_poll_s, "the control: the registry poll cannot ask for the pass"
    _set_preference(options, PreferenceName.CONSOLES, (CONSOLE_ID,))
    logs: list[str] = []

    async with _running(options, logs) as service:
        await world.console.notify(now_playing_frame(device_id=CONSOLE_ID, source=RADIO))
        await eventually(lambda: CONSOLE_IP in _slaves(service), "the console joined")
        await eventually(lambda: _faded_back(world.console, 30), "and its fade finished")
        await eventually(lambda: not world.console.answering, "and the box sent the last frame its fade caused")
        # A frame already sent is read within a loop turn on loopback; this is margin over that
        # turn, far under the poll that would otherwise ask, so the house is quiet when the row goes.
        await asyncio.sleep(0.2)
        _unset_preference(options, PreferenceName.CONSOLES)
        await eventually(
            lambda: CONSOLE_IP not in _slaves(service),
            "and left once it was no longer allowed",
            timeout=left_within_s,
        )


class _PassCountingMaster(ZoneMaster):
    """The real master, counting the passes that reach it.

    Every pass that holds a zone asks the master which boxes a station change left behind, whoever
    is in the zone and whatever else the pass does, so that call is one tick per pass. A pass that
    changes nothing is otherwise invisible from outside, which is the point of it being idempotent.
    """

    passes = 0

    def slaves_left_on_an_old_stream(self) -> list[str]:
        self.passes += 1
        return super().slaves_left_on_an_old_stream()


@asynccontextmanager
async def _running_counting_passes(
    options: ServiceOptions, logs: list[str]
) -> AsyncGenerator[tuple[ZoneService, Callable[[], int]]]:
    """The real wiring, with the master built through the ``open_zone_master`` port as the counter above."""
    ports = replace(build_production().zone_ports, open_zone_master=_PassCountingMaster)
    service = ZoneService(options, log=recording_into(logs), ports=ports)

    def passes() -> int:
        master = service.master
        return master.passes if isinstance(master, _PassCountingMaster) else 0

    task = asyncio.create_task(service.run())
    try:
        yield service, passes
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _quiet(passes: Callable[[], int], *, for_s: float = 0.3, within_s: float = 5.0) -> int:
    """Wait until no pass has run for ``for_s``, and answer how many had run by then."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + within_s
    seen, since = passes(), loop.time()
    while loop.time() - since < for_s:
        assert loop.time() < deadline, f"the house never went quiet: {passes()} passes"
        await asyncio.sleep(0.02)
        if passes() != seen:
            seen, since = passes(), loop.time()
    return seen


def _questions(logs: list[str], name: str) -> int:
    """How many times a box's answer to "what are you playing" was read, taken or dropped alike."""
    return sum(line.startswith(f"probe: {name}") for line in logs)


async def test_a_preference_take_asks_for_a_pass_only_when_the_console_list_moved(world: World, tmp_path: Path) -> None:
    """Who belongs is the only thing a preference changes that the pass acts on.

    A fade, a rewind, a window or a hold is read where it is used, so a take that moves all four
    asks for no pass. A take that moves the console list asks for one, and that pass is what lets a
    console go (``test_a_console_taken_off_the_list_leaves_the_zone``). The console is allowed from
    the start, so it is in the speaker book: taking it off the list, and allowing it again, asks for
    no registry read - which is the one other thing that would ask for a pass, and the read count
    shows it did not run. The registry poll is pushed out past every wait here, and no box says
    anything.
    """
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    _set_preference(options, PreferenceName.CONSOLES, (CONSOLE_ID,))
    logs: list[str] = []

    def reads() -> int:
        return world.registry.paths.count(DEVICES_PATH)

    async with _running_counting_passes(options, logs) as (_service, passes):
        await eventually(lambda: passes() > 0, "the start ran its pass")
        before = await _quiet(passes)
        _set_preference(options, PreferenceName.FADE, 1.0)
        _set_preference(options, PreferenceName.REWIND, 5.0)
        _set_preference(options, PreferenceName.WINDOW, 0.5)
        _set_preference(options, PreferenceName.HOLD, 1.5)
        for line in (
            "a joining box fades in over 1.0 s, set by cli",
            "an MPD channel starts 5 s back, set by cli",
            "the dialling window is 0.5 s, set by cli",
            "a key is held after 1.5 s, set by cli",
        ):
            await eventually(lambda line=line: _said(logs, line), f"taken in: {line}")
        assert await _quiet(passes) == before, "a take that moved no console asked for a pass"

        read_at_start = reads()
        _unset_preference(options, PreferenceName.CONSOLES)
        await eventually(lambda: _said(logs, "consoles allowed into the zone: none"), "the list was taken in")
        await eventually(lambda: passes() > before, "and the take that moved it asked for a pass", timeout=5.0)
        before = await _quiet(passes)

        _set_preference(options, PreferenceName.CONSOLES, (CONSOLE_ID,))
        await eventually(lambda: sum("consoles allowed into the zone: " in line for line in logs) >= 3, "allowed again")
        await eventually(lambda: passes() > before, "which asked for a pass too", timeout=5.0)
        await _quiet(passes)
        assert reads() == read_at_start, "a console the speaker book already holds needs no registry read"


async def test_a_console_put_on_the_list_while_the_house_runs_is_watched_and_joins_when_it_wakes(
    world: World, tmp_path: Path
) -> None:
    """The other direction, without a restart: a console nobody allowed at start is not even watched.

    The take that allows it asks for a registry read at once rather than at the next poll - the
    registry read is where watching is decided - and the box is asked what it is playing, the
    question every box is asked at start. So its FIRST frame after that is read against standby:
    "radio" is a wake, and it is taken in, with no standby frame sent to it first. The poll is
    pushed out past every wait, so it cannot be what found the console.

    The probe line is the barrier before the wake, because a frame read before the answer lands
    would be overwritten by it; in the house the wake comes long after the question.
    """
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    within_s = 5.0
    assert within_s < options.registry_poll_s, "the control: the registry poll cannot be what finds it"
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: _said(logs, f"({HALLWAY_ID}) at {HALLWAY_IP}"), "the start read the registry")
        assert not _said(logs, f"({CONSOLE_ID}) at {CONSOLE_IP}"), "the control: not watched while not allowed"
        _set_preference(options, PreferenceName.CONSOLES, (CONSOLE_ID,))
        await eventually(lambda: _said(logs, f"({CONSOLE_ID}) at {CONSOLE_IP}"), "watched at once", timeout=within_s)
        await eventually(
            lambda: _said(logs, f"{CONSOLE_NAME}: {SourceName.STANDBY}"),
            "and asked what it is playing",
            timeout=within_s,
        )
        await world.console.notify(now_playing_frame(device_id=CONSOLE_ID, source=RADIO))
        await eventually(lambda: CONSOLE_IP in _slaves(service), "and taken in on its first wake", timeout=within_s)
        reads = [path for path in world.registry.paths if path == DEVICES_PATH]
        assert len(reads) == 2, f"one read at start and one for the take, not a read per loop turn: {len(reads)}"
        # The take's read asked only the box new to the book: a box asked at start is not asked again.
        assert _questions(logs, CONSOLE_NAME) == 1, "the console was asked once"
        assert _questions(logs, "Bose Hallway") == 1, "and a box asked at start was not asked again"


async def test_a_console_put_on_the_list_while_it_plays_the_house_stream_is_taken_in_at_once(
    world: World, tmp_path: Path
) -> None:
    """Awake when it is allowed, and already playing the house's stream: taken in without a wake.

    The answer to the question it is asked is what places it, exactly as at start, and a box
    playing OUR stream belongs by the membership rule. Before a take asked for a registry read
    and asked the box, it waited for the next poll to be watched at all and then for a frame it
    had no reason to send. A console awake on a station of its own is NOT this case: as any box on
    its own station does, it stays out until it goes to standby and is switched on again, or
    somebody dials a channel on it.
    """
    world.console.now_playing = now_playing_document(device_id=CONSOLE_ID, source=RADIO, owner=MASTER_ID)
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    within_s = 5.0
    assert within_s < options.registry_poll_s, "the control: the registry poll cannot be what finds it"
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: _said(logs, f"({HALLWAY_ID}) at {HALLWAY_IP}"), "the start read the registry")
        assert not joins(world.console), "the control: not taken in while not allowed"
        _set_preference(options, PreferenceName.CONSOLES, (CONSOLE_ID,))
        await eventually(lambda: CONSOLE_IP in _slaves(service), "taken in at once", timeout=within_s)


async def test_a_box_the_registry_adds_after_the_start_is_taken_in_on_its_first_wake(
    world: World, tmp_path: Path
) -> None:
    """Any box first listed mid-run is asked what it is playing, as every box is at start.

    Without the question its first frame is the first thing the service hears from it, and a
    frame saying "radio" alone reads as a box on its own station rather than one just switched
    on - so a box added to the registry mid-run was not taken in on its first wake, only on the
    one after. No standby frame is sent to it here: its answer is what says it was asleep.
    """
    entries = json.loads(devices_at({STUDIO_ID: STUDIO_IP, HALLWAY_ID: HALLWAY_IP, CONSOLE_ID: CONSOLE_IP}))
    world.registry.body = json.dumps([entry for entry in entries if entry["device_id"] != HALLWAY_ID])
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await eventually(lambda: _said(logs, f"({STUDIO_ID}) at {STUDIO_IP}"), "the start read the registry")
        assert not _said(logs, f"({HALLWAY_ID}) at"), "the control: the hallway is not listed yet"
        world.registry.body = json.dumps(entries)
        await eventually(lambda: _said(logs, f"({HALLWAY_ID}) at {HALLWAY_IP}"), "watched from the next registry read")
        await eventually(lambda: _said(logs, f"Bose Hallway: {SourceName.STANDBY}"), "and asked what it is playing")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: HALLWAY_IP in _slaves(service), "and taken in on its first wake", timeout=5.0)
        # Two more reads: the poll reads, then asks, then waits, so the question that followed the
        # first of them has been answered by the time the second starts.
        read = world.registry.paths.count(DEVICES_PATH)
        await eventually(lambda: world.registry.paths.count(DEVICES_PATH) >= read + 2, "the poll went on reading")
        assert _questions(logs, "Bose Hallway") == 1, "the late box was asked once, not on every read"
        assert _questions(logs, "Bose Studio") == 1, "and a box asked at start was not asked again"


def _listed_mid_run(world: World, *late: str) -> list[dict[str, object]]:
    """Leave ``late`` out of the device list the start reads, and answer the whole list to hand back later."""
    entries: list[dict[str, object]] = json.loads(
        devices_at({STUDIO_ID: STUDIO_IP, HALLWAY_ID: HALLWAY_IP, CONSOLE_ID: CONSOLE_IP})
    )
    world.registry.body = json.dumps([entry for entry in entries if entry["device_id"] not in late])
    return entries


def _answered(logs: list[str], name: str, source: str) -> bool:
    """Whether the service has done with a box's answer, whether it took it or dropped it."""
    return any(line.startswith("probe: ") and name in line and source in line for line in logs)


@pytest.mark.parametrize(
    "clock_step_s",
    [
        pytest.param(0.0, id="one-clock"),
        # The wall clock set back an hour between the question and the frame - an NTP correction,
        # or somebody setting the date. The frame then carries a time EARLIER than the moment the
        # question went out, and a rule comparing the two read the stale answer as the newer word.
        pytest.param(-3600.0, id="the-clock-stepped-back"),
    ],
)
async def test_an_answer_the_box_contradicted_on_the_way_is_dropped_and_leaves_it_off(
    world: World, tmp_path: Path, clock_step_s: float
) -> None:
    """A box switched off while its answer is on the wire stays off: the frame is the newer word.

    The hallway is listed mid-run, awake on a station of its own, and asked what it is playing;
    the box takes its answer when the question arrives and the body is held back on the wire.
    Meanwhile somebody switches it off and it says STANDBY. Read after that frame, the stale
    "radio" is standby-then-radio, which is a wake, and the pass took the box in - switching back
    on a box a person had just switched off. The answer is dropped instead, because the box has
    named a source in a frame of its own since the question went out.

    "Since" is the ORDER the reader took things in, never a comparison of two wall-clock readings:
    the second arm stamps the STANDBY frame an hour before the question, which is what a clock set
    back in between produces, and the answer must still be dropped.

    The last step is the liveness pair: the same box, really switched on afterwards, IS taken in,
    so nothing unrelated kept it out while the answer was being refused.
    """
    entries = _listed_mid_run(world, HALLWAY_ID)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=RADIO)
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        try:
            await eventually(lambda: _said(logs, f"({STUDIO_ID}) at {STUDIO_IP}"), "the start read the registry")
            world.registry.body = json.dumps(entries)
            await eventually(lambda: "/now_playing" in world.hallway.paths(), "the hallway was asked what it plays")
            frames.clock_step_s = clock_step_s
            await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
            await eventually(lambda: service.policy.is_asleep(HALLWAY_ID), "the service read it switching off")
            # Only that frame: after the step every reading, the service's and the observer's
            # alike, is on the new clock, and unshifted they agree with each other again.
            frames.clock_step_s = 0.0
        finally:
            released.set()
        await eventually(lambda: _answered(logs, "Bose Hallway", RADIO), "the held answer arrived")
        assert service.policy.is_asleep(HALLWAY_ID), "the stale answer overwrote the box switching itself off"
        # A pass that took the stale answer runs within a loop turn or two on loopback; this is
        # margin over it, so a join that was going to happen has happened.
        await asyncio.sleep(0.5)
        assert not joins(world.hallway), "a box somebody switched off was taken into the zone"

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: HALLWAY_IP in _slaves(service), "the control: a real wake takes it in", timeout=5.0)


async def test_a_box_switched_off_while_the_start_asks_it_is_not_taken_in_on_its_answer(
    world: World, tmp_path: Path
) -> None:
    """The start's own round reads the frames sent during it, so a stale answer cannot take a box in.

    A previous run died without dissolving the zone: the studio is remembered as a member and is
    still on our stream. The start asks it what it plays, the box takes its answer as the question
    arrives, and the body is held on the wire while somebody switches the box off and it says
    STANDBY. The reader used to start only once the start-up was over, so that frame sat in the
    queue unread, the stale "our stream" was taken, and the start's first pass took into the zone a
    box a person had just switched off. The frame is read while the round is out now, so the answer
    is dropped exactly as it is in any later round.

    The last step is the liveness pair: the same box, really switched on afterwards, IS taken in.
    """
    options = _options(world, tmp_path)
    _save_state(options, ZoneState(channel="1", members=(STUDIO_ID,)))
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO, owner=MASTER_ID)
    released = asyncio.Event()
    world.studio.held["/now_playing"] = released
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        try:
            await eventually(lambda: "/now_playing" in world.studio.paths(), "the start asked the studio what it plays")
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
            await eventually(
                lambda: _source_read_to_the_end(service, frames, STUDIO_ID, SourceName.STANDBY),
                "the reader read the studio's STANDBY while its answer was on the wire",
            )
        finally:
            released.set()
        await eventually(lambda: _answered(logs, "Bose Studio", RADIO), "the held answer arrived")
        # Both arms reach this: a start that took the answer joins the studio in its first pass and
        # lets it go once the queued frame is read afterwards, so the join is already on the wire.
        await eventually(lambda: believed(options) == (), "the switched-off box was written out of the zone")
        assert joins(world.studio) == [], "the start took in a box somebody switched off while it was asked"
        assert service.policy.is_asleep(STUDIO_ID), "the frame, not the stale answer, placed the box"

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: STUDIO_IP in _slaves(service), "the control: a real wake takes it in", timeout=5.0)


def _source_read_to_the_end(service: ZoneService, frames: _Frames, device_id: str, source: str) -> bool:
    """Whether the reader has taken a frame naming ``source`` from ``device_id`` and done with it."""
    put = any(event.device_id == device_id and event.source == source for event in frames.put)
    return put and service.events.empty()


async def _switched_on_while_its_standby_answer_is_held(
    world: World,
    service: ZoneService,
    frames: _Frames,
    logs: list[str],
    released: asyncio.Event,
    *,
    source: str = RADIO,
) -> None:
    """The hallway is asked, switched on while its STANDBY answer is held, and the answer released.

    Released only once the reader has read the ``source`` frame to the end, so the answer arrives
    after a frame of the box's own and is dropped - the path under test, said in the log.
    """
    try:
        await eventually(lambda: "/now_playing" in world.hallway.paths(), "the hallway was asked what it plays")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=source))
        await eventually(
            lambda: _source_read_to_the_end(service, frames, HALLWAY_ID, source),
            "the reader read the hallway switching on while its answer was on the wire",
        )
    finally:
        released.set()
    await eventually(lambda: _answered(logs, "Bose Hallway", SourceName.STANDBY), "the held answer arrived")
    assert not _said(logs, f"probe: Bose Hallway: {SourceName.STANDBY}"), "the stale answer was taken, not dropped"


async def test_a_box_switched_on_while_the_start_asks_it_is_taken_in_on_that_one_wake(
    world: World, tmp_path: Path
) -> None:
    """An answer is the box's state when it answered: STANDBY then a source read since is a wake.

    The start asks the hallway what it plays; it answers STANDBY as the question arrives, and the
    body is held on the wire while somebody switches it on and it names its own station. That
    frame is newer, so the answer is dropped - and dropped alone, the frame arrived with nothing
    before it, read as a box simply playing its own radio, and the box stayed out until it was
    switched on a SECOND time. The two together are the standby-to-radio transition a wake is.
    """
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        await _switched_on_while_its_standby_answer_is_held(world, service, frames, logs, released)
        await eventually(lambda: HALLWAY_IP in _slaves(service), "the one wake took the hallway in", timeout=5.0)


async def test_a_box_put_on_aux_while_its_standby_answer_is_held_is_not_taken_in(world: World, tmp_path: Path) -> None:
    """Backlog rank 246 (b): the negative arm. Standby then AUX is no wake, read across a dropped answer too.

    The replay hands the two to the membership rule in the order the box said them, and that rule
    alone decides what the transition means. Taking every dropped STANDBY answer as a wake instead
    would keep the positive tests green and switch a person's AUX box into the zone.
    """
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        await _switched_on_while_its_standby_answer_is_held(world, service, frames, logs, released, source=AUX)
        assert _said(logs, "Bose Hallway named a source after it was asked and answered STANDBY"), "the replay ran"
        # Margin over the pass the replay asks for, which runs within a loop turn or two on loopback.
        await asyncio.sleep(0.5)
        assert not joins(world.hallway), "a box put on AUX was taken into the zone"
        assert HALLWAY_IP not in _slaves(service)


async def test_a_box_listed_later_and_switched_on_while_it_is_asked_is_taken_in_on_that_one_wake(
    world: World, tmp_path: Path
) -> None:
    """The same wake read across a dropped answer, in a round the registry poll opens mid-run.

    The hallway is listed only after the start, so its round runs with the reader already going:
    this gap did not need the start-up's ordering to open, and closing it at start alone would
    leave it here.
    """
    entries = _listed_mid_run(world, HALLWAY_ID)
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        await eventually(lambda: _said(logs, f"({STUDIO_ID}) at {STUDIO_IP}"), "the start read the registry")
        world.registry.body = json.dumps(entries)
        await _switched_on_while_its_standby_answer_is_held(world, service, frames, logs, released)
        await eventually(lambda: HALLWAY_IP in _slaves(service), "the one wake took the hallway in", timeout=5.0)


async def test_a_frame_that_names_no_source_leaves_an_answer_on_the_way_standing(world: World, tmp_path: Path) -> None:
    """A touch says nothing about what a box plays, so the answer read after it is still news.

    Only a frame in which the box NAMES its source is newer than an answer to "what are you
    playing". A ``userActivityUpdate`` is a person touching the box and carries no source at all,
    and if it counted, a box somebody walked past while its answer was on the wire would be left
    unplaced - read as awake - and its next wake would not be taken as one.

    The hallway is listed mid-run and asleep; its answer is held back after the headers, it sends
    a touch, and the answer is released only once the reader has read that touch to the end. The
    answer must be TAKEN, and the liveness pair shows the placing mattered: the box's first wake
    afterwards takes it in.
    """
    entries = _listed_mid_run(world, HALLWAY_ID)
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = _options(world, tmp_path)
    logs: list[str] = []
    frames = _Frames()

    async with _running(options, logs, ports=_relaying(frames)) as service:
        try:
            await eventually(lambda: _said(logs, f"({STUDIO_ID}) at {STUDIO_IP}"), "the start read the registry")
            world.registry.body = json.dumps(entries)
            await eventually(lambda: "/now_playing" in world.hallway.paths(), "the hallway was asked what it plays")
            await world.hallway.notify(user_activity_frame(device_id=HALLWAY_ID))
            await eventually(
                lambda: _read_to_the_end(service, frames, HALLWAY_ID, FrameKind.USER_ACTIVITY_UPDATE),
                "the reader read the touch before the answer arrived",
            )
        finally:
            released.set()
        await eventually(lambda: _answered(logs, "Bose Hallway", SourceName.STANDBY), "the held answer arrived")
        assert _said(logs, f"probe: Bose Hallway: {SourceName.STANDBY}"), "the answer was taken, not dropped"
        assert service.policy.is_asleep(HALLWAY_ID), "and it placed the box: asleep"

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: HALLWAY_IP in _slaves(service), "so its first wake takes it in", timeout=5.0)


async def test_each_answer_is_taken_as_it_arrives_and_a_slow_box_holds_up_no_other(
    world: World, tmp_path: Path
) -> None:
    """Two boxes listed at once, one slow to answer: the other is placed without waiting for it.

    The console plays the house's stream, which by the membership rule is a reason to be in the
    zone the moment its answer is read. It was read only once EVERY box asked had answered, so a
    box slow to answer - up to the HTTP timeout, eight seconds - held back every box asked with
    it. That happens at start as well as mid-run, whenever the first registry read failed.
    """
    entries = _listed_mid_run(world, HALLWAY_ID, CONSOLE_ID)
    world.console.now_playing = now_playing_document(device_id=CONSOLE_ID, source=RADIO, owner=MASTER_ID)
    released = asyncio.Event()
    world.hallway.held["/now_playing"] = released
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,))
    logs: list[str] = []

    async with _running(options, logs) as service:
        try:
            await eventually(lambda: _said(logs, f"({STUDIO_ID}) at {STUDIO_IP}"), "the start read the registry")
            world.registry.body = json.dumps(entries)
            await eventually(lambda: "/now_playing" in world.hallway.paths(), "the hallway was asked what it plays")
            await eventually(lambda: CONSOLE_IP in _slaves(service), "the console was taken in", timeout=5.0)
            assert not released.is_set(), "the control: the hallway's answer was still on the wire"
        finally:
            released.set()
        await eventually(lambda: _said(logs, f"Bose Hallway: {SourceName.STANDBY}"), "and the hallway's came later")


async def test_a_stored_preference_that_is_not_usable_is_named_once_and_ignored(world: World, tmp_path: Path) -> None:
    """A row nobody can use is said once, and the configured window goes on deciding.

    Another preference is set AFTER it, so the rows the service reads change while the bad one stays
    - which is the read that would name it a second time. The window is 2.0 s from the options, so
    1 then 2 a second apart reading as ONE number shows the configured value is what runs, rather
    than the default (0.8 s) or the floor (0.5 s), either of which splits it.
    """
    options = _dialable_world(world, tmp_path, dial_window_s=2.0)
    logs: list[str] = []

    async with _running(options, logs) as service:
        await _both_wake(world)
        with contextlib.closing(sqlite3.connect(options.database)) as raw, raw:
            raw.execute("INSERT INTO preference VALUES ('dialling.window_s', '\"fast\"', 'cli', '')")
        await eventually(
            lambda: _said(logs, 'dialling.window_s = "fast" in the house database is ignored'), "it was named"
        )
        _set_preference(options, PreferenceName.FADE, 1.0)
        await eventually(lambda: _said(logs, "a joining box fades in over 1.0 s, set by cli"), "the next row was read")
        assert sum("is ignored" in line for line in logs) == 1, "once, not on every read"

        await _press_preset(world.studio, STUDIO_ID, 1)
        await asyncio.sleep(1.0)
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(
            lambda: (_station_url(service) or "").endswith("?c=12"), "one number, on the configured window"
        )
        assert not _said(logs, "no such channel")


async def test_a_stored_number_nothing_can_read_costs_one_value_and_not_the_house(world: World, tmp_path: Path) -> None:
    """Two rows the rule once let raise: a 401-digit integer no float can hold, there at the start,
    and a 5000-digit literal the JSON decoder refuses, written while the service runs. Each is named
    once, cut short in the log, and the service goes on: a preference set afterwards is still taken
    in, which is the watch that ``OverflowError`` or ``ValueError`` out of it would have ended."""
    options = _options(world, tmp_path)
    _set_preference(options, PreferenceName.REWIND, 10**400)
    logs: list[str] = []

    async with _running(options, logs):
        at_start = f"mpd.rewind_s = 1{'0' * 79}... in the house database is ignored (refused: mpd.rewind_s is too"
        await eventually(lambda: _said(logs, at_start), "the row there at the start was named")
        with contextlib.closing(sqlite3.connect(options.database)) as raw, raw:
            raw.execute("INSERT INTO preference VALUES ('dialling.hold_threshold_s', ?, 'cli', '')", ("1" * 5000,))
        mid_run = f"dialling.hold_threshold_s = {'1' * 80}... in the house database is ignored (not JSON)"
        await eventually(lambda: _said(logs, mid_run), "the row written mid-run was named")
        _set_preference(options, PreferenceName.FADE, 1.0)
        await eventually(lambda: _said(logs, "a joining box fades in over 1.0 s, set by cli"), "the watch goes on")
        assert all(len(line) < 300 for line in logs if "is ignored" in line), "a row is quoted cut short"


async def test_a_rewind_with_a_fraction_is_logged_as_it_was_set(world: World, tmp_path: Path) -> None:
    """2.5 s is what runs, so 2.5 s is what the line says - not the "2 s" a whole-second format
    rounded it down to."""
    options = _options(world, tmp_path)
    logs: list[str] = []

    async with _running(options, logs):
        _set_preference(options, PreferenceName.REWIND, 2.5)
        await eventually(lambda: _said(logs, "an MPD channel starts 2.5 s back, set by cli"), "it was taken in")


def _gaps_from(box: FakeSpeaker, first: int) -> list[float]:
    """The time between each volume write from the ``first``-th on and the write after it."""
    times = box.volumes_at[first:]
    return [later - earlier for earlier, later in itertools.pairwise(times)]


async def test_a_fade_changed_while_a_box_climbs_keeps_its_pace_and_the_next_fade_takes_the_new_one(
    world: World, tmp_path: Path
) -> None:
    """The climb in progress keeps the length it started with; the next join uses the new one.

    2.4 s over eight steps is a write every 0.3 s. The change to 0.0 is taken in while the studio
    is on its way up - the line saying so is the barrier - and every write the studio receives AFTER
    that is still 0.3 s from the one before it. The hallway, joining once the change is in, is put
    back in one write: 0.0 means no climb at all (the design, and ``FADE_FLOOR_S``), not eight steps
    with no pause between them.
    """
    options = _options(world, tmp_path)
    _set_preference(options, PreferenceName.FADE, 2.4)
    step_s = 2.4 / 8
    logs: list[str] = []

    async with _running(options, logs):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: any(0 < level < 30 for level in world.studio.volumes), "the studio began to climb")
        _set_preference(options, PreferenceName.FADE, 0.0)
        await eventually(lambda: _said(logs, "a joining box fades in over 0.0 s, set by cli"), "it took it")
        taken_at = len(world.studio.volumes)
        await eventually(lambda: _faded_back(world.studio, 30), "the studio's climb finished")
        after = _gaps_from(world.studio, taken_at)
        assert len(after) >= 3, f"too few writes left to say anything: {world.studio.volumes}"
        assert min(after) >= step_s * 0.8, f"the climb in progress was re-timed: {after}"

        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.hallway, 30), "the hallway's level was put back")
        assert world.hallway.volumes == [0, 30], "a fade of 0.0 puts the level back in one write, not a climb"


async def test_a_preference_read_that_fails_keeps_what_is_in_use_and_says_so_once_each_way(
    world: World, tmp_path: Path
) -> None:
    """A database that cannot be read is said once when it starts failing and once when it answers.

    The failure is an error and is logged as one, beside every other failure; the recovery is not,
    and is a preference line. A value set while the reads fail is not taken in until one succeeds -
    and is then, which is the proof that the watch outlived the failure rather than ending on it.
    """
    options = _options(world, tmp_path)
    failing = f"{ERROR_KIND}: "
    kept = "keeping the preferences already in use"
    logs: list[str] = []

    async with _running_with_a_store_that_can_fail(options, logs) as (_service, store):
        await eventually(lambda: _said(logs, "member(s) remembered from the last run"), "it started")
        store.reading_preferences_fails = True
        await eventually(lambda: _said(logs, kept), "the failure was said")
        _set_preference(options, PreferenceName.FADE, 1.0)
        await asyncio.sleep(options.switch_poll_s * 6)
        said_failing = [line for line in logs if kept in line]
        assert len(said_failing) == 1, "once, not every poll"
        assert said_failing[0].startswith(failing), f"and as an error: {said_failing[0]}"
        assert not _said(logs, "fades in over 1.0 s"), "nothing was taken from a read that failed"

        store.reading_preferences_fails = False
        await eventually(lambda: _said(logs, "a joining box fades in over 1.0 s, set by cli"), "taken in on recovery")
        assert [line for line in logs if "the house database answers again" in line] == [
            "prefs: the house database answers again"
        ]


# Dialling the station library. The library is loaded into the house database before the service
# starts, through the store's own one-transaction replace, from an archive whose stations stand on
# ``fake_stations``. The master and the probe reach them through ``loopback_resolver`` and a policy
# that allows the loopback; the production policy would refuse every one of them, which is what
# the house-rule tests at the end keep. Style shelf ``211`` holds the stations in vote order, so
# ``2111`` is its #1 and ``21111`` that station's own number, the first permanent one the shelf gave.

LIBRARY_SHA = "0123456789abcdef0123456789abcdef01234567"


def _loopback_allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return address == LOOPBACK


ON_THE_LOOPBACK = AddressGuard(resolve=loopback_resolver(), allows=_loopback_allowed)


def _library_ports() -> ZoneServicePorts:
    """The production wiring, with the master and the probe let through to the loopback stations."""
    return replace(
        build_production().zone_ports,
        open_zone_master=partial(ZoneMaster, guard=ON_THE_LOOPBACK),
        open_probe=partial(AudioProbe, guard=ON_THE_LOOPBACK),
    )


def _store_quiet(_kind: str, _text: str) -> None:
    """The store's narration, which these tests do not read."""


def _with_library(options: ServiceOptions, tmp_path: Path, stations: Sequence[Line], *, sha: str = LIBRARY_SHA) -> None:
    """The library the next start finds in the house database, put there the way an update puts it."""
    archive = write_archive(tmp_path / "library.tar.gz", Archive(lines=library_of(stations)))
    store = SqlHouseStore(options.database, log=_store_quiet)
    store.open(exclusive=True)
    try:
        store.replace_library(
            archive,
            sha=sha,
            order=options.shelf_order,
            max_bad_fraction=MAX_BAD_FRACTION,
            max_unpacked_bytes=UNPACKED_CAP,
        )
    finally:
        store.close()


def _rock(stations: Stations, *paths: str) -> list[Line]:
    """Stations on style shelf 211, one per path, in falling votes: the first path is the shelf's #1."""
    return [Line(n=n, votes=1000 - n, styles=("11",), url=stations.url(path)) for n, path in enumerate(paths, start=1)]


async def _dial(world: World, digits: str) -> None:
    """A number pressed at the studio as a zone slave presses it, one preset per digit."""
    for digit in digits:
        await _press_preset_as_a_slave(world.studio, STUDIO_ID, int(digit))
        await asyncio.sleep(0.1)


def _public_only(service: object) -> bool:
    master = getattr(service, "master", None)
    return master is not None and master.station is not None and master.station.public_only


async def test_a_short_rank_plays_the_shelf_s_top_station_for_the_whole_zone(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            assert _station_url(service) == world.station_url, "it starts on the house's channel 1"

            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the zone plays the shelf's #1")
            assert _public_only(service), "fetched through the guard"
            assert any("dialled 2111: library 21111" in line for line in logs)
    assert _state_of(options).channel == "2111", "the number the person dialled is what is remembered"


async def test_the_station_s_own_number_while_it_plays_is_already_playing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the zone plays the shelf's #1")
            started = len(stations.asked)

            await _dial(world, "21111")
            await eventually(lambda: any("dialled 21111: already playing it" in line for line in logs), "said")
            # The probe asked once more; the master did not start the station again.
            assert stations.asked[started:] == ["/mp3"]

            await _dial(world, "2111")
            await eventually(lambda: any("dialled 2111: already playing it" in line for line in logs), "and again")
            assert stations.asked[started:] == ["/mp3", "/mp3"], "the short rank again is the same channel"


async def test_a_zone_formed_again_plays_the_library_station_that_was_dialled(world: World, tmp_path: Path) -> None:
    """The pass that forms the zone anew plays the station the number named, not the house's channel 1."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the shelf's #1 plays")

            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
            await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
            await eventually(lambda: not _slaves(service), "the zone is empty")
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: len(joins(world.studio)) == 2, "the studio was taken in again")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the library station plays again")


async def test_a_library_number_that_names_no_station_does_nothing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2166")
            await eventually(lambda: any("dialled 2166: no such channel" in line for line in logs), "said")
            assert _station_url(service) == world.station_url
            assert stations.asked == []


async def test_a_station_that_gives_no_audio_leaves_the_zone_as_it_was(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: any("gives no audio (no_audio)" in line for line in logs), "said")
            await asyncio.sleep(0.3)
            assert _station_url(service) == world.station_url, "the zone stays on what it was playing"
    assert _state_of(options).channel is None, "and nothing is remembered as dialled"


async def test_a_restart_resolves_the_remembered_library_number_again(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/aac", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the remembered number plays")
            assert _public_only(service)


async def test_a_box_out_of_multiroom_dials_a_library_station_for_itself(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            await eventually(lambda: world.studio.bodies_for("/select") != [], "and got the house's channel")
            await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "and said it is playing again")
            on_its_own = len(world.studio.bodies_for("/select"))

            for digit in "2111":
                await _press_preset(world.studio, STUDIO_ID, int(digit))
                await asyncio.sleep(0.1)

            await eventually(lambda: len(world.studio.bodies_for("/select")) > on_its_own, "it dialled for itself")
            assert _stream_in(world.studio.bodies_for("/select")[-1]) == stations.url("/mp3")
            assert _station_url(service) == world.station_url, "and the house is still on its channel"
    assert _state_of(options).channel is None


@pytest.mark.parametrize("path", ["/mp3", "/custom/v1/playback/live"])
async def test_no_box_is_ever_handed_a_stream_where_it_expects_a_station_document(
    world: World, tmp_path: Path, path: str
) -> None:
    """Slaves shown the zone's library station, and a box dialling one alone, get ``/station?data=``.

    A box FETCHES the location of a station it is shown and reads it as a station document.
    Handed the stream itself it never reaches the end: measured 2026-12-21, a slave held one
    connection to the station per join, ran out of memory and rebooted. The second path is a
    stream shaped like the legacy station document: a library station is a stream by where it
    came from, so its shape must not let it through.
    """
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, path))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url(path), "the zone plays 2111")
            await eventually(
                lambda: any(stations.url(path) in _streams_shown(box) for box in (world.studio, world.hallway)),
                "the slaves were shown 2111",
            )
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            await eventually(lambda: world.studio.bodies_for("/select") != [], "and got the zone's station")

    handed = [
        body
        for box in (world.studio, world.hallway)
        for endpoint in ("/masterMsg", "/select")
        for body in box.bodies_for(endpoint)
        if "location=" in body
    ]
    assert handed, "the test saw what the boxes were handed"
    raw = [body for body in handed if re.search(r'location="(?:[^"]*/)?station\?data=', body) is None]
    assert raw == [], f"a box was handed a location that is no station document: {raw[0][:160] if raw else ''}"


def _streams_shown(box: FakeSpeaker) -> list[str]:
    """The streams named by every selection the master pushed at this slave."""
    return [_stream_in(body) for body in box.bodies_for("/masterMsg") if "location=" in body]


async def test_a_box_switched_out_is_handed_the_library_station_only_after_hearing_it_again(
    world: World, tmp_path: Path
) -> None:
    """The hand-over asks the station through the guard once more, right before the ``/select``."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/gone-quiet"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/gone-quiet"), "the zone plays 2111")
            asked = len(stations.asked)
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            heard = stations.url("/gone-quiet")
            await eventually(
                lambda: any(_stream_in(body) == heard for body in world.studio.bodies_for("/select")),
                "it was handed 2111",
            )
            assert "/gone-quiet" in stations.asked[asked:], "asked again at the hand-over"


async def test_a_box_switched_out_is_handed_no_library_station_that_gives_no_audio_now(
    world: World, tmp_path: Path
) -> None:
    """A station heard at the dial and quiet at the hand-over is not handed to the box: it stays released."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/gone-quiet"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/gone-quiet"), "the zone plays 2111")
            selects = len(world.studio.bodies_for("/select"))
            stations.gone_quiet = True
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            await eventually(lambda: any("gives no audio now" in line for line in logs), "said so")
            assert len(world.studio.bodies_for("/select")) == selects, "the box was handed nothing"
            said = [line for line in logs if "gives no audio now" in line]
            assert len(said) == 1
            assert "library 21111 Station 1 gives no audio now (no_audio)" in said[0]


class _BreakingProbe:
    """A station probe that answers from ``answers`` in order, and raises once they are used up.

    The port promises never to raise, so this is the defect no rule of the probe foresees, which is
    what the background tasks' own error lines are for.
    """

    def __init__(self, *answers: ProbeVerdict) -> None:
        self._answers = list(answers)

    def __call__(self, *, log: LogFn) -> ProbeStation:
        """The ``open_probe`` port: the service opens one probe and keeps it."""
        return self._ask

    async def _ask(self, url: str, *, deadline_s: float) -> ProbeVerdict:
        if not self._answers:
            raise RuntimeError(f"broke on {url}")
        return self._answers.pop(0)


def _failures(logs: list[str], error: str) -> set[str]:
    """What each line reporting ``error`` says failed, without the clock and the kind ahead of it."""
    return {line.rpartition(f": {error}")[0].split(maxsplit=1)[-1] for line in logs if error in line}


async def test_an_asking_again_that_breaks_is_logged_as_what_it_was(world: World, tmp_path: Path) -> None:
    """The start's asking gets no audio, the one after ``library.ask_again_s`` breaks: no channel start failed."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_ask_again_s=1.0, library_fallback_tries=0)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        ports = replace(_library_ports(), open_probe=_BreakingProbe(ProbeVerdict.NO_AUDIO))
        async with _running(options, logs, ports=ports):
            await _both_wake(world)
            await eventually(lambda: _failures(logs, "RuntimeError: broke on") != set(), "the failure was logged")
    assert _failures(logs, "RuntimeError: broke on") == {"asking the remembered library number again"}


async def test_a_dialled_library_number_that_breaks_is_logged_as_what_it_was(world: World, tmp_path: Path) -> None:
    """The dial's asking breaks before anything is booked, so no channel start failed."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        ports = replace(_library_ports(), open_probe=_BreakingProbe())
        async with _running(options, logs, ports=ports):
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _failures(logs, "RuntimeError: broke on") != set(), "the failure was logged")
    assert _failures(logs, "RuntimeError: broke on") == {"the dialled library number 2111"}


async def test_a_hand_over_that_breaks_is_logged_as_what_it_was(world: World, tmp_path: Path) -> None:
    """The dial's asking hears the station, the one before the hand-over breaks: no channel start failed."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        ports = replace(_library_ports(), open_probe=_BreakingProbe(ProbeVerdict.AUDIO))
        async with _running(options, logs, ports=ports) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the zone plays 2111")
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: _failures(logs, "RuntimeError: broke on") != set(), "the failure was logged")
    assert _failures(logs, "RuntimeError: broke on") == {"handing a library station to a box out of multiroom"}


async def test_a_house_dial_does_not_wait_for_the_hand_over_s_asking(world: World, tmp_path: Path) -> None:
    """The station asked before a released box is handed it is asked outside the pass's lock.

    A dial books its number under that lock, so asking inside it made a person pressing a number
    wait out the asking, up to ``library.no_audio_s`` per box let go, with every other key queued.
    """
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=20.0)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "the zone plays 2111")
            asked = len(stations.asked)
            stations.late_s = 15.0
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio was released")
            await eventually(lambda: "/late-mp3" in stations.asked[asked:], "the hand-over is asking the station")
            dialled_at = time.monotonic()
            for digit in "12":
                await _press_preset_as_a_slave(world.hallway, HALLWAY_ID, int(digit))
                await asyncio.sleep(0.1)
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")
            assert time.monotonic() - dialled_at < 8.0, "the dial waited out the hand-over's asking"
            await eventually(
                lambda: any("the house moved on" in line for line in logs),
                "the hand-over saw the house move",
                timeout=20.0,
            )
            assert not any(_stream_in(body) == stations.url("/late-mp3") for body in world.studio.bodies_for("/select"))


async def test_a_number_dialled_while_a_library_station_is_asked_wins(world: World, tmp_path: Path) -> None:
    """The later number is the later wish: a library station still being asked does not book over it."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="12", name="Twelve", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=12"),
            )
        ),
    )
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 3.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the library station is being asked")
            await _dial(world, "12")
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")
            await eventually(lambda: any("a later number came first" in line for line in logs), "2111 gave way")
            assert _station_url(service) == f"{world.station_url}?c=12", "and 2111 did not book itself over it"
    assert _state_of(options).channel == "12"


def _one_and_twelve(world: World, options: ServiceOptions) -> None:
    """A house list of two radio channels, 1 and 12, both in the rotation."""
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="12", name="Twelve", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=12"),
            )
        ),
    )


async def _studio_out_of_multiroom(world: World, service: ZoneService) -> None:
    """The studio double-taps itself out of multiroom and is handed the zone's channel."""
    await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
    await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
    await eventually(lambda: world.studio.bodies_for("/select") != [], "and got the house's channel")
    await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "and said it is playing again")


async def test_a_box_out_of_multiroom_dialling_for_itself_does_not_cancel_the_zone_s_library_dial(
    world: World, tmp_path: Path
) -> None:
    """A later number supersedes only the numbers dialled for the same audience: the zone's, or one box's own."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 3.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _studio_out_of_multiroom(world, service)
            for digit in "2111":
                await _press_preset_as_a_slave(world.hallway, HALLWAY_ID, int(digit))
                await asyncio.sleep(0.1)
            await eventually(lambda: "/late-mp3" in stations.asked, "the zone's library station is being asked")
            for digit in "12":
                await _press_preset(world.studio, STUDIO_ID, int(digit))
                await asyncio.sleep(0.1)
            await eventually(lambda: any("playing Twelve on its own" in line for line in logs), "the studio dialled 12")
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "the zone plays 2111")
            assert not any("a later number came first" in line for line in logs), "the studio's 12 cancelled nothing"
    assert _state_of(options).channel == "2111"


async def test_a_next_in_the_zone_does_not_step_from_a_box_s_own_pending_library_dial(
    world: World, tmp_path: Path
) -> None:
    """Where a box out of multiroom is heading is its own; a step in the zone steps from the zone's channel."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 3.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _studio_out_of_multiroom(world, service)
            for digit in "2111":
                await _press_preset(world.studio, STUDIO_ID, int(digit))
                await asyncio.sleep(0.1)
            await eventually(lambda: "/late-mp3" in stations.asked, "the studio's library station is being asked")
            await _tap_key(HALLWAY_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone stepped 1 to 12")
            assert any("stepped +1: 1 to 12" in line for line in logs)
            late = stations.url("/late-mp3")
            await eventually(
                lambda: any(_stream_in(body) == late for body in world.studio.bodies_for("/select")),
                "the studio plays its 2111",
            )
            assert _station_url(service) != stations.url("/mp3"), "the zone never stepped along the shelf"
    assert _state_of(options).channel == "12"


async def test_a_dead_station_falls_back_to_the_next_one_on_its_shelf(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the next station plays")
            said = "dialled 2111: library 21111 Station 1 gives no audio (no_audio); playing library 21112 Station 2"
            assert any(f"{said} instead" in line for line in logs)
    assert _state_of(options).channel == "2111", "the number dialled is remembered, not the one that played"


async def test_the_fallback_asks_no_more_stations_than_it_may(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_fallback_tries=1)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/missing", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: any("nor did 1 more on its shelf" in line for line in logs), "it gave up")
            assert "/mp3" not in stations.asked, "the third station was never asked"
            assert _station_url(service) == world.station_url, "and the zone stays on what it was playing"


async def test_no_fallback_asks_only_the_station_dialled(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_fallback_tries=0)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: any("leaving the zone as it was" in line for line in logs), "it gave up")
            assert stations.asked == ["/html"]
            assert _station_url(service) == world.station_url


async def test_the_fallback_walks_past_several_dead_stations(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/missing", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the third station plays")
            assert any("playing library 21113 Station 3 instead" in line for line in logs)


async def test_a_shelf_shorter_than_the_tries_asks_each_station_once(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/missing"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: any("leaving the zone as it was" in line for line in logs), "it gave up")
            asked_again = [line for line in logs if "gives no audio" in line and line.endswith(" either")]
            assert asked_again == [line for line in asked_again if "library 21112 Station 2" in line]
            assert len(asked_again) == 1, "the second station was asked once, and the first not again"
            assert any("nor did 1 more on its shelf" in line for line in logs)
            assert _station_url(service) == world.station_url


async def _next(steps: int = 1) -> None:
    for _ in range(steps):
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.PRESS)
        await _forward_key(STUDIO_IP, KeyName.NEXT_TRACK, KeyState.RELEASE)


async def test_next_on_a_library_station_plays_the_next_station_of_its_shelf(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac", "/moved"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the shelf's #1 plays")
            await _next()
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "next played #2")
            assert any("stepped +1: 21111 to 21112" in line for line in logs)
    assert _state_of(options).channel == "21112", "a step dials the station's own number"


async def test_previous_on_a_shelf_s_first_station_wraps_to_its_last(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac", "/moved"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the shelf's #1 plays")
            await _forward_key(STUDIO_IP, KeyName.PREV_TRACK, KeyState.PRESS)
            await _forward_key(STUDIO_IP, KeyName.PREV_TRACK, KeyState.RELEASE)
            await eventually(lambda: _station_url(service) == stations.url("/moved"), "previous wrapped to #3")


async def test_previous_onto_a_silent_station_falls_back_backwards_along_the_shelf(
    world: World, tmp_path: Path
) -> None:
    """Backlog rank 267: a fallback searches in the direction of the step that led to it.

    Forwards, Previous onto a silent #2 landed on #3, the station already playing, so nobody could
    step back past a silent station. Previous now goes on to #1; Next and a dialled number still
    go forwards.
    """
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/html", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2113")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the shelf's #3 plays")
            await _forward_key(STUDIO_IP, KeyName.PREV_TRACK, KeyState.PRESS)
            await _forward_key(STUDIO_IP, KeyName.PREV_TRACK, KeyState.RELEASE)
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "previous passed #2 to #1")
            assert any("playing library 21111 Station 1 instead" in line for line in logs), logs


async def test_the_page_s_previous_onto_a_silent_station_falls_back_backwards_too(world: World, tmp_path: Path) -> None:
    """The page's step takes its own way to the shelf walk, so it is held to rank 267 on its own."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/html", "/aac"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2113")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the shelf's #3 plays")
            answer = await service.step(-1, asked_by=PEER)
            assert answer.instead, answer
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "previous passed #2 to #1")


async def test_a_held_thumb_on_a_library_station_changes_no_rotation(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the library station plays")
            await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: any("a library station has no rotation" in line for line in logs), "said so")
            assert [channel.number for channel in _channels_of(options).channels] == ["1"]
            assert _station_url(service) == stations.url("/mp3"), "and the station plays on"


PUBLIC_ONLY = AddressGuard(resolve=loopback_resolver())
"""The production address policy, with only the name lookup pointed at the loopback stations."""


def _public_only_ports() -> ZoneServicePorts:
    """The production wiring with the production address policy: a loopback station is a private one."""
    return replace(
        build_production().zone_ports,
        open_zone_master=partial(ZoneMaster, guard=PUBLIC_ONLY),
        open_probe=partial(AudioProbe, guard=PUBLIC_ONLY),
    )


async def test_a_library_station_on_a_private_address_is_never_asked_by_the_dial(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/aac"))
        async with _running(options, logs, ports=_public_only_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: any("leaving the zone as it was" in line for line in logs), "it gave up")
            assert any("gives no audio (refused)" in line for line in logs)
            assert stations.asked == [], "no request reached a station on a private address"
            assert _station_url(service) == world.station_url


async def test_a_restart_onto_a_library_station_on_a_private_address_never_fetches_it(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_public_only_ports()):
            # Only woken, not waited for into the zone: a zone whose one station is refused is never joined.
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: any("refused by the guard" in line for line in logs), "the master refused it")
            assert stations.asked == []


# What the lens review and the pre-flight found the dial, the restart and the step did not yet do.


async def test_a_library_dial_still_asking_when_the_switch_goes_off_books_nothing(world: World, tmp_path: Path) -> None:
    """Off is hands-off: a number whose station answers after the switch went off is not booked for later."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 1.5
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the library station is being asked")
            _flip(options, on=False)
            await eventually(lambda: service.master is None, "the house stood down")
            await eventually(
                lambda: any("the number 2111 ignored, the house is switched off" in line for line in logs),
                "the late answer was dropped",
                timeout=5.0,
            )
    assert _state_of(options).channel is None, "nothing was booked for the next switch-on"


@pytest.mark.parametrize("later", ["55", "2166"], ids=["house-number", "library-number"])
async def test_a_later_number_that_names_nothing_does_not_cancel_a_library_dial(
    world: World, tmp_path: Path, later: str
) -> None:
    """Only a later number that names a channel is a later wish; a mistyped one leaves the earlier one be."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 3.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the library station is being asked")
            await _dial(world, later)
            await eventually(lambda: any(f"dialled {later}: no such channel" in line for line in logs), "said")
            assert not any("dialled 2111: library" in line for line in logs), "2111 was still being asked"
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "2111 still plays")
            assert not any("a later number came first" in line for line in logs)
    assert _state_of(options).channel == "2111"


async def test_two_nexts_inside_one_station_s_asking_move_two_stations(world: World, tmp_path: Path) -> None:
    """Each press steps from where the previous one is going, not from what still plays meanwhile."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 1.5
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/late-mp3", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the shelf's #1 plays")
            await _next()
            await eventually(lambda: "/late-mp3" in stations.asked, "the first next is asking #2")
            await asyncio.sleep(0.7)  # past the dialling window, still inside #2's late answer
            await _next()
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "two nexts reached #3")
            assert any("stepped +1: 21112 to 21113" in line for line in logs)
    assert _state_of(options).channel == "21113"


async def test_a_restart_asks_the_remembered_station_and_falls_back_along_its_shelf(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the next station plays")
            said = "the remembered number 2111: library 21111 Station 1 gives no audio (no_audio)"
            assert any(f"{said}; playing library 21112 Station 2 instead" in line for line in logs)
            assert "/html" not in stations.asked[stations.asked.index("/aac") :], "the dead one is not fetched"


async def test_a_restart_onto_a_shelf_with_no_audio_plays_nothing_meanwhile(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/missing"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            said = [
                line
                for line in logs
                if "the house plays nothing for now; asking again while a box is on, at most every 60 s" in line
            ]
            assert len(said) == 1, "said once, where it was found, and not asked again before library.ask_again_s"
            assert "nor did 1 more on its shelf" in said[0]
            await asyncio.sleep(0.3)
            assert _station_url(service) is None, "neither the dead station nor the house's channel 1"
            assert not any("is not in the list any more" in line for line in logs)
            assert not any("nothing has been seeded" in line for line in logs), "the list is not empty"
            await _dial(world, "1")
            await eventually(lambda: _station_url(service) == world.station_url, "a dial plays again")
            assert len([line for line in logs if "plays nothing for now" in line]) == 1


async def test_a_restart_before_the_station_answers_plays_it_once_it_does(world: World, tmp_path: Path) -> None:
    """A start that came before the uplink asks the remembered station again, so nobody has to dial."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_ask_again_s=1.0, library_fallback_tries=0)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        stations.gone_quiet = True
        _with_library(options, tmp_path, _rock(stations, "/gone-quiet"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            assert _station_url(service) is None, "nothing plays while the station gives no audio"
            stations.gone_quiet = False
            await eventually(lambda: _station_url(service) == stations.url("/gone-quiet"), "it plays, with no dial")
            assert _public_only(service), "fetched through the guard"
            assert any(line.endswith("the remembered number 2111: library 21111 Station 1") for line in logs)
    assert _state_of(options).channel == "2111"


async def test_a_remembered_station_that_stays_quiet_is_asked_at_most_once_per_ask_again_s(
    world: World, tmp_path: Path
) -> None:
    """Asked again, but never faster than library.ask_again_s, and one line per asking, not per pass."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_ask_again_s=1.0, library_fallback_tries=0)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        stations.gone_quiet = True
        _with_library(options, tmp_path, _rock(stations, "/gone-quiet"))
        async with _running(options, logs, ports=_library_ports()):
            await _both_wake(world)
            await eventually(lambda: stations.asked.count("/gone-quiet") >= 2, "asked again after the start")
            first_again = time.monotonic()
            await eventually(lambda: stations.asked.count("/gone-quiet") >= 4, "and again", timeout=20.0)
            elapsed = time.monotonic() - first_again
            asked = stations.asked.count("/gone-quiet")
            said = [line for line in logs if "the remembered number 2111" in line and "gives no audio" in line]
        assert elapsed >= 1.8, f"two more askings came {elapsed:.2f} s apart, under twice library.ask_again_s"
        assert len(said) in {asked, asked - 1}, "one line per asking (the last may still be under way)"


async def test_a_stop_while_the_remembered_number_is_asked_again_does_not_wait_it_out(
    world: World, tmp_path: Path
) -> None:
    options = replace(
        _options(world, tmp_path, dial_window_s=0.5),
        library_ask_again_s=1.0,
        library_fallback_tries=0,
        library_no_audio_s=20.0,
    )
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/quiet-then-held"))
        started = None
        async with _running(options, logs, ports=_library_ports()):
            await _both_wake(world)
            stations.held = True
            asked = stations.asked.count("/quiet-then-held")
            await eventually(lambda: stations.asked.count("/quiet-then-held") > asked, "it is asked again, and held")
            started = time.monotonic()
        assert started is not None
        assert time.monotonic() - started < 3.0, "the stop ended the asking instead of waiting 20 s for it"


@pytest.mark.parametrize("nobody_hears", ["every box asleep", "the switch off"])
async def test_a_remembered_station_is_not_asked_again_once_nobody_could_hear_it(
    world: World, tmp_path: Path, nobody_hears: str
) -> None:
    """The asking again is for a box that would play the station: once every box sleeps, or the
    switch is off, the station is not contacted again however often library.ask_again_s comes round."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_ask_again_s=1.0, library_fallback_tries=0)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        stations.gone_quiet = True
        _with_library(options, tmp_path, _rock(stations, "/gone-quiet"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await eventually(lambda: stations.asked.count("/gone-quiet") >= 2, "the control: asked again while on")
            if nobody_hears == "the switch off":
                await _off_and_the_zone_dissolved(world, options)
            else:
                await _both_fall_asleep(world)
                asleep = (STUDIO_ID, HALLWAY_ID)
                await eventually(lambda: all(service.policy.is_asleep(box) for box in asleep), "both were heard asleep")
            await asyncio.sleep(0.5)  # an asking already under way ends; a gone-quiet answer is at once
            asked = stations.asked.count("/gone-quiet")
            await asyncio.sleep(3.0)  # three times library.ask_again_s
            assert stations.asked.count("/gone-quiet") == asked, f"asked again with {nobody_hears}"


async def test_a_number_dialled_while_the_remembered_one_is_asked_again_stays(world: World, tmp_path: Path) -> None:
    """A dial is a later wish than the remembered number: when the asking already under way hears its
    station after the dial was booked, the house stays on what was dialled and the station is not booked."""
    options = replace(
        _options(world, tmp_path, dial_window_s=0.5),
        library_ask_again_s=1.0,
        library_fallback_tries=0,
        library_no_audio_s=2.0,
    )
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 30.0  # the start's asking gives no audio within library.no_audio_s
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await eventually(lambda: any("plays nothing for now" in line for line in logs), "the start heard nothing")
            stations.late_s = 1.5  # the next asking hears it, 1.5 s after it asks
            asked = stations.asked.count("/late-mp3")
            await eventually(lambda: stations.asked.count("/late-mp3") > asked, "asked again", timeout=5.0)
            await _dial(world, "1")
            await eventually(lambda: _station_url(service) == world.station_url, "the dialled house channel plays")
            await eventually(
                lambda: any(line.endswith("the remembered number 2111: library 21111 Station 1") for line in logs),
                "the control: the asking under way heard its station",
            )
            await asyncio.sleep(0.5)
            assert _station_url(service) == world.station_url, "the station the asking heard was played over the dial"
            now = (await service.page_status()).now
            assert now.number == "1", f"the house reads as on {now.number}, the station the asking heard"
    assert _state_of(options).channel == "1"


async def test_a_shelf_station_with_no_address_the_house_can_play_is_said_and_passed_over(
    world: World, tmp_path: Path
) -> None:
    """The walk along a shelf names every station it passes over, the one whose stored address the
    house cannot play included, instead of counting it silently."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_fallback_tries=2)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/mp3", "/aac"))
        # A stored address the channel rule refuses: the import's rule and the channel's agreeing is
        # what keeps this out today, so the walk must not count on it.
        with contextlib.closing(sqlite3.connect(options.database)) as raw, raw:
            raw.execute("UPDATE station SET url = ? WHERE url = ?", ("ftp://radio.example/2", stations.url("/mp3")))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the third station plays")
            assert any("library 21112 Station 2 has no address the house can play either" in line for line in logs)


@pytest.mark.parametrize("stored_raw", [False, True], ids=["in the archive", "in the database already"])
async def test_a_station_name_with_control_characters_reaches_no_log_line_raw(
    world: World, tmp_path: Path, *, stored_raw: bool
) -> None:
    """The dial names the station it passed over and the one it plays; both names come from the data
    repo, so an escape sequence in one must not reach the terminal showing the journal, and a newline
    must not forge a line. A database loaded before names were mended holds them raw."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        silent, plays = _rock(stations, "/html", "/mp3")
        named = {silent.id: "Quiet \x1b[31mRed FM", plays.id: "Loud FM\nzone: every box left"}
        if stored_raw:
            _with_library(options, tmp_path, [silent, plays])
            with contextlib.closing(sqlite3.connect(options.database)) as raw, raw:
                raw.executemany(
                    "UPDATE station SET name = ? WHERE id = ?", [(name, id_) for id_, name in named.items()]
                )
        else:
            _with_library(options, tmp_path, [replace(line, name=named[line.id]) for line in (silent, plays)])
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the second station plays")
    said = [line for line in logs if "Quiet" in line or "Loud" in line]
    assert any("Quiet [31mRed FM gives no audio" in line for line in said), said
    assert any("Loud FM zone: every box left instead" in line for line in said), said
    assert not [line for line in said if any(ord(character) < 0x20 for character in line)]


async def test_a_stop_during_the_restart_s_asking_does_not_wait_it_out(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=20.0)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 30.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        started = None
        async with _running(options, logs, ports=_library_ports()):
            await eventually(lambda: "/late-mp3" in stations.asked, "the remembered station is being asked")
            started = time.monotonic()
        assert started is not None
        assert time.monotonic() - started < 3.0, "the stop ended the asking instead of waiting 20 s for it"


async def test_a_box_out_of_multiroom_is_never_handed_a_station_that_gave_no_audio(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            await asyncio.sleep(0.5)
            assert stations.url("/html") not in "".join(world.studio.bodies_for("/select"))
            assert world.studio.bodies_for("/select") == []


async def test_a_box_out_of_multiroom_after_a_restart_gets_the_station_the_restart_heard(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_state(options, ZoneState(channel="2111"))
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/aac"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _double_tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)
            await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
            await eventually(lambda: world.studio.bodies_for("/select") != [], "and got a station of its own")
            selected = world.studio.bodies_for("/select")[-1]
            assert _stream_in(selected) == stations.url("/aac"), "the one that gave audio"


async def test_a_stalled_station_falls_back_once_library_no_audio_s_is_up(world: World, tmp_path: Path) -> None:
    """The setting reaches the probe: at 1 s the stalled #1 gives way after about 1 s, not after the default 5."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=1.0)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 10.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the stalled station is being asked")
            asked_at = time.monotonic()
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the next station plays")
            elapsed = time.monotonic() - asked_at
            assert any("gives no audio (timeout); playing library 21112 Station 2 instead" in line for line in logs)
            assert 0.9 <= elapsed < 2.5


async def test_a_dial_after_a_fallback_asks_the_station_dialled_again(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=1.0)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 10.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3", "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the fallback plays")
            stations.late_s = 0.0
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "the dialled one plays now")


async def test_a_stop_during_a_dial_s_asking_does_not_wait_it_out(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=20.0)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 30.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        started = None
        async with _running(options, logs, ports=_library_ports()):
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the library station is being asked")
            started = time.monotonic()
        assert started is not None
        assert time.monotonic() - started < 3.0


async def test_a_country_shelf_number_plays_that_shelf_s_station(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        lines = [
            Line(n=1, votes=999, styles=("12",), url=stations.url("/aac")),
            Line(n=2, votes=998, styles=("11",), url=stations.url("/mp3")),
        ]
        _with_library(options, tmp_path, lines)
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "3111")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the country's #1 plays")
            await _dial(world, "2111")
            await eventually(lambda: _station_url(service) == stations.url("/mp3"), "the style's #1 is another")


async def test_a_retired_station_s_own_number_plays_its_shelf_s_top_station(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    logs: list[str] = []
    with serve_stations() as stations:
        first, second = _rock(stations, "/mp3", "/aac")
        _with_library(options, tmp_path, [first, second])
        _with_library(options, tmp_path, [replace(first, status="retired"), second], sha="e" * 40)
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "21111")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the shelf's #1 now plays")
            assert any("dialled 21111: library 21112 Station 2" in line for line in logs)


async def test_a_house_number_of_two_or_three_digits_dials_the_house_list(world: World, tmp_path: Path) -> None:
    """Only four digits and more starting 2 or 3 belong to the library (user, 2026-12-13)."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="21", name="TwentyOne", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=21"),
                Channel(number="211", name="Two-eleven", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=211"),
            )
        ),
    )
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "21")
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=21", "the house's 21")
            await asyncio.sleep(0.6)
            await _dial(world, "211")
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=211", "the house's 211")
            assert stations.asked == [], "the library was never asked"


class _RecordingPage:
    """A page server that records what the service handed it and serves until cancelled."""

    def __init__(self) -> None:
        self.opened: list[tuple[PageAddress, tuple[str, ...]]] = []
        self.house: HouseFace | None = None
        self.serving = asyncio.Event()

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
        self.opened.append((address, access.texts()))
        self.house = house
        return self

    async def serve(self) -> None:
        self.serving.set()
        await asyncio.Event().wait()


class _PageThatCannotListen:
    """A page server whose port is taken: ``serve`` raises the way uvicorn's bind failure is reported."""

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
        return self

    async def serve(self) -> None:
        message = "port 8400 on 192.0.2.1 is taken"
        raise PageServerError(message)


async def test_the_page_is_served_on_the_zone_address_for_the_configured_subnets(world: World, tmp_path: Path) -> None:
    page = _RecordingPage()
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    async with _running(options, logs, ports=replace(build_production().zone_ports, open_page_server=page)):
        await asyncio.wait_for(page.serving.wait(), timeout=10)
        assert page.opened == [(PageAddress(host=options.bind_ip, port=8400), ("127.0.0.0/8",))]
        assert page.house is not None
        status = await page.house.page_status()
        assert status.library is None
        assert [line.name for line in status.speakers] == sorted(line.name for line in status.speakers)
        assert await page.house.shelves() == ()


async def test_a_page_that_cannot_listen_leaves_the_house_running_and_says_so(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=_PageThatCannotListen())
    # The service and its task are built here rather than through _running, which yields the
    # service and keeps its task: the assertion is about the TASK, which must still be running.
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await eventually(lambda: any("page: not served" in line for line in logs), "page: not served")
        await asyncio.sleep(0.2)
        assert not task.done(), "a page that cannot listen ended the hold"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_taken_web_port_leaves_the_house_running_and_is_said_once(world: World, tmp_path: Path) -> None:
    # The real page server, not a double: 65-web.toml promises "the house keeps running without the
    # page and says once that the port was taken", and only the real bind can keep or break that.
    logs: list[str] = []
    with socket.socket() as holder:
        holder.bind((MASTER, 0))
        holder.listen()
        port = int(holder.getsockname()[1])
        options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",), web_port=port)
        ports = replace(build_production().zone_ports, open_page_server=open_page_server)
        service = ZoneService(options, log=recording_into(logs), ports=ports)
        task = asyncio.create_task(service.run())
        try:
            await eventually(lambda: any("page: not served" in line for line in logs), "page: not served")
            await asyncio.sleep(0.5)
            assert not task.done(), "a taken web port ended the hold"
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    said = [line for line in logs if f"{MASTER}:{port}: taken" in line]
    assert len(said) == 1, said
    assert "page: not served, the house runs on without it" in said[0]
    # A page that never listened is never announced: its address would point at nothing.
    assert [line for line in logs if "page: http" in line] == []


async def test_a_page_that_listens_is_announced_once_with_its_address(world: World, tmp_path: Path) -> None:
    with socket.socket() as probe:
        probe.bind((MASTER, 0))
        port = int(probe.getsockname()[1])
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",), web_port=port)
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=open_page_server)
    async with _running(options, logs, ports=ports):
        await eventually(lambda: any("page: http" in line for line in logs), "the page's address said")
        await asyncio.sleep(0.2)
    said = [line for line in logs if "page: http" in line]
    assert said == [f"page: page: http://{MASTER}:{port}/ for 127.0.0.0/8"], said


class _PageThatBreaks:
    """A page server that fails some way the port does not name: an ``OSError`` from the bind itself."""

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
        return self

    async def serve(self) -> None:
        message = "cannot assign requested address"
        raise OSError(message)


async def test_a_page_that_breaks_any_other_way_is_named_and_the_house_runs_on(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=_PageThatBreaks())
    # Built here rather than through _running, for the reason the test above gives.
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await eventually(
            lambda: any("page: not served, the house runs on without it: OSError" in line for line in logs),
            "the page's OSError named",
        )
        await asyncio.sleep(0.2)
        assert not task.done(), "a page that broke ended the hold"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_no_subnets_means_no_page_and_one_line(world: World, tmp_path: Path) -> None:
    page = _RecordingPage()
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=page)
    async with _running(_options(world, tmp_path), logs, ports=ports):
        await eventually(lambda: any("page: off" in line for line in logs), "page: off")
    assert page.opened == []
    assert sum("page: off" in line for line in logs) == 1


class _PageSlowToStop:
    """A page with a request open: once cancelled it takes ``STOP_S`` to return, as uvicorn's graceful stop may."""

    STOP_S = 1.0

    def __init__(self) -> None:
        self.serving = asyncio.Event()
        self.stopped = False

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
        return self

    async def serve(self) -> None:
        self.serving.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(self.STOP_S)
            self.stopped = True


class _PageStoppedBySignal:
    """A page server into which the service's SIGINT lands, raised there the way lib_cli_exit_tools raises it."""

    def __init__(self) -> None:
        self.serving = asyncio.Event()
        self.signal = asyncio.Event()

    def __call__(self, *, address: PageAddress, access: AllowedSubnets, house: HouseFace, log: LogFn) -> PageServer:
        return self

    async def serve(self) -> None:
        self.serving.set()
        await self.signal.wait()
        raise SigIntInterrupt


async def test_a_stop_that_lands_in_the_page_stops_the_service_and_stands_the_house_down(
    world: World, tmp_path: Path
) -> None:
    """A stop the page lets out ends the hold like a stop anywhere else: the zone is dissolved, the stop goes on up."""
    page = _PageStoppedBySignal()
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=page)
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await asyncio.wait_for(page.serving.wait(), timeout=10)
        await _both_wake(world)
        page.signal.set()
        done, _ = await asyncio.wait({task}, timeout=10)
        assert done, "the stop landed in the page and the house ran on"
        assert isinstance(task.exception(), SigIntInterrupt), task.exception()
        assert len(dissolves(world.studio)) == 1, "the house was not stood down"
        assert not any("page: not served" in line for line in logs), "the stop was read as a page failure"
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


_INTERRUPT_FOR: Final[dict[int, type[CliSignalError]]] = {
    signal.SIGINT: SigIntInterrupt,
    signal.SIGTERM: SigTermInterrupt,
}


@dataclass
class _StoppedHouse:
    """What one run stopped by a real signal did: where the signal went off, and what it ended."""

    fired: bool = False
    """The signal was sent from where the test means it to land."""
    lost: bool = False
    """The hold was still running long after the signal: the stop was swallowed where it landed."""
    dissolves: int = -1
    """``/setZone`` with no members the studio received, read before the world was torn down."""


async def _from_a_protocol_callback(signum: int, house: _StoppedHouse) -> None:
    """Send ``signum`` from inside ``datagram_received``, which asyncio runs as a callback."""
    loop = asyncio.get_running_loop()

    class _Sends(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple[str | Any, int]) -> None:
            house.fired = True
            os.kill(os.getpid(), signum)

    receiver, _ = await loop.create_datagram_endpoint(_Sends, local_addr=("127.0.0.1", 0))
    try:
        sender, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=receiver.get_extra_info("sockname")
        )
        sender.sendto(b"stop")
        sender.close()
        await eventually(lambda: house.fired, "the datagram reached the protocol")
    finally:
        receiver.close()


def _reading_volume_sends(
    read_volume: Callable[[str], Awaitable[int]], signum: int, house: _StoppedHouse
) -> Callable[[str], Awaitable[int]]:
    """The volume read, sending ``signum`` the first time it asks the hallway.

    The service makes that call inside ``try ... except Exception`` (joining at its own volume is
    the safe failure), so a stop raised there is what that ``except`` catches.
    """

    async def read(ip: str) -> int:
        if ip == HALLWAY_IP and not house.fired:
            house.fired = True
            os.kill(os.getpid(), signum)
        return await read_volume(ip)

    return read


async def _stop_the_held_zone(
    world: World, *, landing: str, signum: int, hold: asyncio.Task[None], house: _StoppedHouse
) -> None:
    """Take the studio in, set the signal off where ``landing`` says, and see whether the hold ends."""
    await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
    await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
    if landing == "protocol callback":
        await _from_a_protocol_callback(signum, house)
    else:
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: house.fired, "the hallway's volume was read")
    done, _ = await asyncio.wait({hold}, timeout=10)
    if not done:
        house.lost = True
        hold.cancel()


async def _a_house_stopped_by(signum: int, *, landing: str, tmp_path: Path, house: _StoppedHouse) -> None:
    """The service holding a real zone until ``signum`` stops it, inside one ``run_until_stopped``."""
    async with _a_world() as world:
        ports = build_production().zone_ports
        if landing == "except Exception":
            ports = replace(ports, read_volume=_reading_volume_sends(ports.read_volume, signum, house))
        logs: list[str] = []
        hold = asyncio.create_task(ZoneService(_options(world, tmp_path), log=recording_into(logs), ports=ports).run())
        driver = asyncio.create_task(_stop_the_held_zone(world, landing=landing, signum=signum, hold=hold, house=house))
        try:
            await hold
        except asyncio.CancelledError:
            if not house.lost:
                raise
        finally:
            driver.cancel()
            await asyncio.gather(driver, return_exceptions=True)
            house.dissolves = len(dissolves(world.studio))


@pytest.mark.parametrize("landing", ["protocol callback", "except Exception"], ids=["callback", "except"])
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["SIGINT", "SIGTERM"])
def test_a_stop_signal_dissolves_the_zone_wherever_it_lands(signum: int, landing: str, tmp_path: Path) -> None:
    """SIGINT or SIGTERM ends the hold and dissolves the zone, even where an exception would be lost.

    ``lib_cli_exit_tools`` raises a signal into whatever frame runs. In a protocol callback asyncio's
    runner logged it and ran on, and in an ``except Exception`` the service read it as one failed
    call; either way the house ran on until systemd's KILL, with real speakers left in a zone whose
    master had gone. ``run_until_stopped`` makes the signal a cancel of the hold instead.

    Its handlers are installed first, as ``run_cli`` installs them before any command runs: they
    raise, so a run that routed nothing would lose the stop rather than kill the test process.
    """
    house = _StoppedHouse()
    stopped_by: list[type[BaseException]] = []
    restore = install_signal_handlers()
    try:
        run_until_stopped(_a_house_stopped_by(signum, landing=landing, tmp_path=tmp_path, house=house))
    except CliSignalError as exc:
        stopped_by.append(type(exc))
    finally:
        restore()

    assert house.fired, "the signal was never sent where it was meant to land"
    assert not house.lost, "the stop was swallowed where it landed, and the house ran on"
    assert house.dissolves == 1, "the zone was not dissolved"
    assert stopped_by == [_INTERRUPT_FOR[signum]], "the run did not report the signal that stopped it"


async def test_a_page_slow_to_stop_never_holds_up_the_stand_down(world: World, tmp_path: Path) -> None:
    page = _PageSlowToStop()
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=page)
    # Built here rather than through _running: the moment of the cancel is what is measured.
    service = ZoneService(options, log=recording_into(logs), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await asyncio.wait_for(page.serving.wait(), timeout=10)
        await _both_wake(world)
    except BaseException:
        task.cancel()
        raise
    loop = asyncio.get_running_loop()
    cancelled_at = loop.time()
    task.cancel()
    await eventually(lambda: len(dissolves(world.studio)) == 1, "the stand-down dissolved the zone")
    dissolved_after = loop.time() - cancelled_at
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert dissolved_after < 0.5, f"the stand-down began {dissolved_after:.2f} s after the stop"
    assert page.stopped, "the service returned before the page it was serving had stopped"


async def test_the_page_names_the_station_on_air_or_none_never_the_one_its_number_resolves_to_now(
    world: World, tmp_path: Path
) -> None:
    """A library update that retires the station on air leaves it playing; the page's heart stars that one or none.

    The number of a retired station resolves to its shelf's #1, so an answer built by resolving the
    number again would put the #1's id under the retired station's name, and its heart would star
    a station nobody is hearing.
    """
    page = _RecordingPage()
    options = replace(_options(world, tmp_path, dial_window_s=0.5), web_allowed_subnets=("127.0.0.0/8",))
    logs: list[str] = []
    with serve_stations() as stations:
        rock = _rock(stations, "/mp3", "/aac")
        _with_library(options, tmp_path, rock)
        async with _running(options, logs, ports=replace(_library_ports(), open_page_server=page)) as service:
            await asyncio.wait_for(page.serving.wait(), timeout=10)
            assert page.house is not None
            await _both_wake(world)
            await _dial(world, "21112")
            await eventually(lambda: _station_url(service) == stations.url("/aac"), "the shelf's #2 plays")
            now = (await page.house.page_status()).now
            assert (now.number, now.name, now.station) == ("21112", "Station 2", rock[1].id), "the control"

            update = write_archive(
                tmp_path / "update.tar.gz", Archive(lines=library_of([rock[0], replace(rock[1], status="retired")]))
            )
            await service.store.replace_library(
                update,
                sha="f" * 40,
                order=options.shelf_order,
                max_bad_fraction=MAX_BAD_FRACTION,
                max_unpacked_bytes=UNPACKED_CAP,
            )
            assert _station_url(service) == stations.url("/aac"), "nothing playing is interrupted by an update"
            now = (await page.house.page_status()).now
            assert now.name == "Station 2"
            assert now.station in {rock[1].id, None}, f"the page names {now.station}, not the station on air"


# The same dial and step paths with the house's web page in the place of the box: what they answer.


class _DialsForNoBox(ZoneService):
    """The service, with the dial and step paths handed no box, as the web page hands them none."""

    async def dialled(self, number: str) -> PlayAnswer | None:
        """``number`` from no box: a library number awaited rather than dispatched, a house number booked."""
        dial = self._a_dial(None, number)
        if reserved_for_the_library(number):
            return await self._dialled_library_number(dial)
        channel = self._channels.by_number(number)
        return None if channel is None else await self._dialled_house_number(dial, channel)

    async def led_to(self, steps: int) -> str | PlayAnswer:
        return await self._where_a_step_leads(None, steps)


@asynccontextmanager
async def _dialling_for_no_box(
    options: ServiceOptions, logs: list[str], *, ports: ZoneServicePorts | None = None
) -> AsyncGenerator[_DialsForNoBox]:
    """:func:`_running`, with the service above."""
    wired = ports if ports is not None else build_production().zone_ports
    service = _DialsForNoBox(options, log=recording_into(logs), ports=wired)
    task = asyncio.create_task(service.run())
    try:
        yield service
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_a_house_number_from_no_box_moves_the_zone_and_answers_playing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _dialling_for_no_box(options, logs) as service:
        await _both_wake(world)
        answer = await service.dialled("12")
        assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve")
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")
        assert any("the page dialled 12: Twelve" in line for line in logs)
    assert _state_of(options).channel == "12"


async def test_a_play_while_another_program_holds_a_zone_port_answers_waiting(world: World, tmp_path: Path) -> None:
    """No zone can be built, so nobody hears the number, whoever is on: it is booked, and plays once one can be.

    The control is the second play of the same service: the port is free, the zone stands, and it says so.
    """
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((MASTER, 40002))
        held.listen(1)
        async with _running(options, logs) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: any("a port is busy" in line for line in logs), "a pass found the port held")

            answer = await service.play("12", asked_by=PEER)

            assert answer == PlayAnswer(
                outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.ZONE_PORT_HELD
            ), "switching a speaker on would not help, and the page says so"
            assert joins(world.studio) == [], "and nobody was taken into a zone"
            assert _state_of(options).channel == "12", "it is booked all the same"

            held.close()
            await eventually(
                lambda: _station_url(service) == f"{world.station_url}?c=12", "it plays once the port is free"
            )
            assert await service.play("1", asked_by=PEER) == PlayAnswer(
                outcome=PlayOutcome.PLAYING, number="1", name="One"
            )
    await nothing_answers_on(MASTER, 40002)


async def test_a_play_after_the_house_went_off_does_not_blame_a_port_that_is_free_by_now(
    world: World, tmp_path: Path
) -> None:
    """A house that is off asks for no port, so what its last pass found is no word on who holds it now."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((MASTER, 40002))
        held.listen(1)
        async with _running(options, logs) as service:
            await eventually(lambda: any("a port is busy" in line for line in logs), "a pass found the port held")
            _flip(options, on=False)
            await eventually(lambda: any("switch" in line and line.endswith(": off") for line in logs), "off was seen")
            await asyncio.sleep(0.2)  # the pass the switch asked for
            held.close()
            assert not any("the ports are free again" in line for line in logs), "nobody asked, so nobody says so"

            answer = await service.play("12", asked_by=PEER)

            assert answer == PlayAnswer(
                outcome=PlayOutcome.WAITING,
                number="12",
                name="Twelve",
                switched_on=True,
                waiting_for=WaitReason.NO_SPEAKER,
            )
    await nothing_answers_on(MASTER, 40002)


async def test_a_play_with_no_speaker_on_while_a_port_is_held_names_the_port(world: World, tmp_path: Path) -> None:
    """Both are missing; the port comes first, because no speaker switched on would hear the house before it."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    with socket.socket() as held:
        held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        held.bind((MASTER, 40002))
        held.listen(1)
        async with _running(options, logs) as service:
            await eventually(lambda: any("a port is busy" in line for line in logs), "a pass found the port held")
            assert await service.play("12", asked_by=PEER) == PlayAnswer(
                outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.ZONE_PORT_HELD
            )
    await nothing_answers_on(MASTER, 40002)


async def test_a_play_while_the_only_speaker_on_plays_alone_says_to_bring_it_into_multiroom(
    world: World, tmp_path: Path
) -> None:
    """A speaker is on, so "switch one on" would be no help; brought into multiroom, it hears the number."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    world.studio.echo_on_select = True
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(_slaves(service)) == 1, "the studio is in the zone")
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        await eventually(
            lambda: world.studio.echoes == 1 and not service.policy.is_asleep(STUDIO_ID), "the studio plays alone"
        )

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.NOT_IN_MULTIROOM
        )
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "and then it hears 12")


async def test_a_play_with_a_speaker_on_its_aux_input_says_to_bring_it_into_multiroom(
    world: World, tmp_path: Path
) -> None:
    """Nobody took it out of multiroom: it is on, it never came in, and the same button brings it in."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=AUX))
        await eventually(lambda: _said(logs, f"said: Bose Studio: {AUX}"), "the studio is on, on its aux input")

        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.NOT_IN_MULTIROOM
        )


async def test_a_play_with_only_a_console_on_that_may_not_join_does_not_say_to_bring_it_in(
    world: World, tmp_path: Path
) -> None:
    """The page has no button for a console nobody allows, so the only help is another speaker switched on.

    It was allowed when the registry was read and is not any more, and no poll has set it aside yet.
    """
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,), registry_poll_s=30.0)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.console.notify(now_playing_frame(device_id=CONSOLE_ID, source=AUX))
        await eventually(lambda: _said(logs, f"said: Bose Cinema: {AUX}"), "the console is on")
        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.NOT_IN_MULTIROOM
        ), "the control: allowed, it could be brought in"
        await service.set_setting(PreferenceName.CONSOLES, [], asked_by=PEER)

        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.NO_SPEAKER
        )


async def test_a_play_while_the_only_box_on_refuses_to_join_answers_what_the_house_believes(
    world: World, tmp_path: Path
) -> None:
    """Backlog [273] (c): a box that refused its join is still on and still belongs, and is tried again.

    The house counts it as on its way in, as it counts any box it is about to take in, so the page
    hears "playing" and not "waiting"; the retry (``JOIN_RETRY_S``) then takes it in without a press.
    The hallway stays asleep, so the refusing studio is the only box that could hear the number.
    """
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    world.studio.refuse = frozenset({"/setZone"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: any("did not join" in line for line in logs), "the studio refused")

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve")
        world.studio.refuse = frozenset()
        await eventually(
            lambda: any("joined;" in line for line in logs), "it is taken in by the retry", timeout=JOIN_RETRY_S + 10.0
        )


async def test_a_house_number_from_no_box_with_no_speaker_on_is_booked_and_answers_waiting(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _dialling_for_no_box(options, logs) as service:
        await eventually(lambda: service.master is not None, "the zone stands, empty")
        answer = await service.dialled("12")
        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=WaitReason.NO_SPEAKER
        )
        assert world.fetches == [], "a zone nobody is in pulls no station"
        assert joins(world.studio) == [], "and no box is taken in for the page"
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "a box switched on hears 12")


@pytest.mark.parametrize(
    ("paths", "number", "expected"),
    [
        pytest.param(
            ("/mp3", "/aac"),
            "2111",
            PlayAnswer(outcome=PlayOutcome.PLAYING, number="21111", name="Station 1"),
            id="it-gives-audio",
        ),
        pytest.param(
            ("/html", "/mp3"),
            "2111",
            PlayAnswer(outcome=PlayOutcome.PLAYING, number="21112", name="Station 2", instead=True),
            id="the-next-of-its-shelf-instead",
        ),
        pytest.param(
            ("/html", "/missing"),
            "2111",
            PlayAnswer(outcome=PlayOutcome.NO_AUDIO, number="2111", name="Station 1"),
            id="nothing-on-its-shelf",
        ),
        pytest.param(("/mp3",), "2166", None, id="no-such-number"),
    ],
)
async def test_what_a_library_number_from_no_box_answers(
    world: World, tmp_path: Path, paths: tuple[str, ...], number: str, expected: PlayAnswer | None
) -> None:
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, *paths))
        async with _dialling_for_no_box(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            assert await service.dialled(number) == expected


async def test_the_number_of_a_retired_station_answers_that_another_plays_instead(world: World, tmp_path: Path) -> None:
    """A retired station's own number names its shelf's first, which is not the station asked for."""
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        rock = _rock(stations, "/mp3", "/aac")
        _with_library(options, tmp_path, rock)
        _with_library(options, tmp_path, [rock[0], replace(rock[1], status="retired")], sha="f" * 40)
        async with _dialling_for_no_box(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            answer = await service.dialled("21112")
            assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="21111", name="Station 1", instead=True)


async def test_a_library_number_from_no_box_overtaken_by_a_house_number_says_so(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    with serve_stations() as stations:
        stations.late_s = 1.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _dialling_for_no_box(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            earlier = asyncio.create_task(service.dialled("2111"))
            await eventually(lambda: "/late-mp3" in stations.asked, "the library station is being asked")
            later = await service.dialled("12")
            assert later is not None
            assert later.outcome is PlayOutcome.PLAYING
            assert await earlier == PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number="2111", name="Station 1")
    assert _state_of(options).channel == "12"


async def test_a_step_from_no_box_leads_to_the_next_number_or_nowhere(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _dialling_for_no_box(options, logs) as service:
        await _both_wake(world)
        assert await service.led_to(1) == PlayAnswer(outcome=PlayOutcome.NOWHERE, number="1", name="Channel 1")
        assert any("the page stepped +1: there is nowhere to step to" in line for line in logs)
    _one_and_twelve(world, options)
    async with _dialling_for_no_box(options, logs) as service:
        await eventually(lambda: service.master is not None, "the zone stands, its channels read")
        assert await service.led_to(1) == "12"


async def test_a_step_from_no_box_inside_an_mpd_channel_answers_stepped(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _dialling_for_no_box(options, []) as service:
            await _on_the_mpd_channel(world, service)
            answer = await service.led_to(1)
            assert answer == PlayAnswer(outcome=PlayOutcome.STEPPED, number="12", name="Hoerbuecher")
            assert "play 3" in fake.seen, "mpd was asked for the file after the third"


# The web page's play and step: the switch row, the order of the writes, the bounds and the cap.

POLL_NEVER_S = 60.0
"""A switch poll no test waits for: the service keeps believing what it read at its start."""


async def test_a_play_on_a_house_switched_off_books_the_number_and_switches_it_on(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: any("registry" in line for line in logs), "the service started")
        answer = await service.play("12", asked_by=PEER)
        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", switched_on=True, waiting_for=WaitReason.NO_SPEAKER
        )
        dialled = next(n for n, line in enumerate(logs) if f"{PEER} on the page dialled 12: Twelve" in line)
        switched = next(n for n, line in enumerate(logs) if f"{PEER} on the page switched the house on" in line)
        assert dialled < switched
        await _both_wake(world)
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the house came on with 12")


async def test_a_play_reads_the_switch_row_and_not_what_the_service_last_acted_on(world: World, tmp_path: Path) -> None:
    """Off and then Play inside one switch poll: the service still believes it is on, the row says off."""
    options = replace(_options(world, tmp_path), switch_poll_s=POLL_NEVER_S)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _both_wake(world)
        _flip(options, on=False)
        answer = await service.play("12", asked_by=PEER)
        assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve", switched_on=True)
        assert _is_on(options), "or the service would stand the house down at its next poll"


async def _off_and_the_zone_dissolved(world: World, options: ServiceOptions) -> None:
    """The switch off, acted on: both boxes were sent the empty zone, and neither has said yet that it sleeps."""
    _flip(options, on=False)
    await eventually(lambda: len(dissolves(world.studio)) == 1, "the studio was let go")
    await eventually(lambda: len(dissolves(world.hallway)) == 1, "the hallway was let go")


async def _both_fall_asleep(world: World) -> None:
    await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
    await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))


@pytest.mark.parametrize(
    "poll_s",
    [
        pytest.param(0.05, id="the-house-is-on-again-before-they-report"),
        pytest.param(1.0, id="they-report-before-the-house-is-on-again"),
    ],
)
async def test_a_play_before_the_released_boxes_report_standby_answers_waiting(
    world: World, tmp_path: Path, poll_s: float
) -> None:
    """Off sent both to sleep. Until they say so their last word is still our stream, and nobody hears it."""
    options = replace(_options(world, tmp_path), switch_poll_s=poll_s)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _both_wake(world)
        await _off_and_the_zone_dissolved(world, options)

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", switched_on=True, waiting_for=WaitReason.NO_SPEAKER
        )
        await asyncio.sleep(0.3)
        await _both_fall_asleep(world)
        await eventually(lambda: service.master is not None and not _slaves(service), "the house is on, and silent")
        assert _is_on(options)
    assert _state_of(options).channel == "12"


async def test_a_stray_word_of_our_stream_after_the_off_does_not_make_a_play_heard(
    world: World, tmp_path: Path
) -> None:
    """A frame already on its way when the zone was dissolved still names our stream: it is not a box that hears."""
    options = replace(_options(world, tmp_path), switch_poll_s=1.0)
    _one_and_twelve(world, options)
    frames = _Frames()
    async with _running(options, [], ports=_relaying(frames)) as service:
        await _both_wake(world)
        await _off_and_the_zone_dissolved(world, options)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO, owner=MASTER_ID))
        await eventually(
            lambda: any(event.stream_owner == MASTER_ID for event in frames.put) and service.events.empty(),
            "the stray frame was read to the end",
        )

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", switched_on=True, waiting_for=WaitReason.NO_SPEAKER
        )


async def test_a_play_with_one_box_asleep_and_one_that_never_left_answers_playing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _both_wake(world)
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: len(_slaves(service)) == 1, "the hallway is out, and the studio never left")

        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.PLAYING, number="12", name="Twelve"
        )


async def test_a_play_once_a_released_box_is_in_the_zone_again_answers_playing(world: World, tmp_path: Path) -> None:
    """The house came back with a box that never went to sleep: what our Off did to it is over."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        await _off_and_the_zone_dissolved(world, options)
        _flip(options, on=True)
        await eventually(lambda: len(_slaves(service)) == 2, "both are in the zone again")
        await eventually(lambda: sum(" joined; " in line for line in logs) == 4, "for the second time each")

        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.PLAYING, number="12", name="Twelve"
        )


async def test_a_play_with_a_released_box_just_switched_on_answers_playing(world: World, tmp_path: Path) -> None:
    """Let go by our Off, asleep, and then switched on by a person: it is on its way in, and it will hear this."""
    options = replace(_options(world, tmp_path), switch_poll_s=0.5)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _both_wake(world)
        await _off_and_the_zone_dissolved(world, options)
        await _both_fall_asleep(world)
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio was heard to fall asleep")
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: not service.policy.is_asleep(STUDIO_ID), "the studio is waking")

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve", switched_on=True)
        await eventually(lambda: len(joins(world.studio)) == 2, "and it was taken in")


async def test_a_play_between_an_off_seen_and_the_zone_dissolved_answers_waiting(world: World, tmp_path: Path) -> None:
    """A join still holds the zone when the service sees the Off: the zone stands, and it is about to go."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(_slaves(service)) == 1, "the studio is in the zone")
        world.hallway.slow["POST /setZone"] = 1.0
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway is being taken in")
        _flip(options, on=False)
        await eventually(lambda: any("switch" in line and line.endswith(": off") for line in logs), "the Off was seen")
        assert dissolves(world.studio) == [], "the control: the join still holds the zone"

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(
            outcome=PlayOutcome.WAITING, number="12", name="Twelve", switched_on=True, waiting_for=WaitReason.NO_SPEAKER
        )
        await eventually(lambda: len(dissolves(world.studio)) == 1, "the Off was acted on after it")


async def test_a_play_whose_house_is_switched_off_while_it_asks_changes_nothing(world: World, tmp_path: Path) -> None:
    """The off came after the tap and wins, and the row says so before the service has acted on it."""
    options = replace(_options(world, tmp_path), switch_poll_s=POLL_NEVER_S)
    with serve_stations() as stations:
        stations.late_s = 1.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            playing = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            _flip(options, on=False)
            assert await playing == PlayAnswer(outcome=PlayOutcome.SWITCHED_OFF, number="2111", name="Station 1")
            assert not _is_on(options)
    assert _state_of(options).channel != "2111"


async def test_a_number_dialled_at_a_box_while_a_play_reads_the_switch_row_wins(world: World, tmp_path: Path) -> None:
    """The box's number completed after the tap on the page, so it is the later wish, and it stays booked."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), switch_poll_s=POLL_NEVER_S)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await _both_wake(world)
        gate = store.gates["is_on"] = threading.Event()
        reads = len(store.named("is_on"))
        try:
            earlier = asyncio.create_task(service.play("1", asked_by=PEER))
            await eventually(lambda: len(store.named("is_on")) > reads, "the play is reading the switch row")
            await _dial(world, "12")
            await eventually(lambda: any("Studio dialled 12: Twelve" in line for line in logs), "12 was dialled")
        finally:
            gate.set()
        assert await earlier == PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number="1", name="One")
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")
    assert _state_of(options).channel == "12"


async def test_a_play_that_finds_no_audio_leaves_the_house_switched_off(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/html", "/missing"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await eventually(lambda: any("registry" in line for line in logs), "the service started")
            answer = await service.play("2111", asked_by=PEER)
            assert answer == PlayAnswer(outcome=PlayOutcome.NO_AUDIO, number="2111", name="Station 1")
            assert not _is_on(options)


@pytest.mark.parametrize(
    ("refused", "booked"),
    [pytest.param("save_state", False, id="the-number"), pytest.param("set_switch", True, id="the-switch")],
)
async def test_a_play_whose_write_fails_never_switches_the_house_on_without_its_number(
    world: World, tmp_path: Path, refused: str, booked: bool
) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    _flip(options, on=False)
    async with _running_on_a_slow_store(options, [], stall_s=0.0) as (service, store):
        await eventually(lambda: len(store.named("is_on")) > 1, "the service is up")
        store.fails.add(refused)
        with pytest.raises(StoreError, match=refused):
            await service.play("12", asked_by=PEER)
        store.fails.clear()
        assert not _is_on(options)
        assert (_state_of(options).channel == "12") is booked


async def _nothing_of_twelve_is_left(service: ZoneService, options: ServiceOptions, station_url: str) -> None:
    """The page, the database and the zone all say channel 1, the one that plays."""
    assert ((await service.page_status()).now.number, _station_url(service)) == ("1", f"{station_url}?c=1")
    await eventually(lambda: _state_of(options).channel == "1", "the database says 1 as well")


async def test_a_play_whose_save_is_refused_leaves_the_house_on_what_it_plays(world: World, tmp_path: Path) -> None:
    """And the same number asked for again plays: nothing is left that says the house is on it already."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await _both_wake(world)
        await service.play("1", asked_by=PEER)
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=1", "the house plays 1")
        store.fails.add("save_state")
        with pytest.raises(StoreError, match="save_state"):
            await service.play("12", asked_by=PEER)
        store.fails.clear()
        await _nothing_of_twelve_is_left(service, options, world.station_url)
        assert len([line for line in logs if "dialled 12" in line and "not booked" in line]) == 1
        assert await service.play("12", asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.PLAYING, number="12", name="Twelve"
        )
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the second asking plays 12")


async def test_a_number_not_booked_is_not_what_a_save_behind_it_leaves_in_the_database(
    world: World, tmp_path: Path
) -> None:
    """A volume step owed to the hallway is saved while the refused save is still out, with the new number in it."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running_on_a_slow_store(options, [], stall_s=0.0) as (service, store):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        await eventually(lambda: not _state_of(options).muted, "the fade is over")
        await service.play("1", asked_by=PEER)
        saves = len(store.named("save_state"))
        refused = store.gates["save_state"] = threading.Event()
        behind = threading.Event()
        store.fails.add("save_state")
        try:
            play = asyncio.create_task(service.play("12", asked_by=PEER))
            await eventually(lambda: len(store.named("save_state")) > saves, "the number is being saved")
            assert service.turn(-2, asked_by=PEER)
            store.gates["save_state"] = behind
            refused.set()
            with pytest.raises(StoreError, match="save_state"):
                await play
            store.fails.clear()
        finally:
            refused.set()
            behind.set()
        await eventually(lambda: any(saved.channel == "12" for saved in store.saved), "the control: 12 was saved")
        await _nothing_of_twelve_is_left(service, options, world.station_url)


async def test_a_number_nothing_has_answers_none_and_writes_no_line(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await _both_wake(world)
            before = _state_of(options).channel
            assert [await service.play(number, asked_by=PEER) for number in ("5", "2166", "999999")] == [
                None,
                None,
                None,
            ]
            assert not [line for line in logs if "the page" in line]
    assert _state_of(options).channel == before


async def test_a_fifth_play_at_once_is_refused_and_a_finished_one_makes_room(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        _with_library(options, tmp_path, _rock(stations, "/mp3"))
        async with _running_on_a_slow_store(options, [], stall_s=0.0) as (service, store):
            await _both_wake(world)
            # Held at the switch row, where no later play has overtaken them yet: those still count.
            gate = store.gates["is_on"] = threading.Event()
            reads = len(store.named("is_on"))
            try:
                four = [asyncio.create_task(service.play("2111", asked_by=PEER)) for _ in range(4)]
                await eventually(lambda: len(store.named("is_on")) > reads, "the first reads the switch row")
                with pytest.raises(DialsBusyError):
                    await service.play("2111", asked_by=PEER)
                with pytest.raises(DialsBusyError):
                    await service.step(1, asked_by=PEER)
            finally:
                gate.set()
            await asyncio.gather(*four)
            assert await service.play("2166", asked_by=PEER) is None, "there is room again"


_NINE: Final = ("1", "2", "3", "4", "5", "6", "11", "12", "13")


def _nine_channels(world: World, options: ServiceOptions) -> None:
    _save_channels(
        options,
        ChannelList(
            channels=tuple(
                Channel(number=n, name=f"C{n}", kind=ChannelKind.RADIO, url=f"{world.station_url}?c={n}") for n in _NINE
            )
        ),
    )


_AT_ONCE_S: Final = 2.0
"""Less than ``_TAKEN_IN_S``, which each of these tests checks is not over yet, and far more than a busy host needs."""

_TAKEN_IN_S: Final = 3.0


@asynccontextmanager
async def _while_a_box_is_taken_in(world: World, service: ZoneService) -> AsyncGenerator[None]:
    """The studio is in the zone, and the body runs while the hallway's slow join holds the zone's lock."""
    await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
    await eventually(lambda: len(_slaves(service)) == 1, "the studio is in the zone")
    world.hallway.slow["POST /setZone"] = _TAKEN_IN_S
    await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
    await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway is being taken in")
    yield


@asynccontextmanager
async def _tapped_before_a_save_that_hangs[T](
    store: SlowStore, *asks: Coroutine[Any, Any, T]
) -> AsyncGenerator[list[asyncio.Task[T]]]:
    """The taps, each past its read of the switch row, with the first one's save held up until the body ends.

    The reads are held until every one of them is asked for. The store has one thread, and an
    answer that is there already is taken without a turn of the loop, so the first tap could
    otherwise queue its save ahead of the others' reads, and they would wait for this test's gate
    instead of for the zone.
    """
    reads, saves = threading.Event(), threading.Event()
    saved = len(store.named("save_state"))
    store.gates["is_on"] = reads
    try:
        tapped = [asyncio.create_task(ask) for ask in asks]
        await asyncio.sleep(0.05)
        store.gates["save_state"] = saves
        reads.set()
        await eventually(lambda: len(store.named("save_state")) > saved, "the first is being saved")
        yield tapped
    finally:
        reads.set()
        saves.set()


async def _tapped_in_a_row(ask: Callable[[int], Coroutine[Any, Any, PlayAnswer | None]]) -> list[asyncio.Task[Any]]:
    """More taps than the page may have under way, 0.05 s apart, and none of them refused."""
    tapped: list[asyncio.Task[Any]] = []
    for n in range(MAX_PAGE_DIALS + 3):
        tapped.append(asyncio.create_task(ask(n)))
        await asyncio.sleep(0.05)
    refused = [tap.exception() for tap in tapped if tap.done()]
    assert not any(refused), refused
    return tapped


async def test_the_last_of_many_quick_plays_wins_while_the_zone_is_busy(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _nine_channels(world, options)
    async with _running(options, []) as service:
        async with _while_a_box_is_taken_in(world, service):
            tapped = await _tapped_in_a_row(lambda n: service.play(_NINE[n + 1], asked_by=PEER))
            overtaken = [await asyncio.wait_for(play, _AT_ONCE_S) for play in tapped[:-1]]
            assert not tapped[-1].done(), "the control: the zone is still busy"
        assert overtaken == [
            PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number=number, name=f"C{number}") for number in _NINE[1:7]
        ]
        assert await tapped[-1] == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="C12")
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the last one tapped plays")


async def test_every_one_of_many_quick_steps_counts_while_the_zone_is_busy(world: World, tmp_path: Path) -> None:
    """Each moves on from where the one before it leads, and only the last of them waits for the zone."""
    options = _options(world, tmp_path)
    _nine_channels(world, options)
    async with _running(options, []) as service:
        async with _while_a_box_is_taken_in(world, service):
            tapped = await _tapped_in_a_row(lambda _: service.step(1, asked_by=PEER))
            overtaken = [await asyncio.wait_for(step, _AT_ONCE_S) for step in tapped[:-1]]
            assert not tapped[-1].done(), "the control: the zone is still busy"
        assert overtaken == [
            PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number=number, name=f"C{number}") for number in _NINE[1:7]
        ]
        assert await tapped[-1] == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="C12")
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "seven steps on from 1")


async def test_a_step_moves_on_from_a_play_that_still_waits_for_the_zone(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _nine_channels(world, options)
    async with _running(options, []) as service:
        async with _while_a_box_is_taken_in(world, service):
            play = asyncio.create_task(service.play("5", asked_by=PEER))
            await asyncio.sleep(0.05)
            step = asyncio.create_task(service.step(1, asked_by=PEER))
            answer = await asyncio.wait_for(play, _AT_ONCE_S)
            assert not step.done(), "the control: the zone is still busy"
        assert answer == PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number="5", name="C5")
        assert await step == PlayAnswer(outcome=PlayOutcome.PLAYING, number="6", name="C6")


async def test_a_pause_ends_at_once_the_plays_that_wait_for_the_zone(world: World, tmp_path: Path) -> None:
    """The one that waits is told at once, and what it was going to do is not where the next step starts."""
    options = _options(world, tmp_path)
    _nine_channels(world, options)
    async with _running(options, []) as service:
        async with _while_a_box_is_taken_in(world, service):
            play = asyncio.create_task(service.play("5", asked_by=PEER))
            await asyncio.sleep(0.05)
            paused = asyncio.create_task(service.pause(asked_by=PEER))
            answer = await asyncio.wait_for(play, _AT_ONCE_S)
            assert not paused.done(), "the control: the pause waits for the zone too"
            step = asyncio.create_task(service.step(1, asked_by=PEER))
            await asyncio.sleep(0.05)
            assert not step.done(), "the control: the zone is still busy"
        assert answer == PlayAnswer(outcome=PlayOutcome.STOPPED, number="5", name="C5")
        assert await paused
        stepped = await step
        assert stepped is not None
        assert stepped.number == "2"
    assert _state_of(options).channel == "2"


async def test_a_play_that_is_being_booked_is_not_cut_short_by_a_later_one(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _three_channels(world, options)
    async with _running_on_a_slow_store(options, [], stall_s=0.0) as (service, store):
        await _both_wake(world)
        await eventually(lambda: len(_slaves(service)) == 2, "both are in the zone")
        async with _tapped_before_a_save_that_hangs(
            store, service.play("2", asked_by=PEER), service.play("3", asked_by=PEER)
        ) as (booked, later):
            await asyncio.sleep(0.2)
            assert not booked.done() and not later.done(), "the control: 2 is being booked and 3 waits behind it"
        assert await booked == PlayAnswer(outcome=PlayOutcome.PLAYING, number="2", name="C2")
        assert await later == PlayAnswer(outcome=PlayOutcome.PLAYING, number="3", name="C3")
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=3", "and 3 plays in the end")


async def test_a_step_inside_a_music_channel_that_waits_for_the_zone_ends_with_a_later_play(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running_on_a_slow_store(options, [], stall_s=0.0) as (service, store):
            await _on_the_mpd_channel(world, service)
            # A play of the same number holds the zone's lock while it is saved, and changes nothing.
            asked = len(fake.seen)
            taps = (service.play("12", asked_by=PEER), service.step(1, asked_by=PEER), service.play("1", asked_by=PEER))
            async with _tapped_before_a_save_that_hangs(store, *taps) as (held, step, later):
                ended = await asyncio.wait_for(asyncio.shield(step), _AT_ONCE_S)
                assert not held.done(), "the control: the lock is still held"
            assert ended is not None
            assert ended.outcome is PlayOutcome.OVERTAKEN
            assert (await later) is not None
            assert "play 3" not in fake.seen[asked:], "the music player was not moved"


async def test_a_step_the_music_player_is_being_told_is_not_cut_short_by_a_later_play(
    world: World, tmp_path: Path
) -> None:
    async with (
        _mpd(status_lines=PLAYING_AT_61_5) as fake,
        _running(_radio_and_mpd(world, tmp_path, fake), []) as service,
    ):
        await _on_the_mpd_channel(world, service)
        answered = fake.held["play 3"] = asyncio.Event()
        try:
            step = asyncio.create_task(service.step(1, asked_by=PEER))
            await eventually(lambda: "play 3" in fake.seen, "the music player is told to move")
            later = asyncio.create_task(service.play("1", asked_by=PEER))
            await asyncio.sleep(0.2)
            assert not step.done() and not later.done(), "the control: it has not answered yet"
        finally:
            answered.set()
        assert (await step).outcome is PlayOutcome.STEPPED
        assert await later == PlayAnswer(outcome=PlayOutcome.PLAYING, number="1", name="One")


class _AnImpatientPage(ZoneService):
    """The service, with the page's bound shortened to what a test can wait for."""

    def _page_dial_bound_s(self) -> float:
        return 0.2


async def test_a_play_past_its_bound_answers_still_asking_and_books_the_station_later(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        stations.late_s = 1.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        service = _AnImpatientPage(options, log=recording_into([]), ports=_library_ports())
        running = asyncio.create_task(service.run())
        try:
            await _both_wake(world)
            answer = await service.play("2111", asked_by=PEER)
            assert answer == PlayAnswer(outcome=PlayOutcome.STILL_ASKING, number="2111", name=None)
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "it plays all the same")
        finally:
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running


async def test_a_play_whose_browser_went_away_goes_on(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        stations.late_s = 0.5
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            request = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "the person did tap")


async def test_a_play_nobody_waits_for_says_its_own_failure(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await _both_wake(world)
        gate = store.gates["save_state"] = threading.Event()
        store.fails.add("save_state")
        saves = len(store.named("save_state"))
        request = asyncio.create_task(service.play("12", asked_by=PEER))
        await eventually(lambda: len(store.named("save_state")) > saves, "the number is being saved")
        request.cancel()
        gate.set()
        await eventually(
            lambda: any("a play nobody waited for failed: StoreError" in line for line in logs), "the failure is said"
        )
        store.fails.clear()


async def test_a_service_stopped_while_a_play_asks_books_nothing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        stations.late_s = 5.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            before = _state_of(options).channel
            playing = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
        with pytest.raises(DialsStoppedError):
            await playing
    assert _state_of(options).channel == before


async def test_two_steps_at_once_reach_two_stations(world: World, tmp_path: Path) -> None:
    """Tapped twice quickly, next moves by two: the second step starts where the first is heading."""
    options = _options(world, tmp_path)
    with serve_stations() as stations:
        stations.late_s = 0.5
        _with_library(options, tmp_path, _rock(stations, "/mp3", "/late-mp3", "/aac"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            await service.play("2111", asked_by=PEER)
            first, second = await asyncio.gather(service.step(1, asked_by=PEER), service.step(1, asked_by=PEER))
            assert first == PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number="21112", name="Station 2")
            assert second == PlayAnswer(outcome=PlayOutcome.PLAYING, number="21113", name="Station 3")


async def test_two_steps_at_once_through_the_house_s_own_channels_move_by_two(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _save_channels(
        options,
        ChannelList(
            channels=tuple(
                Channel(number=n, name=f"C{n}", kind=ChannelKind.RADIO, url=f"{world.station_url}?c={n}")
                for n in ("1", "2", "3")
            )
        ),
    )
    async with _running(options, []) as service:
        await _both_wake(world)
        await asyncio.gather(service.step(1, asked_by=PEER), service.step(1, asked_by=PEER))
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=3", "two steps on from 1")


async def test_a_step_from_the_page_that_changes_no_number_answers_what_it_did(world: World, tmp_path: Path) -> None:
    """A house with one channel has nowhere to go; inside a music channel a step moves by a track.

    Each line names the browser that asked (backlog [264]): "the page" alone says nothing of who did it.
    """
    logs: list[str] = []
    async with _running(_options(world, tmp_path), logs) as service:
        await _both_wake(world)
        assert await service.step(1, asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.NOWHERE, number="1", name="Channel 1"
        )
        assert any(f"{PEER} on the page stepped +1: there is nowhere to step to" in line for line in logs)
    async with (
        _mpd(status_lines=PLAYING_AT_61_5) as fake,
        _running(_radio_and_mpd(world, tmp_path, fake), logs) as service,
    ):
        await _on_the_mpd_channel(world, service)
        assert await service.step(1, asked_by=PEER) == PlayAnswer(
            outcome=PlayOutcome.STEPPED, number="12", name="Hoerbuecher"
        )
        assert any(f"{PEER} on the page stepped +1 file inside 12" in line for line in logs)


async def test_a_step_on_a_house_switched_off_changes_nothing(world: World, tmp_path: Path) -> None:
    """The row again: the service still believes it is on."""
    options = replace(_options(world, tmp_path), switch_poll_s=POLL_NEVER_S)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _both_wake(world)
        _flip(options, on=False)
        answer = await service.step(1, asked_by=PEER)
        assert answer.outcome is PlayOutcome.SWITCHED_OFF
        assert not _is_on(options)
        assert _station_url(service) == f"{world.station_url}?c=1"


# The web page's house switch and house volume.


# What ends a play or a step of the page after it was tapped: a pause, all off, a later number, the service's stop.


def _three_channels(world: World, options: ServiceOptions) -> None:
    """A list of the house's own channels 1, 2 and 3, each with an address of its own."""
    channels = tuple(
        Channel(number=n, name=f"C{n}", kind=ChannelKind.RADIO, url=f"{world.station_url}?c={n}") for n in "123"
    )
    _save_channels(options, ChannelList(channels=channels))


async def test_a_pause_ends_a_play_still_asking_although_nothing_plays(world: World, tmp_path: Path) -> None:
    """The play would switch the house on, and no switch row can tell it of a pause that changed nothing."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    with serve_stations() as stations:
        stations.late_s = 2.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, logs, ports=_library_ports()) as service:
            await eventually(lambda: any("registry" in line for line in logs), "the service started")
            playing = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            tapped_at = time.monotonic()
            assert await service.pause(asked_by=PEER) is False, "the control: nobody was in the zone to pause"
            assert await playing == PlayAnswer(outcome=PlayOutcome.STOPPED, number="2111", name="Station 1")
            assert time.monotonic() - tapped_at < 1.0, "the station is not asked to its end"
            assert not _is_on(options)
    assert _state_of(options).channel != "2111"


async def test_a_pause_ends_the_plays_before_it_wherever_they_wait(world: World, tmp_path: Path) -> None:
    """One number is being saved and one waits behind it: neither is booked, and neither switches the house on."""
    options = _options(world, tmp_path)
    _three_channels(world, options)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await eventually(lambda: any("registry" in line for line in logs), "the service started")
        gate = store.gates["save_state"] = threading.Event()
        saves, reads = len(store.named("save_state")), len(store.named("is_on"))
        try:
            # Together, so that both have read the switch row before the save holds up the store's one thread.
            earlier, later = (
                asyncio.create_task(service.play("2", asked_by=PEER)),
                asyncio.create_task(service.play("3", asked_by=PEER)),
            )
            await eventually(lambda: len(store.named("save_state")) > saves, "2 is being saved")
            await asyncio.sleep(0.1)
            off = asyncio.create_task(service.pause(asked_by=PEER))
            await asyncio.sleep(0.1)
        finally:
            gate.set()
        await off
        outcomes = [answer.outcome for answer in await asyncio.gather(earlier, later) if answer is not None]
        assert outcomes == [PlayOutcome.STOPPED, PlayOutcome.STOPPED]
        assert len(store.named("is_on")) > reads + 1, "the control: both plays read the switch row"
        assert "2" in {state.channel for state in store.saved}, "the control: 2 was being saved"
        assert "3" not in {state.channel for state in store.saved}, "the one that waited was never booked"
        assert not _is_on(options)
    assert _state_of(options).channel not in {"2", "3"}, "the house comes back on as it was switched off"


async def test_a_play_after_a_pause_wins_over_the_play_the_pause_ended(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    with serve_stations() as stations:
        stations.late_s = 2.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            ended = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            assert await service.pause(asked_by=PEER)
            answer = await service.play("12", asked_by=PEER)
            assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve")
            assert (await ended) == PlayAnswer(outcome=PlayOutcome.STOPPED, number="2111", name="Station 1")
            assert _is_on(options)
    assert _state_of(options).channel == "12"


async def test_a_pause_from_the_page_leaves_a_number_dialled_at_a_speaker_alone(world: World, tmp_path: Path) -> None:
    """A key asks what the service has acted on, as it always did; only the page's own taps are ended."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), switch_poll_s=POLL_NEVER_S)
    with serve_stations() as stations:
        stations.late_s = 1.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            await _dial(world, "2111")
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            assert await service.pause(asked_by=PEER)
            await eventually(lambda: _station_url(service) == stations.url("/late-mp3"), "the key's number plays")


async def test_a_step_is_overtaken_by_a_number_dialled_after_its_tap(world: World, tmp_path: Path) -> None:
    """The step was tapped first and waited for the switch row: it may not land on top of the later number."""
    options = replace(_options(world, tmp_path, dial_window_s=0.5), switch_poll_s=POLL_NEVER_S)
    _three_channels(world, options)
    logs: list[str] = []
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await _both_wake(world)
        gate = store.gates["is_on"] = threading.Event()
        reads = len(store.named("is_on"))
        try:
            step = asyncio.create_task(service.step(1, asked_by=PEER))
            await eventually(lambda: len(store.named("is_on")) > reads, "the step is reading the switch row")
            await _dial(world, "3")
            await eventually(lambda: any("Studio dialled 3: C3" in line for line in logs), "3 was dialled")
        finally:
            gate.set()
        assert (await step).outcome is PlayOutcome.OVERTAKEN
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=3", "the zone moved to 3")
    assert _state_of(options).channel == "3"


async def test_an_overtaken_step_does_not_move_the_music_player(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = replace(_radio_and_mpd(world, tmp_path, fake), switch_poll_s=POLL_NEVER_S)
        logs: list[str] = []
        async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
            await _on_the_mpd_channel(world, service)
            gate = store.gates["is_on"] = threading.Event()
            reads, asked = len(store.named("is_on")), len(fake.seen)
            try:
                step = asyncio.create_task(service.step(1, asked_by=PEER))
                await eventually(lambda: len(store.named("is_on")) > reads, "the step is reading the switch row")
                dialled = len([line for line in logs if "Studio dialled 12: Hoerbuecher" in line])
                await _dial(world, "12")
                await eventually(
                    lambda: len([line for line in logs if "Studio dialled 12: Hoerbuecher" in line]) > dialled,
                    "12 was dialled again",
                )
            finally:
                gate.set()
            assert (await step).outcome is PlayOutcome.OVERTAKEN
            assert "play 3" not in fake.seen[asked:]


async def test_five_stations_tapped_in_a_row_ask_the_fifth_and_stop_asking_the_four(
    world: World, tmp_path: Path
) -> None:
    options = replace(_options(world, tmp_path), library_no_audio_s=20.0)
    with serve_stations() as stations:
        stations.late_s = 15.0
        _with_library(options, tmp_path, _rock(stations, *["/late-mp3"] * 4, "/aac"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            started = time.monotonic()
            silent: list[asyncio.Task[PlayAnswer | None]] = []
            for n in range(1, 5):
                silent.append(asyncio.create_task(service.play(f"2111{n}", asked_by=PEER)))
                await eventually(lambda n=n: stations.asked.count("/late-mp3") == n, f"station {n} is being asked")
            fifth = await service.play("21115", asked_by=PEER)
            assert fifth == PlayAnswer(outcome=PlayOutcome.PLAYING, number="21115", name="Station 5")
            outcomes = [answer.outcome for answer in await asyncio.gather(*silent) if answer is not None]
            assert outcomes == [PlayOutcome.OVERTAKEN] * 4
            assert time.monotonic() - started < 5.0, "none of the four was asked to its end"


async def test_a_number_dialled_at_a_speaker_stops_the_page_s_asking_at_once(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path, dial_window_s=0.5), library_no_audio_s=20.0)
    _one_and_twelve(world, options)
    with serve_stations() as stations:
        stations.late_s = 15.0
        _with_library(options, tmp_path, _rock(stations, "/late-mp3"))
        async with _running(options, [], ports=_library_ports()) as service:
            await _both_wake(world)
            playing = asyncio.create_task(service.play("2111", asked_by=PEER))
            await eventually(lambda: "/late-mp3" in stations.asked, "the station is being asked")
            await _dial(world, "12")
            answer = await asyncio.wait_for(playing, timeout=5.0)
            assert answer == PlayAnswer(outcome=PlayOutcome.OVERTAKEN, number="2111", name="Station 1")
            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")


async def test_a_step_inside_a_music_channel_nobody_hears_leaves_the_music_player_alone(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            for box, device_id in ((world.studio, STUDIO_ID), (world.hallway, HALLWAY_ID)):
                await box.notify(now_playing_frame(device_id=device_id, source=SourceName.STANDBY))
            await eventually(lambda: service.master is not None and not service.master.slaves, "the zone is empty")
            asked = len(fake.seen)
            assert await service.step(1, asked_by=PEER) == PlayAnswer(
                outcome=PlayOutcome.NOBODY, number="12", name="Hoerbuecher"
            )
            assert not [line for line in fake.seen[asked:] if line.startswith("play ")]


@pytest.mark.parametrize(
    ("status", "refused", "outcome"),
    [
        pytest.param(["state: stop", "playlistlength: 0"], None, PlayOutcome.NOT_READY, id="nothing-is-loaded"),
        pytest.param(None, "status", PlayOutcome.NOT_READY, id="it-does-not-answer"),
        pytest.param(["state: play", "song: 0", "playlistlength: 1"], None, PlayOutcome.NOWHERE, id="one-entry"),
        pytest.param(["state: stop", "playlistlength: 1"], None, PlayOutcome.STEPPED, id="one-entry-that-ran-out"),
    ],
)
async def test_what_a_step_inside_a_music_channel_answers(
    world: World, tmp_path: Path, status: list[str] | None, refused: str | None, outcome: PlayOutcome
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            if status is not None:
                fake.status_lines = status
            if refused is not None:
                fake.refuse[refused] = "not now"
            asked = len(fake.seen)
            assert await service.step(1, asked_by=PEER) == PlayAnswer(outcome=outcome, number="12", name="Hoerbuecher")
            played = [line for line in fake.seen[asked:] if line.startswith("play ")]
            assert played == (["play 0"] if outcome is PlayOutcome.STEPPED else [])
            fake.refuse.clear()


async def test_a_key_in_an_mpd_channel_with_one_file_still_starts_that_file_over(world: World, tmp_path: Path) -> None:
    """Only the page is told that there is nothing else to step to; a key keeps what it does."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            fake.status_lines = ["state: play", "song: 0", "playlistlength: 1"]
            asked = len(fake.seen)
            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: "play 0" in fake.seen[asked:], "mpd was asked for its one file")


async def test_a_play_or_step_that_arrives_once_the_stop_has_begun_is_refused(world: World, tmp_path: Path) -> None:
    """The page is let go last, so a request can land while the house is already being stood down."""
    page = _PageSlowToStop()
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",))
    _one_and_twelve(world, options)
    ports = replace(build_production().zone_ports, open_page_server=page)
    service = ZoneService(options, log=recording_into([]), ports=ports)
    task = asyncio.create_task(service.run())
    try:
        await asyncio.wait_for(page.serving.wait(), timeout=10)
        await _both_wake(world)
        task.cancel()
        await eventually(lambda: len(dissolves(world.studio)) == 1, "the stand-down dissolved the zone")
        assert not page.stopped, "the control: the page still answers"
        with pytest.raises(DialsStoppedError):
            await service.play("12", asked_by=PEER)
        with pytest.raises(DialsStoppedError):
            await service.step(1, asked_by=PEER)
    finally:
        # Once only: a second cancel cuts the stand-down short, and the next test finds the ports taken.
        if not task.cancelling():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert _state_of(options).channel != "12"
    await nothing_answers_on(MASTER, 8090, timeout=2.0)


async def test_the_page_lists_each_box_on_or_in_standby_with_its_level_and_the_console_held_aside(
    world: World, tmp_path: Path
) -> None:
    """On by any source but standby, its level only while on; the console listed, protected, never asked."""
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both joined and faded back up"
        )
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: service.policy.is_asleep(HALLWAY_ID), "the hallway went to standby, its level known")
        status = await service.page_status()
    lines = {line.device_id: line for line in status.speakers}
    assert (lines[STUDIO_ID].power, lines[STUDIO_ID].volume) == (SpeakerPower.ON, 30)
    assert (lines[HALLWAY_ID].power, lines[HALLWAY_ID].volume) == (SpeakerPower.STANDBY, None)
    console = lines[CONSOLE_ID]
    assert (console.name, console.protected, console.power, console.volume) == (
        CONSOLE_NAME,
        True,
        SpeakerPower.UNKNOWN,
        None,
    )
    assert world.console.requests == [], "listed, and still sent nothing"


class _CountsItsPasses(ZoneService):
    """The service, counting its passes, and saying whether a question for a volume is out.

    The test of a question that is NOT asked again needs proof the passes that could have asked it
    ran; nothing a speaker sees tells a pass that asked nobody from no pass at all.
    """

    passes = 0
    passes_held: asyncio.Event | None = None
    """While this is an event not set yet, no pass begins: what boxes say meanwhile meets in one."""

    async def _reconcile(self) -> None:
        if self.passes_held is not None:
            await self.passes_held.wait()
        self.passes += 1
        await super()._reconcile()

    def asking_for_a_level(self) -> bool:
        """Whether a question for a box's volume is still out."""
        return bool(self._level_reads)

    def can_hear(self, device_id: str) -> bool:
        """Whether the house reads this box's notification channel now."""
        return self._house_volume.can_be_heard(device_id)

    def level_known(self, device_id: str) -> int | None:
        """The level the house has written down for a box, which the page shows while it is on."""
        return self._house_volume.level_of(device_id)


@contextlib.asynccontextmanager
async def _running_counted(options: ServiceOptions, logs: list[str]) -> AsyncGenerator[_CountsItsPasses]:
    """:func:`_running`, with the service that counts its passes."""
    service = _CountsItsPasses(options, log=recording_into(logs), ports=build_production().zone_ports)
    task = asyncio.create_task(service.run())
    try:
        yield service
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _volume_reads(box: FakeSpeaker) -> int:
    """How often the service asked this box for its volume."""
    return sum(1 for method, path, _body in box.requests if (method, path) == ("GET", "/volume"))


def _both_play_on_their_own(world: World) -> None:
    """Both boxes are playing a station of their own when the service starts: a restart's case."""
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=RADIO)


async def test_a_box_playing_at_the_start_is_asked_its_volume_once_and_the_page_shows_it(
    world: World, tmp_path: Path
) -> None:
    """A box says its level only when it changes, so one already playing had none and no knob.

    The switch is off, so neither box is taken in and no fade reads or writes a level: what the
    page shows comes from the one question. Asked, never written, and the console not at all.
    """
    options = _options(world, tmp_path)
    _flip(options, on=False)
    _both_play_on_their_own(world)
    world.hallway.volume = 37
    logs: list[str] = []
    async with _running_counted(options, logs) as service:
        await eventually(
            lambda: (
                _said(logs, "volume: Bose Studio: at 30, asked") and _said(logs, "volume: Bose Hallway: at 37, asked")
            ),
            "both boxes were asked",
        )
        status = await service.page_status()
        passes = service.passes
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: service.passes > passes, "a frame asked for another pass")
    lines = {line.device_id: line for line in status.speakers}
    assert (lines[STUDIO_ID].volume, lines[HALLWAY_ID].volume) == (30, 37)
    assert (_volume_reads(world.studio), _volume_reads(world.hallway)) == (1, 1), "a known level is not asked again"
    assert (world.studio.volumes, world.hallway.volumes) == ([], []), "nothing was written"
    assert world.console.requests == []


async def test_a_box_that_does_not_say_its_volume_is_not_asked_at_every_pass(world: World, tmp_path: Path) -> None:
    """Every frame asks for a pass; the box that dropped the question waits out LEVEL_ASK_AGAIN_S.

    The studio is in standby the whole time, and a box that is off is never asked.
    """
    options = _options(world, tmp_path)
    _flip(options, on=False)
    world.hallway.now_playing = now_playing_document(device_id=HALLWAY_ID, source=RADIO)
    world.hallway.refuse = frozenset({"/volume"})
    logs: list[str] = []
    async with _running_counted(options, logs) as service:
        await eventually(lambda: _said(logs, "volume: Bose Hallway: its volume did not come"), "the question failed")
        world.hallway.refuse = frozenset()
        passes = service.passes
        for _ in range(3):
            await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: service.passes >= passes + 2, "the frames asked for passes")
        status = await service.page_status()
    assert (_volume_reads(world.studio), _volume_reads(world.hallway)) == (0, 1)
    assert {line.device_id: line.volume for line in status.speakers}[HALLWAY_ID] is None, "still unknown, not 0"


async def test_a_box_whose_level_was_reported_before_it_came_on_is_not_asked(world: World, tmp_path: Path) -> None:
    """The level is known already, so the box is never asked, however long ago it was heard."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running_counted(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(HALLWAY_ID), "the registry was read")
        await world.hallway.notify(volume_frame(device_id=HALLWAY_ID, level=44))
        await eventually(lambda: service.level_known(HALLWAY_ID) == 44, "the box said its level")
        passes = service.passes
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: service.passes > passes, "the box came on, and a pass ran")
        await eventually(lambda: not service.asking_for_a_level(), "no question is out")
        status = await service.page_status()
    assert _volume_reads(world.hallway) == 0
    assert {line.device_id: line.volume for line in status.speakers}[HALLWAY_ID] == 44


async def test_a_box_whose_channel_is_down_is_asked_its_volume_once_the_channel_opens(
    world: World, tmp_path: Path
) -> None:
    """Unheard, a level would go stale with nobody told; heard from the moment its channel opens.

    The registry poll is set far out, as on a real machine (thirty seconds): the channel opening is
    what must ask for the pass, not the poll that happens to follow it in a test.
    """
    options = replace(_options(world, tmp_path), registry_poll_s=60.0)
    _flip(options, on=False)
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
    await world.studio.cut_the_channel()
    logs: list[str] = []
    async with _running_counted(options, logs) as service:
        await eventually(lambda: "/now_playing" in world.studio.paths(), "the start asked what it plays")
        passes = service.passes
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=SourceName.STANDBY))
        await eventually(lambda: service.passes > passes and not service.asking_for_a_level(), "a pass ran")
        assert _volume_reads(world.studio) == 0, "not asked while nobody hears it"
        await world.studio.mend_the_channel()
        await eventually(lambda: _said(logs, "volume: Bose Studio: at 30, asked"), "asked once the channel opened")
    assert _volume_reads(world.studio) == 1


async def test_an_answer_from_a_box_whose_channel_went_down_meanwhile_is_not_written(
    world: World, tmp_path: Path
) -> None:
    """Nobody would hear the box turned from then on, so its answer would only go stale."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
    released = asyncio.Event()
    world.studio.held["/volume"] = released
    logs: list[str] = []
    try:
        async with _running_counted(options, logs) as service:
            await eventually(lambda: "/volume" in world.studio.paths(), "the question is out")
            await world.studio.cut_the_channel()
            await eventually(lambda: not service.can_hear(STUDIO_ID), "the house knows nobody hears the box")
            released.set()
            await eventually(lambda: not service.asking_for_a_level(), "the answer came")
            known = service.level_known(STUDIO_ID)
    finally:
        released.set()
    assert known is None
    assert not _said(logs, "Bose Studio: at 30, asked")


async def test_a_level_the_box_reported_while_the_question_was_out_beats_the_answer(
    world: World, tmp_path: Path
) -> None:
    """The answer is what the box said when the question arrived; the knob turned after it is newer."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    _both_play_on_their_own(world)
    world.hallway.volume = 37
    released = asyncio.Event()
    world.hallway.held["/volume"] = released
    logs: list[str] = []
    try:
        async with _running_counted(options, logs) as service:
            await eventually(lambda: "/volume" in world.hallway.paths(), "the question is out")
            await world.hallway.turn_the_knob(44)
            await eventually(lambda: service.level_known(HALLWAY_ID) == 44, "the box's report was read")
            released.set()
            await eventually(lambda: not service.asking_for_a_level(), "the old answer came")
            status = await service.page_status()
    finally:
        released.set()
    assert {line.device_id: line.volume for line in status.speakers}[HALLWAY_ID] == 44
    assert not _said(logs, "Bose Hallway: at 37, asked")


PEER = "192.0.2.7"
"""The browser a page request came from, as the web adapter hands it to the service."""


async def test_a_box_reconnecting_while_the_zone_dissolves_is_not_joined_again(world: World, tmp_path: Path) -> None:
    """Backlog rank 255: a transport channel opened during the stand-down is refused, not joined.

    Seen once in the house: the switch went off while a box played, and the box reconnected in the
    few milliseconds between 'standing down' and the dissolve reaching it - it was joined at a
    frame of a zone that was being let go, and its handler outlived the master.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    released = asyncio.Event()
    async with _running(options, logs) as service:
        await _both_wake(world)
        world.hallway.held["/setZone"] = released
        _flip(options, on=False)
        await eventually(lambda: _said(logs, "standing down: dissolving the zone"), "the stand-down began")
        said_before = len(logs)
        reader, writer = await asyncio.open_connection(MASTER, 40002, local_addr=(STUDIO_IP, 0))
        try:
            ended = await asyncio.wait_for(reader.read(1), timeout=5.0)
        finally:
            writer.close()
            released.set()
        await eventually(lambda: service.master is None, "the zone is let go")
    assert ended == b"", "the master closed the channel without sending it a join"
    assert not [line for line in logs[said_before:] if "joins at frame" in line], logs[said_before:]


async def test_a_speaker_switched_off_from_the_page_leaves_the_zone_and_is_not_taken_back(
    world: World, tmp_path: Path
) -> None:
    """Held out at once: a box the release did not reach still reads as playing our stream."""
    options = _options(world, tmp_path)
    world.studio.refuse = frozenset({"POST /removeZoneSlave"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        assert await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER)
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio left the zone")
        await asyncio.sleep(10 * options.registry_poll_s)  # passes that would take it back in
        assert len(joins(world.studio)) == 1, "nothing took it back in"
        assert STUDIO_IP not in _slaves(service)
        assert HALLWAY_IP in _slaves(service), "the other box plays on"
        assert not await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER), "off already"
    assert any(f"page: {PEER} switched Bose Studio off" in line for line in logs)


async def test_a_speaker_switched_on_from_the_page_wakes_on_its_key_and_switches_the_house_on(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        await eventually(lambda: len(joins(world.studio)) == 1, "it came on and was taken into the zone")
        assert world.studio.bodies_for("/key") == [
            '<key state="press" sender="Gabbo">POWER</key>',
            '<key state="release" sender="Gabbo">POWER</key>',
        ]
        assert _is_on(options), "the house was off, and is on now"
        assert world.hallway.bodies_for("/key") == [], "nobody else was touched"
    assert not any("did not come on" in line for line in logs)


ONE_POWER_PRESS: Final = [
    '<key state="press" sender="Gabbo">POWER</key>',
    '<key state="release" sender="Gabbo">POWER</key>',
]
"""What one tap of the POWER key sends; a second tap of the toggle undoes the first."""


async def test_two_page_power_ons_at_once_press_the_power_key_once(world: World, tmp_path: Path) -> None:
    """POWER toggles, so two browsers asking at once must not both decide from the same standby."""
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        changed = await asyncio.gather(
            service.speaker_power(STUDIO_ID, on=True, asked_by=PEER),
            service.speaker_power(STUDIO_ID, on=True, asked_by="192.0.2.8"),
        )
        await eventually(lambda: len(joins(world.studio)) == 1, "it came on and was taken into the zone")
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS
        assert sorted(changed) == [False, True], "one switched it on, the other found it on"


async def test_a_second_page_power_on_before_the_box_reported_presses_nothing(world: World, tmp_path: Path) -> None:
    """A box woken onto a non-preset says nothing of its own: the house's wake is what says it is on."""
    options = _options(world, tmp_path)
    world.studio.power_report_held = asyncio.Event()
    async with _running(options, []) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        await asyncio.sleep(0.6)
        assert service.policy.is_asleep(STUDIO_ID), "the box has not said it is on"
        lines = {line.device_id: line for line in (await service.page_status()).speakers}
        assert lines[STUDIO_ID].power is SpeakerPower.ON, "the page shows what it decides on"
        assert not await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER), "on already"
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS
        world.studio.power_report_held.set()


async def _playing_its_own_station(world: World, service: ZoneService) -> None:
    """The studio is on with its own station and the house is off, so no zone holds it."""
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
    await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
    await eventually(lambda: service.policy.last_source(STUDIO_ID) == RADIO, "the studio said it plays")


async def test_two_page_power_offs_at_once_press_the_power_key_once(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _flip(options, on=False)
    async with _running(options, []) as service:
        await _playing_its_own_station(world, service)
        changed = await asyncio.gather(
            service.speaker_power(STUDIO_ID, on=False, asked_by=PEER),
            service.speaker_power(STUDIO_ID, on=False, asked_by="192.0.2.8"),
        )
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS
        assert sorted(changed) == [False, True], "one switched it off, the other found it off"
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "it went to standby and said so")


async def test_a_second_page_power_off_before_the_box_reported_presses_nothing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _flip(options, on=False)
    world.studio.power_report_held = asyncio.Event()
    async with _running(options, []) as service:
        await _playing_its_own_station(world, service)
        assert await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER)
        await asyncio.sleep(0.6)
        assert service.policy.last_source(STUDIO_ID) == RADIO, "the box has not said it went to standby"
        assert not await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER), "off already"
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS
        world.studio.power_report_held.set()


async def test_a_speaker_that_does_not_answer_its_power_key_leaves_the_house_off(world: World, tmp_path: Path) -> None:
    """A failed press costs the request, never the house: the row is written only after the box took it."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    world.studio.refuse = frozenset({"POST /key"})
    async with _running(options, []) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        with pytest.raises(httpx.HTTPError):
            await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        assert not _is_on(options), "the house stays off"
        assert not service.policy.is_waking(STUDIO_ID), "and the box is not counted as coming on"


async def test_a_speaker_that_does_not_come_on_is_said_once_with_who_asked(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    world.studio.power_key_works = False
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        await eventually(
            lambda: any("did not come on" in line for line in logs), "the line about the box", timeout=15.0
        )
    said = [line for line in logs if "did not come on" in line]
    assert len(said) == 1
    assert f"Bose Studio did not come on after {PEER} switched it on" in said[0]


async def test_a_speaker_switched_off_before_its_on_check_is_not_said_to_have_failed(
    world: World, tmp_path: Path
) -> None:
    """Backlog rank 298: on, joined, then off from the page inside the check's window.

    The check read only that the box sleeps when its time came, so the off in between read as an
    on that never happened (seen live: on 21:38:04, off 21:38:08, 'did not come on' 21:38:12).
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        await eventually(lambda: len(joins(world.studio)) == 1, "it came on and was taken into the zone")
        assert await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER)
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "it went to standby and said so")
        await asyncio.sleep(POWER_ON_CHECK_S + 1.0)
    assert not any("did not come on" in line for line in logs)


async def _switched_on_from_the_page_and_in_the_zone(world: World, service: ZoneService) -> None:
    await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
    assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
    await eventually(lambda: len(joins(world.studio)) == 1, "it came on and was taken into the zone")


async def test_a_speaker_let_go_by_the_switch_before_its_on_check_is_not_said_to_have_failed(
    world: World, tmp_path: Path
) -> None:
    """The box names no source of its own, so only the stand-down knows why it sleeps."""
    options = _options(world, tmp_path)
    world.studio.power_report_held = asyncio.Event()
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _switched_on_from_the_page_and_in_the_zone(world, service)
        _flip(options, on=False)
        await eventually(lambda: _said(logs, "standing down: dissolving"), "the house stood down")
        assert service.policy.is_asleep(STUDIO_ID), "the control: the last word of the box is standby"
        await asyncio.sleep(POWER_ON_CHECK_S)
    assert not _said(logs, "did not come on")


async def test_a_speaker_switched_off_at_its_own_key_before_its_on_check_is_not_said_to_have_failed(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _switched_on_from_the_page_and_in_the_zone(world, service)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "it said that it sleeps")
        await asyncio.sleep(POWER_ON_CHECK_S + 1.0)
    assert not _said(logs, "did not come on")


async def test_a_speaker_the_page_presses_off_again_is_not_said_to_have_failed(world: World, tmp_path: Path) -> None:
    """Not in the zone, so the page presses its POWER key; the box never reported that it had come on."""
    options = _options(world, tmp_path)
    world.studio.power_report_held = asyncio.Event()
    world.studio.refuse = frozenset({"POST /setZone"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        assert await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER)
        assert len([body for body in world.studio.bodies_for("/key") if 'state="press"' in body]) == 2
        assert service.policy.is_asleep(STUDIO_ID), "the control: the last word of the box is standby"
        await asyncio.sleep(POWER_ON_CHECK_S + 1.0)
    assert not _said(logs, "did not come on")


async def test_a_speaker_put_on_its_own_from_the_page_leaves_the_zone_and_comes_back_in(
    world: World, tmp_path: Path
) -> None:
    """Alone: released and handed the house channel; multiroom: taken back in, the flag gone."""
    options = _options(world, tmp_path)
    world.studio.echo_on_select = True  # it names the station it was handed, as a real box does
    world.studio.echo_held = asyncio.Event()
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        # The release's standby report first, then the station the box names: "already" below is
        # decided by what the service last HEARD, so it must have heard both, in that order.
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the service heard the release's standby")
        world.studio.echo_held.set()
        await eventually(
            lambda: world.studio.echoes == 1 and not service.policy.is_asleep(STUDIO_ID),
            "the studio was handed the channel, and the service heard it play",
        )
        assert STUDIO_IP not in _slaves(service)
        assert STUDIO_ID in out_of_multiroom(options)
        assert not await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER), "already"

        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)
        await eventually(lambda: len(joins(world.studio)) == 2, "the studio was taken back in")
        assert STUDIO_ID not in out_of_multiroom(options)
        assert world.studio.bodies_for("/key") == [], "a box that was on needs no key"
    assert any(f"page: {PEER} put Bose Studio on its own" in line for line in logs)


async def test_in_multiroom_right_after_on_its_own_keeps_the_box_in_the_zone(world: World, tmp_path: Path) -> None:
    """The last press wins: "on its own" only flags a joined box, so "in multiroom" before the pass clears the flag.

    Nothing between the two calls yields to the pass, so the box is still in the zone when the
    second arrives: that is the window in which the second used to answer "it was already".
    """
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await _both_wake(world)
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.MULTIROOM, asked_by="192.0.2.8"), "changed"
        await asyncio.sleep(10 * options.registry_poll_s)  # passes that would let it go
        assert STUDIO_ID not in out_of_multiroom(options), "the flag was cleared"
        assert world.studio.bodies_for("/removeZoneSlave") == [], "it was never released"
        assert STUDIO_IP in _slaves(service), "it stays in the zone"
        assert len(joins(world.studio)) == 1


async def test_a_speaker_in_standby_put_on_its_own_wakes_on_the_house_channel(world: World, tmp_path: Path) -> None:
    """The one path no gesture at the box has: the /select that hands it the channel wakes it."""
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await _both_wake(world)
        # Switched off at the box: it leaves the zone and says so.
        world.studio.zone_master = None
        world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=SourceName.STANDBY)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio went to standby and left")
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        assert len(world.studio.played) == 1, "handed the channel at once"
        assert len(joins(world.studio)) == 1, "and not taken back into the zone"


async def test_a_speaker_the_page_woke_on_its_own_reads_on_before_it_says_so(world: World, tmp_path: Path) -> None:
    """The /select that hands a standby box the channel wakes it; a non-preset station may bring no report.

    Until the box names a source, the page must decide from the house's own hand-over: its level
    can be moved, and switching it off presses POWER once - read as standby, that press turned a
    playing box off and switched the house on. It stays out of the zone either way.
    """
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await _both_wake(world)
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined at 30")
        world.studio.zone_master = None
        world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=SourceName.STANDBY)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=SourceName.STANDBY))
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio went to standby and left")
        world.studio.echo_held = asyncio.Event()  # the box names no station of its own yet
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        assert len(world.studio.played) == 1, "handed the channel"
        assert service.policy.is_asleep(STUDIO_ID), "the box has said nothing since"

        level = world.studio.volume
        service.speaker_turn(STUDIO_ID, 2, asked_by=PEER)
        await eventually(lambda: world.studio.volumes[-1:] == [level + 2], "its level moved")
        assert await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER)
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS, "the box was on: one press switches it off"
        await asyncio.sleep(10 * options.registry_poll_s)  # passes that would take it in
        assert len(joins(world.studio)) == 1, "the hand-over took nobody into the zone"
        world.studio.echo_held.set()


async def test_a_page_off_for_a_speaker_switched_off_at_its_key_unheard_presses_nothing(
    world: World, tmp_path: Path
) -> None:
    """Switched off at its key while its channel was down: the house still reads it on, and POWER toggles.

    The page asks the box before it presses: pressed from the old reading, POWER switched the box
    ON and the page answered "changed".
    """
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _playing_its_own_station(world, service)
        await _cut_off(service, logs, world.studio)
        world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=SourceName.STANDBY)
        assert not await service.speaker_power(STUDIO_ID, on=False, asked_by=PEER), "it was off already"
        assert world.studio.bodies_for("/key") == [], "no press"
        assert f'source="{SourceName.STANDBY}"' in world.studio.now_playing, "the box stays off"


async def test_a_page_on_for_a_speaker_switched_on_at_its_key_unheard_presses_nothing(
    world: World, tmp_path: Path
) -> None:
    """The mirror: switched on while nobody heard, a press from the old standby switched it off."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        await _cut_off(service, logs, world.studio)
        world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO)
        assert not await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER), "it was on already"
        assert world.studio.bodies_for("/key") == [], "no press"
        assert f'source="{RADIO}"' in world.studio.now_playing, "the box stays on"
        assert not _is_on(options), "and the house was not switched on for it"


async def test_a_speaker_heard_again_is_asked_what_it_plays(world: World, tmp_path: Path) -> None:
    """A box says a change once: one made while its channel was down is learned by asking it."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _playing_its_own_station(world, service)
        await _cut_off(service, logs, world.studio)
        world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=SourceName.STANDBY)
        await world.studio.mend_the_channel()
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "asked once its channel was back")
        lines = {line.device_id: line for line in (await service.page_status()).speakers}
        assert lines[STUDIO_ID].power is SpeakerPower.STANDBY


async def test_a_speaker_that_missed_the_start_up_question_is_asked_again_until_it_answers(
    world: World, tmp_path: Path
) -> None:
    """Unknown is not for the rest of the run: the box is asked at every registry read, and said once."""
    options = _options(world, tmp_path)
    _flip(options, on=False)
    world.studio.refuse = frozenset({"/now_playing"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: any("Bose Studio did not answer" in line for line in logs), "asked at the start")
        await asyncio.sleep(10 * options.registry_poll_s)  # reads that ask it again, and fail again
        asked = world.studio.paths().count("/now_playing")
        world.studio.refuse = frozenset()
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "asked again, it answered standby")
        assert asked > 1, "it was asked again while it did not answer"
        assert sum("Bose Studio did not answer" in line for line in logs) == 1, "said once, not every read"
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS


async def test_a_page_request_for_a_speaker_not_heard_from_asks_it_first(world: World, tmp_path: Path) -> None:
    """Between two registry reads, the page's own question is what makes an unknown box switchable."""
    options = replace(_options(world, tmp_path), registry_poll_s=30.0)
    _flip(options, on=False)
    world.studio.refuse = frozenset({"/now_playing"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await eventually(lambda: any("Bose Studio did not answer" in line for line in logs), "asked at the start")
        world.studio.refuse = frozenset()
        assert await service.speaker_power(STUDIO_ID, on=True, asked_by=PEER)
        assert world.studio.bodies_for("/key") == ONE_POWER_PRESS
        await eventually(lambda: f'source="{RADIO}"' in world.studio.now_playing, "the box came on")


async def test_one_speaker_turned_from_the_page_moves_alone_in_or_out_of_the_zone(world: World, tmp_path: Path) -> None:
    """Only that box, from where it is; the other box keeps its level, and nobody is owed a step."""
    options = _options(world, tmp_path)
    world.studio.echo_on_select = True
    async with _running(options, []) as service:
        await _both_wake(world)
        await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both joined at 30")
        hallway_writes = len(world.hallway.volumes)
        # A thumb tapped at the studio opens its house-volume window; the report of the page's write
        # lands in it, and must not move the hallway as if a hand had made the step.
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        service.speaker_turn(STUDIO_ID, 4, asked_by=PEER)
        await eventually(lambda: world.studio.volumes[-1] == 34, "the studio went up by four")

        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        # Waited on what the SERVICE heard: the double counts its echo once it has sent the frame,
        # and the service, still holding the release's standby until it reads it, refuses the step.
        await eventually(
            lambda: world.studio.echoes == 1 and not service.policy.is_asleep(STUDIO_ID),
            "the studio plays on its own, and the service heard it",
        )
        service.speaker_turn(STUDIO_ID, -6, asked_by=PEER)
        await eventually(lambda: world.studio.volumes[-1] == 28, "on its own, it moves too")
        assert len(world.hallway.volumes) == hallway_writes, "the hallway was never written"
        assert owed_volume(options) == {}


async def test_a_speaker_turned_while_it_fades_in_ends_at_the_moved_level(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    world.studio.volume = 20
    world.studio.slow["POST /volume"] = 0.15
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _state_of(options).muted == {STUDIO_ID: 20}, "its level is noted as it comes in")
        service.speaker_turn(STUDIO_ID, 5, asked_by=PEER)
        await eventually(lambda: _faded_back(world.studio, 25), "the fade ended at the moved level")
        assert 20 not in world.studio.volumes[1:], "the level it was fading to before the step was never written"
    assert any(f"Bose Studio +5 from {PEER} on the page, as it comes in" in line for line in logs), logs


async def test_a_speaker_turned_from_the_page_names_who_asked(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined at 30")
        service.speaker_turn(STUDIO_ID, 2, asked_by=PEER)
        await eventually(lambda: world.studio.volumes[-1] == 32, "the studio went up by two")
    assert any(f"Bose Studio +2 from {PEER} on the page" in line for line in logs), logs


async def test_a_speaker_that_is_off_or_unheard_is_not_turned(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    world.hallway.refuse = frozenset({"/now_playing"})
    async with _running(options, []) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio answered that it is in standby")
        for device_id, refusal in [(STUDIO_ID, SpeakerRefusal.OFF), (HALLWAY_ID, SpeakerRefusal.UNKNOWN)]:
            with pytest.raises(SpeakerRefusedError) as refused:
                service.speaker_turn(device_id, 2, asked_by=PEER)
            assert refused.value.refusal is refusal
    assert world.studio.volumes == []


async def test_the_page_is_refused_a_speaker_it_may_not_or_cannot_switch(world: World, tmp_path: Path) -> None:
    """No such box, the console nobody allowed, and a box that has named no source yet."""
    options = _options(world, tmp_path)
    world.hallway.refuse = frozenset({"/now_playing"})
    async with _running(options, []) as service:
        await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the registry was read")
        for device_id, refusal in [
            ("AABBCC0000FF", SpeakerRefusal.NO_SUCH_SPEAKER),
            (CONSOLE_ID, SpeakerRefusal.PROTECTED),
            (HALLWAY_ID, SpeakerRefusal.UNKNOWN),
        ]:
            with pytest.raises(SpeakerRefusedError) as refused:
                await service.speaker_power(device_id, on=True, asked_by=PEER)
            assert refused.value.refusal is refusal
    assert world.console.requests == []
    assert world.hallway.bodies_for("/key") == []


async def test_a_volume_step_from_the_page_moves_every_box_in_multiroom_once(world: World, tmp_path: Path) -> None:
    """With a thumb's window open on one of them: the report of our own write is no step by hand.

    The turn at the end is the barrier: a box's reports are read in order, so a hallway at 25
    (20, the page's 2, the hand's 3) says that nothing in between moved it.
    """
    options = _options(world, tmp_path)
    logs: list[str] = []
    world.hallway.volume = 20
    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (32, 22), "both moved, each by two")
        await _tap_key(STUDIO_IP, KeyName.THUMBS_DOWN)  # the other thumb: up again so soon is a double tap
        await world.studio.turn_the_knob(35)
        await eventually(lambda: world.hallway.volume == 25, "the hand's three came on top of the page's two")
        assert world.hallway.volumes[-2:] == [22, 25]
    assert any(f"house +2 from {PEER} on the page" in line for line in logs)


async def test_a_volume_step_from_the_page_is_owed_to_a_box_that_is_off(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        assert not service.turn(2, asked_by=PEER), "nobody is in multiroom, so nobody would hear it"
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        assert owed_volume(options) == {}, "a refused step is owed to nobody"
        assert service.turn(-2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 28, "the studio went down")
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: -2}, "the hallway is owed it")


def _box_is_quiet(options: ServiceOptions, box: FakeSpeaker) -> bool:
    """No fade, no house step and no report of one is still to come from this box."""
    return not _state_of(options).muted and not _a_house_volume_write_is_running() and not box.answering


@pytest.mark.parametrize(("near_the_end", "step", "end"), [(2, -2, 0), (98, 2, 100)])
async def test_a_step_that_moves_nobody_in_multiroom_is_owed_to_nobody(
    world: World, tmp_path: Path, near_the_end: int, step: int, end: int
) -> None:
    """The step back is the barrier: it would leave the hallway owing had the one nobody heard counted."""
    options = _options(world, tmp_path)
    world.studio.volume = near_the_end
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, near_the_end) and _box_is_quiet(options, world.studio),
            "it joined and is quiet",
        )
        assert service.turn(step, asked_by=PEER)
        await eventually(lambda: world.studio.volume == end and _box_is_quiet(options, world.studio), "at the end")
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: step}, "a step somebody heard is owed")
        assert service.turn(step, asked_by=PEER), "the page is answered as before"
        await eventually(lambda: _box_is_quiet(options, world.studio), "nothing to hear")
        assert service.turn(-step, asked_by=PEER)
        await eventually(lambda: world.studio.volume == near_the_end, "the studio is back")
        await eventually(lambda: owed_volume(options) == {}, "and so is the hallway")


async def test_a_step_is_judged_by_where_the_queued_ones_take_a_box(world: World, tmp_path: Path) -> None:
    """From 4: the first is being written, the second waits behind it, and the third has nowhere to go."""
    options = _options(world, tmp_path)
    world.studio.volume = 4
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, 4) and _box_is_quiet(options, world.studio), "joined and quiet"
        )
        world.studio.slow["POST /volume"] = 0.3
        assert service.turn(-2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 2, "the first write is out, and unanswered")
        assert service.turn(-2, asked_by=PEER)
        assert service.turn(-2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 0 and _box_is_quiet(options, world.studio), "all written")
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: -2}, "two down and one up")


async def test_a_step_is_judged_by_the_level_a_fading_box_is_going_to(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    world.studio.volume = 2
    world.studio.slow["POST /volume"] = 0.1
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _state_of(options).muted == {STUDIO_ID: 2}, "its level is noted")
        assert service.turn(-2, asked_by=PEER)
        assert service.turn(-2, asked_by=PEER)
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: _state_of(options).muted == {STUDIO_ID: 2}, "down to nothing and up again")
        await eventually(lambda: owed_volume(options) == {}, "and the hallway the same")


async def test_a_step_one_box_can_still_take_is_owed_in_full(world: World, tmp_path: Path) -> None:
    """The studio is at nothing already; the hallway still comes down, so the console owes it too."""
    options = replace(_options(world, tmp_path), consoles_allowed=(CONSOLE_ID,))
    world.studio.volume = 2
    async with _running(options, []) as service:
        await _both_wake(world)
        await eventually(
            lambda: (
                _faded_back(world.studio, 2)
                and _faded_back(world.hallway, 30)
                and _box_is_quiet(options, world.hallway)
            ),
            "both joined",
        )
        for level in (28, 26):
            assert service.turn(-2, asked_by=PEER)
            await eventually(lambda level=level: world.hallway.volume == level, f"the hallway at {level}")
        await eventually(lambda: owed_volume(options) == {CONSOLE_ID: -4}, "both are owed")
        assert world.studio.volume == 0


async def test_a_step_counts_for_a_box_whose_level_nobody_knows(world: World, tmp_path: Path) -> None:
    """Its level could not be read, at the join or when asked, and it never reported one: it may move."""
    options = _options(world, tmp_path)
    world.studio.refuse = frozenset({"GET /volume"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        # Not the master's list: that names the box before it is asked, and until it has said yes a
        # box whose level nobody knows is in multiroom for nobody, so the step would be refused.
        await eventually(lambda: _said(logs, "zone: Bose Studio joined;"), "the studio joined")
        await eventually(lambda: _said(logs, "volume: Bose Studio: its volume did not come"), "the question failed")
        assert service.turn(-2, asked_by=PEER)
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: -2}, "owed")


async def test_a_thumb_s_step_to_the_top_is_owed_although_nobody_else_hears_it(world: World, tmp_path: Path) -> None:
    """Its box has made the step already, so where that box can still go says nothing about it."""
    options = _options(world, tmp_path)
    world.studio.volume = 98
    async with _running(options, []):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(
            lambda: _faded_back(world.studio, 98) and _box_is_quiet(options, world.studio), "joined and quiet"
        )
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(100)
        await eventually(lambda: owed_volume(options) == {HALLWAY_ID: 2}, "the hallway is owed it")


async def test_a_step_that_lands_during_a_fade_s_last_write_is_not_lost(world: World, tmp_path: Path) -> None:
    """The box is at 30 and its answer is still out, so the step can only move the note the fade drops next."""
    options = _options(world, tmp_path)
    world.studio.slow["POST /volume"] = 0.15
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the last write of the fade arrived")
        assert service.turn(-2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 28, "the step was written behind it")
        await eventually(lambda: not _state_of(options).muted, "and the note is gone")


async def test_a_second_step_starts_from_the_first_before_the_box_reports_it(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        await eventually(lambda: not _state_of(options).muted, "the fade is over")
        world.studio.report_on_volume = False
        for level in (28, 26):
            assert service.turn(-2, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"down to {level}")
            await eventually(lambda: not _a_house_volume_write_is_running(), "the write has returned")


@pytest.mark.parametrize("gap_s", [0.05, 0.1, 0.15, 0.25, 0.4])
async def test_five_quick_steps_from_the_page_arrive_as_five(world: World, tmp_path: Path, gap_s: float) -> None:
    """Each report is a quarter of a second late, so that of an earlier write meets the later steps."""
    options = _options(world, tmp_path)
    world.studio.volume = 20
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 20), "the studio joined and faded back up")
        await eventually(lambda: not _state_of(options).muted and not world.studio.answering, "and is quiet")
        world.studio.volume_report_late_s = 0.25
        for _ in range(5):
            assert service.turn(2, asked_by=PEER)
            await asyncio.sleep(gap_s)
        await eventually(lambda: not _a_house_volume_write_is_running() and not world.studio.answering, "all reported")
        assert world.studio.volume == 30
        assert (await service.page_status()).volume == 30


@pytest.mark.parametrize("gap_s", [0.0, 0.1, 0.3])
async def test_five_quick_steps_after_a_thumb_arrive_as_five(world: World, tmp_path: Path, gap_s: float) -> None:
    """The same with the studio's own volume keys, one tap of which takes 0.085 s besides the gap."""
    options = _options(world, tmp_path)
    world.hallway.volume = 20
    async with _running(options, []):
        await _both_wake(world)
        await eventually(
            lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 20), "both joins faded back up"
        )
        await eventually(lambda: not _state_of(options).muted and not world.hallway.answering, "and it is quiet")
        world.hallway.volume_report_late_s = 0.25
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        for level in (32, 34, 36, 38, 40):
            await world.studio.turn_the_knob(level)
            await asyncio.sleep(gap_s)
        await eventually(lambda: not _a_house_volume_write_is_running() and not world.hallway.answering, "all reported")
        assert world.hallway.volume == 30


async def _joined_at(world: World, options: ServiceOptions, studio: int, hallway: int) -> None:
    """Both in multiroom at these levels, and quiet: no fade, write or report is still to come."""
    world.studio.volume, world.hallway.volume = studio, hallway
    await _both_wake(world)
    await eventually(
        lambda: _faded_back(world.studio, studio) and _faded_back(world.hallway, hallway), "both joins faded back up"
    )
    await eventually(
        lambda: _box_is_quiet(options, world.studio) and _box_is_quiet(options, world.hallway), "and both are quiet"
    )


async def _the_page_shows(service: ZoneService, volume: int | None, *, within_s: float = 5.0) -> None:
    """The status is asked again until it says this: what a box said or stopped saying is read a moment later."""
    deadline = time.monotonic() + within_s
    while (shown := (await service.page_status()).volume) != volume:
        assert time.monotonic() < deadline, f"the page shows {shown}, not {volume}"
        await asyncio.sleep(0.02)


async def _cut_off(service: ZoneService, logs: list[str], box: FakeSpeaker) -> None:
    """The box's channel is gone, and the service has read that: until then nothing can tell it."""
    said = len(logs)
    await box.cut_the_channel()
    await eventually(
        lambda: any(box.device_id in line and "Closed" in line for line in logs[said:]) and service.events.empty(),
        "the observer said its channel closed, and the reader took what it had",
    )


def _asked_its_volume(box: FakeSpeaker) -> int:
    return sum(1 for method, path, _body in box.requests if (method, path) == ("GET", "/volume"))


@pytest.mark.parametrize("back", [True, False], ids=["the channel is back", "the channel is still down"])
async def test_a_step_never_starts_from_a_level_the_box_left_while_nobody_listened(
    world: World, tmp_path: Path, *, back: bool
) -> None:
    """Turned from 40 to 10 by hand in the gap: the step goes to 12, and no write goes near 42."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        await _cut_off(service, logs, world.studio)
        world.studio.volume = 10
        if back:
            await world.studio.mend_the_channel()
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: not _a_house_volume_write_is_running(), "the writes are over")
        assert world.studio.volumes[-1] == 12
        assert world.hallway.volumes[-1] == 22


@pytest.mark.parametrize("back", [True, False], ids=["the channel is back", "the channel is still down"])
async def test_a_level_written_while_nobody_listened_is_no_starting_point_either(
    world: World, tmp_path: Path, *, back: bool
) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        await _cut_off(service, logs, world.studio)
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 42, "written without a channel")
        await eventually(lambda: not _a_house_volume_write_is_running(), "and the write has returned")
        world.studio.volume = 10
        if back:
            await world.studio.mend_the_channel()
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: not _a_house_volume_write_is_running(), "the writes are over")
        assert world.studio.volumes[-2:] == [42, 12]


async def test_a_step_behind_a_write_that_outlived_the_channel_starts_from_where_the_box_is(
    world: World, tmp_path: Path
) -> None:
    """The box took 42 and has not answered when its channel goes, comes back and reports a hand's 10."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        answer = world.studio.held["/volume"] = asyncio.Event()
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 42, "the write is out")
        await _cut_off(service, logs, world.studio)
        await world.studio.mend_the_channel()
        await world.studio.turn_the_knob(10)
        assert service.turn(2, asked_by=PEER)
        answer.set()
        await eventually(lambda: not _a_house_volume_write_is_running(), "the writes are over")
        assert world.studio.volumes[-2:] == [42, 12]


async def test_the_status_s_volume_leaves_out_a_box_nobody_has_heard_since_its_channel_went(
    world: World, tmp_path: Path
) -> None:
    """The hallway alone until the studio has said where it is: an open channel by itself says nothing."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        await _the_page_shows(service, 30)
        await _cut_off(service, logs, world.studio)
        world.studio.volume = 10
        await _the_page_shows(service, 20)
        await world.studio.mend_the_channel()
        assert (await service.page_status()).volume == 20
        await world.studio.turn_the_knob(12)
        await _the_page_shows(service, 16)


async def test_a_thumb_s_first_report_after_the_channel_was_down_steps_nobody(world: World, tmp_path: Path) -> None:
    """From 40 to 10 unheard, then a thumb and one tap up: 12 is where it starts, not 28 down."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        await _cut_off(service, logs, world.studio)
        world.studio.volume = 10
        await world.studio.mend_the_channel()
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        await world.studio.turn_the_knob(12)
        await world.studio.turn_the_knob(14)
        await eventually(lambda: world.hallway.volumes[-1] == 22, "the second report is the first step")
        assert world.hallway.volumes[-2:] == [20, 22], "and nothing was written before it"


async def test_a_level_written_before_a_box_was_ever_heard_is_no_starting_point(world: World, tmp_path: Path) -> None:
    """A box is taken in on its answer to what it is playing, before its channel has ever opened."""
    options = _options(world, tmp_path)
    world.studio.volume = 40
    world.studio.now_playing = now_playing_document(device_id=STUDIO_ID, source=RADIO, owner=MASTER_ID)
    await world.studio.cut_the_channel()
    async with _running(options, []) as service:
        await eventually(lambda: _faded_back(world.studio, 40), "the join faded back up")
        await eventually(lambda: _box_is_quiet(options, world.studio), "and the studio is quiet")
        world.studio.volume = 10
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: not _a_house_volume_write_is_running(), "the writes are over")
        assert world.studio.volumes[-1] == 12


async def test_a_box_that_is_heard_again_is_read_once_and_then_believed(world: World, tmp_path: Path) -> None:
    """The gap costs one question, at the first step after it, and no tap after that asks again.

    The box's own reports of these writes are still on their way: what we wrote is what is known.
    """
    world.studio.report_on_volume = False
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        await _cut_off(service, logs, world.studio)
        world.studio.volume = 10
        said = len(logs)
        await world.studio.mend_the_channel()
        await eventually(
            lambda: any(f"{STUDIO_ID}: watching" in line for line in logs[said:]) and service.events.empty(),
            "the service hears the box again",
        )
        asked = _asked_its_volume(world.studio)
        for level in (12, 14, 16):
            assert service.turn(2, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"up to {level}")
            await eventually(lambda: not _a_house_volume_write_is_running(), "and the write has returned")
        assert _asked_its_volume(world.studio) == asked + 1


async def test_a_step_on_a_box_whose_channel_is_up_reads_nothing(world: World, tmp_path: Path) -> None:
    """The control: what the house writes and hears is enough, so no tap costs a question."""
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _joined_at(world, options, 40, 20)
        asked = _asked_its_volume(world.studio)
        for level in (42, 44, 46):
            assert service.turn(2, asked_by=PEER)
            await eventually(lambda level=level: world.studio.volume == level, f"up to {level}")
        await world.studio.turn_the_knob(30)
        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 32, "and from a level a hand set")
        assert _asked_its_volume(world.studio) == asked


async def test_the_status_s_volume_is_the_mean_of_the_boxes_in_multiroom(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), web_volume_step=3)
    world.hallway.volume = 19
    world.hallway.slow["POST /volume"] = 0.15
    async with _running(options, []) as service:
        await eventually(lambda: service.master is not None, "the zone stands, empty")
        status = await service.page_status()
        assert (status.volume, status.volume_step) == (None, 3)
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        assert (await service.page_status()).volume == 30
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: world.hallway.volumes[:1] == [0], "the hallway was turned down to join")
        assert (await service.page_status()).volume == 25, "it counts with the level it is fading up to"
        await eventually(lambda: _faded_back(world.hallway, 19), "and it got there")
        assert (await service.page_status()).volume == 25


async def test_the_status_says_how_long_a_play_may_take_with_these_settings(world: World, tmp_path: Path) -> None:
    """The page gives up waiting a little after that, so it must follow the settings the asking follows."""
    options = replace(_options(world, tmp_path), library_no_audio_s=7.0, library_fallback_tries=2)
    async with _running(options, []) as service:
        await eventually(lambda: service.master is not None, "the zone stands, empty")
        assert (await service.page_status()).play_bound_s == 7.0 * 3 + PAGE_READ_BOUND_S


async def test_a_play_posted_to_the_page_is_heard_on_the_speakers(world: World, tmp_path: Path) -> None:
    """The whole way once, over a real socket: the guard, the route, the house and the zone."""
    with socket.socket() as probe:
        probe.bind((MASTER, 0))
        port = int(probe.getsockname()[1])
    options = replace(_options(world, tmp_path), web_allowed_subnets=("127.0.0.0/8",), web_port=port)
    _one_and_twelve(world, options)
    logs: list[str] = []
    ports = replace(build_production().zone_ports, open_page_server=open_page_server)
    async with _running(options, logs, ports=ports) as service:
        await _both_wake(world)
        await eventually(lambda: any("page: http" in line for line in logs), "the page's address said")
        async with httpx.AsyncClient(base_url=f"http://{MASTER}:{port}") as client:
            answer = await client.post("/api/v1/play", json={"number": "12"})
            refused = await client.post("/api/v1/play", json={"number": "1"}, headers={"Origin": "http://evil.example"})
        assert (answer.status_code, answer.json()["outcome"]) == (200, "playing")
        assert refused.status_code == 403
        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone moved to 12")


def test_the_page_asks_a_box_within_the_page_s_own_bound() -> None:
    """A box that does not answer must leave the page request time to decide and press."""
    assert PAGE_ASK_BOUND_S < PAGE_READ_BOUND_S


# The page's Stop is a pause: every box in the zone is muted and MPD holds its place; nothing writes the switch.


async def _playing_twelve(world: World, service: ZoneService) -> None:
    """Both boxes in the zone on 12, each faded back to the 30 a fresh box reports."""
    await _both_wake(world)
    assert await service.play("12", asked_by=PEER) == PlayAnswer(
        outcome=PlayOutcome.PLAYING, number="12", name="Twelve"
    )
    await eventually(lambda: _station_url(service) == f"{world.station_url}?c=12", "the zone is on 12")
    await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both faded back up")


async def test_a_pause_mutes_every_box_in_the_zone_and_the_passes_leave_it_so(world: World, tmp_path: Path) -> None:
    """Muted with the level noted, so a restart puts it back; the house's switch is not touched."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _playing_twelve(world, service)

        assert await service.pause(asked_by=PEER)

        assert (world.studio.volume, world.hallway.volume) == (0, 0)
        status = await service.page_status()
        assert status.paused, "the page is told, and shows Play"
        assert status.volume == 30, "the level it comes back to"
        assert _state_of(options).muted == {STUDIO_ID: 30, HALLWAY_ID: 30}, "a restart puts them back"
        await asyncio.sleep(10 * options.registry_poll_s)  # passes that would put a forgotten mute back
        assert (world.studio.volume, world.hallway.volume) == (0, 0)
        assert not await service.pause(asked_by=PEER), "paused already"
        assert _is_on(options), "a pause is not the switch"
        assert len(_slaves(service)) == 2, "and nobody left the zone"
    assert any(f"page: {PEER} paused the house" in line for line in logs)


async def test_a_play_of_the_paused_number_puts_every_level_back(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)
        fetched = len(world.fetches)

        answer = await service.play("12", asked_by=PEER)

        assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="12", name="Twelve")
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
        assert not (await service.page_status()).paused
        assert _state_of(options).muted == {}
        assert len(world.fetches) == fetched, "the station was not started again"
    assert any("the pause is over" in line for line in logs)


async def test_a_step_from_the_page_ends_the_pause_on_the_next_station(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)

        assert (await service.step(1, asked_by=PEER)).outcome is PlayOutcome.PLAYING

        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=1", "the zone moved on to 1")
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")


async def test_a_page_volume_step_while_paused_moves_the_level_the_pause_ends_on(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)

        assert service.turn(2, asked_by=PEER)
        await asyncio.sleep(0.3)
        assert (world.studio.volume, world.hallway.volume) == (0, 0), "nothing is heard while paused"

        await service.play("12", asked_by=PEER)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (32, 32), "both at the moved level")


@pytest.mark.parametrize("fade_s", [0.0, 0.8], ids=["no fade", "a fade"])
async def test_a_box_the_page_puts_into_multiroom_while_paused_joins_muted(
    world: World, tmp_path: Path, fade_s: float
) -> None:
    """Never heard until the pause ends: no step of a climb, and no level put back in one write.

    The page joins a box that plays on its own, which is no switch-on: the house stays paused.
    """
    options = replace(_options(world, tmp_path), fade_s=fade_s)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        await eventually(lambda: HALLWAY_IP not in _slaves(service), "the hallway plays on its own")
        await eventually(lambda: not service.policy.is_asleep(HALLWAY_ID), "and said it is playing again")
        assert await service.pause(asked_by=PEER)
        written = len(world.hallway.volumes)

        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)
        await eventually(lambda: len(joins(world.hallway)) == 2, "the hallway was taken in again")
        await asyncio.sleep(MUTE_HOLD_S + options.fade_s + 0.3)  # a whole fade, had one climbed
        assert world.hallway.volume == 0, "it stays as quiet as the house"
        assert set(world.hallway.volumes[written:]) == {0}, f"heard while paused: {world.hallway.volumes[written:]}"
        assert (await service.page_status()).paused

        await service.play("12", asked_by=PEER)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")


async def test_a_pause_in_the_middle_of_a_fade_stops_the_climb_at_zero(world: World, tmp_path: Path) -> None:
    """A box climbing back after its join goes quiet with the house, and no later step of it is heard."""
    options = replace(_options(world, tmp_path), fade_s=2.0)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: any(0 < level < 30 for level in world.hallway.volumes), "the hallway climbs")
        climbed = len(world.hallway.volumes)

        assert await service.pause(asked_by=PEER)
        await eventually(lambda: world.hallway.volume == 0, "the hallway went quiet with the house")
        quiet_at = len(world.hallway.volumes)
        await asyncio.sleep(options.fade_s + 0.5)  # the rest of the climb, had it gone on

        assert world.hallway.volumes[quiet_at:] == [], "no step of the climb after the pause"
        assert 30 not in world.hallway.volumes[climbed:], "the cut climb was not put back first, not even for a moment"
        await service.play("12", asked_by=PEER)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")


async def test_a_step_inside_a_paused_music_channel_ends_the_pause(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            assert await service.pause(asked_by=PEER)
            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (0, 0), "both quiet")

            assert (await service.step(1, asked_by=PEER)).outcome is PlayOutcome.STEPPED

            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
            assert not (await service.page_status()).paused


async def test_a_pause_with_nobody_in_the_zone_changes_nothing(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await eventually(lambda: service.master is not None, "the zone stands, empty")
        assert not await service.pause(asked_by=PEER)
        assert not (await service.page_status()).paused


async def test_a_pause_on_a_music_channel_pauses_mpd_and_a_play_rewinds_from_its_place(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _both_wake(world)
            answer = await service.play("12", asked_by=PEER)
            assert answer is not None
            assert answer.outcome is PlayOutcome.PLAYING
            await eventually(lambda: (_station_url(service) or "").endswith("?c=12"), "the zone is on 12")
            await eventually(lambda: any(line.startswith("play") for line in fake.seen), "mpd took the channel")
            seen = len(fake.seen)

            assert await service.pause(asked_by=PEER)

            assert fake.seen[seen:] == ["status", "pause 1"], "its place first, then the pause"
            assert positions_of(options)["12"] == Place(track=2, seconds=61.5)
            seen = len(fake.seen)

            await service.play("12", asked_by=PEER)

            assert fake.seen[seen:] == ["seek 2 41.500", "pause 0"], "rewound by mpd.rewind_s, then on"


# The remote while the house is paused: a number, a step, a switch-on or a volume key ends the pause.


async def _paused_on_twelve(world: World, service: ZoneService) -> None:
    """Both boxes in the zone on 12 at 30, then paused and quiet."""
    await _playing_twelve(world, service)
    assert await service.pause(asked_by=PEER)
    await eventually(lambda: (world.studio.volume, world.hallway.volume) == (0, 0), "both quiet")


async def test_a_preset_pressed_at_a_member_while_paused_plays_it_at_each_box_s_own_level(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _paused_on_twelve(world, service)

        await _press_preset_as_a_slave(world.studio, STUDIO_ID, 1)

        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=1", "the zone moved to 1")
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
        assert not (await service.page_status()).paused
        assert _state_of(options).muted == {}
    assert any("Bose Studio dialled 1: the pause is over" in line for line in logs)


async def test_the_paused_music_channel_dialled_at_a_box_goes_on_from_its_place(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            assert await service.pause(asked_by=PEER)
            seen = len(fake.seen)

            await _press_preset_as_a_slave(world.studio, STUDIO_ID, 1)
            await _press_preset_as_a_slave(world.studio, STUDIO_ID, 2)

            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
            assert fake.seen[seen:] == ["seek 2 41.500", "pause 0"], "rewound by mpd.rewind_s, then on"


async def test_another_channel_dialled_at_a_box_while_music_is_paused_leaves_mpd_s_place_alone(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            assert await service.pause(asked_by=PEER)
            seen = len(fake.seen)

            await _press_preset_as_a_slave(world.studio, STUDIO_ID, 1)

            await eventually(lambda: _station_url(service) == f"{world.station_url}?c=1", "the zone moved to 1")
            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
            assert not any(line.startswith(("seek", "pause 0")) for line in fake.seen[seen:]), fake.seen[seen:]
            assert positions_of(options)["12"] == Place(track=2, seconds=61.5), "kept for the next time"


async def test_next_at_a_box_while_paused_ends_the_pause_on_the_next_channel(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_on_twelve(world, service)

        await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)

        await eventually(lambda: _station_url(service) == f"{world.station_url}?c=1", "the zone stepped on to 1")
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
        assert not (await service.page_status()).paused


async def _paused_and_heard(world: World, service: ZoneService) -> None:
    """Paused on 12, and every report of our own mutes has arrived."""
    await _paused_on_twelve(world, service)
    await eventually(lambda: not world.studio.answering and not world.hallway.answering, "both said they are at zero")
    await asyncio.sleep(0.05)


@pytest.mark.parametrize("thumb", [False, True], ids=["the knob alone", "after a tapped thumb"])
async def test_the_first_press_at_a_paused_box_only_brings_every_level_back(
    world: World, tmp_path: Path, thumb: bool
) -> None:
    """The user's rule: the pause ends for the house, and every box is where it was before, with no step added.

    A thumb tapped before it changes nothing about that. The next press is an ordinary one: it moves
    this box, and after the thumb the other one with it.
    """
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _paused_and_heard(world, service)
        if thumb:
            await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        written, quiet = len(world.studio.volumes), len(world.hallway.volumes)

        await world.studio.turn_the_knob(4)

        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both are back")
        assert not (await service.page_status()).paused
        await asyncio.sleep(1.0)
        assert world.studio.volumes[written:] == [30]
        assert world.hallway.volumes[quiet:] == [30]
        assert _state_of(options).muted == {}

        await world.studio.turn_the_knob(33)
        await eventually(lambda: world.hallway.volume == (33 if thumb else 30), "the thumb still counts")
        await asyncio.sleep(0.5)
        assert (world.studio.volume, world.hallway.volume) == (33, 33 if thumb else 30)
        assert world.studio.volumes[written:] == [30], "its own hand moved it"
    assert any("Bose Studio was turned by hand: the pause is over" in line for line in logs)
    assert not any(line.startswith("dial: Bose Studio dialled") for line in logs)


async def test_a_key_held_at_a_paused_box_near_the_top_ends_at_the_top(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    world.studio.volume = 98
    async with _running(options, []) as service:
        await _both_wake(world)
        await eventually(lambda: _faded_back(world.studio, 98) and _faded_back(world.hallway, 30), "both up")
        await eventually(lambda: not _state_of(options).muted, "and the fades are over")
        assert await service.pause(asked_by=PEER)
        await eventually(lambda: not world.studio.answering, "the studio said it is at zero")
        await asyncio.sleep(0.05)

        written = len(world.studio.volumes)
        world.studio.slow["POST /volume"] = 0.4
        world.studio.volume_report_late_s = 0.4
        await world.studio.turn_the_knob(2)
        await eventually(lambda: world.studio.volumes[written:] == [98], "the old level is on its way")
        for level in (4, 6):
            await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=level))

        await eventually(lambda: world.studio.volume == 100, "the studio is at the top")


async def _the_house_knows_the_studio_is_at(service: ZoneService, level: int) -> None:
    """The house has heard the press and, where it wrote that level itself, the box has answered the write."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10.0
    while {box.device_id: box.volume for box in (await service.page_status()).speakers}[STUDIO_ID] != level:
        assert loop.time() < deadline, f"timed out waiting for: the house knows the studio is at {level}"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("late_s", [0.0, 0.25], ids=["our write is reported at once", "a quarter of a second late"])
@pytest.mark.parametrize("thumb", [False, True], ids=["the knob alone", "after a tapped thumb"])
async def test_a_held_volume_key_at_a_paused_box_moves_it_by_every_press_after_the_first(
    world: World, tmp_path: Path, thumb: bool, late_s: float
) -> None:
    """The first brings the old level back; each later one moves the box from wherever it is by then.

    Every press here meets a box that has taken what we wrote before it. One made while a write of
    ours is on the wire is a different case: whether the box took it before or after the write,
    its report does not say (``HouseVolume.turned_by``).
    """
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        world.studio.volume_report_late_s = late_s
        if thumb:
            await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        back_at = 36 if thumb else 30
        await world.studio.turn_the_knob(2)
        await eventually(lambda: world.studio.volume == 30 and not _state_of(options).muted, "the old levels are back")
        for level in (32, 34, 36):
            await world.studio.turn_the_knob(level)
            await _the_house_knows_the_studio_is_at(service, level)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (36, back_at), "both are back")
        await asyncio.sleep(1.5)
        assert (world.studio.volume, world.hallway.volume) == (36, back_at)
        assert (await service.page_status()).volume == round((36 + back_at) / 2)


@pytest.mark.parametrize("our_write", ["is not answered", "is not reported"])
@pytest.mark.parametrize("thumb", [False, True], ids=["the knob alone", "after a tapped thumb"])
async def test_presses_our_own_write_went_over_are_given_again(
    world: World, tmp_path: Path, thumb: bool, our_write: str
) -> None:
    """The box went 2, 4, 6 before the level we put back reached it, and says so afterwards.

    The 2 only brings the 30 back, so own level and four: neither the 28 between 2 and 30 read as a
    turn, nor the last two presses lost or counted twice.
    """
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        if thumb:
            await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        written = len(world.studio.volumes)
        world.studio.volume_report_late_s = 0.4
        if our_write == "is not answered":
            world.studio.slow["POST /volume"] = 0.4
        await world.studio.turn_the_knob(2)
        await eventually(lambda: world.studio.volumes[written:] == [30], "the level went back")
        await asyncio.sleep(0.05)
        for level in (4, 6):
            await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=level))

        back_at = 34 if thumb else 30
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (34, back_at), "both are back")
        await asyncio.sleep(2.0)
        assert (world.studio.volume, world.hallway.volume) == (34, back_at)
        assert _state_of(options).muted == {}


async def test_a_press_our_own_write_went_over_before_the_box_reported_it_is_given_again(
    world: World, tmp_path: Path
) -> None:
    """The box goes to 4, takes the 30 we put back, and only then says both, in that order."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        written = len(world.studio.volumes)
        world.studio.turn_report_late_s = 0.3
        world.studio.volume = 2
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=2))
        press = asyncio.create_task(world.studio.turn_the_knob(4))
        await eventually(lambda: world.studio.volumes[written:] == [30], "the level went back")
        assert not press.done(), "the control: the box has not reported the 4 yet"
        await press

        await eventually(lambda: world.studio.volume == 32, "the press counts")
        await asyncio.sleep(1.0)
        assert (world.studio.volume, world.hallway.volume) == (32, 30)


async def test_a_press_after_our_level_and_ahead_of_a_queued_one_is_not_written_over(
    world: World, tmp_path: Path
) -> None:
    """The box takes 32 and says so but is slow to answer; a press waits behind that, and the next comes on top."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        written = len(world.studio.volumes)
        world.studio.report_on_volume = False
        await world.studio.turn_the_knob(2)
        await eventually(lambda: world.studio.volumes[written:] == [30], "the level went back")
        await eventually(lambda: not _state_of(options).muted, "and was answered")
        world.studio.slow["POST /volume"] = 0.5
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=4))
        await eventually(lambda: world.studio.volumes[written:] == [30, 32], "the press was given again")
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=6))
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=32))
        await world.studio.turn_the_knob(34)

        await eventually(lambda: world.studio.volume == 36, "three presses after the first")
        await asyncio.sleep(1.5)
        assert world.studio.volume == 36


async def test_a_turned_box_is_like_any_other_once_it_has_named_its_level(world: World, tmp_path: Path) -> None:
    """From then on a press is the room's own: a step from the page that meets it wins, as at every box."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        await world.studio.turn_the_knob(4)
        await eventually(lambda: world.studio.volume == 30 and not world.studio.answering, "back, and said so")
        await world.studio.turn_the_knob(32)
        await asyncio.sleep(0.1)
        world.studio.volume_report_late_s = 0.4

        assert service.turn(2, asked_by=PEER)
        await eventually(lambda: world.studio.volume == 34, "the page moved it")
        await asyncio.sleep(0.05)
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=33))
        await asyncio.sleep(1.0)
        assert world.studio.volume == 34


async def test_a_second_pause_right_after_a_turn_notes_the_level_the_turn_led_to(world: World, tmp_path: Path) -> None:
    """The box never named that level, so the turn has not settled; a press that meets the pause is not added."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_and_heard(world, service)
        world.studio.report_on_volume = False
        for _ in range(2):
            await world.studio.turn_the_knob(world.studio.volume + 2)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (32, 30), "both are back")
        await eventually(lambda: not _state_of(options).muted, "and the notes are gone")
        world.studio.slow["POST /volume"] = 0.4
        pausing = asyncio.create_task(service.pause(asked_by=PEER))
        await asyncio.sleep(0.2)
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=34))
        assert await pausing
        await asyncio.sleep(0.2)
        assert (await service.page_status()).paused
        assert _state_of(options).muted == {STUDIO_ID: 32, HALLWAY_ID: 30}


async def test_presses_made_while_the_music_is_slow_to_go_on_count_from_the_second(
    world: World, tmp_path: Path
) -> None:
    """The levels go back once MPD plays, and the hand is on the key all the while."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            assert await service.pause(asked_by=PEER)
            await eventually(lambda: not world.studio.answering, "the studio said it is at zero")
            await asyncio.sleep(0.05)
            written = len(world.studio.volumes)
            fake.held["pause 0"] = asyncio.Event()

            for level in (2, 4, 6):
                await world.studio.turn_the_knob(level)
            await asyncio.sleep(0.2)
            assert world.studio.volumes[written:] == [], "MPD has not answered yet"
            fake.held["pause 0"].set()

            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (34, 30), "both are back")
            assert world.studio.volumes[written:] == [34]


async def test_presses_made_while_another_box_is_being_taken_in_count_from_the_second(
    world: World, tmp_path: Path
) -> None:
    """The pause ends only once the zone is free, so all three reports come while the house is still paused."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        await eventually(lambda: HALLWAY_IP not in _slaves(service), "the hallway plays on its own")
        await eventually(lambda: not service.policy.is_asleep(HALLWAY_ID), "and said it is playing again")
        await eventually(lambda: not _state_of(options).muted, "the fades are over")
        assert await service.pause(asked_by=PEER)
        await eventually(lambda: not world.studio.answering, "the studio said it is at zero")
        await asyncio.sleep(0.05)
        world.hallway.slow["POST /setZone"] = 1.5
        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)
        await asyncio.sleep(0.4)
        written = len(world.studio.volumes)

        for level in (2, 4, 6):
            await world.studio.turn_the_knob(level)
        await asyncio.sleep(0.3)
        assert (await service.page_status()).paused, "the hallway is still on its way in"
        assert world.studio.volumes[written:] == []

        await eventually(lambda: world.studio.volume == 34, "back, and moved by the last two presses")
        assert world.studio.volumes[written:] == [34]


async def test_a_turned_box_that_did_not_take_its_level_back_gets_it_from_a_later_pass(
    world: World, tmp_path: Path
) -> None:
    """A press made in between counts as well."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _paused_and_heard(world, service)
        world.studio.refuse = frozenset({"POST /volume"})
        await world.studio.turn_the_knob(4)
        await eventually(lambda: any("Bose Studio: volume not put back" in line for line in logs), "it refused")
        await asyncio.sleep(OWN_REPORT_S + 0.2)
        await world.studio.turn_the_knob(6)
        await eventually(lambda: _state_of(options).muted == {STUDIO_ID: 32}, "a restart would find it moved")
        world.studio.refuse = frozenset()

        await eventually(lambda: world.studio.volume == 32, "a later pass put it back", timeout=30.0)
        await asyncio.sleep(0.5)
        assert (world.studio.volume, world.hallway.volume) == (32, 30)


@pytest.mark.parametrize("muted", [True, False], ids=["at our zero", "never muted"])
async def test_a_paused_box_whose_level_was_lost_comes_back_at_its_own_level(
    world: World, tmp_path: Path, muted: bool
) -> None:
    """Its channel dropped while paused and it will not say its level: the pause noted it."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _playing_twelve(world, service)
        await eventually(lambda: not _state_of(options).muted, "the fades are over")
        if not muted:
            world.studio.refuse = frozenset({"POST /volume"})
        assert await service.pause(asked_by=PEER)
        world.studio.refuse = frozenset({"GET /volume"})
        await asyncio.sleep(OWN_REPORT_S + 0.2)
        await _cut_off(service, logs, world.studio)
        said = len(logs)
        await world.studio.mend_the_channel()
        await eventually(lambda: any(f"{STUDIO_ID}: watching" in line for line in logs[said:]), "heard again")
        await asyncio.sleep(0.1)

        await world.studio.turn_the_knob(world.studio.volume + 4)

        await eventually(lambda: world.hallway.volume == 30, "the pause is over")
        await asyncio.sleep(0.5)
        assert (world.studio.volume, world.hallway.volume) == (30, 30)


async def test_a_box_the_pause_could_not_quieten_is_put_back_by_the_first_press_like_any_other(
    world: World, tmp_path: Path
) -> None:
    """It stood at 30 all along, so the press to 32 is taken back; the next one counts."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        await eventually(lambda: not _state_of(options).muted, "the fades are over")
        world.studio.refuse = frozenset({"POST /volume"})
        assert await service.pause(asked_by=PEER)
        world.studio.refuse = frozenset()
        await asyncio.sleep(OWN_REPORT_S + 0.2)

        await world.studio.turn_the_knob(32)

        await eventually(lambda: world.hallway.volume == 30, "the pause is over")
        await asyncio.sleep(0.5)
        assert (world.studio.volume, world.hallway.volume) == (30, 30)
        await world.studio.turn_the_knob(32)
        await asyncio.sleep(0.5)
        assert (world.studio.volume, world.hallway.volume) == (32, 30)


async def test_a_volume_key_while_music_is_paused_puts_the_music_on_from_its_place(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await _both_wake(world)
            answer = await service.play("12", asked_by=PEER)
            assert answer is not None
            assert answer.outcome is PlayOutcome.PLAYING
            await eventually(lambda: any(line.startswith("play") for line in fake.seen), "mpd took the channel")
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            assert await service.pause(asked_by=PEER)
            await eventually(lambda: not world.studio.answering, "the studio said it is at zero")
            await asyncio.sleep(0.05)
            seen = len(fake.seen)

            await world.studio.turn_the_knob(4)

            await eventually(lambda: fake.seen[seen:] == ["seek 2 41.500", "pause 0"], "the music goes on")
            await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "and both are heard")


@pytest.mark.parametrize("before", ["at its level", "climbing", "just stepped"])
async def test_the_late_reports_of_our_own_writes_never_end_the_pause(
    world: World, tmp_path: Path, before: str
) -> None:
    """A report comes up to 0.25 s after its write, so those of a climb or a step arrive once paused."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    for box in (world.studio, world.hallway):
        box.volume_report_late_s = 0.25
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        if before == "climbing":
            await eventually(lambda: 0 < world.studio.volume < 30, "the studio is on its way up")
        else:
            await eventually(lambda: _faded_back(world.studio, 30) and _faded_back(world.hallway, 30), "both up")
            await eventually(lambda: not _state_of(options).muted, "and the fades are over")
        if before == "just stepped":
            assert service.turn(2, asked_by=PEER)
            await eventually(lambda: world.studio.volume == 32, "the step was written")

        assert await service.pause(asked_by=PEER)
        await asyncio.sleep(1.5)

        assert (await service.page_status()).paused, [line for line in logs if "pause" in line]
        assert (world.studio.volume, world.hallway.volume) == (0, 0)


@pytest.mark.parametrize("while_out", ["GET /volume", "POST /volume"])
async def test_a_hand_from_just_before_the_pause_does_not_end_it(world: World, tmp_path: Path, while_out: str) -> None:
    """The report was on its way when Pause was pressed: the pause is the later wish."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        await eventually(lambda: not _state_of(options).muted, "the fades are over")
        world.studio.slow[while_out] = 0.4
        pausing = asyncio.create_task(service.pause(asked_by=PEER))
        await asyncio.sleep(0.2)
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=33))
        assert await pausing
        await asyncio.sleep(0.5)

        assert (await service.page_status()).paused
        assert (world.studio.volume, world.hallway.volume) == (0, 0)


async def test_a_turn_that_met_the_pause_moves_no_level_the_others_come_back_at(world: World, tmp_path: Path) -> None:
    """The studio's level is noted already and its zero is on the way: it comes back unmoved, so they do too."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        await eventually(lambda: not _state_of(options).muted, "the fades are over")
        await _tap_key(STUDIO_IP, KeyName.THUMBS_UP)
        world.studio.slow["POST /volume"] = 0.4
        pausing = asyncio.create_task(service.pause(asked_by=PEER))
        await asyncio.sleep(0.2)
        await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=33))
        assert await pausing
        await asyncio.sleep(0.5)
        assert (await service.page_status()).paused
        assert _state_of(options).muted == {STUDIO_ID: 30, HALLWAY_ID: 30}


@pytest.mark.parametrize("thumb", [False, True], ids=["the knob alone", "after a tapped thumb"])
async def test_a_box_the_page_joined_while_paused_climbs_to_its_own_level_moved_by_the_later_presses(
    world: World, tmp_path: Path, thumb: bool
) -> None:
    """Its climb is still waiting to start when the hand turns it."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        await eventually(lambda: HALLWAY_IP not in _slaves(service), "the hallway plays on its own")
        await eventually(lambda: not service.policy.is_asleep(HALLWAY_ID), "and said it is playing again")
        assert await service.pause(asked_by=PEER)
        assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)
        await eventually(lambda: len(joins(world.hallway)) == 2, "the hallway joined again")
        await eventually(lambda: world.hallway.volume == 0 and not world.hallway.answering, "and is quiet")
        await asyncio.sleep(0.05)

        if thumb:
            await _tap_key(HALLWAY_IP, KeyName.THUMBS_UP)
        back_at = 34 if thumb else 30
        for level in (2, 4, 6):
            await world.hallway.turn_the_knob(level)

        await eventually(lambda: world.studio.volume == back_at, "the studio is heard again")
        await asyncio.sleep(MUTE_HOLD_S + 2.0)
        assert (world.studio.volume, world.hallway.volume) == (back_at, 34)
        assert _state_of(options).muted == {}


async def test_a_join_the_house_tries_again_by_itself_leaves_the_house_paused(world: World, tmp_path: Path) -> None:
    """Nobody touched a speaker: the hallway refused before the pause and is taken in during it."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    world.hallway.refuse = frozenset({"/setZone"})
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)
        await eventually(lambda: any("did not join" in line for line in logs), "the hallway refused once")
        await eventually(lambda: _faded_back(world.studio, 30), "the studio is up")
        assert await service.pause(asked_by=PEER)
        world.hallway.refuse = frozenset()

        await eventually(
            lambda: any("Bose Hallway joined;" in line for line in logs), "taken in", timeout=JOIN_RETRY_S + 10.0
        )
        await asyncio.sleep(MUTE_HOLD_S + 1.0)

        assert (await service.page_status()).paused, [line for line in logs if "pause" in line]
        assert (world.studio.volume, world.hallway.volume) == (0, 0)


@pytest.mark.parametrize("says_so", [True, False], ids=["it reports", "it says nothing"])
@pytest.mark.parametrize("button", ["power", "in multiroom"])
async def test_a_box_switched_on_from_the_page_while_paused_ends_the_pause(
    world: World, tmp_path: Path, button: str, says_so: bool
) -> None:
    """The page's hand is a person's too, and a box may name no source of its own when it wakes."""
    options = _options(world, tmp_path)
    if not says_so:
        world.hallway.power_report_held = asyncio.Event()
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        await eventually(lambda: service.policy.is_asleep(HALLWAY_ID), "the hallway said it sleeps")
        assert await service.pause(asked_by=PEER)

        if button == "power":
            assert await service.speaker_power(HALLWAY_ID, on=True, asked_by=PEER)
        else:
            assert await service.speaker_mode(HALLWAY_ID, mode=SpeakerMode.MULTIROOM, asked_by=PEER)

        await eventually(lambda: world.studio.volume == 30 and _faded_back(world.hallway, 30), "both are heard")
        assert not (await service.page_status()).paused
        if world.hallway.power_report_held is not None:
            world.hallway.power_report_held.set()


async def test_a_box_double_tapped_out_of_multiroom_while_paused_plays_at_its_own_level(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_on_twelve(world, service)

        await _studio_out_of_multiroom(world, service)

        await eventually(lambda: world.studio.volume == 30, "the studio plays on its own at its own level")
        assert world.hallway.volume == 0, "the rest of the house stays paused"
        assert (await service.page_status()).paused
        assert _state_of(options).muted == {HALLWAY_ID: 30}


async def test_a_thumb_held_while_paused_still_changes_the_rotation_and_nothing_else(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _paused_on_twelve(world, service)

        await _hold_key(STUDIO_IP, KeyName.THUMBS_DOWN)

        await eventually(lambda: _channels_of(options).rotation_numbers() == ("1",), "12 was taken out")
        assert (await service.page_status()).paused
        assert (world.studio.volume, world.hallway.volume) == (0, 0)


@pytest.mark.parametrize("wake", ["on a preset", "on what it last played", "naming its own station"])
async def test_a_box_switched_on_while_the_house_is_paused_ends_the_pause(
    world: World, tmp_path: Path, wake: str
) -> None:
    """Somebody switching a box on wants to hear it, and the house has one stream: the pause is over.

    Each way a wake is heard, alone: the press on a preset, the press on a selection that is none
    (preset 0, after which a box may name no source for hours), and the frame naming its station.
    """
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
        assert await service.pause(asked_by=PEER)
        await eventually(lambda: world.studio.volume == 0, "the studio is quiet")

        if wake == "naming its own station":
            await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        else:
            await _press_preset(world.hallway, HALLWAY_ID, 1 if wake == "on a preset" else 0)

        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway was taken in")
        await eventually(lambda: _faded_back(world.hallway, 30) and world.studio.volume == 30, "both heard again")
        assert not (await service.page_status()).paused
    assert any("Bose Hallway was switched on: the pause is over" in line for line in logs), [
        line for line in logs if "pause" in line
    ]


async def test_a_box_switched_on_while_music_is_paused_puts_the_music_on_from_its_place(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        async with _running(options, []) as service:
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: _faded_back(world.studio, 30), "the studio joined and faded back up")
            answer = await service.play("12", asked_by=PEER)
            assert answer is not None
            assert answer.outcome is PlayOutcome.PLAYING
            await eventually(lambda: any(line.startswith("play") for line in fake.seen), "mpd took the channel")
            assert await service.pause(asked_by=PEER)
            seen = len(fake.seen)

            await _press_preset(world.hallway, HALLWAY_ID, 1)

            await eventually(lambda: "pause 0" in fake.seen[seen:], "the music goes on")
            assert "seek 2 41.500" in fake.seen[seen:], "a little before where it stood"


async def test_a_member_saying_again_what_it_plays_leaves_the_house_paused(world: World, tmp_path: Path) -> None:
    """Only a box that was asleep has been switched on; one in the zone names its stream now and then."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _paused_on_twelve(world, service)
        heard = len(logs)

        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: any(line.startswith("said: Bose Studio") for line in logs[heard:]), "it was read")
        await asyncio.sleep(0.5)

        assert (await service.page_status()).paused
        assert (world.studio.volume, world.hallway.volume) == (0, 0)


async def test_all_off_is_not_read_back_as_a_press_and_a_press_brings_a_box_back(world: World, tmp_path: Path) -> None:
    """The house releases its boxes and presses no key, so what they say on the way to standby is no
    person: nothing is dialled and nobody is woken. A person's press afterwards is one, and joins."""
    options = _options(world, tmp_path, dial_window_s=0.5)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _paused_on_twelve(world, service)

        assert await service.all_off(asked_by=PEER)
        await eventually(lambda: _slaves(service) == (), "both were released")
        heard = len(logs)
        await world.studio.notify(user_activity_frame(device_id=STUDIO_ID))
        await asyncio.sleep(1.0)  # a dialling window and a pass, had anything been read as a wake

        assert [line for line in logs[heard:] if line.startswith(("dial", "zone"))] == []
        assert world.studio.bodies_for("/key") == world.hallway.bodies_for("/key") == [], "a release, never a key"
        assert (len(joins(world.studio)), len(joins(world.hallway))) == (1, 1)

        await _wake_on_preset(world.studio, STUDIO_ID, 1)
        await eventually(lambda: len(joins(world.studio)) == 2, "a person's press brings the studio back")


async def test_all_off_also_sends_a_box_whose_join_is_on_the_wire_when_it_is_pressed(
    world: World, tmp_path: Path
) -> None:
    """The pass holds the zone while it takes a box in; the button waits for it, so that box goes off too."""
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(joins(world.studio)) == 1, "the studio was taken into the zone")
        released = asyncio.Event()
        world.hallway.held["/setZone"] = released
        await world.hallway.notify(now_playing_frame(device_id=HALLWAY_ID, source=RADIO))
        await eventually(lambda: len(joins(world.hallway)) == 1, "the hallway's join is on the wire")
        pressed = asyncio.create_task(service.all_off(asked_by=PEER))
        await asyncio.sleep(0.3)
        released.set()
        assert await pressed
        await eventually(lambda: _slaves(service) == (), "both were released")


# The page's power button: every box in multiroom to standby, the house's switch left as it is.


async def test_all_off_sends_every_box_in_multiroom_to_standby_and_leaves_the_switch_on(
    world: World, tmp_path: Path
) -> None:
    options = _options(world, tmp_path)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _both_wake(world)

        assert await service.all_off(asked_by=PEER)

        await eventually(lambda: _slaves(service) == (), "both were released")
        assert world.studio.bodies_for("/key") == world.hallway.bodies_for("/key") == [], "a release, never a key"
        await asyncio.sleep(10 * options.registry_poll_s)  # passes that would take them back in
        assert (len(joins(world.studio)), len(joins(world.hallway))) == (1, 1), "nothing took them back"
        assert _is_on(options), "the switch is the operator's"
        assert not await service.all_off(asked_by=PEER), "nobody was in multiroom"
    assert any(f"page: {PEER} switched every speaker in multiroom off" in line for line in logs)


async def test_all_off_leaves_a_box_on_its_own_alone(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        await _both_wake(world)
        assert await service.speaker_mode(STUDIO_ID, mode=SpeakerMode.ALONE, asked_by=PEER)
        await eventually(lambda: STUDIO_IP not in _slaves(service), "the studio plays on its own")
        keys = len(world.studio.bodies_for("/key"))

        assert await service.all_off(asked_by=PEER)

        await eventually(lambda: _slaves(service) == (), "the hallway was released")
        assert len(world.studio.bodies_for("/key")) == keys, "the studio was not pressed off"
        assert STUDIO_ID in out_of_multiroom(options)


async def test_all_off_while_paused_ends_the_pause_and_leaves_each_box_at_its_level(
    world: World, tmp_path: Path
) -> None:
    """A box switched on later plays at the level it had, never at the pause's zero."""
    options = _options(world, tmp_path)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)

        assert await service.all_off(asked_by=PEER)

        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "both put back")
        assert _slaves(service) == ()
        assert not (await service.page_status()).paused
        assert _state_of(options).muted == {}


# Idle: paused, or an own channel at its end, for the configured time switches every box in multiroom off.

_SHORT_MINUTE_S = 0.6
"""One minute of the idle time in these tests: an idle time of 1 then lasts 0.6 s, not a minute."""


async def test_a_house_paused_for_the_idle_time_switches_every_box_in_multiroom_off(
    world: World, tmp_path: Path
) -> None:
    options = replace(_options(world, tmp_path), idle_off_min=1.0)
    _one_and_twelve(world, options)
    logs: list[str] = []
    async with _running(options, logs, idle_minute_s=_SHORT_MINUTE_S) as service:
        await _playing_twelve(world, service)
        await asyncio.sleep(1.0)
        assert len(_slaves(service)) == 2, "the control: a house that plays is not idle"

        assert await service.pause(asked_by=PEER)

        await eventually(lambda: _slaves(service) == (), "both were released", timeout=5.0)
        await eventually(lambda: (world.studio.volume, world.hallway.volume) == (30, 30), "each at its own level")
        assert _is_on(options)
    assert any("idle for 0.6 s: switching every speaker in multiroom off" in line for line in logs)
    assert any("Bose Studio was switched off (idle for 0.6 s); released it" in line for line in logs)


async def test_an_own_channel_that_ran_out_switches_every_box_in_multiroom_off(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = replace(_radio_and_mpd(world, tmp_path, fake, end=ChannelEnd.STOP), idle_off_min=1.0)
        async with _running(options, [], idle_minute_s=_SHORT_MINUTE_S) as service:
            await _on_the_mpd_channel(world, service)
            await asyncio.sleep(1.0)
            assert len(_slaves(service)) == 2, "the control: a book that plays is not idle"

            fake.status_lines = RAN_OUT_WITH_5

            await eventually(lambda: _slaves(service) == (), "both were released", timeout=5.0)


async def test_a_file_step_and_the_idle_look_never_talk_to_mpd_at_once(world: World, tmp_path: Path) -> None:
    """Backlog rank 244: every exchange with MPD goes through the one MPD lock.

    A step held the pass's lock only, and the idle watch the MPD lock only, so with MPD slow to
    answer the step's ``status`` the watch's own ``status`` went out on the same connection: its
    read raised 'readuntil() called while another coroutine is already waiting', and that ended
    the watch and with it the whole service.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = replace(_radio_and_mpd(world, tmp_path, fake), idle_off_min=1.0)
        logs: list[str] = []
        released = asyncio.Event()
        async with _running(options, logs, idle_minute_s=_SHORT_MINUTE_S) as service:
            await _on_the_mpd_channel(world, service)
            fake.held["status"] = released
            asked = fake.seen.count("status")
            await _tap_key(STUDIO_IP, KeyName.NEXT_TRACK)
            await eventually(lambda: fake.seen.count("status") > asked, "the step asked mpd where it is")
            # Past one look of the idle watch (one a second at an idle time of one short minute).
            await asyncio.sleep(2.5 * IDLE_LOOK_FLOOR_S)
            released.set()
            await eventually(lambda: "play 3" in fake.seen, "the step went on to the next file")
            await asyncio.sleep(2.5 * IDLE_LOOK_FLOOR_S)
            assert len(_slaves(service)) == 2, "the house plays on"
        assert not any("readuntil" in line for line in logs), logs


async def test_a_switch_off_while_mpd_loads_a_dialled_channel_plays_nothing_afterwards(
    world: World, tmp_path: Path
) -> None:
    """Backlog rank 244: the stand-down waits for the start's MPD half, and the start gives up.

    The stand-down talked to MPD without the MPD lock: it closed the connection under a dialled
    start still loading, and that start then went on to play() on the master the stand-down had
    just stopped - fetching a station for nobody until the service ended.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _radio_and_mpd(world, tmp_path, fake)
        logs: list[str] = []
        released = asyncio.Event()
        fake.held['load "hoerbuecher"'] = released
        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 1)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: 'load "hoerbuecher"' in fake.seen, "mpd was asked for the book")
            _flip(options, on=False)
            # Past the switch watch's poll, inside the stand-down's wait for MPD.
            await asyncio.sleep(2.5)
            released.set()
            await eventually(lambda: _slaves(service) == (), "the house stood down")
            await asyncio.sleep(1.0)
            assert not [line for line in world.fetches if "c=12" in line], "a station was fetched for nobody"
            assert service.master is None
        assert fake.hung_up_by_client >= 1, "and the stand-down closed mpd's connection once it had it"


async def test_a_start_overtaken_while_mpd_says_where_it_was_loads_nothing(world: World, tmp_path: Path) -> None:
    """Backlog rank 244: a start asks its token again between remembering the place and loading.

    Overtaken while MPD answered where the book had got to, a start used to load its own channel
    anyway, only for the later start to load another over it - a wasted load, and the rewind it
    costs the place.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        one_output = f"{world.station_url}?c=mpd"
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(number="2", name="Hoerbuecher", kind=ChannelKind.MPD, url=one_output, mpd_entry="books"),
                    Channel(number="3", name="Kindermusik", kind=ChannelKind.MPD, url=one_output, mpd_entry="kids"),
                )
            ),
        )
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
            released = asyncio.Event()
            fake.held["status"] = released
            asked = fake.seen.count("status")
            await _press_preset(world.studio, STUDIO_ID, 3)
            await eventually(lambda: fake.seen.count("status") > asked, "the start asked where the book had got to")
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: _said(logs, "dialled 1: One"), "the later number was booked")
            released.set()
            await eventually(lambda: _station_name(service) == "One", "the house is on the later number")
            assert 'load "kids"' not in fake.seen, fake.seen


async def test_a_file_step_queued_behind_a_play_never_steps_the_channel_being_left(
    world: World, tmp_path: Path
) -> None:
    """Backlog rank 272 R1: Next pressed while a page Play of another MPD channel is being booked.

    The step reads the channel already booked and waits for the pass lock. It used to talk to MPD
    without the MPD lock, while the start was loading the new book: it found no channel in MPD and
    was lost, or interleaved its commands with the load. It now waits for the load and steps in
    the book the Play put on.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
        one_output = f"{world.station_url}?c=mpd"
        _save_channels(
            options,
            ChannelList(
                channels=(
                    Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                    Channel(number="2", name="Hoerbuecher", kind=ChannelKind.MPD, url=one_output, mpd_entry="books"),
                    Channel(number="3", name="Kindermusik", kind=ChannelKind.MPD, url=one_output, mpd_entry="kids"),
                )
            ),
        )
        logs: list[str] = []
        async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
            gate = store.gates["save_state"] = threading.Event()
            saves = len(store.named("save_state"))
            try:
                playing = asyncio.create_task(service.play("3", asked_by=PEER))
                await eventually(lambda: len(store.named("save_state")) > saves, "the play is saving its number")
                await _next()
                await eventually(lambda: _said(logs, "stepped +1 file inside 3"), "the step waits behind the play")
                mark = len(fake.seen)
            finally:
                gate.set()
            await playing
            await eventually(lambda: 'load "kids"' in fake.seen[mark:], "the second book was loaded")
            loaded = fake.seen.index('load "kids"', mark)
            assert not [line for line in fake.seen[mark:loaded] if line.startswith("play ")], "the first book stepped"
            await eventually(lambda: "play 3" in fake.seen[loaded:], "the step moved one file on in the second book")
            assert not _said(logs, "there is no file to step"), "the step was not lost"


def _one_and_two_books(world: World, tmp_path: Path, fake: FakeMpd) -> ServiceOptions:
    """Channel 1 a station, channels 2 and 3 two books on MPD's one output."""
    options = _with_mpd(_options(world, tmp_path, seed=True, dial_window_s=0.5), fake)
    one_output = f"{world.station_url}?c=mpd"
    _save_channels(
        options,
        ChannelList(
            channels=(
                Channel(number="1", name="One", kind=ChannelKind.RADIO, url=f"{world.station_url}?c=1"),
                Channel(number="2", name="Hoerbuecher", kind=ChannelKind.MPD, url=one_output, mpd_entry="books"),
                Channel(number="3", name="Kindermusik", kind=ChannelKind.MPD, url=one_output, mpd_entry="kids"),
            )
        ),
    )
    return options


async def _hang_mpd_in_a_channel_start(world: World, service: ZoneService, fake: FakeMpd) -> asyncio.Event:
    """The house on channel 2, and the start of channel 3 waiting for an MPD that answers nothing."""
    await _both_wake(world)
    await _press_preset(world.studio, STUDIO_ID, 2)
    await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
    released = asyncio.Event()
    for line in ("status", "clear", 'load "kids"'):
        fake.held[line] = released
    asked = fake.seen.count("status")
    await _press_preset(world.studio, STUDIO_ID, 3)
    await eventually(lambda: fake.seen.count("status") > asked, "the start asked where the book had got to")
    return released


_STEPPED_IN_THE_NEW_BOOK = ["status", "clear", "repeat 1", 'load "kids"', "play 0", "status", "play 3"]
"""One place asked for the book being left, the new one loaded, and only then the step, on from song 2."""


@asynccontextmanager
async def _a_play_waits(
    world: World, options: ServiceOptions, logs: list[str], *, number: str = "3"
) -> AsyncGenerator[tuple[ZoneService, SlowStore, asyncio.Task[PlayAnswer | None]]]:
    """The house on channel 2, and the page's Play of ``number`` waiting behind a box being taken in."""
    async with _running_on_a_slow_store(options, logs, stall_s=0.0) as (service, store):
        await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
        await eventually(lambda: len(_slaves(service)) == 1, "the studio is in the zone")
        await _press_preset(world.studio, STUDIO_ID, 2)
        await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
        async with _while_a_box_is_taken_in(world, service):
            play = asyncio.create_task(service.play(number, asked_by=PEER))
            await eventually(lambda: _said(logs, f"the page dialled {number}"), "the play is on its way to the booking")
            assert not play.done(), "the control: the zone is still busy"
            yield service, store, play


async def _a_page_step_waits(service: ZoneService, store: SlowStore) -> asyncio.Task[PlayAnswer]:
    """The page's Next, past its read of the switch row and so waiting for the busy zone."""
    reads = len(store.named("is_on"))
    step = asyncio.create_task(service.step(1, asked_by=PEER))
    await eventually(lambda: len(store.named("is_on")) > reads, "the step is on its way")
    await asyncio.sleep(0.1)
    assert not step.done(), "the control: the zone is still busy"
    return step


async def test_the_page_s_next_right_after_play_steps_in_the_new_book_while_the_zone_is_busy(
    world: World, tmp_path: Path
) -> None:
    """The step waits for the zone behind the play, so it had the lock before the play's start had run.

    It then moved one file on in the book being left, answered that it had stepped in the new one, and
    the place in the old book was written down one file too far.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        async with _a_play_waits(world, options, []) as (service, store, play):
            mark = len(fake.seen)
            step = await _a_page_step_waits(service, store)
            assert await play == PlayAnswer(outcome=PlayOutcome.PLAYING, number="3", name="Kindermusik")
            assert await step == PlayAnswer(outcome=PlayOutcome.STEPPED, number="3", name="Kindermusik")
            assert fake.seen[mark:] == _STEPPED_IN_THE_NEW_BOOK
        assert positions_of(options)["2"] == AT_61_5


@pytest.mark.parametrize(("key", "lands_on"), [(KeyName.NEXT_TRACK, "play 3"), (KeyName.PREV_TRACK, "play 1")])
async def test_a_key_right_after_the_page_s_play_steps_in_the_new_book_while_the_zone_is_busy(
    world: World, tmp_path: Path, key: str, lands_on: str
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs) as (_, _, play):
            mark = len(fake.seen)
            await _tap_key(STUDIO_IP, key)
            await eventually(lambda: _said(logs, "file inside 3: Kindermusik"), "the key was read")
            assert not play.done(), "the control: the zone is still busy"
            await play
            await eventually(lambda: lands_on in fake.seen[mark:], "the key moved one file")
            assert fake.seen[mark:] == [*_STEPPED_IN_THE_NEW_BOOK[:-1], lands_on]


async def test_a_held_key_right_after_the_page_s_play_goes_on_in_the_new_book_while_the_zone_is_busy(
    world: World, tmp_path: Path
) -> None:
    """From the first file of A a hold goes to B, the fourth file; a tap would go to the second."""
    kids = ["A/1.mp3", "A/2.mp3", "A/3.mp3", "B/1.mp3"]
    async with _mpd(status_lines=PLAYING_THE_FIRST, playlists={"kids": kids}) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs) as (_, _, play):
            mark = len(fake.seen)
            await _hold_key(STUDIO_IP, KeyName.NEXT_TRACK, threshold_s=options.hold_threshold_s)
            await eventually(lambda: _said(logs, "directory inside 3: Kindermusik"), "the hold was read")
            assert not play.done(), "the control: the zone is still busy"
            await play
            await eventually(lambda: "play 3" in fake.seen[mark:], "the hold went on to the next directory")
            assert fake.seen[mark:] == [*_STEPPED_IN_THE_NEW_BOOK[:-1], "playlistinfo", "play 3"]


@pytest.mark.parametrize("asked_from", ["the page", "a speaker"])
async def test_the_number_playing_asked_again_while_another_loads_ends_on_it(
    world: World, tmp_path: Path, asked_from: str
) -> None:
    """Backlog rank 331: on channel 2, Play 3, then 2 again before mpd has loaded 3.

    What plays is still 2, so the second wish was answered "already playing it", and 3 went on
    loading and took the house, with 2 booked.
    """
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
            loading = fake.held['load "kids"'] = asyncio.Event()
            mark, fetched = len(fake.seen), len(world.fetches)
            await service.play("3", asked_by=PEER)
            await eventually(lambda: 'load "kids"' in fake.seen[mark:], "mpd is loading the second book")

            if asked_from == "the page":
                answer = await service.play("2", asked_by=PEER)
                assert answer == PlayAnswer(outcome=PlayOutcome.PLAYING, number="2", name="Hoerbuecher")
            else:
                await _press_preset(world.studio, STUDIO_ID, 2)
                await eventually(lambda: _state_of(options).channel == "2", "the number was booked")
            loading.set()

            await eventually(lambda: 'load "books"' in fake.seen[mark:], "mpd was given the first book back")
            await eventually(lambda: len(world.fetches) > fetched, "and its stream was fetched afresh")
            assert _station_name(service) == "Hoerbuecher"
            assert [line for line in fake.seen[mark:] if line.startswith("load ")] == ['load "kids"', 'load "books"']

            # The control: with nothing else under way, the number playing is still no change.
            settled = len(fake.seen)
            await service.play("2", asked_by=PEER)
            assert _said(logs, "dialled 2: already playing it"), logs
            assert fake.seen[settled:] == []


async def test_a_step_that_finds_its_start_loading_waits_for_it_and_steps_in_the_new_book(
    world: World, tmp_path: Path
) -> None:
    """The other order at the lock: the start has MPD before the step asks for it."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _both_wake(world)
            await _press_preset(world.studio, STUDIO_ID, 2)
            await eventually(lambda: _station_name(service) == "Hoerbuecher", "the house is on the first book")
            loading = fake.held['load "kids"'] = asyncio.Event()
            mark = len(fake.seen)
            await service.play("3", asked_by=PEER)
            await eventually(lambda: 'load "kids"' in fake.seen[mark:], "mpd is loading the second book")
            step = asyncio.create_task(service.step(1, asked_by=PEER))
            await eventually(lambda: _said(logs, "stepped +1 file inside 3"), "the step waits for mpd")
            loading.set()
            assert (await step).outcome is PlayOutcome.STEPPED
            assert fake.seen[mark:] == _STEPPED_IN_THE_NEW_BOOK


async def test_a_key_whose_play_is_overtaken_moves_nothing_in_the_book_being_left(world: World, tmp_path: Path) -> None:
    """The key was meant for channel 3, which a later play keeps from ever being loaded."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs) as (service, _, play):
            mark = len(fake.seen)
            await _next()
            await eventually(lambda: _said(logs, "file inside 3: Kindermusik"), "the key was read")
            later = asyncio.create_task(service.play("1", asked_by=PEER))
            answer = await play
            assert answer is not None and answer.outcome is PlayOutcome.OVERTAKEN
            assert not later.done(), "the control: the zone is still busy"
            await later
            await eventually(lambda: _station_name(service) == "One", "the house is on the later number")
            assert fake.seen[mark:] == ["status"], "mpd was asked for the place in the book left, and nothing else"
        assert len([line for line in logs if "mpd holds channel 2, so the step is not carried out" in line]) == 1, logs
        assert positions_of(options)["2"] == AT_61_5


async def test_a_key_right_after_the_page_s_play_of_a_station_leaves_both_alone(world: World, tmp_path: Path) -> None:
    """The key was pressed in the book: it neither steps the rotation from the station nor the book left."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs, number="1") as (_, _, play):
            mark = len(fake.seen)
            await _next()
            await eventually(lambda: _said(logs, "file inside 2: Hoerbuecher"), "the key was read")
            await play
            await eventually(lambda: _said(logs, "channel 2: mpd holds no channel now"), "the step was refused")
            assert fake.seen[mark:] == ["status"], "mpd was asked for the place in the book left, and nothing else"
        assert _state_of(options).channel == "1"
        assert positions_of(options)["2"] == AT_61_5


async def test_a_step_in_a_book_mpd_does_not_have_is_answered_not_ready(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs) as (service, store, _):
            fake.refuse["load"] = "No such playlist"
            mark = len(fake.seen)
            step = await _a_page_step_waits(service, store)
            assert await step == PlayAnswer(outcome=PlayOutcome.NOT_READY, number="3", name="Kindermusik")
            assert not [line for line in fake.seen[mark:] if line.startswith("play ")], "the first book was stepped"
        assert _said(logs, "channel 3: mpd holds no channel now"), logs


async def test_a_step_in_a_book_that_hangs_while_loading_is_answered_not_ready_soon(
    world: World, tmp_path: Path
) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _a_play_waits(world, options, logs) as (service, store, play):
            loading = fake.held['load "kids"'] = asyncio.Event()
            mark = len(fake.seen)
            step = await _a_page_step_waits(service, store)
            try:
                await play
                began = time.monotonic()
                assert (await step).outcome is PlayOutcome.NOT_READY
                took = time.monotonic() - began
                assert not [line for line in fake.seen[mark:] if line.startswith("play ")], "a book was stepped"
            finally:
                loading.set()
        assert took < MPD_LOCK_WAIT_S + 0.5, f"the step held the pass's lock for {took:.1f} s"
        assert _said(logs, "channel 3: mpd is busy, so the step is not carried out"), logs


async def test_a_step_behind_a_hung_mpd_does_not_hold_up_the_switch_off(world: World, tmp_path: Path) -> None:
    """The step waits for MPD under the pass's lock, so every second it waits the switch-off waits too."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            try:
                await _next()
                await eventually(lambda: _said(logs, "stepped +1 file inside 3"), "the step was read")
                _flip(options, on=False)
                began = time.monotonic()
                await eventually(lambda: _said(logs, "standing down: dissolving"), "the stand-down", timeout=30.0)
                took = time.monotonic() - began
            finally:
                released.set()
        # The stand-down's own wait for MPD, and the step's short one before it.
        assert took < MPD_TIMEOUT_S + 2.5, f"the switch-off took {took:.1f} s"
        assert len([line for line in logs if "is busy, so the step is not carried out" in line]) == 1, logs


async def test_the_house_stands_down_without_an_mpd_that_stays_busy(world: World, tmp_path: Path) -> None:
    """Leaving a directory channel asks MPD twice, so one start can hold it longer than the stand-down waits."""
    async with _mpd(status_lines=PLAYING_AT_61_5, directories={"Buch": BOOK_IN_DATABASE_ORDER}) as fake:
        options = _radio_and_directory(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            await _on_the_mpd_channel(world, service)
            await eventually(lambda: any(line.startswith("play ") for line in fake.seen), "the book is playing")
            fake.held["status"], fake.held["playlistinfo"] = asyncio.Event(), asyncio.Event()
            asked = fake.seen.count("status")
            await _press_preset(world.studio, STUDIO_ID, 1)
            await eventually(lambda: fake.seen.count("status") > asked, "the start asked where the book had got to")
            try:
                _flip(options, on=False)
                began = time.monotonic()
                await asyncio.sleep(MPD_TIMEOUT_S - 1.5)
                fake.held["status"].set()  # and it goes on to a question MPD never answers
                await eventually(lambda: _said(logs, "standing down: dissolving"), "the stand-down", timeout=30.0)
                took = time.monotonic() - began
                assert "playlistinfo" in fake.seen, "the control: the start still held mpd"
            finally:
                fake.held["playlistinfo"].set()
        assert took < MPD_TIMEOUT_S + 2.0, f"the switch-off took {took:.1f} s"
        assert _said(logs, "mpd is still busy after 5 s; the house is switched off without it"), logs


async def test_a_page_step_behind_a_hung_mpd_is_answered_not_ready_soon(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        async with _running(options, []) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            try:
                began = time.monotonic()
                answers = await asyncio.gather(*(service.step(1, asked_by=PEER) for _ in range(3)))
                took = time.monotonic() - began
            finally:
                released.set()
        assert [answer.outcome for answer in answers] == [PlayOutcome.NOT_READY] * 3
        assert took < 3.0, f"three steps share one wait, and took {took:.1f} s"


async def test_a_box_switched_on_behind_a_hung_mpd_joins_once_mpd_is_free(world: World, tmp_path: Path) -> None:
    """The pass that takes a box in starts the channel first; it waits for MPD no longer than a step does."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        # No registry read in the test asks for a pass, so the one that takes the box in was owed.
        options = replace(_one_and_two_books(world, tmp_path, fake), registry_poll_s=60.0)
        logs: list[str] = []
        async with _running(options, logs) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            assert await service.all_off(asked_by=PEER)
            await eventually(lambda: service.policy.is_asleep(STUDIO_ID), "the studio went to standby")
            await eventually(lambda: _station_name(service) is None, "nobody is in the zone, so it plays nothing")
            before = len(joins(world.studio))
            woken = time.monotonic()
            await world.studio.notify(now_playing_frame(device_id=STUDIO_ID, source=RADIO))
            await eventually(lambda: _said(logs, "channel 3 waits until mpd is free"), "the pass gave up waiting")
            assert await service.all_off(asked_by=PEER) is False, "the control: it is not in the zone yet"
            assert time.monotonic() - woken < 3.5, "and the pass's lock is free while mpd is not"
            released.set()
            await eventually(lambda: len(joins(world.studio)) > before, "the studio was taken in")
            assert _station_name(service) == "Kindermusik"
            assert len([line for line in logs if "waits until mpd is free" in line]) == 1, "said once, not every pass"


async def test_a_pause_behind_a_hung_mpd_is_quick_and_pauses_mpd_once_it_is_free(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            began = time.monotonic()
            assert await service.pause(asked_by=PEER)
            took = time.monotonic() - began
            assert took < 3.5, f"the pause took {took:.1f} s"
            assert "pause 1" not in fake.seen
            released.set()
            await eventually(lambda: "pause 1" in fake.seen, "mpd was paused once it was free")
            assert await service.pause(asked_by=PEER) is False, "the control: the house is paused"


async def test_a_pause_over_before_mpd_is_free_never_pauses_mpd(world: World, tmp_path: Path) -> None:
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            assert await service.pause(asked_by=PEER)
            await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=6))  # no channel start
            await eventually(lambda: _said(logs, "the pause is over"), "a hand ended the pause")
            released.set()
            await eventually(lambda: _station_name(service) == "Kindermusik", "the house is on the second book")
            await asyncio.sleep(0.5)
            assert "pause 1" not in fake.seen, "a house that plays was paused by the pause before it"


async def test_a_pause_over_while_mpd_is_being_paused_has_mpd_play_on(world: World, tmp_path: Path) -> None:
    """The late pause does not hold the pass's lock, so the pause can end before MPD has answered it."""
    async with _mpd(status_lines=PLAYING_AT_61_5) as fake:
        options = _one_and_two_books(world, tmp_path, fake)
        logs: list[str] = []
        async with _running(options, logs) as service:
            released = await _hang_mpd_in_a_channel_start(world, service, fake)
            assert await service.pause(asked_by=PEER)
            fake.held["pause 1"] = asyncio.Event()
            released.set()
            await eventually(lambda: "pause 1" in fake.seen, "mpd was asked to pause once it was free")
            await world.studio.notify(volume_frame(device_id=STUDIO_ID, level=6))  # no channel start
            await eventually(lambda: _said(logs, "the pause is over"), "a hand ended the pause")
            fake.held["pause 1"].set()
            await eventually(
                lambda: any(line.startswith(("play ", "seek ")) for line in _from(fake.seen, "pause 1")),
                "mpd plays on",
            )


async def test_an_idle_time_of_zero_never_switches_anybody_off(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), idle_off_min=0.0)
    _one_and_twelve(world, options)
    async with _running(options, []) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)
        await asyncio.sleep(1.5)
        assert len(_slaves(service)) == 2


async def test_an_idle_time_set_during_a_pause_holds_for_that_pause(world: World, tmp_path: Path) -> None:
    """Changed on the page or with ``prefs set`` while the house stands paused, and taken in without a restart."""
    options = replace(_options(world, tmp_path), idle_off_min=20.0)
    _one_and_twelve(world, options)
    async with _running(options, [], idle_minute_s=_SHORT_MINUTE_S) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)
        await service.store.set_preferences({PreferenceName.IDLE: 1.0}, source=PreferenceSource.APP)
        await eventually(lambda: _slaves(service) == (), "both were released", timeout=8.0)


async def test_an_idle_time_set_to_never_during_a_pause_keeps_the_speakers_on(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), idle_off_min=5.0)
    _one_and_twelve(world, options)
    async with _running(options, [], idle_minute_s=_SHORT_MINUTE_S) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)
        await service.store.set_preferences({PreferenceName.IDLE: 0.0}, source=PreferenceSource.APP)
        await asyncio.sleep(4.5)
        assert len(_slaves(service)) == 2


async def _up(logs: list[str]) -> None:
    """Wait until the service has read its database, before which there is no page to ask from."""
    await eventually(lambda: any(line.startswith("switch: ") for line in logs), "the service is up")


def _setting(settings: HouseSettings, name: PreferenceName) -> HouseSetting:
    return next(setting for setting in settings.settings if setting.name is name)


async def test_the_page_reads_every_preference_with_its_default_and_who_set_it(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), idle_off_min=30.0, mpd_rewind_s=20.0)
    _set_preference(options, PreferenceName.REWIND, 5.0)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _up(logs)
        settings = service.settings()
    assert [setting.name for setting in settings.settings] == list(PreferenceName)
    rewind, idle = _setting(settings, PreferenceName.REWIND), _setting(settings, PreferenceName.IDLE)
    assert (rewind.value, rewind.default, rewind.set_by) == (5.0, 20.0, PreferenceSource.CLI)
    assert (idle.value, idle.default, idle.set_by) == (30.0, 30.0, None)


async def test_a_setting_made_on_the_page_holds_at_once_and_after_a_restart(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), switch_poll_s=30.0)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _up(logs)
        settings = await service.set_setting(PreferenceName.IDLE, 45, asked_by=PEER)
        idle = _setting(settings, PreferenceName.IDLE)
        assert (idle.value, idle.set_by) == (45.0, PreferenceSource.APP)
        assert service.settings() == settings, "the service runs on it without waiting for the poll, 30 s off"
    assert any(f"page: {PEER} set membership.idle_off_min" in line for line in logs)
    logs.clear()
    async with _running(options, logs) as service:
        await _up(logs)
        assert _setting(service.settings(), PreferenceName.IDLE).value == 45.0


async def test_a_setting_put_back_on_the_page_is_the_configured_one_again(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), switch_poll_s=30.0, fade_s=0.0)
    _set_preference(options, PreferenceName.FADE, 2.0)
    logs: list[str] = []
    async with _running(options, logs) as service:
        await _up(logs)
        assert _setting(service.settings(), PreferenceName.FADE).value == 2.0, "the control: the row held"
        fade = _setting(await service.reset_setting(PreferenceName.FADE, asked_by=PEER), PreferenceName.FADE)
        assert (fade.value, fade.set_by) == (0.0, None)
        again = await service.reset_setting(PreferenceName.FADE, asked_by=PEER)
        assert _setting(again, PreferenceName.FADE) == fade, "putting back what is not set changes nothing"
    assert sum("put volume.fade_s back" in line for line in logs) == 1


async def test_a_setting_the_rule_refuses_is_not_stored(world: World, tmp_path: Path) -> None:
    options = _options(world, tmp_path)
    async with _running(options, []) as service:
        before = service.settings()
        with pytest.raises(PreferenceRefusedError):
            await service.set_setting(PreferenceName.FADE, 60, asked_by=PEER)
        assert service.settings() == before
    store = _store_of(options)
    try:
        assert store.load_preferences() == ()
    finally:
        store.close()


async def test_a_setting_the_database_does_not_take_in_time_is_answered_busy_within_the_bound(
    world: World, tmp_path: Path
) -> None:
    logs: list[str] = []
    async with _running_on_a_slow_store(_options(world, tmp_path), logs, stall_s=0.0) as (service, store):
        await _up(logs)
        held = threading.Event()
        store.gates["set_preferences"] = held
        try:
            asked = asyncio.create_task(service.set_setting(PreferenceName.IDLE, 45, asked_by=PEER))
            done, _ = await asyncio.wait({asked}, timeout=PAGE_READ_BOUND_S + 1.0)
            assert asked in done, "the page is answered within the bound, the database or not"
            assert isinstance(asked.exception(), TimeoutError)
        finally:
            held.set()


async def test_an_idle_time_set_to_never_just_before_it_runs_out_keeps_the_speakers_on(
    world: World, tmp_path: Path
) -> None:
    """Set while the watch sleeps on its look; the look after it must read the new time, not the old.

    The look is a quarter of the idle time, so the change at 2.9 of 3 seconds lands inside the sleep
    that ends at the switch-off in most runs, and never makes a correct watch switch anybody off.
    """
    options = replace(_options(world, tmp_path), idle_off_min=5.0)
    _one_and_twelve(world, options)
    async with _running(options, [], idle_minute_s=_SHORT_MINUTE_S) as service:
        await _playing_twelve(world, service)
        assert await service.pause(asked_by=PEER)
        await asyncio.sleep(2.9)
        await service.set_setting(PreferenceName.IDLE, 0, asked_by=PEER)
        await asyncio.sleep(1.5)
        assert len(_slaves(service)) == 2


async def test_the_page_lets_a_console_into_the_house_and_out_again(world: World, tmp_path: Path) -> None:
    options = replace(_options(world, tmp_path), registry_poll_s=30.0, switch_poll_s=30.0)
    async with _running(options, []) as service:
        await eventually(lambda: bool(service.settings().consoles), "the registry named the console")
        consoles = service.settings().consoles
        assert [(one.device_id, one.allowed) for one in consoles] == [(CONSOLE_ID, False)], "the console alone"
        settings = await service.set_setting(PreferenceName.CONSOLES, [CONSOLE_ID], asked_by=PEER)
        assert [known.allowed for known in settings.consoles] == [True]
        async with asyncio.timeout(10.0):  # far under the registry poll, which would let it in too
            while CONSOLE_ID in {line.device_id for line in (await service.page_status()).speakers if line.protected}:
                await asyncio.sleep(0.01)
        settings = await service.set_setting(PreferenceName.CONSOLES, [], asked_by=PEER)
        assert [known.allowed for known in settings.consoles] == [False], "listed still, and out"
