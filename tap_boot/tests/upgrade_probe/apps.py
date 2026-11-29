from django.apps import AppConfig


class UpgradeProbeConfig(AppConfig):
    name = "tap_boot.tests.upgrade_probe"
    label = "tap_upgrade_probe"
    default_auto_field = "django.db.models.BigAutoField"
