"""SampleReception — what one accepted request to the sample receiver mints (req-tap-cares-receiver-sample).

A run-minted type: it inherits `RunMinted`, and `tap_run_id` is its whole natural key, so one
reception has one node. The route's opt-in reception (`tap_cares.receivers.reception`) stamps it
with its `ReceptionJob`'s id. It is found by `tap_run_id`; there is no edge from the job to it.

Spec: tap_cares/specs/spec-tap-cares-receiver.md
"""

from typing import Any, ClassVar

from django.db import models

from tap_cares.runs import RunMinted
from tap_grid.event_time import NO_EVENT_TIME, NoEventTime
from tap_grid.models import BaseModel, Entity, clamp_to_fields

_FIELD_CRUD_SCHEMA: dict[str, Any] = {
    "message": {"type": "string", "minLength": 1},
}


def display_name(message: str) -> str:
    """The node's display name: the message, cut to what an entity's name holds.

    The message is sender input with no upper bound but the receiver's body limit, and is kept
    whole in the `message` field. An entity's name is a bounded column (`Entity.name`), so the name
    is the message's leading characters, as many as that column holds (`clamp_to_fields`).
    """
    return clamp_to_fields(message, (Entity, "name"))


class SampleReception(RunMinted, BaseModel):
    """The message one signed request to the sample receiver carried."""

    ENTITY_TYPE: ClassVar[str] = "validation_sample__sample_reception"
    ENTITY_NAME: ClassVar[str] = "Sample Reception"
    ENTITY_DESCRIPTION: ClassVar[str] = (
        "The result one accepted request to the validation_sample receiver mints: the message its signed "
        "JSON body carried."
    )
    # A reception's own result: found again by the run that minted it (req-tap-cares-run-id).
    NATURAL_KEY: ClassVar[tuple[str, ...]] = ("tap_run_id",)
    # Nothing here says when a thing happened in the world (req-grid-entity-event-time rule 1).
    EVENT_TIME: ClassVar[NoEventTime] = NO_EVENT_TIME

    # The stamp is declared nowhere here: the mixin supplies the field and its schema entry.
    FIELD_CRUD_SCHEMA: ClassVar[dict[str, Any]] = _FIELD_CRUD_SCHEMA
    CREATE_REQUIRED: ClassVar[list[str]] = ["message"]
    REPLACE_REQUIRED: ClassVar[list[str]] = ["message"]

    message = models.TextField()

    class Meta(BaseModel.Meta):
        db_table = "validation_sample__sample_reception"

    def get_name(self) -> str:
        return display_name(self.message)

    def __str__(self) -> str:
        return self.message
