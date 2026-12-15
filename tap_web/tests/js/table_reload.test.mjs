// Table panel page-size reload keeps the page's own parameters (req-web-stdpanel-table-pagination-9).
// Run with `node --test`; tap_web/tests/test_table_panel.py::test_js_reload_keeps_page_params runs it when node exists.
// panel-table.js is a browser IIFE: it is loaded into a vm context with stub globals, and the test seam
// (window.__TAP_TABLE_TEST__) hands back panelReloadUrl and reloadPanel. No Tabulator or real DOM is needed.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const src = readFileSync(new URL("../../static/tap_web/js/panel-table.js", import.meta.url), "utf8");
const seam = {};
const window = {__TAP_TABLE_TEST__: seam, location: {href: "http://x/", origin: "http://x", pathname: "/"}};
const document = {readyState: "complete", addEventListener() {}, querySelectorAll: () => [], documentElement: {}};
const calls = [];
const htmx = {ajax: (method, url, opts) => calls.push({method, url, opts})};
vm.runInNewContext(src, {window, document, history: {}, sessionStorage: {}, console, URL, URLSearchParams, htmx});
const {panelReloadUrl, reloadPanel} = seam;

// A footer element as the nav bar renders it: the attributes the reload reads, and closest() to its panel.
const footerWith = (attrs, panelEl = {id: "panel"}) => ({
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    closest: (selector) => (selector === ".tap-panel--table" ? panelEl : null),
});
const base = {"data-tap-panel-slug": "table-panel", "data-tap-panel-id": "1234"};
const query = (url) => new URLSearchParams(url.split("?")[1]);

test("the seam exposes the reload", () => {
    assert.equal(typeof panelReloadUrl, "function");
    assert.equal(typeof reloadPanel, "function");
});

test("a page-size reload carries the panel's page parameters", () => {
    const url = panelReloadUrl(footerWith({...base, "data-tap-panel-query": "host=abc-123"}), "50");
    assert.ok(url.startsWith("/panel/table-panel--1234/?"), url);
    const q = query(url);
    assert.equal(q.get("host"), "abc-123");
    assert.equal(q.get("page_size"), "50");
    assert.equal(q.get("offset"), "0");
});

test("paging keys are set once, never duplicated, whatever the query held", () => {
    const url = panelReloadUrl(footerWith({...base, "data-tap-panel-query": "host=h&offset=40&page_size=10"}), "0");
    const q = query(url);
    assert.deepEqual(q.getAll("offset"), ["0"]);
    assert.deepEqual(q.getAll("page_size"), ["0"]);
    assert.deepEqual(q.getAll("host"), ["h"]);
});

test("values are encoded, repeated keys survive, and nothing is concatenated raw", () => {
    const raw = new URLSearchParams([["host", "a&b=c <x>\"'"], ["tag", "one"], ["tag", "two"]]).toString();
    const url = panelReloadUrl(footerWith({...base, "data-tap-panel-query": raw}), "25");
    const q = query(url);
    assert.equal(q.get("host"), "a&b=c <x>\"'");
    assert.deepEqual(q.getAll("tag"), ["one", "two"]);
    assert.ok(!/[<>"' ]/.test(url), url);
});

test("no page parameters gives just the paging keys", () => {
    for (const attrs of [base, {...base, "data-tap-panel-query": ""}]) {
        const q = query(panelReloadUrl(footerWith(attrs), "100"));
        assert.deepEqual([...q.keys()].sort(), ["offset", "page_size"]);
    }
});

test("a footer without its slug or id builds no URL", () => {
    assert.equal(panelReloadUrl(footerWith({"data-tap-panel-id": "1"}), "10"), null);
    assert.equal(panelReloadUrl(footerWith({"data-tap-panel-slug": "s"}), "10"), null);
});

test("reloadPanel swaps the panel with the URL that keeps the page parameters", () => {
    calls.length = 0;
    const panelEl = {id: "the-panel"};
    const footer = footerWith({...base, "data-tap-panel-query": "host=abc-123"}, panelEl);
    const select = {closest: (selector) => (selector === "[data-tap-table-footer]" ? footer : null)};
    reloadPanel(select, "50");
    assert.equal(calls.length, 1);
    assert.equal(calls[0].method, "GET");
    assert.equal(query(calls[0].url).get("host"), "abc-123");
    assert.equal(calls[0].opts.target, panelEl);
    assert.equal(calls[0].opts.swap, "outerHTML");
});
