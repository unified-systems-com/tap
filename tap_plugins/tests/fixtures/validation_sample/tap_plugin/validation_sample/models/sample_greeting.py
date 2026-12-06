"""SampleGreeting — the result one run of the sample action mints (req-tap-cares-action-sample).

A run-minted type: `run_id` is its whole natural key, so one run has one greeting, and
`ctx.submit_grift` stamps it with the `ActionJob`'s entity id (req-tap-cares-action-writes-1). It is
found by `run_id`; there is no edge from the job to it.

Spec: tap_cares/specs/spec-tap-cares-action.md
"""

from typing import Any, ClassVar

from django.db import models

from tap_grid.event_time import NO_EVENT_TIME, NoEventTime
from tap_grid.models import BaseModel

_FIELD_CRUD_SCHEMA: dict[str, Any] = {
    "run_id": {"type": "string", "format": "uuid"},
    "greeting": {"type": "string", "minLength": 1},
    "previous_run_id": {"type": ["string", "null"], "format": "uuid"},
}


class SampleGreeting(BaseModel):
    """What one run of the sample action said, and the run it followed."""

    ENTITY_TYPE: ClassVar[str] = "validation_sample__sample_greeting"
    ENTITY_NAME: ClassVar[str] = "Sample Greeting"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "The result one run of the validation_sample action mints: the greeting it was configured with and "
        "the id of the run before it in the same series."
    )
    # A run's own result: found again by the run that minted it (req-tap-cares-run-id).
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("run_id",)
    # Nothing here says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = _FIELD_CRUD_SCHEMA
    CREATE_REQUIRED: ClassVar[list[str]] = ["run_id", "greeting"]
    REPLACE_REQUIRED: ClassVar[list[str]] = ["run_id", "greeting"]

    run_id = models.UUIDField(db_index=True)
    greeting = models.TextField()
    # Null on the first run of a series: there was no run before it (unobserved is null, not "").
    previous_run_id = models.UUIDField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "validation_sample__sample_greeting"

    def get_name(self) -> str:
        return self.greeting

    def __str__(self) -> str:
        return self.greeting
