"""The house's web page: a Starlette app served by uvicorn on the zone service's own loop.

Nothing outside this package names starlette or uvicorn (import-linter: "The web framework stays
inside the web adapter"), and nothing here reaches the house except through the application's
``HouseFace`` port. The composition root takes two names from it: ``open_page_server``, and
``is_a_stop``, which the service asks before it reads what its page task raised as a failure.
"""

from __future__ import annotations

from .server import open_page_server
from .stops import is_a_stop

__all__ = ["is_a_stop", "open_page_server"]
