"""The probe's one table. The ``head`` and ``corrupt`` variants carry the column ``0002`` adds."""

import os

from django.db import models

from tap_boot.tests.upgrade_probe import ENV, SOURCE


class UpgradeProbe(models.Model):
    label = models.CharField(max_length=64, default="", blank=True)
    if os.environ.get(ENV) != SOURCE:
        marker = models.CharField(max_length=64, default="", blank=True)

    class Meta:
        db_table = "tap_upgrade_probe"

    def __str__(self) -> str:
        return self.label
