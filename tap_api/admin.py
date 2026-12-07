"""The route switch in the admin, read-only: flips go through ``manage.py api_route`` (req-tap-api-route-switch)."""

from __future__ import annotations

from typing import Any

from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from tap_api.models import ApiRoute


@admin.register(ApiRoute)
class ApiRouteAdmin(SimpleHistoryAdmin):
    list_display = ("app_label", "serving", "changed_at")
    readonly_fields = ("app_label", "serving", "changed_at")

    def has_add_permission(self, request: Any) -> bool:
        return False

    def has_change_permission(self, request: Any, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: Any, obj: Any = None) -> bool:
        return False
