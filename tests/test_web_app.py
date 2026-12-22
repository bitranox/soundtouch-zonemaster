"""The page's HTTP face: who may ask, what each route answers, and what it refuses."""

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
from lib_cli_exit_tools import SigIntInterrupt, SigTermInterrupt

from soundtouch_zonemaster import __init__conf__
from soundtouch_zonemaster.adapters.web.app import build_app
from soundtouch_zonemaster.adapters.web.budget import (
    HOUSE_UP_BURST,
    HOUSE_UP_PER_S,
    MAX_PEERS,
    VOLUME_BURST,
    VOLUME_PER_S,
    PeerBudgets,
)
from soundtouch_zonemaster.adapters.web.guard import MAX_BODY_BYTES
from soundtouch_zonemaster.adapters.web.lines import MAX_REFUSED_PEERS, OncePer
from soundtouch_zonemaster.adapters.web.models import status_json
from soundtouch_zonemaster.adapters.web.static import STATIC_ROOT, StaticBundle
from soundtouch_zonemaster.adapters.web.stops import is_a_stop
from soundtouch_zonemaster.application.errors import DialsBusyError
from soundtouch_zonemaster.domain.browse import (
    Facet,
    NowOn,
    PageStatus,
    PlayAnswer,
    PlayOutcome,
    SearchHit,
    ShelfFilter,
    ShelfPage,
    ShelfRow,
    ShelfSummary,
    SpeakerLine,
    SpeakerMode,
    SpeakerPower,
    SpeakerRefusal,
    SpeakerRefusedError,
    SpeakerState,
    WaitReason,
)
from soundtouch_zonemaster.domain.channellist import Channel
from soundtouch_zonemaster.domain.enums import ChannelKind
from soundtouch_zonemaster.domain.favourites import Favourite, FavouriteRefusal, FavouriteRefusedError, FavouriteRow
from soundtouch_zonemaster.domain.housesettings import HouseConsole, HouseSetting, HouseSettings
from soundtouch_zonemaster.domain.housevolume import MAX_PAGE_STEP
from soundtouch_zonemaster.domain.library import (
    MAX_NUMBER_DIGITS,
    LibraryStation,
    LibraryStatus,
    Shelf,
    ShelfKind,
    StationStatus,
)
from soundtouch_zonemaster.domain.preferences import PreferenceName, PreferenceSource, checked
from soundtouch_zonemaster.domain.webaccess import AllowedSubnets, PageAddress

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from starlette.types import Message, Scope

    from soundtouch_zonemaster.adapters.web.guard import PageGuard

ROCK = Shelf(kind=ShelfKind.STYLE, key="11")
AUSTRIA = Shelf(kind=ShelfKind.COUNTRY, key="11")
STATION_ID = "00000000-0000-0000-0000-000000000001"
STATION = LibraryStation(
    id=STATION_ID, name="First <b>FM</b>", url="http://stream1.example.org/", country="AT", status=StationStatus.ACTIVE
)
ROOM5_ID = "AABBCC0000A5"
INSIDE = ("192.0.2.5", 50000)
SITE = PageAddress(host="192.0.2.1", port=8400, names=("radio.example.org",))


@dataclass
class FakeHouse:
    """A HouseFace with fixed answers, recording what the page asked."""

    asked: list[str] = field(default_factory=list[str])
    favourites_kept: list[Favourite] = field(default_factory=list[Favourite])
    search_gate: asyncio.Event | None = None
    fail_with: BaseException | None = None
    channels: tuple[Channel, ...] = ()
    played: PlayAnswer | None = None
    """What a play answers; None, as the house answers a number nothing has."""
    heard: bool = True
    """Whether a speaker is in multiroom, which a volume step asks."""
    speaker_refusal: SpeakerRefusal | None = None
    """What every speaker request is refused with; None answers it."""

    async def page_status(self) -> PageStatus:
        self._ask("status")
        return PageStatus(
            library=None,
            house_on=True,
            paused=False,
            now=NowOn(None, None, None, None),
            speakers=(),
            volume=None,
            volume_step=2,
            play_bound_s=20.0,
        )

    async def shelves(self) -> tuple[ShelfSummary, ...]:
        self._ask("shelves")
        return (
            ShelfSummary(shelf=ROCK, number="211", name="Rock", stations=1),
            ShelfSummary(shelf=AUSTRIA, number="311", name="AT", stations=2),
        )

    async def shelf_page(self, shelf: Shelf, *, only: ShelfFilter, after: int) -> ShelfPage | None:
        self._ask(f"shelf {shelf.kind.value}{shelf.key} {only.country} {only.style} {after}")
        if shelf != ROCK:
            return None
        summary = ShelfSummary(shelf=ROCK, number="211", name="Rock", stations=1)
        row = ShelfRow(number="21111", short="2111", station=STATION)
        return ShelfPage(summary=summary, only=only, total=1, facets=(Facet("AT", 1),), rows=(row,), next_after=None)

    async def search(self, folded: str) -> tuple[SearchHit, ...]:
        self._ask(f"search {folded}")
        if self.search_gate is not None:
            await self.search_gate.wait()
        return (SearchHit(number="21111", station=STATION, shelf=ROCK),)

    def house_channels(self) -> tuple[Channel, ...]:
        return self.channels

    async def favourites(self) -> tuple[FavouriteRow, ...]:
        return tuple(
            FavouriteRow(favourite=f, number="21111", name=STATION.name, active=True) for f in self.favourites_kept
        )

    async def add_favourite(self, favourite: Favourite) -> None:
        self._ask("add")
        if favourite.shelf != ROCK:
            raise FavouriteRefusedError(FavouriteRefusal.NOT_ON_THE_SHELF, favourite)
        if favourite not in self.favourites_kept:
            self.favourites_kept.append(favourite)

    async def remove_favourite(self, favourite: Favourite) -> None:
        if favourite in self.favourites_kept:
            self.favourites_kept.remove(favourite)

    async def play(self, number: str, *, asked_by: str) -> PlayAnswer | None:
        self._ask(f"play {number} {asked_by}")
        return self.played

    async def step(self, steps: int, *, asked_by: str) -> PlayAnswer:
        self._ask(f"step {steps:+d} {asked_by}")
        return PlayAnswer(outcome=PlayOutcome.NOWHERE, number="12", name="Twelve")

    async def pause(self, *, asked_by: str) -> bool:
        self._ask(f"pause {asked_by}")
        return True

    async def all_off(self, *, asked_by: str) -> bool:
        self._ask(f"off {asked_by}")
        return False

    def turn(self, step: int, *, asked_by: str) -> bool:
        self._ask(f"turn {step:+d} {asked_by}")
        return self.heard

    async def speaker_power(self, device_id: str, *, on: bool, asked_by: str) -> bool:
        self._speaker(f"power {device_id} {on} {asked_by}", device_id)
        return on

    async def speaker_mode(self, device_id: str, *, mode: SpeakerMode, asked_by: str) -> bool:
        self._speaker(f"mode {device_id} {mode.value} {asked_by}", device_id)
        return False

    def speaker_turn(self, device_id: str, step: int, *, asked_by: str) -> None:
        self._speaker(f"speaker turn {device_id} {step:+d} {asked_by}", device_id)

    def settings(self) -> HouseSettings:
        self._ask("settings")
        return HouseSettings(
            settings=(
                HouseSetting(name=PreferenceName.IDLE, value=45.0, default=30.0, set_by=PreferenceSource.APP),
                HouseSetting(name=PreferenceName.CONSOLES, value=(ROOM5_ID,), default=(), set_by=None),
            ),
            consoles=(HouseConsole(device_id=ROOM5_ID, name="Room5", allowed=True),),
        )

    async def set_setting(self, name: PreferenceName, value: object, *, asked_by: str) -> HouseSettings:
        self._ask(f"set {name} {checked(name, value)} {asked_by}")
        return self.settings()

    async def reset_setting(self, name: PreferenceName, *, asked_by: str) -> HouseSettings:
        self._ask(f"reset {name} {asked_by}")
        return self.settings()

    def _speaker(self, what: str, device_id: str) -> None:
        self._ask(what)
        if self.speaker_refusal is not None:
            raise SpeakerRefusedError(self.speaker_refusal, device_id)

    def _ask(self, what: str) -> None:
        self.asked.append(what)
        if self.fail_with is not None:
            raise self.fail_with


def _app(house: FakeHouse, logs: list[str]) -> PageGuard:
    access = AllowedSubnets.parse(["192.0.2.0/24"])
    bundle = StaticBundle.load(STATIC_ROOT)
    return build_app(house=house, access=access, address=SITE, bundle=bundle, log=lambda _kind, text: logs.append(text))


def _client(house: FakeHouse, *, peer: tuple[str, int] = INSIDE, logs: list[str] | None = None) -> httpx.AsyncClient:
    app = _app(house, [] if logs is None else logs)
    # The base URL is the page's own address: httpx sends it as the Host header the guard checks.
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=peer), base_url="http://192.0.2.1:8400")


async def test_an_allowed_peer_gets_the_page_with_its_security_headers() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/html")
    assert "default-src 'self'" in answer.headers["content-security-policy"]
    assert answer.headers["x-content-type-options"] == "nosniff"
    assert answer.headers["referrer-policy"] == "no-referrer"


@pytest.mark.parametrize("peer", [("198.51.100.7", 1), ("127.0.0.1", 1), ("testclient", 1)])
async def test_a_peer_outside_the_subnets_is_refused_before_any_route(peer: tuple[str, int]) -> None:
    house = FakeHouse()
    async with _client(house, peer=peer) as client:
        answers = [await client.get(path) for path in ("/", "/api/v1/status", "/static/app.css", "/nope")]
    assert {answer.status_code for answer in answers} == {403}
    assert answers[1].json() == {"ok": False, "error": "forbidden"}
    assert house.asked == []


async def test_a_refused_peer_is_told_to_close_and_named_in_the_log_once() -> None:
    logs: list[str] = []
    async with _client(FakeHouse(), peer=("198.51.100.7", 1), logs=logs) as client:
        answers = [await client.get("/api/v1/status") for _ in range(3)]
    assert {answer.headers["connection"] for answer in answers} == {"close"}
    assert logs == ["page: refused 198.51.100.7, outside web.allowed_subnets"]


async def test_refused_peers_past_the_cap_are_not_named() -> None:
    logs: list[str] = []
    app = _app(FakeHouse(), logs)
    for n in range(MAX_REFUSED_PEERS + 5):
        transport = httpx.ASGITransport(app=app, client=(f"198.51.100.{n}", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.1:8400") as client:
            await client.get("/")
    assert len(logs) == MAX_REFUSED_PEERS + 1
    assert logs[-1] == "page: further refused peers not logged"
    assert logs[0] == "page: refused 198.51.100.0, outside web.allowed_subnets"


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8400", "192.0.2.1:8401", "radio.example.org.evil"])
async def test_an_allowed_peer_naming_another_host_is_misdirected(host: str) -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get("/api/v1/status", headers={"Host": host})
    assert (answer.status_code, answer.json()) == (421, {"ok": False, "error": "misdirected"})
    assert answer.headers["connection"] == "close"
    assert house.asked == []


@pytest.mark.parametrize("host", ["192.0.2.1", "192.0.2.1:8400", "radio.example.org", "RADIO.example.org:8400"])
async def test_the_page_answers_to_its_address_and_its_configured_names(host: str) -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/status", headers={"Host": host})
    assert answer.status_code == 200


@pytest.mark.parametrize("hosts", [[], [b"192.0.2.1", b"192.0.2.1"]])
async def test_a_request_without_exactly_one_host_is_misdirected(hosts: list[bytes]) -> None:
    # httpx always sends one Host header, so this request is built as the ASGI scope uvicorn would hand over.
    sent: list[Message] = []
    headers = [(b"host", host) for host in hosts]
    scope: Scope = {"type": "http", "method": "GET", "path": "/", "headers": headers, "client": INSIDE}

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(message)

    await _app(FakeHouse(), [])(scope, receive, send)
    assert sent[0]["status"] == 421


async def test_a_forwarded_header_never_lets_a_refused_peer_in() -> None:
    async with _client(FakeHouse(), peer=("198.51.100.7", 1)) as client:
        answer = await client.get("/api/v1/status", headers={"X-Forwarded-For": "192.0.2.5", "X-Real-IP": "192.0.2.5"})
    assert answer.status_code == 403


async def test_a_shelf_page_reaches_the_house_with_its_filter_and_answers_json() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get("/api/v1/shelves/style/11", params={"only": "AT", "after": "0"})
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    body = answer.json()
    assert body["rows"][0] == {
        "number": "21111",
        "short": "2111",
        "station": STATION_ID,
        "name": "First <b>FM</b>",
        "country": "AT",
    }
    assert body["facets"] == [{"value": "AT", "stations": 1}]
    # The shelf object carries kind and key like every other shelf on the wire, so a row's heart
    # names the shelf being shown without the page keeping the URL it asked by.
    assert body["shelf"] == {"kind": "style", "key": "11", "number": "211", "name": "Rock", "stations": 1}
    assert house.asked == ["shelf 211 AT None 0"]


async def test_a_country_shelf_is_narrowed_by_a_style() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get("/api/v1/shelves/country/11", params={"only": "12"})
    assert (answer.status_code, house.asked) == (404, ["shelf 311 None 12 0"])


async def test_the_shelf_tiles_are_grouped_into_styles_and_countries() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/shelves")
    assert answer.json() == {
        "styles": [{"kind": "style", "key": "11", "number": "211", "name": "Rock", "stations": 1}],
        "countries": [{"kind": "country", "key": "11", "number": "311", "name": "AT", "stations": 2, "code": "AT"}],
    }


async def test_the_house_channels_are_listed_by_number_name_and_kind() -> None:
    channel = Channel(number="12", name="Room1 radio", kind=ChannelKind.RADIO, url="http://radio.example.org/")
    async with _client(FakeHouse(channels=(channel,))) as client:
        answer = await client.get("/api/v1/channels")
    assert answer.json() == {"channels": [{"number": "12", "name": "Room1 radio", "kind": "radio"}]}


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/shelves/genre/11",
        "/api/v1/shelves/style/17",
        "/api/v1/shelves/style/11?only=at",
        "/api/v1/shelves/style/11?only=12",
        "/api/v1/shelves/country/11?only=AT",
        "/api/v1/shelves/style/11?after=-1",
        "/api/v1/shelves/style/11?after=100001",
        "/api/v1/shelves/style/11?after=1e3",
    ],
)
async def test_a_shelf_request_the_page_never_sends_is_refused(path: str) -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get(path)
    assert (answer.status_code, answer.json()) == (400, {"ok": False, "error": "refused"})
    assert house.asked == []


async def test_an_unknown_api_path_is_not_found() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/nope")
    assert answer.status_code == 404


async def test_a_shelf_nobody_numbered_is_not_found() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/shelves/country/66")
    assert (answer.status_code, answer.json()["error"]) == (404, "not_found")


async def test_a_search_is_folded_before_it_reaches_the_house() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get("/api/v1/search", params={"q": "  JAZZ "})
    assert answer.json()["hits"][0]["number"] == "21111"
    assert answer.json()["hits"][0]["shelf"] == {"kind": "style", "key": "11"}
    assert house.asked == ["search jazz"]


@pytest.mark.parametrize("query", ["x" * 65, "a" + chr(0) + "b"])
async def test_a_search_the_page_never_sends_is_refused(query: str) -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/search", params={"q": query})
    assert answer.status_code == 400


async def test_an_empty_search_finds_nothing_without_asking_the_house() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.get("/api/v1/search", params={"q": "   "})
    assert (answer.json(), house.asked) == ({"hits": []}, [])


async def test_a_second_search_while_one_runs_is_told_busy() -> None:
    gate = asyncio.Event()
    house = FakeHouse(search_gate=gate)
    async with _client(house) as client:
        first = asyncio.create_task(client.get("/api/v1/search", params={"q": "a"}))
        async with asyncio.timeout(5):
            while house.asked != ["search a"]:
                await asyncio.sleep(0)
        # Bounded: without the lock check the second search waits on the gate too, and the test
        # must FAIL on that (TimeoutError) rather than hang the run.
        second = await asyncio.wait_for(client.get("/api/v1/search", params={"q": "b"}), 5)
        gate.set()
        assert (await first).status_code == 200
    assert (second.status_code, second.json()["error"]) == (429, "busy")


async def test_favourites_are_added_once_listed_and_removed() -> None:
    house = FakeHouse()
    path = f"/api/v1/favourites/{STATION_ID}/style/11"
    async with _client(house) as client:
        assert (await client.put(path)).status_code == 204
        assert (await client.put(path)).status_code == 204
        listed = (await client.get("/api/v1/favourites")).json()["favourites"]
        assert (await client.delete(path)).status_code == 204
        assert (await client.delete(path)).status_code == 204
    shelf = {"kind": "style", "key": "11"}
    assert listed == [{"station": STATION_ID, "shelf": shelf, "number": "21111", "name": STATION.name, "active": True}]
    assert house.favourites_kept == []


async def test_a_favourite_on_a_shelf_without_the_station_is_refused_by_code() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.put(f"/api/v1/favourites/{STATION_ID}/style/12")
    assert (answer.status_code, answer.json()) == (404, {"ok": False, "error": "not_on_the_shelf"})


@pytest.mark.parametrize(
    "station",
    [
        "00000000-0000-0000-0000-00000000000G",
        "ABCDEF00-0000-0000-0000-000000000001",
        "x" * 40,
        # One character past a valid id: match() accepts it, only fullmatch() refuses it.
        STATION_ID + "0",
    ],
)
async def test_a_favourite_id_that_is_no_station_id_is_refused(station: str) -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.put(f"/api/v1/favourites/{station}/style/11")
    assert answer.status_code == 400


@pytest.mark.parametrize(("failure", "code"), [(TimeoutError(), 503), (RuntimeError("db at 192.0.2.9 gone"), 503)])
async def test_a_house_that_cannot_answer_is_unavailable_and_says_no_more(failure: BaseException, code: int) -> None:
    async with _client(FakeHouse(fail_with=failure)) as client:
        answer = await client.get("/api/v1/shelves")
    assert answer.status_code == code
    assert answer.json()["error"] in {"busy", "unavailable"}
    assert "192.0.2.9" not in answer.text


async def test_a_play_is_answered_with_what_came_of_it() -> None:
    played = PlayAnswer(
        outcome=PlayOutcome.PLAYING, number="21112", name="Second <b>FM</b>", instead=True, switched_on=True
    )
    house = FakeHouse(played=played)
    async with _client(house) as client:
        answer = await client.post("/api/v1/play", json={"number": "2111"})
    assert answer.status_code == 200
    assert answer.headers["cache-control"] == "no-store"
    assert answer.json() == {
        "outcome": "playing",
        "number": "21112",
        "name": "Second <b>FM</b>",
        "instead": True,
        "switched_on": True,
        "waiting_for": None,
    }
    assert house.asked == [f"play 2111 {INSIDE[0]}"], "the browser's address goes with it, for the log"


@pytest.mark.parametrize("reason", list(WaitReason))
async def test_a_waiting_play_says_why_nobody_hears_it(reason: WaitReason) -> None:
    """Backlog [273]: a held zone port is no "switch a speaker on"; the page needs to tell the two apart."""
    house = FakeHouse(played=PlayAnswer(outcome=PlayOutcome.WAITING, number="12", name="Twelve", waiting_for=reason))
    async with _client(house) as client:
        answer = await client.post("/api/v1/play", json={"number": "12"})
    assert (answer.json()["outcome"], answer.json()["waiting_for"]) == ("waiting", reason.value)


async def test_a_number_nothing_has_is_no_such_number() -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.post("/api/v1/play", json={"number": "9" * MAX_NUMBER_DIGITS})
    assert answer.status_code == 404
    assert answer.json() == {"ok": False, "error": "no_such_number"}


SETTINGS = {
    "settings": {
        "membership.idle_off_min": {"value": 45.0, "default": 30.0, "set_by": "app"},
        "membership.consoles_allowed": {"value": [ROOM5_ID], "default": [], "set_by": None},
    },
    "consoles": [{"id": ROOM5_ID, "name": "Room5", "allowed": True}],
    "version": __init__conf__.version,
}


async def test_the_settings_answer_names_the_release_that_runs() -> None:
    """Backlog [316]: the settings page shows which version the house runs, read from the package itself."""
    async with _client(FakeHouse()) as client:
        said = (await client.get("/api/v1/settings")).json().get("version")
    assert said == __init__conf__.version
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", str(said)), said


async def test_the_settings_are_read_set_and_put_back_and_each_answer_carries_them_all() -> None:
    house = FakeHouse()
    idle, consoles = "/api/v1/settings/membership.idle_off_min", "/api/v1/settings/membership.consoles_allowed"
    async with _client(house) as client:
        answers = [
            await client.get("/api/v1/settings"),
            await client.put(idle, json={"value": 45}),
            await client.put(consoles, json={"value": [ROOM5_ID]}),
            await client.delete(idle),
        ]
    assert [(answer.status_code, answer.json()) for answer in answers] == [(200, SETTINGS)] * 4
    assert [asked for asked in house.asked if asked != "settings"] == [
        f"set membership.idle_off_min 45.0 {INSIDE[0]}",
        f"set membership.consoles_allowed ('{ROOM5_ID}',) {INSIDE[0]}",
        f"reset membership.idle_off_min {INSIDE[0]}",
    ]


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("membership.idle_off_min", '{"value": -1}'),
        ("membership.idle_off_min", '{"value": "45"}'),
        ("membership.idle_off_min", '{"value": true}'),
        ("membership.idle_off_min", '{"value": NaN}'),
        ("membership.idle_off_min", '{"value": 1e400}'),
        ("membership.idle_off_min", '{"value": null}'),
        ("membership.idle_off_min", "{}"),
        ("membership.idle_off_min", '{"value": 45, "name": "volume.fade_s"}'),
        ("membership.idle_off_min", '{"value": ["AABBCC0000A5"]}'),
        ("membership.consoles_allowed", '{"value": 1}'),
        ("membership.consoles_allowed", '{"value": ["no speaker"]}'),
        ("database.url", '{"value": 1}'),
    ],
)
async def test_a_setting_nothing_can_hold_is_refused_and_says_nothing_of_why(name: str, body: str) -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.put(
            f"/api/v1/settings/{name}", content=body, headers={"content-type": "application/json"}
        )
    assert (answer.status_code, answer.json()) == (400, {"ok": False, "error": "refused"})
    assert house.asked == []


async def test_putting_back_what_is_no_setting_is_refused() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.delete("/api/v1/settings/database.url")
    assert (answer.status_code, house.asked) == (400, [])


async def test_a_step_a_pause_an_off_and_a_volume_step_reach_the_house() -> None:
    house = FakeHouse()
    async with _client(house) as client:
        stepped = [await client.post("/api/v1/step", json={"steps": steps}) for steps in (1, -1)]
        paused = await client.post("/api/v1/pause", json={})
        off = await client.post("/api/v1/off", json={})
        turned = [await client.post("/api/v1/volume", json={"step": step}) for step in (-10, 10)]
    assert [answer.json()["outcome"] for answer in stepped] == ["nowhere", "nowhere"]
    assert (paused.json(), off.json()) == ({"changed": True}, {"changed": False}), "each says what the house said"
    assert [answer.status_code for answer in turned] == [204, 204]
    peer = INSIDE[0]
    assert house.asked == [
        f"step +1 {peer}",
        f"step -1 {peer}",
        f"pause {peer}",
        f"off {peer}",
        f"turn -10 {peer}",
        f"turn +10 {peer}",
    ]


async def test_the_house_switch_is_no_route_of_the_page() -> None:
    """The switch is the operator's (the ``switch`` command): the page can only pause, or switch its speakers off."""
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.post("/api/v1/switch", json={"on": False})
    assert (answer.status_code, house.asked) == (404, [])


async def test_a_volume_step_nobody_would_hear_is_refused_by_code() -> None:
    async with _client(FakeHouse(heard=False)) as client:
        answer = await client.post("/api/v1/volume", json={"step": 2})
    assert answer.status_code == 409
    assert answer.json() == {"ok": False, "error": "nobody"}


class _Clock:
    """A monotonic clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


PAGE_CLIMB_S = 0.3
"""The page's own wait between two steps up: ``CLIMB_MS`` in static/js/volume.js, whose ``MAX_STEP``
is ``MAX_PAGE_STEP``. Python cannot import the script, so this one number mirrors it by hand."""


def test_the_volume_budget_lets_a_climb_of_the_page_s_own_bar_through_and_no_faster() -> None:
    """Up costs its size and down costs 1; what is spent comes back at ``VOLUME_PER_S``."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    assert [budgets.spend("a", MAX_PAGE_STEP) for _ in range(3)] == [True] * 3
    assert budgets.spend("a", -MAX_PAGE_STEP), "a step down costs 1, not its size"
    assert not budgets.spend("a", MAX_PAGE_STEP), "9 left: a burst is four of the largest step at most"
    clock.now += PAGE_CLIMB_S
    assert [budgets.spend("a", MAX_PAGE_STEP) for _ in range(3)] == [True, True, False], "0.3 s brought 12 back"
    clock.now += 10.0
    assert [budgets.spend("a", 1) for _ in range(int(VOLUME_BURST))] == [True] * int(VOLUME_BURST), "it fills"
    assert not budgets.spend("a", 1), "and no further, however long it waited"
    clock.now -= 5.0
    assert not budgets.spend("a", 1), "a clock that went back gives nothing back"
    assert VOLUME_PER_S > MAX_PAGE_STEP / PAGE_CLIMB_S, "the page's own climb never meets the bound"


def test_two_browsers_climbing_at_the_page_s_own_rate_are_never_refused() -> None:
    """Two phones, or a house bar beside a speaker bar on two pages, each climb within their own budget."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    paid: list[bool] = []
    for _ in range(40):  # 12 s of both climbing at once
        paid += [budgets.spend("192.0.2.5", MAX_PAGE_STEP), budgets.spend("192.0.2.6", MAX_PAGE_STEP)]
        clock.now += PAGE_CLIMB_S
    assert paid == [True] * 80


def test_one_browser_over_the_rate_is_refused_while_another_is_not() -> None:
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    flood = [budgets.spend("192.0.2.5", MAX_PAGE_STEP) for _ in range(20)]
    assert flood.count(False) == 16, "four of the largest step, then busy"
    assert budgets.spend("192.0.2.6", MAX_PAGE_STEP), "the other browser still has its whole burst"
    assert not budgets.spend("192.0.2.5", MAX_PAGE_STEP), "the flooding one is still busy"


def _spend_to_nothing(budgets: PeerBudgets, peer: str) -> None:
    """Empty ``peer``'s bucket by steps down, which leave the house's bucket alone."""
    for _ in range(int(VOLUME_BURST)):
        budgets.spend(peer, -1)


def _steps_down_left(budgets: PeerBudgets, peer: str) -> int:
    """How many steps down ``peer`` may still take now (each costs 1)."""
    taken = 0
    while budgets.spend(peer, -1):
        taken += 1
    return taken


def test_the_budgets_track_no_more_than_max_peers_and_push_out_the_least_recently_seen() -> None:
    """Memory stays bounded however many addresses ask; the least recently seen bucket goes first."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    for n in range(MAX_PEERS):
        _spend_to_nothing(budgets, f"peer{n}")
    clock.now += 0.25  # every one has 10 again
    assert budgets.spend("peer0", -1), "peer0 has 9 left and is now the most recently seen"
    assert _steps_down_left(budgets, "newcomer") == 10, "it pushed out peer1 (10 left), not peer0 (9)"
    assert len(budgets) == MAX_PEERS
    for n in range(MAX_PEERS, 3 * MAX_PEERS):
        budgets.spend(f"peer{n}", -1)
        assert len(budgets) <= MAX_PEERS


def test_a_bucket_filled_again_is_dropped_before_a_spent_one() -> None:
    """A full bucket is what a new browser gets anyway, so dropping it first takes nothing from anyone."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    _spend_to_nothing(budgets, "peer0")  # the least recently seen, and spent
    budgets.spend("refilled", -1)
    for n in range(1, MAX_PEERS - 1):
        _spend_to_nothing(budgets, f"peer{n}")
    clock.now += 0.25  # "refilled" is full again; every spent one has 10
    assert _steps_down_left(budgets, "newcomer") == int(VOLUME_BURST), "the full bucket went, not peer0's"
    assert len(budgets) == MAX_PEERS


def test_many_browsers_together_cannot_raise_the_house_past_its_own_bound() -> None:
    """A host with many addresses (or one forcing evictions) gets a burst per address, never past the house's."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    admitted = 0
    for second in range(50):  # 5 s, 40 new addresses every 0.1 s, each with a whole burst of its own
        addresses = (f"2001:db8:0:1:0:0:{second:x}:{n:x}" for n in range(40))  # all of one /64
        admitted += sum(budgets.spend(address, MAX_PAGE_STEP) for address in addresses)
        clock.now += 0.1
    raised = admitted * MAX_PAGE_STEP
    assert raised <= HOUSE_UP_BURST + HOUSE_UP_PER_S * 5.0, f"{raised} raised in 5 s"


def test_three_browsers_climbing_at_once_at_the_page_s_rate_all_get_through() -> None:
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    paid: list[bool] = []
    for _ in range(40):  # 12 s
        paid += [budgets.spend(f"192.0.2.{n}", MAX_PAGE_STEP) for n in (5, 6, 7)]
        clock.now += PAGE_CLIMB_S
    assert paid == [True] * 120


def test_a_step_down_is_never_refused_by_the_house_bound() -> None:
    """Quieter is never a shock: with the house bound spent, every browser may still turn down."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    for n in range(MAX_PEERS):
        budgets.spend(f"192.0.2.{n}", MAX_PAGE_STEP)
    assert not budgets.spend("192.0.2.200", MAX_PAGE_STEP), "the house bound is spent"
    assert budgets.spend("192.0.2.200", -MAX_PAGE_STEP)
    assert budgets.spend("192.0.2.0", -MAX_PAGE_STEP)


def test_a_browser_over_its_own_rate_does_not_drain_the_house() -> None:
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    flood = [budgets.spend("192.0.2.5", MAX_PAGE_STEP) for _ in range(20)]
    assert flood.count(True) == int(VOLUME_BURST) // MAX_PAGE_STEP
    left = int(HOUSE_UP_BURST - VOLUME_BURST)
    assert [budgets.spend("192.0.2.6", 1) for _ in range(left)] == [True] * left, "16 refusals took nothing"


def test_a_step_the_house_refuses_costs_the_browser_nothing() -> None:
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    assert budgets.spend("192.0.2.7", 30), "10 left of its own, 30 of the house's"
    assert [budgets.spend("192.0.2.6", 1) for _ in range(30)] == [True] * 30, "the house's bound spent"
    assert not budgets.spend("192.0.2.7", MAX_PAGE_STEP), "refused by the house, not by its own bucket"
    clock.now += 0.25  # 10 back to 192.0.2.7, 30 to the house
    assert budgets.spend("192.0.2.7", 20), "it still had its 10, so it has 20 now"


def test_a_bucket_pushed_out_before_it_filled_again_hands_its_level_to_the_newcomer() -> None:
    """Forcing evictions with new addresses buys no fresh burst while the pushed-out ones are still spent."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    for n in range(MAX_PEERS):
        _spend_to_nothing(budgets, f"peer{n}")
    assert not budgets.spend("newcomer", 1), "it took the level of the spent bucket it pushed out"


def test_two_addresses_of_one_ipv6_64_are_two_browsers() -> None:
    """Every device of a home network shares its /64: one phone over its rate leaves the others' steps alone."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    _spend_to_nothing(budgets, "2001:db8:0:1::5")
    assert budgets.spend("2001:db8:0:1::6", MAX_PAGE_STEP), "its own burst, for a step up"
    assert budgets.spend("2001:db8:0:1::6", -MAX_PAGE_STEP), "and for a step down"


@pytest.mark.parametrize(
    ("first", "second", "shared"),
    [
        ("2001:db8:0:1::5", "2001:0DB8:0000:0001:0000:0000:0000:0005", True),
        ("::ffff:192.0.2.5", "192.0.2.5", True),
        ("192.0.2.5", "192.0.2.6", False),
    ],
)
def test_one_address_in_another_spelling_is_the_same_browser(first: str, second: str, *, shared: bool) -> None:
    """An IPv6 address in any spelling is one browser; an IPv4 address mapped into IPv6 is its IPv4 address."""
    clock = _Clock()
    budgets = PeerBudgets(clock=clock)
    _spend_to_nothing(budgets, first)
    assert budgets.spend(second, -1) is not shared


@pytest.mark.parametrize("path", ["/api/v1/volume", "/api/v1/speakers/AABBCC0000A1/volume"])
async def test_volume_steps_faster_than_a_person_are_refused_busy_before_the_house_sees_them(path: str) -> None:
    """Backlog [264]: one host may not raise every room by 100 within a second, nor write a line per request."""
    house = FakeHouse()
    async with _client(house) as client:
        started = asyncio.get_running_loop().time()
        answers = [await client.post(path, json={"step": 10}) for _ in range(20)]
        took = asyncio.get_running_loop().time() - started
    codes = [answer.status_code for answer in answers]
    assert 429 in codes, f"20 steps of +10 in {took:.2f} s all reached the house"
    assert {answer.json()["error"] for answer in answers if answer.status_code == 429} == {"busy"}
    assert len(house.asked) == codes.count(204), "a refused step never reaches the house"
    assert 10 * len(house.asked) <= VOLUME_BURST + VOLUME_PER_S * took + 10, "what got through is within the budget"


async def test_one_browser_spending_its_volume_budget_leaves_another_browser_s_untouched() -> None:
    """The budget is per browser: one host over the rate cannot make every other page answer busy."""
    app = _app(FakeHouse(), [])
    flooder = httpx.ASGITransport(app=app, client=INSIDE)
    other = httpx.ASGITransport(app=app, client=("192.0.2.6", 50000))
    paths = ("/api/v1/volume", "/api/v1/speakers/AABBCC0000A1/volume")
    async with httpx.AsyncClient(transport=flooder, base_url="http://192.0.2.1:8400") as client:
        flood = [(await client.post(paths[n % 2], json={"step": 10})).status_code for n in range(20)]
    async with httpx.AsyncClient(transport=other, base_url="http://192.0.2.1:8400") as client:
        answers = [(await client.post(path, json={"step": 10})).status_code for path in paths]
    assert 429 in flood, "the flooding browser spent its own burst, on both routes together"
    assert answers == [204, 204], "the other browser has its whole burst, on either route"


async def test_a_browser_over_the_volume_bound_is_named_once_a_window_on_both_routes_together() -> None:
    """The page answers busy and the house hears nothing, so the log is the only place that says who asks too fast."""
    logs: list[str] = []
    app = _app(FakeHouse(), logs)
    paths = ("/api/v1/volume", "/api/v1/speakers/AABBCC0000A1/volume")
    for peer in ("192.0.2.5", "::ffff:192.0.2.5", "192.0.2.6"):
        transport = httpx.ASGITransport(app=app, client=(peer, 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.1:8400") as client:
            codes = [(await client.post(paths[n % 2], json={"step": 10})).status_code for n in range(20)]
        assert 429 in codes, f"{peer} went over the bound"
    assert logs == [
        "page: 192.0.2.5 asks for volume steps faster than the bound; answered busy",
        "page: 192.0.2.6 asks for volume steps faster than the bound; answered busy",
    ]


async def test_a_host_with_many_addresses_cannot_fill_the_log_with_refused_volume_steps() -> None:
    logs: list[str] = []
    app = _app(FakeHouse(), logs)
    for n in range(1, 101):
        transport = httpx.ASGITransport(app=app, client=(f"192.0.2.{n}", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://192.0.2.1:8400") as client:
            codes = [(await client.post("/api/v1/volume", json={"step": 10})).status_code for _ in range(8)]
        assert 429 in codes, f"192.0.2.{n} went over the bound"
    assert len(logs) == MAX_REFUSED_PEERS + 1
    assert logs[-1] == "page: other browsers ask for volume steps faster than the bound; answered busy"


async def test_each_speaker_control_reaches_the_house_with_the_id_and_who_asked() -> None:
    house = FakeHouse()
    speaker = "/api/v1/speakers/aabbcc0000a1"
    async with _client(house) as client:
        powered = await client.post(f"{speaker}/power", json={"on": True})
        moded = await client.post(f"{speaker}/mode", json={"mode": "alone"})
        turned = await client.post(f"{speaker}/volume", json={"step": -3})
    assert (powered.status_code, powered.json()) == (200, {"changed": True})
    assert (moded.status_code, moded.json()) == (200, {"changed": False})
    assert turned.status_code == 204
    assert house.asked == [
        f"power AABBCC0000A1 True {INSIDE[0]}",
        f"mode AABBCC0000A1 alone {INSIDE[0]}",
        f"speaker turn AABBCC0000A1 -3 {INSIDE[0]}",
    ]


@pytest.mark.parametrize("refusal", list(SpeakerRefusal))
@pytest.mark.parametrize(
    ("control", "body"), [("power", {"on": False}), ("mode", {"mode": "multiroom"}), ("volume", {"step": 2})]
)
async def test_a_speaker_the_house_refuses_is_answered_by_its_code(
    refusal: SpeakerRefusal, control: str, body: dict[str, object]
) -> None:
    status = {"no_such_speaker": 404, "protected": 423, "off": 409, "unknown": 409}[refusal.value]
    logs: list[str] = []
    async with _client(FakeHouse(speaker_refusal=refusal), logs=logs) as client:
        answer = await client.post(f"/api/v1/speakers/AABBCC0000A1/{control}", json=body)
    assert (answer.status_code, answer.json(), logs) == (status, {"ok": False, "error": refusal.value}, [])


@pytest.mark.parametrize("raw", ["AABBCC0000A", "AABBCC0000A1A", "GGBBCC0000A1", "AABBCC0000A%0A"])
async def test_an_id_no_speaker_can_have_is_no_such_speaker_and_never_asked(raw: str) -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.post(f"/api/v1/speakers/{raw}/power", json={"on": True})
    assert (answer.status_code, answer.json()) == (404, {"ok": False, "error": "no_such_speaker"})
    assert house.asked == []


async def test_a_play_past_the_cap_is_busy_and_no_failure_worth_a_line() -> None:
    logs: list[str] = []
    async with _client(FakeHouse(fail_with=DialsBusyError("four already")), logs=logs) as client:
        answer = await client.post("/api/v1/play", json={"number": "2111"})
    assert (answer.status_code, answer.json()["error"], logs) == (429, "busy", [])


_REFUSED_BODIES = {
    "play": [
        '{"number": ""}',
        '{"number": "x"}',
        '{"number": " 2111"}',
        '{"number": "2111\\n"}',
        '{"number": "\\u00b21"}',
        '{"number": 2111}',
        '{"number": "2111", "on": true}',
        f'{{"number": "{"1" * (MAX_NUMBER_DIGITS + 1)}"}}',
        "{}",
        "[]",
        "2111",
        "",
        "[" * MAX_BODY_BYTES,
    ],
    "step": ['{"steps": 0}', '{"steps": 2}', '{"steps": -2}', '{"steps": true}', '{"steps": 1.0}', '{"steps": "1"}'],
    "pause": ['{"on": false}', "[]", "null", "", '{"x": 1}'],
    "off": ['{"on": false}', "[]", "null", "", '{"x": 1}'],
    "volume": ['{"step": 0}', '{"step": 11}', '{"step": -11}', '{"step": true}', '{"step": 1.5}', '{"step": "2"}'],
    "speakers/AABBCC0000A1/power": ['{"on": 1}', '{"on": "on"}', "{}", '{"on": true, "mode": "alone"}'],
    "speakers/AABBCC0000A1/mode": ['{"mode": "ALONE"}', '{"mode": "off"}', '{"mode": 1}', "{}", '{"on": true}'],
    "speakers/AABBCC0000A1/volume": ['{"step": 0}', '{"step": 11}', '{"step": true}', '{"step": "2"}'],
}


@pytest.mark.parametrize(
    ("route", "body"), [(route, body) for route, bodies in _REFUSED_BODIES.items() for body in bodies]
)
async def test_a_body_the_page_never_sends_is_refused(route: str, body: str) -> None:
    house = FakeHouse()
    async with _client(house) as client:
        answer = await client.post(f"/api/v1/{route}", content=body, headers={"Content-Type": "application/json"})
    assert answer.status_code == 400
    assert answer.json() == {"ok": False, "error": "refused"}
    assert house.asked == []


_CHANGES = [
    ("POST", "/api/v1/play"),
    ("POST", "/api/v1/pause"),
    ("POST", "/api/v1/off"),
    ("POST", "/api/v1/speakers/AABBCC0000A1/power"),
    ("PUT", f"/api/v1/favourites/{STATION_ID}/style/11"),
    ("DELETE", f"/api/v1/favourites/{STATION_ID}/style/11"),
]


@pytest.mark.parametrize(("method", "path"), _CHANGES)
@pytest.mark.parametrize(
    "origins",
    [
        ["http://evil.example"],
        ["null"],
        [""],
        ["http://192.0.2.1:8401"],
        ["http://192.0.2.1:8400/"],
        ["ftp://192.0.2.1:8400"],
        ["192.0.2.1:8400"],
        ["http://192.0.2.1:8400", "http://192.0.2.1:8400"],
    ],
)
async def test_a_change_another_site_s_page_asks_for_is_refused(method: str, path: str, origins: list[str]) -> None:
    house = FakeHouse()
    headers = [("Content-Type", "application/json"), *(("Origin", origin) for origin in origins)]
    async with _client(house) as client:
        answer = await client.request(method, path, content=b"{}", headers=headers)
    assert answer.status_code == 403
    assert answer.json() == {"ok": False, "error": "forbidden"}
    assert answer.headers["connection"] == "close"
    assert house.asked == []


@pytest.mark.parametrize(
    "origin",
    ["http://192.0.2.1:8400", "http://radio.example.org", "https://RADIO.example.org", "http://radio.example.org:8400"],
)
async def test_a_change_from_the_page_s_own_address_or_a_configured_name_is_taken(origin: str) -> None:
    async with _client(FakeHouse()) as client:
        posted = await client.post("/api/v1/pause", json={}, headers={"Origin": origin})
        starred = await client.put(f"/api/v1/favourites/{STATION_ID}/style/11", headers={"Origin": origin})
    assert (posted.status_code, starred.status_code) == (200, 204)


async def test_reading_is_open_to_any_origin() -> None:
    """No answer carries a CORS header, so the browser shows another site none of what it read."""
    async with _client(FakeHouse()) as client:
        answer = await client.get("/api/v1/status", headers={"Origin": "http://evil.example"})
    assert answer.status_code == 200
    assert "access-control-allow-origin" not in answer.headers


@pytest.mark.parametrize(
    "kinds",
    [[], ["text/plain"], ["application/x-www-form-urlencoded"], ["application/jsonp"], ["application/json"] * 2],
)
async def test_a_post_that_is_not_declared_json_is_refused(kinds: list[str]) -> None:
    """What a form on another site can send without asking; a browser old enough names no origin with it."""
    house = FakeHouse()
    headers = [("Content-Type", kind) for kind in kinds]
    async with _client(house) as client:
        answer = await client.post("/api/v1/pause", content=b"{}", headers=headers)
    assert (answer.status_code, house.asked) == (403, [])


async def test_json_with_its_charset_is_still_json() -> None:
    async with _client(FakeHouse()) as client:
        kind = {"Content-Type": "Application/JSON; charset=utf-8"}
        answer = await client.post("/api/v1/pause", content=b"{}", headers=kind)
    assert answer.status_code == 200


async def test_a_body_over_the_cap_is_refused_whether_or_not_it_declares_its_length() -> None:
    path = f"/api/v1/favourites/{STATION_ID}/style/11"
    async with _client(FakeHouse()) as client:
        declared = await client.put(path, content=b"x" * (MAX_BODY_BYTES + 1))

        async def chunks() -> AsyncIterator[bytes]:
            yield b"x" * MAX_BODY_BYTES
            yield b"x"

        streamed = await client.put(path, content=chunks())
    assert (declared.status_code, streamed.status_code) == (413, 413)


@pytest.mark.parametrize(
    "path",
    [
        "/static/../app.py",
        "/static/%2e%2e/app.py",
        "/static/..%2fapp.py",
        "/static/js%5c..%5capp.py",
        "/static//etc/passwd",
        "/static/app.css%00.js",
        "/static/",
    ],
)
async def test_no_request_path_reaches_a_file_outside_the_bundle(path: str) -> None:
    async with _client(FakeHouse()) as client:
        answer = await client.get(path)
    assert answer.status_code == 404


async def test_a_static_file_carries_an_etag_and_answers_304_when_unchanged() -> None:
    async with _client(FakeHouse()) as client:
        first = await client.get("/static/app.css")
        second = await client.get("/static/app.css", headers={"If-None-Match": first.headers["etag"]})
    assert (first.status_code, second.status_code) == (200, 304)
    assert first.headers["cache-control"] == "no-cache"


def test_the_bundle_refuses_a_tree_past_its_caps(tmp_path: Path) -> None:
    for n in range(201):
        (tmp_path / f"{n}.js").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="at most 200 files"):
        StaticBundle.load(tmp_path)


async def test_a_failing_store_is_said_once_however_often_the_page_asks() -> None:
    logs: list[str] = []
    async with _client(FakeHouse(fail_with=RuntimeError("gone")), logs=logs) as client:
        answers = [await client.get("/api/v1/shelves") for _ in range(5)]
    assert {answer.status_code for answer in answers} == {503}
    assert logs == ["page: /api/v1/shelves unavailable: RuntimeError: gone"]


def test_a_line_is_said_once_per_code_per_window_and_counts_what_it_held() -> None:
    now = [100.0]
    limit = OncePer(window_s=60.0, clock=lambda: now[0])
    assert limit.admit("busy") == 0
    assert limit.admit("busy") is None
    assert limit.admit("unavailable") == 0
    now[0] = 159.9
    assert limit.admit("busy") is None
    now[0] = 160.0
    assert limit.admit("busy") == 2
    assert limit.admit("busy") is None


def test_codes_a_host_chooses_are_kept_up_to_a_most_and_forgotten_once_their_window_is_over() -> None:
    now = [100.0]
    limit = OncePer(window_s=60.0, clock=lambda: now[0])

    def say(code: str) -> tuple[str, int | None]:
        kept = limit.code_within(code, most=2, others="others")
        return kept, limit.admit(kept)

    assert [say("a"), say("b"), say("c"), say("d")] == [("a", 0), ("b", 0), ("others", 0), ("others", None)]
    assert say("a") == ("a", None), "one already kept stays itself"
    now[0] = 159.9
    assert say("e") == ("others", None)
    now[0] = 160.0
    assert say("e") == ("e", 0), "the old ones are gone, so there is room again"
    assert say("others") == ("others", 0), "their held counts are gone with them"


def test_the_status_carries_the_switch_the_age_and_the_shelf_as_an_object() -> None:
    loaded = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
    status = PageStatus(
        library=LibraryStatus(sha="a" * 40, loaded_at=loaded, stations=3, bad_lines=0, seconds=1.0),
        house_on=False,
        paused=True,
        now=NowOn(number="21111", name="First FM", station=STATION_ID, shelf=ROCK),
        speakers=(
            SpeakerLine(
                device_id="AABBCC0000A1",
                name="Room1",
                state=SpeakerState.ON_ITS_OWN,
                power=SpeakerPower.ON,
                volume=12,
                protected=False,
            ),
        ),
        volume=24,
        volume_step=2,
        play_bound_s=25.5,
    )
    body = status_json(status, languages=("de", "en"), now=loaded + timedelta(seconds=90, microseconds=900))
    assert body == {
        "library": {"sha": "a" * 12, "loaded_at": loaded.isoformat(), "age_s": 90, "stations": 3},
        "house_on": False,
        "paused": True,
        "now": {"number": "21111", "name": "First FM", "station": STATION_ID, "shelf": {"kind": "style", "key": "11"}},
        "speakers": [
            {
                "id": "AABBCC0000A1",
                "name": "Room1",
                "state": "on_its_own",
                "power": "on",
                "volume": 12,
                "protected": False,
            }
        ],
        "volume": 24,
        "volume_step": 2,
        "play_bound_s": 25.5,
        "languages": ["de", "en"],
    }


@pytest.mark.parametrize(("seconds", "age"), [(-30, 0), (0, 0), (3 * 10**9, 2**31 - 1)])
def test_a_library_age_is_clamped_to_what_the_page_can_show(seconds: int, age: int) -> None:
    loaded = datetime(2026, 12, 14, 3, 0, tzinfo=UTC)
    status = PageStatus(
        library=LibraryStatus(sha="a" * 40, loaded_at=loaded, stations=3, bad_lines=0, seconds=1.0),
        house_on=True,
        paused=False,
        now=NowOn(None, None, None, None),
        speakers=(),
        volume=None,
        volume_step=2,
        play_bound_s=20.0,
    )
    body = status_json(status, languages=(), now=loaded + timedelta(seconds=seconds))
    assert body["library"] == {"sha": "a" * 12, "loaded_at": loaded.isoformat(), "age_s": age, "stations": 3}


async def test_a_service_stop_raised_into_a_request_is_let_out_not_answered() -> None:
    """lib_cli_exit_tools raises SIGINT in whatever frame runs; in a request it must leave the app, not become a 503."""
    async with _client(FakeHouse(fail_with=SigIntInterrupt())) as client:
        with pytest.raises(SigIntInterrupt):
            await client.get("/api/v1/shelves")


@pytest.mark.parametrize(
    ("raised", "stop"),
    [(SigIntInterrupt(), True), (SigTermInterrupt(), True), (RuntimeError("db gone"), False), (OSError(), False)],
)
def test_only_the_service_s_signals_are_a_stop(raised: BaseException, stop: bool) -> None:
    assert is_a_stop(raised) is stop
