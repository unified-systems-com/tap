"""The worker process side of ``ctx.submit_grift_batches`` (req-tap-cares-collector-parallel rules 7 and 8).

A worker is a process core starts, never a plugin's. It runs ``django.setup()`` once, holds one
database connection, and imports one document at a time. Everything it needs to import as the
run arrives in the descriptor the run's context built (``RunContext.import_descriptor``): the
actor, the scopes, the batch stamp and the run's redaction values, and how a document is imported
as that kind of run. It takes nothing else, no plugin code runs here, and nothing here is
particular to a collector.

Nothing in this module is imported at module level from Django or the grid: the parent names
these functions to a ``ProcessPoolExecutor``, and the worker imports the rest after its own
``django.setup()``.
"""

from __future__ import annotations

import contextvars
from typing import Any

#: While a query runs, Postgres checks this often whether the worker is still connected, and
#: cancels the query once it is not (rule 9, Q145c). The backstop for when core itself is gone.
CLIENT_CONNECTION_CHECK_INTERVAL = "5s"


def _check_the_client(sender: Any, connection: Any, **_: Any) -> None:
    """Set the lost-client check on every connection this worker opens."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SET client_connection_check_interval = %s", [CLIENT_CONNECTION_CHECK_INTERVAL])


def start_worker(databases: dict[str, str]) -> None:
    """Run once in each worker process: set Django up, and connect where the parent is connected.

    ``databases`` names the database each alias of the parent uses. A worker started by
    forkserver or spawn reads its settings afresh, and those name the database the settings file
    names; the parent's may differ (a test database), so the parent says which.
    """
    import django

    django.setup()

    from django.db import connections
    from django.db.backends.signals import connection_created

    # Close anything inherited before this process opens a connection of its own (rule 7).
    connections.close_all()
    for alias, name in databases.items():
        connections.settings[alias]["NAME"] = name
    connection_created.connect(_check_the_client, dispatch_uid="tap_cares.parallel_worker.check_the_client")


def import_document(descriptor: Any, document: Any, dangling_edge_mode: str) -> Any:
    """Import one document as the run described by ``descriptor``; the import's own result.

    Each document runs in a fresh ``contextvars.Context`` built from the descriptor, never in
    whatever the worker held from the document before (rule 8).
    """
    return contextvars.Context().run(_import_in_fresh_context, descriptor, document, dangling_edge_mode)


def _import_in_fresh_context(descriptor: Any, document: Any, dangling_edge_mode: str) -> Any:
    from django.contrib.auth import get_user_model
    from django.db import close_old_connections

    from tap_auth.actors import acting_as

    close_old_connections()
    try:
        actor = get_user_model().objects.get(pk=descriptor.actor_id)
        with acting_as(actor):
            # The descriptor says how its kind of run imports a document; the worker knows no kind.
            return descriptor.import_one(document, dangling_edge_mode=dangling_edge_mode)
    finally:
        # The connection is cleaned up after each document (rule 7), as a request's is.
        close_old_connections()
