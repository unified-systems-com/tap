"""Receivers became tap_api routes (ruling l1, unified-systems-com/tap#1766): the columns added.

The first of three: ``api_label`` on ``Receiver`` and ``ReceptionJob`` and ``credential_kind`` on
``ReceptionJob``, empty for now. ``0018_receivers_become_routes_versions`` carries the stored rows and
``0019_receivers_become_routes_drops`` drops what the new versions have no place for. A migration that
rewrites rows does nothing else (req-boot-upgrade-parity-9).
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tap_cares", "0016_receiver_activation_versions"),
    ]

    operations = [
        migrations.AddField(
            model_name="receiver", name="api_label", field=models.CharField(default="", max_length=100)
        ),
        migrations.AddField(
            model_name="historicalreceiver",
            name="api_label",
            field=models.CharField(db_index=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="receptionjob",
            name="api_label",
            field=models.CharField(db_index=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="historicalreceptionjob",
            name="api_label",
            field=models.CharField(db_index=True, default="", max_length=100),
        ),
        migrations.AddField(
            model_name="receptionjob", name="credential_kind", field=models.CharField(default="", max_length=32)
        ),
        migrations.AddField(
            model_name="historicalreceptionjob",
            name="credential_kind",
            field=models.CharField(default="", max_length=32),
        ),
    ]
