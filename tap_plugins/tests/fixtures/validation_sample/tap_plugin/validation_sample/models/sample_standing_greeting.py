"""SampleStandingGreeting — the persistent node the sample action maintains (req-tap-cares-action-sample).

One per run configuration: the greeting that configuration currently says. It outlives every run,
so it carries no `tap_run_id`; it is marked with the configuration's entity id, a plain indexed field
that is also its natural key, so a repeated write lands on the one row and two configurations of
the action keep their own (req-tap-cares-action-writes, "An action knows which persistent results
are its own").

Spec: tap_cares/specs/spec-tap-cares-action.md
"""

from typing import Any, ClassVar

from django.db import models
from tap_plugin.validation_sample.models.sample_greeting import display_name

from tap_grid.event_time import NO_EVENT_TIME, NoEventTime
from tap_grid.models import BaseModel

_FIELD_CRUD_SCHEMA: dict[str, Any] = {
    "run_configuration_id": {"type": "string", "format": "uuid"},
    "greeting": {"type": "string", "minLength": 1},
}


class SampleStandingGreeting(BaseModel):
    """The greeting one configuration of the sample action currently stands at."""

    ENTITY_TYPE: ClassVar[str] = "validation_sample__sample_standing_greeting"
    ENTITY_NAME: ClassVar[str] = "Sample Standing Greeting"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "The persistent node the validation_sample action maintains: one per run configuration, holding the "
        "greeting that configuration's last complete write left."
    )
    # The configuration that maintains it: the mark that tells one series' node from another's.
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("run_configuration_id",)
    # Nothing here says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME

    FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = _FIELD_CRUD_SCHEMA
    CREATE_REQUIRED: ClassVar[list[str]] = ["run_configuration_id", "greeting"]
    REPLACE_REQUIRED: ClassVar[list[str]] = ["run_configuration_id", "greeting"]

    run_configuration_id = models.UUIDField(db_index=True)
    greeting = models.TextField()

    class Meta(BaseModel.Meta):
        db_table = "validation_sample__sample_standing_greeting"

    def get_name(self) -> str:
        return display_name(self.greeting)

    def __str__(self) -> str:
        return self.greeting
