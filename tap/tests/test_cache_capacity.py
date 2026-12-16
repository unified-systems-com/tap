"""The cache makes live allauth rate-limit counters far less likely to be evicted.

req-tap-serving-cache-capacity.

The test settings replace ``CACHES`` with LocMemCache, so these read the production settings module,
``tap.settings``, which ``tap.test_settings`` imports first.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core.cache.backends.db import DatabaseCache

import tap.settings as production_settings


def _default_cache() -> dict[str, Any]:
    default: dict[str, Any] = production_settings.CACHES["default"]
    return default


@pytest.mark.spec("req-tap-serving-cache-capacity-1")
def test_max_entries_is_stated_as_100_000() -> None:
    default = _default_cache()
    assert default["BACKEND"] == "django.core.cache.backends.db.DatabaseCache"
    assert default["LOCATION"] == "tap_cache"
    assert default["OPTIONS"] == {"MAX_ENTRIES": 100_000}


@pytest.mark.spec("req-tap-serving-cache-capacity-1")
def test_a_databasecache_built_from_the_settings_takes_the_limit_and_the_default_cull() -> None:
    default = _default_cache()
    params = {key: value for key, value in default.items() if key not in ("BACKEND", "LOCATION")}
    cache = DatabaseCache(default["LOCATION"], params)
    assert cache._max_entries == 100_000
    # CULL_FREQUENCY is not set, so Django's default of 3 applies (a third of the entries per cull).
    assert cache._cull_frequency == 3
