"""A run carries the provenance of the request that started it into its worker (owner ruling 2026-12-06, Q13c).

A collector, emitter or action run started while serving a credentialed request records the request's
open batch provenance (:mod:`tap_grid.batch_provenance`) on its job, in ``request_provenance``, in the
same write that creates the job. The worker task re-opens it around the whole run, so every batch the
run creates later is stamped as the request's own are, and the run's writes into its lifecycle batch
(created during the request, so stamped) still pass the join rule (Q13b). A run started by the
scheduler, at boot or by a session user carries ``{}`` and re-opens nothing.

The token's scope ceiling is not carried: the run executes as its component's program actor, and the
ceiling governs who may start it (owner ruling 2026-12-06, Q17a; cutting the run's own checks, Q17b, is
deferred, tap#1804).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])


def current_request_provenance() -> dict[str, Any]:
    """The provenance to record on a job being created now: what the request has open, or ``{}``."""
    from tap_grid.batch_provenance import current

    return current()


def recorded_provenance(job_model: type, job_id: Any) -> dict[str, Any]:
    """The provenance a run's job recorded, for its worker to re-open; ``{}`` when it recorded none.

    A job that cannot be found re-opens nothing and is logged: its run's later batches go unstamped, and
    the task's own missing-job handling decides what the run does.
    """
    job = job_model.objects.filter(entity_id=job_id).first() if job_id else None  # type: ignore[attr-defined]
    if job is None:
        logger.warning(
            "[c7e2] run provenance: no %s %s to read request_provenance from; its batches go unstamped",
            getattr(job_model, "__name__", job_model),
            job_id,
        )
        return {}
    return dict(getattr(job, "request_provenance", None) or {})


def carries_request_provenance(job_model: type, job_id_param: str) -> Callable[[F], F]:
    """Re-open the job's recorded request provenance around the decorated task body."""

    def decorate(task_body: F) -> F:
        @functools.wraps(task_body)
        def run(*args: Any, **kwargs: Any) -> Any:
            from tap_grid.batch_provenance import reopened

            job_id = kwargs.get(job_id_param)
            if job_id is None:
                import inspect

                bound = inspect.signature(task_body).bind_partial(*args, **kwargs)
                job_id = bound.arguments.get(job_id_param)
            with reopened(recorded_provenance(job_model, job_id)):
                return task_body(*args, **kwargs)

        return run  # type: ignore[return-value]

    return decorate
