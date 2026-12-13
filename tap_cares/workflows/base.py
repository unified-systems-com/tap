"""WorkflowBase: the abstract base of a tap_cares workflow (req-tap-cares-workflow-declaration).

A workflow declares, in its own class body: ``WORKFLOW_VERSION``, ``DEADLINE``, its manifest of reach
(``MANIFEST``: entries ``(kind, key, (min, max))``), and ``on_step_failure(self, step)``, which is
required and never inherited (Q70). Its ``act(self, ctx)`` starts steps through ``ctx.start_run``
(the start call lands in PR 4).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import timedelta
from typing import Any, ClassVar

__all__ = ["WorkflowBase"]


class WorkflowBase(ABC):
    """Base class every registered workflow subclasses."""

    WORKFLOW_VERSION: ClassVar[int]
    DEADLINE: ClassVar[timedelta]
    MANIFEST: ClassVar[frozenset[tuple[str, str, tuple[int, int]]]]

    @abstractmethod
    def act(self, ctx: Any) -> None:
        """Do the work: start steps through ``ctx`` and report how the run went."""

    def on_step_failure(self, step: Any) -> None:
        """Declared by every workflow; the base defines none, so an inherited one is refused at registration."""
        raise NotImplementedError(f"{type(self).__name__} must declare its own on_step_failure(self, step)")
