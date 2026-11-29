from django.db import migrations

from tap_boot.tests.upgrade_probe.operations import INITIAL


class Migration(migrations.Migration):
    initial = True
    operations = INITIAL
