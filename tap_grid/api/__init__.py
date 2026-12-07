"""tap_grid's API router: the graph reads, mounted by tap_api at ``/api/tap_grid/`` (req-tap-api-core-routes).

Spec: tap_api/specs/spec-tap-api-v0.md. The path names the owner, so the code sits with the owner (owner
ruling 2026-12-06, tap-api Q4). :meth:`tap_grid.apps.TapCoreConfig.get_api_router` imports this module
lazily, so loading tap_grid never imports Ninja (req-tap-api-router-hook-3).

Every operation here is session-only: none declares ``auth``, so tap_api's default ``SESSION`` applies.
"""

from __future__ import annotations

from ninja import Router


def build_router() -> Router:
    """One router for tap_grid: ``entity-types/``, ``searches/`` and ``gryphon/`` under it.

    TAP-IMPLEMENTS: req-tap-api-core-routes@90343d5c642f/5553cfb3c0b0 (surface) — core reads under /api/tap_grid/
    """
    from tap_grid.api.entity_types import router as entity_types
    from tap_grid.api.gryphon import router as gryphon
    from tap_grid.api.searches import router as searches

    router = Router()
    router.add_router("/entity-types/", entity_types, tags=["Entity Types"])
    router.add_router("/searches/", searches, tags=["Searches"])
    router.add_router("/gryphon/", gryphon, tags=["Gryphon"])
    return router
