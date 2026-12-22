"""The page's routes: the shell, its files, and a small JSON API over the HouseFace port.

The handlers are the methods of one ``_Routes`` per app, which holds what they share (the house,
the bundle, the search lock); ``_answering`` turns what a handler raises into the page's error
answers, so no handler carries its own ``try``. The one thing it lets out is the service's stop
(``stops.is_a_stop``), which is no failure of the request.
"""

import asyncio
import time
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ...application.errors import DialsBusyError
from ...domain.browse import SpeakerRefusal, SpeakerRefusedError, query_or_refuse
from ...domain.favourites import FavouriteRefusal, FavouriteRefusedError
from ...domain.library import ShelfKind
from ...domain.preferences import PreferenceRefusedError
from .budget import PeerBudgets, browser_of
from .guard import PageGuard
from .lines import MAX_REFUSED_PEERS, OncePer
from .models import (
    EmptyBody,
    ModeBody,
    PlayBody,
    RefusedError,
    SettingBody,
    StepBody,
    SwitchBody,
    VolumeBody,
    after_or_refuse,
    body_or_refuse,
    channel_json,
    device_id_or_refuse,
    favourite_json,
    favourite_or_refuse,
    hit_json,
    only_or_refuse,
    page_json,
    play_json,
    setting_name_or_refuse,
    settings_json,
    shelf_or_refuse,
    status_json,
    summary_json,
)
from .stops import is_a_stop

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from starlette.requests import Request

    from ...application.ports import HouseFace
    from ...domain.browse import ShelfSummary
    from ...domain.logfn import LogFn
    from ...domain.webaccess import AllowedSubnets, PageAddress
    from .static import StaticBundle

    type Handler = Callable[[Request], Awaitable[Response]]

__all__ = ["build_app"]

_NO_STORE: Final = {"cache-control": "no-store"}
_REFUSAL_STATUS: Final[Mapping[FavouriteRefusal | SpeakerRefusal, int]] = MappingProxyType(
    {
        FavouriteRefusal.FULL: 409,
        FavouriteRefusal.NOT_ON_THE_SHELF: 404,
        SpeakerRefusal.NO_SUCH_SPEAKER: 404,
        SpeakerRefusal.PROTECTED: 423,
        SpeakerRefusal.OFF: 409,
        SpeakerRefusal.UNKNOWN: 409,
    }
)
"""The page's status for each refusal the house gives; a test holds it to every member of both enums."""
FAILURE_LINE_EVERY_S: Final = 60.0
"""A failing store is said once a minute per error code, however often the page asks."""


def build_app(
    *, house: HouseFace, access: AllowedSubnets, address: PageAddress, bundle: StaticBundle, log: LogFn
) -> PageGuard:
    """The page as one ASGI app: the guard around Starlette's routes."""
    pages = _Routes(house=house, bundle=bundle, volume_bound=_VolumeBound(log=log))
    failures = _Failures(log=log, limit=OncePer(window_s=FAILURE_LINE_EVERY_S, clock=time.monotonic))
    routes = [
        Route("/", _answering(pages.index, failures=failures)),
        Route("/static/{path:path}", _answering(pages.static, failures=failures)),
        Route("/api/v1/status", _answering(pages.status, failures=failures)),
        Route("/api/v1/shelves", _answering(pages.shelves, failures=failures)),
        Route("/api/v1/shelves/{kind}/{key}", _answering(pages.shelf, failures=failures)),
        Route("/api/v1/search", _answering(pages.search, failures=failures)),
        Route("/api/v1/channels", _answering(pages.channels, failures=failures)),
        Route("/api/v1/favourites", _answering(pages.favourites, failures=failures)),
        Route(
            "/api/v1/favourites/{station}/{kind}/{key}",
            _answering(pages.favourite, failures=failures),
            methods=["PUT", "DELETE"],
        ),
        Route("/api/v1/settings", _answering(pages.settings, failures=failures)),
        Route("/api/v1/settings/{name}", _answering(pages.setting, failures=failures), methods=["PUT", "DELETE"]),
        Route("/api/v1/play", _answering(pages.play, failures=failures), methods=["POST"]),
        Route("/api/v1/step", _answering(pages.step, failures=failures), methods=["POST"]),
        Route("/api/v1/pause", _answering(pages.pause, failures=failures), methods=["POST"]),
        Route("/api/v1/off", _answering(pages.all_off, failures=failures), methods=["POST"]),
        Route("/api/v1/volume", _answering(pages.volume, failures=failures), methods=["POST"]),
        Route("/api/v1/speakers/{id}/power", _answering(pages.speaker_power, failures=failures), methods=["POST"]),
        Route("/api/v1/speakers/{id}/mode", _answering(pages.speaker_mode, failures=failures), methods=["POST"]),
        Route("/api/v1/speakers/{id}/volume", _answering(pages.speaker_volume, failures=failures), methods=["POST"]),
    ]
    return PageGuard(Starlette(routes=routes), access=access, address=address, log=log)


class _Failures:
    """The log line for a request the house could not answer, at most once per code per window."""

    def __init__(self, *, log: LogFn, limit: OncePer) -> None:
        self._log = log
        self._limit = limit

    def say(self, code: str, text: str) -> None:
        held = self._limit.admit(code)
        if held is None:
            return
        more = f" ({held} more not logged)" if held else ""
        self._log("page", f"page: {text}{more}")


class _VolumeBound:
    """The bound on volume steps, and the line that names a browser over it, once per window."""

    def __init__(self, *, log: LogFn) -> None:
        self._budget = PeerBudgets(clock=time.monotonic)
        self._limit = OncePer(window_s=FAILURE_LINE_EVERY_S, clock=time.monotonic)
        self._lines = _Failures(log=log, limit=self._limit)

    def admits(self, peer: str, step: int) -> bool:
        if self._budget.spend(peer, step):
            return True
        others = "other browsers"
        who = self._limit.code_within(browser_of(peer), most=MAX_REFUSED_PEERS, others=others)
        ask = "ask" if who == others else "asks"
        self._lines.say(who, f"{who} {ask} for volume steps faster than the bound; answered busy")
        return False


class _Routes:
    """One handler per route, over one house and one bundle; one search at a time, volume steps per browser budget."""

    def __init__(self, *, house: HouseFace, bundle: StaticBundle, volume_bound: _VolumeBound) -> None:
        self._house = house
        self._bundle = bundle
        self._volume_bound = volume_bound
        self._languages = tuple(
            sorted(key.removeprefix("i18n/").removesuffix(".json") for key in bundle.files if key.startswith("i18n/"))
        )
        self._searching = asyncio.Lock()

    async def index(self, request: Request) -> Response:
        return _file(self._bundle, "index.html", request)

    async def static(self, request: Request) -> Response:
        return _file(self._bundle, str(request.path_params["path"]), request)

    async def status(self, _request: Request) -> Response:
        status = await self._house.page_status()
        return _json(status_json(status, languages=self._languages, now=datetime.now(UTC)))

    async def shelves(self, _request: Request) -> Response:
        return _json(_shelves(await self._house.shelves()))

    async def shelf(self, request: Request) -> Response:
        chosen = shelf_or_refuse(str(request.path_params["kind"]), str(request.path_params["key"]))
        only = only_or_refuse(chosen, request.query_params.get("only"))
        after = after_or_refuse(request.query_params.get("after"))
        page = await self._house.shelf_page(chosen, only=only, after=after)
        return _error(404, "not_found") if page is None else _json(page_json(page))

    async def search(self, request: Request) -> Response:
        folded = _search(request)
        if not folded:
            return _json({"hits": []})
        if self._searching.locked():
            return _error(429, "busy")
        async with self._searching:
            hits = await self._house.search(folded)
        return _json({"hits": [hit_json(hit) for hit in hits]})

    async def channels(self, _request: Request) -> Response:
        return _json({"channels": [channel_json(channel) for channel in self._house.house_channels()]})

    async def favourites(self, _request: Request) -> Response:
        return _json({"favourites": [favourite_json(row) for row in await self._house.favourites()]})

    async def favourite(self, request: Request) -> Response:
        params = request.path_params
        chosen = favourite_or_refuse(str(params["station"]), str(params["kind"]), str(params["key"]))
        if request.method == "PUT":
            await self._house.add_favourite(chosen)
        else:
            await self._house.remove_favourite(chosen)
        return Response(status_code=204, headers=_NO_STORE)

    async def settings(self, _request: Request) -> Response:
        return _json(settings_json(self._house.settings()))

    async def setting(self, request: Request) -> Response:
        """One setting, set or put back; the answer is every setting as it is then."""
        name = setting_name_or_refuse(str(request.path_params["name"]))
        if request.method == "PUT":
            asked = body_or_refuse(SettingBody, await request.body())
            now = await self._house.set_setting(name, asked.value, asked_by=_peer(request))
        else:
            now = await self._house.reset_setting(name, asked_by=_peer(request))
        return _json(settings_json(now))

    async def play(self, request: Request) -> Response:
        asked = body_or_refuse(PlayBody, await request.body())
        answer = await self._house.play(asked.number, asked_by=_peer(request))
        return _error(404, "no_such_number") if answer is None else _json(play_json(answer))

    async def step(self, request: Request) -> Response:
        asked = body_or_refuse(StepBody, await request.body())
        return _json(play_json(await self._house.step(asked.steps, asked_by=_peer(request))))

    async def pause(self, request: Request) -> Response:
        body_or_refuse(EmptyBody, await request.body())
        return _json({"changed": await self._house.pause(asked_by=_peer(request))})

    async def all_off(self, request: Request) -> Response:
        body_or_refuse(EmptyBody, await request.body())
        return _json({"changed": await self._house.all_off(asked_by=_peer(request))})

    async def volume(self, request: Request) -> Response:
        asked = body_or_refuse(VolumeBody, await request.body())
        if not self._volume_bound.admits(_peer(request), asked.step):
            return _error(429, "busy")
        if not self._house.turn(asked.step, asked_by=_peer(request)):
            return _error(409, "nobody")
        return Response(status_code=204, headers=_NO_STORE)

    async def speaker_power(self, request: Request) -> Response:
        device_id = device_id_or_refuse(str(request.path_params["id"]))
        asked = body_or_refuse(SwitchBody, await request.body())
        changed = await self._house.speaker_power(device_id, on=asked.on, asked_by=_peer(request))
        return _json({"changed": changed})

    async def speaker_mode(self, request: Request) -> Response:
        device_id = device_id_or_refuse(str(request.path_params["id"]))
        asked = body_or_refuse(ModeBody, await request.body())
        changed = await self._house.speaker_mode(device_id, mode=asked.mode, asked_by=_peer(request))
        return _json({"changed": changed})

    async def speaker_volume(self, request: Request) -> Response:
        device_id = device_id_or_refuse(str(request.path_params["id"]))
        asked = body_or_refuse(VolumeBody, await request.body())
        if not self._volume_bound.admits(_peer(request), asked.step):
            return _error(429, "busy")
        self._house.speaker_turn(device_id, asked.step, asked_by=_peer(request))
        return Response(status_code=204, headers=_NO_STORE)


def _peer(request: Request) -> str:
    """The browser's address, as the log names who asked; the guard has already let it in."""
    client = request.client
    return "an unknown peer" if client is None else str(client.host)


def _answering(handler: Handler, *, failures: _Failures) -> Handler:
    """``handler``, with what it raises turned into the page's error answers; nothing reaches the house."""

    async def answered(request: Request) -> Response:
        try:
            return await handler(request)
        except RefusedError, PreferenceRefusedError:
            return _error(400, "refused")
        except (FavouriteRefusedError, SpeakerRefusedError) as exc:
            return _error(_REFUSAL_STATUS[exc.refusal], exc.refusal.value)
        except DialsBusyError:
            return _error(429, "busy")  # nothing failed, so nothing is logged
        except TimeoutError:
            failures.say("busy", f"{request.url.path} busy: the store did not answer in time")
            return _error(503, "busy")
        except Exception as exc:  # one page request, never the house: only the stop goes on
            if is_a_stop(exc):
                raise  # the service is being stopped: carried out of uvicorn by the server (server._CarryStops)
            failures.say("unavailable", f"{request.url.path} unavailable: {type(exc).__name__}: {exc}")
            return _error(503, "unavailable")

    return answered


def _search(request: Request) -> str:
    """The search a request asks for, folded; ``RefusedError`` for one the page never sends."""
    try:
        return query_or_refuse(request.query_params.get("q", ""))
    except ValueError as exc:
        raise RefusedError(str(exc)) from None


def _shelves(summaries: tuple[ShelfSummary, ...]) -> dict[str, object]:
    """The shelf tiles as the page groups them: styles, then countries with their code."""
    styles = [summary_json(s) for s in summaries if s.shelf.kind is ShelfKind.STYLE]
    countries = [{**summary_json(s), "code": s.name} for s in summaries if s.shelf.kind is ShelfKind.COUNTRY]
    return {"styles": styles, "countries": countries}


def _json(body: dict[str, object]) -> Response:
    return JSONResponse(body, headers=_NO_STORE)


def _error(status: int, code: str) -> Response:
    return JSONResponse({"ok": False, "error": code}, status_code=status, headers=_NO_STORE)


def _file(bundle: StaticBundle, key: str, request: Request) -> Response:
    found = bundle.get(key)
    if found is None:
        return _error(404, "not_found")
    headers = {"etag": found.etag, "cache-control": "no-cache"}
    if request.headers.get("if-none-match") == found.etag:
        return Response(status_code=304, headers=headers)
    return Response(found.body, media_type=found.content_type, headers=headers)
