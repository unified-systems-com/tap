"""The graph panel's backdrop: grid (default) or dots (req-viz-panel-background).

Covers -1 (the option's values, refused at config validation), -2 (dots replace the grid), -3 (grid without
the key; grid is the default, Q78), and -4 (the backdrop is on the container, so it is static under pan and zoom).
"""

from __future__ import annotations

import re
from pathlib import Path

import jsonschema
import pytest

from tap_viz.panels.graph_panel import GRAPH_CONFIG_SCHEMA, _background_class, _error_ctx

CSS = (Path(__file__).resolve().parents[1] / "static" / "tap_viz" / "css" / "panel-graph.css").read_text()
TEMPLATE = (Path(__file__).resolve().parents[1] / "templates" / "tap_viz" / "panels" / "graph_panel.html").read_text()


def _rule(selector: str) -> str:
    """The body of one CSS rule, by its selector."""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, f"no CSS rule for {selector}"
    return match.group(1)


class TestOptionValues:
    @pytest.mark.spec("req-viz-panel-background-1")
    @pytest.mark.parametrize("value", ["grid", "dots"])
    def test_the_two_values_pass_the_schema(self, value):
        jsonschema.validate({"background": value}, GRAPH_CONFIG_SCHEMA)

    @pytest.mark.spec("req-viz-panel-background-1")
    @pytest.mark.parametrize("value", ["stripes", "", "GRID", 1, None])
    def test_any_other_value_is_refused_at_validation(self, value):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate({"background": value}, GRAPH_CONFIG_SCHEMA)

    @pytest.mark.spec("req-viz-panel-background-1")
    @pytest.mark.parametrize("value", ["stripes", [], ["dots"], {}, {"dots": True}, 1, True])
    def test_a_refused_value_degrades_to_the_grid_in_the_view(self, value):
        # A stored list or dict must fall back too: it is unhashable, so a membership test on it would raise.
        assert _background_class({"background": value}) == "tap-cy-static-grid"

    @pytest.mark.spec("req-viz-panel-background-1")
    def test_the_schema_describes_the_option(self):
        assert GRAPH_CONFIG_SCHEMA["properties"]["background"]["description"]


class TestDotsReplaceTheGrid:
    @pytest.mark.spec("req-viz-panel-background-2")
    def test_dots_select_the_dot_backdrop_class(self):
        assert _background_class({"background": "dots"}) == "tap-cy-static-dots"

    @pytest.mark.spec("req-viz-panel-background-2")
    def test_the_dot_backdrop_draws_no_grid_lines(self):
        body = _rule(".tap-cy-static-dots")
        assert "radial-gradient" in body
        assert "linear-gradient" not in body

    @pytest.mark.spec("req-viz-panel-background-2")
    def test_the_grid_css_is_unchanged(self):
        body = _rule(".tap-cy-static-grid")
        assert body.count("linear-gradient") == 2
        assert "40px 40px" in body

    @pytest.mark.spec("req-viz-panel-background-2")
    def test_the_dots_pitch_is_eighteen_pixels(self):
        assert "18px 18px" in _rule(".tap-cy-static-dots")


class TestGridIsTheDefault:
    @pytest.mark.spec("req-viz-panel-background-3")
    @pytest.mark.parametrize("config", [None, {}, {"height": "420px"}])
    def test_without_the_key_the_panel_draws_the_grid(self, config):
        assert _background_class(config) == "tap-cy-static-grid"

    @pytest.mark.spec("req-viz-panel-background-3")
    def test_the_error_context_carries_the_grid_class(self):
        assert _error_ctx("boom")["graph_background_class"] == "tap-cy-static-grid"


class TestStaticBackdrop:
    @pytest.mark.spec("req-viz-panel-background-4")
    def test_the_class_is_on_the_container_not_the_canvas(self):
        container = re.search(r'id="tap-graph-container-[^"]*"\s*\n\s*class="\{\{ graph_background_class \}\}', TEMPLATE)
        assert container, "the graph container carries the backdrop class from the view context"

    @pytest.mark.spec("req-viz-panel-background-4")
    def test_the_dot_backdrop_does_not_scroll_with_the_content(self):
        assert "background-attachment" not in _rule(".tap-cy-static-dots")
