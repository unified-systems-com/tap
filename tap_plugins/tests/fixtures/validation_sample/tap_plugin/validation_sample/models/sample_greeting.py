"""SampleGreeting — the result one run of the sample action mints (req-tap-cares-action-sample).

A run-minted type: it inherits `RunMinted`, and `tap_run_id` is its whole natural key, so one run
has one greeting. `ctx.submit_grift` stamps it with the `ActionJob`'s entity id
(req-tap-cares-action-writes-1). It is found by `tap_run_id`; there is no edge from the job to it.

Spec: tap_cares/specs/spec-tap-cares-action.md
"""

from typing import Any, ClassVar

from django.db import models

from tap_cares.runs import RunMinted
from tap_grid.event_time import NO_EVENT_TIME, NoEventTime
from tap_grid.models import BaseModel, Entity, clamp_to_fields

_FIELD_CRUD_SCHEMA: dict[str, Any] = {
    "greeting": {"type": "string", "minLength": 1},
    "previous_run_id": {"type": ["string", "null"], "format": "uuid"},
}


def display_name(greeting: str) -> str:
    """The node's display name: the greeting, cut to what an entity's name holds.

    The greeting is a setting with no upper bound and is kept whole in the `greeting` field. An
    entity's name is a bounded column (`Entity.name`), and a longer value is refused by the
    database, not shortened. So the name is the greeting's leading characters, as many as that
    column holds, read off the field and not written here as a number (`clamp_to_fields`).
    """
    return clamp_to_fields(greeting, (Entity, "name"))


class SampleGreeting(RunMinted, BaseModel):
    """What one run of the sample action said, and the run it followed."""

    ENTITY_TYPE: ClassVar[str] = "validation_sample__sample_greeting"
    ENTITY_NAME: ClassVar[str] = "Sample Greeting"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "The result one run of the validation_sample action mints: the greeting it was configured with and "
        "the id of the run before it in the same series."
    )
    # A run's own result: found again by the run that minted it (req-tap-cares-run-id).
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("tap_run_id",)
    # Nothing here says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME

    # The stamp is declared nowhere here: the mixin supplies the field and its schema entry.
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = _FIELD_CRUD_SCHEMA
    CREATE_REQUIRED: ClassVar[list[str]] = ["greeting"]
    REPLACE_REQUIRED: ClassVar[list[str]] = ["greeting"]

    greeting = models.TextField()
    # Null on the first run of a series: there was no run before it (unobserved is null, not "").
    previous_run_id = models.UUIDField(null=True, blank=True)

    class Meta(BaseModel.Meta):
        db_table = "validation_sample__sample_greeting"

    def get_name(self) -> str:
        return display_name(self.greeting)

    def __str__(self) -> str:
        return self.greeting
