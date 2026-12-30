// A layout module path takes one form (req-viz-layout-dual-mode-6). Run with `node --test`; the Python
// wrapper tap_viz/tests/test_layout_module_path.py::test_js_resolver runs it when node exists.
// The cases are the server's too (layout_module_paths.json), so the two sides cannot drift apart.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {loadLayoutModule, resolveLayoutUrl} from "../../static/tap_viz/js/runtime/layout-loader.js";

const cases = JSON.parse(readFileSync(new URL("./layout_module_paths.json", import.meta.url), "utf8"));

test("the case table is not empty", () => {
    assert.ok(cases.accepted.length >= 3 && cases.refused.length >= 20);
});

test("an accepted path resolves to the /static/ URL the loader builds itself", () => {
    for (const {path, url} of cases.accepted) assert.equal(resolveLayoutUrl(path), url, path);
});

test("every other form throws, naming the value", () => {
    for (const {path, why} of cases.refused) {
        assert.throws(() => resolveLayoutUrl(path), (error) => error.message.includes(JSON.stringify(path)), `${why}: ${JSON.stringify(path)}`);
    }
});

test("a value that is not text throws", () => {
    for (const value of [undefined, null, 3, {}, ["a/static/x.js"]]) assert.throws(() => resolveLayoutUrl(value));
});

test("a resolved URL is always a same-origin /static/ path", () => {
    for (const {path} of cases.accepted) {
        const url = new URL(resolveLayoutUrl(path), "https://tap.example");
        assert.equal(url.origin, "https://tap.example");
        assert.ok(url.pathname.startsWith("/static/"));
        assert.equal(url.search + url.hash, "");
    }
});

test("loadLayoutModule rejects a refused path before it imports anything", async () => {
    for (const {path} of cases.refused) {
        await assert.rejects(loadLayoutModule(path), /is not a relative static path/, JSON.stringify(path));
    }
});
