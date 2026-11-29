"""The probe migrations' operations, shared by the three variants' migration modules."""

from typing import Any

from django.db import migrations, models
from django.db.models import F, Value
from django.db.models.functions import Concat, Now

from tap.migration_transforms import Transform

SUFFIX = " [probe 0002]"

INITIAL = [
    migrations.CreateModel(
        name="UpgradeProbe",
        fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("label", models.CharField(blank=True, default="", max_length=64)),
        ],
        options={"db_table": "tap_upgrade_probe"},
    ),
]

ADD_MARKER = migrations.AddField(
    model_name="upgradeprobe",
    name="marker",
    field=models.CharField(blank=True, default="", max_length=64),
)

#: What 0002 declares: the fixture plugin's descriptions, rewritten in place.
TRANSFORMS = (
    Transform(
        table="validation_sample__sample_node",
        columns=("description",),
        reason="the probe's representative transform: appends a suffix to every sample node's description",
    ),
)

#: 0002 runs after the fixture plugin's last migration (whichever is installed), whose rows it rewrites.
DEPENDENCIES = [("tap_upgrade_probe", "0001_baseline"), ("validation_sample", "__latest__")]


def rewrite_descriptions(apps: Any, schema_editor: Any) -> None:
    sample = apps.get_model("validation_sample", "SampleNode")
    sample._base_manager.update(description=Concat(F("description"), Value(SUFFIX)))


def rewrite_and_touch(apps: Any, schema_editor: Any) -> None:
    """The declared rewrite, plus an undeclared one: it re-stamps each rewritten node's spine
    ``updated_at``, as a migration that re-saves rows does. Nothing a reader would call data, and
    exactly what a digest that skips timestamps would miss."""
    rewrite_descriptions(apps, schema_editor)
    sample = apps.get_model("validation_sample", "SampleNode")
    entity = apps.get_model("tap_grid", "Entity")
    ids = sample._base_manager.values_list("entity_id", flat=True)
    entity._base_manager.filter(id__in=ids).update(updated_at=Now())
