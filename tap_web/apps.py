"""TAP Web application configuration."""

from typing import Any

from django.apps import AppConfig

from tap_web.dimensions import WEB_DIMENSIONS


class TapWebConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tap_web"
    verbose_name = "TAP Web"

    # Top-level URL prefixes this app mounts, reserved against Page slugs
    # (req-web-page-slug-sanitize.sec). Collected across all apps by
    # tap_web.reserved.get_reserved_url_prefixes(); see tap_web/reserved.py.
    # tap_web owns /panel and /object (see tap_web/urls.py); /admin and /auth
    # are project-level and declared in tap_web.reserved; /api and /viz are
    # declared by tap_api and tap_viz respectively.
    reserved_url_prefixes: list[str] = ["/panel", "/object"]

    # Same format as TapPluginConfig.edge_types.
    # Processed by register_edge_types_from_list() on startup.
    # Every entry declares its identity (req-grid-edge-identity-declaration). All three are plain
    # keys: one relationship per (source, target) is the whole fact. USES_PANEL's hotlink mirrors
    # the page's panel list as a set, so a panel placed twice on one page is still one edge.
    edge_types: list[dict[str, Any]] = [
        {
            "slug": "USES_PANEL",
            "at_most_one_live_per_source": False,
            "name": "Uses Panel",
            "identity": {"discriminators": []},
            "description": "Page embeds a panel.",
            "sources": [{"type": "page"}],
            "targets": [{"type": "panel"}],
            "default_dimensions": WEB_DIMENSIONS,
            # Type-authored properties only. The 'hotlink' participation payload
            # is system-owned (req-grid-edge-schema-required-5): its shape is
            # validated centrally by tap_grid.hotlink.EDGE_HOTLINK_PAYLOAD_SCHEMA
            # and per-type schemas may not redeclare it. Presence/correspondence
            # is enforced by hotlink validation itself (exact-mode mirror of the
            # Page.definition panel list), which is stricter than a required-key
            # check ever was.
            "property_schema": {
                "type": "object",
                "properties": {
                    "variable_map": {
                        "type": "object",
                        "properties": {
                            "tap_page_vars": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                            "tap_page_persistent_vars": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                        },
                    },
                    # Fixed panel inputs (req-web-page-plink-9): panel-local input
                    # name -> the value this page pins. Laid over the page's query
                    # string when the slot's panel URL is built; fixed wins over
                    # the URL. Strings only — they travel as query parameters.
                    "inputs": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                    },
                },
            },
        },
        {
            "slug": "USES_SEARCH",
            "at_most_one_live_per_source": False,
            "name": "Uses Search",
            "identity": {"discriminators": []},
            "description": "Panel references a Search object as its data source (req-web-stdpanel-table-search).",
            "sources": [{"type": "panel"}],
            "targets": [{"type": "search"}],
            "default_dimensions": WEB_DIMENSIONS,
        },
        {
            # req-web-nav-explicit-parent-edge. Direction: the CHILD page is the source
            # and NESTS_UNDER its parent page (the target). Navigation-only: it moves
            # where the child appears in the breadcrumb, palette tree, sibling popover,
            # column view and nav index; the child's URL is unchanged. Any writer may
            # draw it (typically an instance plugin nesting other plugins' pages under
            # its own), so neither page's owner has to name the other. A reference, not
            # containment: retiring the parent never retires the child.
            "slug": "NESTS_UNDER",
            "at_most_one_live_per_source": False,
            "name": "Nests Under",
            "identity": {"discriminators": []},
            "description": (
                "The source page NESTS_UNDER the target page: navigation surfaces show the source as a child "
                "of the target instead of its URL-derived parent. The source page's URL does not change. When "
                "a page has several, the parent with the highest nav_weight wins, then the lower slug; a cycle "
                "falls back to the URL-derived parent."
            ),
            "sources": [{"type": "page"}],
            "targets": [{"type": "page"}],
            "default_dimensions": WEB_DIMENSIONS,
            # The relationship carries no data: the pair of pages is the whole fact.
            # A closed empty schema refuses any property instead of accepting one
            # unvalidated (req-grid-edge-schema-required).
            "property_schema": {"type": "object", "additionalProperties": False, "properties": {}},
        },
    ]

    def ready(self) -> None:
        from tap_plugins.base import register_edge_types_from_list
        from tap_web.editor import EditorDescriptor
        from tap_web.panels.chart import ChartPanelType
        from tap_web.panels.flip_panel import FlipPanelType
        from tap_web.panels.html import HtmlPanelType
        from tap_web.panels.stat_card_panel import StatCardPanelType
        from tap_web.panels.table_panel import TablePanelType
        from tap_web.panels.text_panel import TextPanelType
        from tap_web.registry import panel_type_registry, register_editor

        register_edge_types_from_list(self.edge_types)

        # The landing node is retired (tap#340, req-web-page-landing-14): the root is
        # decided in the boot profile. An older plugin pin still seeding it is
        # stripped at the seeding boundary with this reason, never failed.
        from tap_grid.registry import retire_entity_type

        retire_entity_type(
            "landing_page",
            "removed 2026-09-08 (tap#340): the root URL is the operator's decision in the boot "
            "profile (web.landing_entity_id + web.landing_slug); re-publish the bundle without "
            "the landing_page node and its USES_LANDING_PAGE edge",
        )

        # The web.landing health probe (req-web-page-landing-13), registered from
        # tap_web's own boundary so the dependency runs tap_web -> tap_health; the
        # probe body runs later, so this is ready()-safe. Non-critical: a wrong
        # landing page is loud, never a reason to call the instance unfit.
        from tap_health.registry import register_health_probe
        from tap_health.selection import READINESS
        from tap_web.health import probe_web_landing

        register_health_probe("web.landing", probe_web_landing, sets=(READINESS,), group="tap_web", critical=False)
        from tap_web.panels.batch_list import BatchListPanelType
        from tap_web.panels.batch_summary import BatchSummaryPanelType
        from tap_web.panels.batch_viewer import BatchViewerPanelType
        from tap_web.panels.editor_panel import EditorPanelType
        from tap_web.panels.sequence_nav import SequenceNavPanelType
        from tap_web.panels.viewer_panel import ViewerPanelType

        panel_type_registry.register("text", TextPanelType)
        panel_type_registry.register("table", TablePanelType)
        panel_type_registry.register("stat-cards", StatCardPanelType)
        panel_type_registry.register("flip", FlipPanelType)
        panel_type_registry.register("viewer", ViewerPanelType)
        panel_type_registry.register("editor", EditorPanelType)
        panel_type_registry.register("chart", ChartPanelType)
        panel_type_registry.register("html", HtmlPanelType)
        panel_type_registry.register("sequence-nav", SequenceNavPanelType)
        panel_type_registry.register("batch-viewer", BatchViewerPanelType)
        panel_type_registry.register("batch-summary", BatchSummaryPanelType)
        panel_type_registry.register("batch-list", BatchListPanelType)

        class _PanelEditorDescriptor(EditorDescriptor):
            """Redirects /object/panel/.../edit/ to the panel-specific editor."""

            entity_type = "panel"

            def get_editor_initial(self, obj: Any) -> dict[str, Any]:
                return {}

            def handle_save(self, form: Any, obj: Any, request: Any) -> Any:
                raise NotImplementedError

            def get_form_class(self, obj: Any) -> None:
                return None

            def get_extra_context(self, obj: Any) -> dict[str, Any]:
                from django.urls import reverse

                from tap_web.page import build_url_id

                return {
                    "edit_url_override": reverse(
                        "panel-edit", kwargs={"panel_url_id": build_url_id(obj.slug, obj.entity_id)}
                    )
                }

        register_editor(_PanelEditorDescriptor())
