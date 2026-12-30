"""A layout module path takes one form, on the server and in the browser (req-viz-layout-dual-mode-5, -6).

The server half is the pattern on `Layout.definition.js_file`, checked on every validated write and
by the version link. The browser half is `resolveLayoutUrl` in the runtime's `layout-loader.js`. It is
covered two ways: `js/layout_loader.test.mjs` runs the real function under `node --test` (skipped,
loudly, where node is absent), and the tests here read the shipped source, which needs no node, and
hold its pattern identical to the server's.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from django.core.exceptions import ValidationError

from tap_grid.models import Entity
from tap_grid.version_links import RecordRefused, Step
from tap_viz.layout_module_path import LAYOUT_MODULE_PATH_PATTERN, is_layout_module_path
from tap_viz.model_links import LINKS
from tap_viz.models import _LAYOUT_DEFINITION_SCHEMA, Layout

REPO = Path(__file__).resolve().parents[2]
TAP_VIZ = REPO / "tap_viz"
JS_TEST = TAP_VIZ / "tests" / "js" / "layout_loader.test.mjs"
CASES = json.loads((TAP_VIZ / "tests" / "js" / "layout_module_paths.json").read_text(encoding="utf-8"))
LOADER_JS = (TAP_VIZ / "static" / "tap_viz" / "js" / "runtime" / "layout-loader.js").read_text(encoding="utf-8")

ACCEPTED: list[str] = [case["path"] for case in CASES["accepted"]]
REFUSED: list[str] = [case["path"] for case in CASES["refused"]]


def _layout(js_file: Any) -> Layout:
    entity = Entity.objects.create(entity_type="layout")
    return Layout(entity=entity, name="L", definition={"js_file": js_file})


@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_the_case_table_is_not_empty() -> None:
    """Every test below is parametrized on this file: an empty table would pass them all."""
    assert len(ACCEPTED) >= 3 and len(REFUSED) >= 20


@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("path", ACCEPTED)
def test_accepted_form_is_a_module_path(path: str) -> None:
    assert is_layout_module_path(path)


@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("path", REFUSED)
def test_every_other_form_is_refused(path: str) -> None:
    assert not is_layout_module_path(path)


@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("value", [None, 3, ["a/static/x.js"], {"a": 1}])
def test_a_value_that_is_not_text_is_refused(value: Any) -> None:
    assert not is_layout_module_path(value)


@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_a_value_has_one_reading_so_a_refusal_is_one_pass() -> None:
    """The segments before `static` cannot be `static`, so the match commits to the first one.

    Without that guard a refused value with many `static` segments was rescanned once per segment:
    4,000 of them took about half a second and the time quadrupled with each doubling, so this value
    would not finish. No timing is asserted; the test completing is the check.
    """
    assert "(?:(?!static/)" in LAYOUT_MODULE_PATH_PATTERN
    # Ending ".js", so the segment check reads every segment; and through the schema, so the pattern runs.
    hostile = "a/" + "static/" * 200_000 + "!.js"
    assert not is_layout_module_path(hostile)
    assert not _schema_accepts(hostile)
    accepted = "a/" + "static/" * 2_000 + "x.js"
    assert is_layout_module_path(accepted)
    assert _schema_accepts(accepted)


def _schema_accepts(path: str) -> bool:
    try:
        jsonschema.validate({"js_file": path}, _LAYOUT_DEFINITION_SCHEMA)
    except jsonschema.ValidationError:
        return False
    return True


@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("path", [*ACCEPTED, *REFUSED])
def test_the_schema_pattern_and_the_segment_check_give_one_answer(path: str) -> None:
    """Two statements of the rule on the server: the schema's pattern, and the version link's check."""
    if path == "":
        pytest.skip("the schema refuses an empty string by minLength before its pattern is asked")
    assert _schema_accepts(path) == is_layout_module_path(path)


@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_the_schema_carries_the_pattern() -> None:
    assert _LAYOUT_DEFINITION_SCHEMA["properties"]["js_file"]["pattern"] == LAYOUT_MODULE_PATH_PATTERN


@pytest.mark.django_db
@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("path", ACCEPTED)
def test_a_layout_with_an_accepted_path_saves(path: str) -> None:
    layout = _layout(path)
    layout.save()
    layout.refresh_from_db()
    assert layout.definition["js_file"] == path


@pytest.mark.django_db
@pytest.mark.spec("req-viz-layout-dual-mode-5")
@pytest.mark.parametrize("path", REFUSED)
def test_a_layout_with_any_other_path_is_refused_on_save(path: str) -> None:
    """Refused by name, never repaired: the row is not written and the error is on `definition`."""
    layout = _layout(path)
    with pytest.raises(ValidationError) as refused:
        layout.save()
    assert "definition" in refused.value.message_dict
    assert not Layout.objects.filter(entity=layout.entity).exists()


@pytest.mark.django_db
@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_a_layout_with_no_module_still_saves() -> None:
    entity = Entity.objects.create(entity_type="layout")
    Layout(entity=entity, name="arrangements only", definition={}).save()


@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_the_version_link_carries_accepted_records_unchanged_and_refuses_the_rest() -> None:
    step = LINKS["layout"].links[2]
    assert isinstance(step, Step)
    assert step.may_refuse
    for path in ACCEPTED:
        record = {"name": "L", "definition": {"js_file": path, "arrangements": []}}
        assert step.upgrade(json.loads(json.dumps(record))) == record
    assert step.upgrade({"name": "L"}) == {"name": "L"}
    assert step.upgrade({"definition": {}}) == {"definition": {}}
    for path in REFUSED:
        with pytest.raises(RecordRefused) as refused:
            step.upgrade({"definition": {"js_file": path}})
        assert "definition.js_file" in str(refused.value)


#: The browser's check, line for line. It is the server's ``is_layout_module_path`` written in JavaScript;
#: CI has no node, so what CI holds is that this text has not moved. Change both checks together, and run
#: ``layout_loader.test.mjs`` with node, which puts the browser's check over the shared case table.
_BROWSER_CHECK = [
    'if (typeof value !== "string" || !value.endsWith(".js")) return false;',
    'const segments = value.split("/");',
    'const firstStatic = segments.indexOf("static");',
    "if (firstStatic < 1 || firstStatic === segments.length - 1) return false;",
    "for (const segment of segments) {",
    'if (segment === "" || segment === "." || segment === ".." || outsideLayoutModuleSegment.test(segment)) return false;',
    "}",
    'return segments[segments.length - 1].length > ".js".length;',
]


@pytest.mark.spec("req-viz-layout-dual-mode-6")
def test_the_browser_check_is_the_server_check() -> None:
    # One outsider anywhere refuses the segment: no anchor, so nothing rests on where "$" matches.
    assert "const outsideLayoutModuleSegment = /[^A-Za-z0-9._-]/;" in LOADER_JS
    start = LOADER_JS.index("export function isLayoutModulePath(value) {")
    body = LOADER_JS[start : LOADER_JS.index("\n}\n", start)].splitlines()[1:]
    assert [line.strip() for line in body] == _BROWSER_CHECK
    # No pattern with a repeated group is left in the loader to be matched against a stored value.
    assert "new RegExp" not in LOADER_JS
    assert LOADER_JS.count(".test(") == 1


@pytest.mark.spec("req-viz-layout-dual-mode-6")
def test_the_loader_builds_the_url_itself_and_passes_nothing_through() -> None:
    """Read from the shipped source, so it holds where node is absent."""
    start = LOADER_JS.index("export function resolveLayoutUrl")
    body = LOADER_JS[start : LOADER_JS.index("\n}\n", start)]
    assert "if (!isLayoutModulePath(jsFile)) {" in body
    assert "throw new Error" in body
    returns = re.findall(r"^\s*return (.*);$", body, re.MULTILINE)
    # The whole expression, not its start: /static/ plus exactly what follows the first "/static/".
    assert returns == ['`/static/${jsFile.slice(jsFile.indexOf("/static/") + "/static/".length)}`'], returns
    assert "startsWith" not in body
    load = LOADER_JS[LOADER_JS.index("export async function loadLayoutModule") :]
    assert load.index("resolveLayoutUrl(jsFile)") < load.index("import(url)")
    assert LOADER_JS.count("import(") == 1


@pytest.mark.spec("req-viz-layout-dual-mode-6")
def test_js_resolver() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed here; the resolver assertions in layout_loader.test.mjs did not run")
    result = subprocess.run(  # noqa: S603  # nosec B603  # nosemgrep - fixed argv, repo-owned test file
        [node, "--test", str(JS_TEST)], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stdout + result.stderr


_SKIPPED_DIRS = {".git", "node_modules", "tests", "_dev-plugins", ".venv", "logs"}
_JS_FILE_VALUE = re.compile(r'"js_file"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _shipped_js_file_values() -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in sorted(REPO.rglob("*")):
        if path.suffix not in {".json", ".md"} or not path.is_file():
            continue
        if _SKIPPED_DIRS.intersection(path.relative_to(REPO).parts):
            continue
        for value in _JS_FILE_VALUE.findall(path.read_text(encoding="utf-8", errors="replace")):
            found.append((str(path.relative_to(REPO)), value))
    return found


@pytest.mark.spec("req-viz-layout-dual-mode-5")
def test_every_module_path_core_ships_or_documents_is_in_the_accepted_form() -> None:
    """Seed data and the examples in specs and skills: a copied example must be a path that saves."""
    values = _shipped_js_file_values()
    assert values, "the scan found no js_file value at all, so it is reading the wrong tree"
    wrong = [(where, value) for where, value in values if not is_layout_module_path(value)]
    assert not wrong, wrong
