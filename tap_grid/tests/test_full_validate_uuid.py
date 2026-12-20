"""A UUID field value is checked as its canonical string, as a date is checked as its ISO text (tap#2010, pinning 5b-2b's
UUID failure).

`BaseModel.full_validate` runs each FIELD_VALIDATION_SCHEMA jsonschema entry on the instance's field value. A row read
back from the database holds a UUIDField as a `uuid.UUID`, which JSON Schema (strings only) rejects with
"UUID(...) is not of type 'string', 'null'". The parent link of a workflow step is exactly that case: its schema is a
uuid-format string, and its value comes back as a UUID. The fix is at this encoding boundary, the same place dates are
handled: the value is serialized to its canonical string before the schema check. No other validation changes.
"""

from __future__ import annotations

import uuid

import pytest
from django.core.exceptions import ValidationError


@pytest.mark.spec("req-grid-entity-validation-11")
def test_a_uuid_value_is_checked_as_its_canonical_string() -> None:
    from tap_cares.models import CollectionJob

    job = CollectionJob(parent_run_id=uuid.UUID("01a27cd6-cc34-75bb-b0e6-27456ff68520"), step_name="fetch")
    try:
        job.full_validate()
    except ValidationError as exc:
        errors = exc.message_dict
        assert "parent_run_id" not in errors, f"a UUID value was refused by its string schema: {errors['parent_run_id']}"


@pytest.mark.spec("req-grid-entity-validation-11")
def test_a_uuid_string_value_still_validates() -> None:
    from tap_cares.models import CollectionJob

    job = CollectionJob(parent_run_id="01a27cd6-cc34-75bb-b0e6-27456ff68520", step_name="fetch")
    try:
        job.full_validate()
    except ValidationError as exc:
        assert "parent_run_id" not in exc.message_dict
