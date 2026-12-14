"""The house's web page: a Starlette app served by uvicorn on the zone service's own loop.

Nothing outside this package names starlette or uvicorn (import-linter: "The web framework stays
inside the web adapter"), and nothing here reaches the house except through the application's
``HouseFace`` port.
"""

from __future__ import annotations

__all__: list[str] = []
