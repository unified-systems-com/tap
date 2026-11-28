"""Which plugin's own seed bundle the write in progress comes from, if any.

A plugin's seed bundles are read from its own package (`manifest.plugin_root`), so the seed path
knows, without trusting the document, which plugin a write comes from. `tap_plugins.seeding.seed_plugin`
binds that slug around each bundle's import; nothing else does. A rule that only a component's own
plugin may write something (req-tap-cares-runconfig-not-configurable-2,
tap_cares/specs/spec-tap-cares-run-configuration.md) reads it with `seeding_plugin()`.

The value is never taken from a document, a boot profile or a caller argument: a boot profile, the
API, the editor and another plugin's bundle all see `None` or a different slug.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager

_SEEDING_PLUGIN: contextvars.ContextVar[str | None] = contextvars.ContextVar("tap_grid_seeding_plugin", default=None)


@contextmanager
def plugin_seed_scope(slug: str) -> Iterator[None]:
    """Mark the writes in this scope as `slug`'s own seed. Only `seed_plugin` opens one."""
    if not slug:
        raise ValueError("plugin_seed_scope needs the plugin's slug")
    token = _SEEDING_PLUGIN.set(slug)
    try:
        yield
    finally:
        _SEEDING_PLUGIN.reset(token)


def seeding_plugin() -> str | None:
    """The slug of the plugin whose own seed is being imported, or None for every other write."""
    return _SEEDING_PLUGIN.get()
