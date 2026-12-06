"""The worker process side of ``ctx.submit_grift_batches`` (req-tap-cares-collector-parallel rules 7 and 8).

A worker is a process core starts, never a plugin's. It runs ``django.setup()`` once, holds one
database connection, and imports one document at a time. Everything it needs to import as the
run arrives in the descriptor the run's context built (``RunContext.import_descriptor``): the
actor, the scopes, the batch stamp and the run's redaction values, and how a document is imported
as that kind of run. It takes nothing else, and nothing here is particular to a collector.

What runs here, exactly. ``django.setup()`` imports every installed app, and a plugin is an
installed app: its package, its models and its ``AppConfig.ready()`` are imported and run in a
worker as they are in every TAP process, because the import needs the plugin's types to write
them. What never runs in a worker is a component: no collector, emitter or action class is
constructed, and none of its methods is called. The worker calls core's import and nothing else.

The masker. A worker is a new process, so the process masker starts with none of the values the
run's process masks. The descriptor carries them, and the worker masks each before it imports
(``tap.secret_masker.mask_value``), so a line the import logs in a worker is scrubbed as it would
be in the run's own process. What a worker returns or raises crosses back to the run's process
and is scrubbed there, where the report is sealed.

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


def name_the_parents_databases(databases: dict[str, str]) -> None:
    """Point each of this process's database aliases at the database the parent uses.

    Before ``django.setup()``: setting Django up imports every installed app and runs its
    ``AppConfig.ready()``, and a hook that queried there would otherwise reach the database the
    settings file names, which under a test run or any re-pointed alias is not the parent's
    (PR# 1715 - tap, Codex). Reading ``settings`` loads the settings module and nothing else; the
    connection handler takes these same dictionaries when the first connection is asked for.
    """
    from django.conf import settings

    unknown = sorted(alias for alias in databases if alias not in settings.DATABASES)
    if unknown:
        raise RuntimeError(
            f"the parent names database alias(es) {', '.join(unknown)} that this worker's settings do not define; "
            "a worker reads the same settings module as its parent"
        )
    for alias, name in databases.items():
        settings.DATABASES[alias]["NAME"] = name


def start_worker(databases: dict[str, str]) -> None:
    """Run once in each worker process: connect where the parent is connected, then set Django up.

    ``databases`` names the database each alias of the parent uses. A worker started by
    forkserver or spawn reads its settings afresh, and those name the database the settings file
    names; the parent's may differ (a test database), so the parent says which, and the worker
    takes the names before anything of Django or an installed app can open a connection.
    """
    import django

    name_the_parents_databases(databases)
    django.setup()

    from django.db import connections
    from django.db.backends.signals import connection_created

    # Close anything opened or inherited before this process imports a document (rule 7). The
    # names are stated again on the handler: it holds the same dictionaries, and this keeps the
    # worker right if a later Django copies them.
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


def mask_run_values(descriptor: Any) -> None:
    """Mask, in this process, every value the run's own process masks (rule 8).

    Before anything of the document is touched, so nothing the import logs here can carry one in
    the clear. A value stays masked for the life of the worker, which ends with its run.
    """
    from tap.secret_masker import mask_value

    for value in descriptor.redact_values:
        mask_value(value)


def _import_in_fresh_context(descriptor: Any, document: Any, dangling_edge_mode: str) -> Any:
    from django.contrib.auth import get_user_model
    from django.db import close_old_connections

    from tap_auth.actors import acting_as

    mask_run_values(descriptor)
    close_old_connections()
    try:
        actor = get_user_model().objects.get(pk=descriptor.actor_id)
        # The actor, in the batch scope the run's own process holds while it runs: what the import
        # writes beside its own batch (the run's count of rows) joins the batch it would there.
        with acting_as(
            actor,
            batch_id=descriptor.scope_batch_id,
            batch_name=descriptor.scope_batch_name,
            batch_description=descriptor.scope_batch_description,
        ):
            # The descriptor says how its kind of run imports a document; the worker knows no kind.
            return descriptor.import_one(document, dangling_edge_mode=dangling_edge_mode)
    finally:
        # The connection is cleaned up after each document (rule 7), as a request's is.
        close_old_connections()
