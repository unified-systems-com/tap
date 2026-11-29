from django.db import migrations

from tap_boot.tests.upgrade_probe.operations import ADD_MARKER, DEPENDENCIES, TRANSFORMS, rewrite_and_touch


class Migration(migrations.Migration):
    dependencies = DEPENDENCIES
    operations = [ADD_MARKER, migrations.RunPython(rewrite_and_touch, migrations.RunPython.noop)]
    tap_transforms = TRANSFORMS
