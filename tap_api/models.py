"""The route switch: one row per switched app mount (req-tap-api-route-switch; ruling l1, owner Q2).

A missing row means off, and so does ``serving=False``. Every flip is kept by simple-history with who
made it and when. Written only through :func:`tap_api.switch.set_serving`.
"""

from __future__ import annotations

from django.db import models
from simple_history.models import HistoricalRecords


class ApiRoute(models.Model):
    """Whether the mount ``/api/<app_label>/`` serves its non-session operations."""

    #: Django's own column for an app label is 100 characters (``django_content_type.app_label``).
    app_label = models.CharField(max_length=100, unique=True)
    serving = models.BooleanField(default=False)
    changed_at = models.DateTimeField(auto_now=True)
    #: Set when the last flip was a boot record's act, not a person's (req-boot-record-operator-2):
    #: ``{"profile", "digest", "run_id", "source"}``. Null when a person made it. History keeps it
    #: per flip beside the user, so a record's act never reads as the bootloader actor's alone.
    record_act = models.JSONField(null=True, blank=True)
    history = HistoricalRecords()

    class Meta:
        verbose_name = "API route switch"
        verbose_name_plural = "API route switches"

    def __str__(self) -> str:
        return f"/api/{self.app_label}/: {'on' if self.serving else 'off'}"
