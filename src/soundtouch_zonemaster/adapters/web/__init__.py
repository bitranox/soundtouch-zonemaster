"""The house's web page: a Starlette app served by uvicorn on the zone service's own loop.

Nothing outside this package names starlette or uvicorn (import-linter: "The web framework stays
inside the web adapter"), and nothing here reaches the house except through the application's
``HouseFace`` port. ``open_page_server`` is the one name the composition root takes from it.
"""

from __future__ import annotations

from .server import open_page_server

__all__ = ["open_page_server"]
