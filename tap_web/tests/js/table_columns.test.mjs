// Table panel column options: field_path (req-web-stdpanel-table-config-22) and empty_text (-23).
// Run with `node --test`; tap_web/tests/test_table_panel.py::test_js_columns runs it when node exists.
// panel-table.js is a browser IIFE: it is loaded into a vm context with stub globals and the test seam
// (window.__TAP_TABLE_TEST__) hands back the pure column builders. No Tabulator or DOM is needed.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import vm from "node:vm";

const src = readFileSync(new URL("../../static/tap_web/js/panel-table.js", import.meta.url), "utf8");
const seam = {};
const window = {__TAP_TABLE_TEST__: seam, location: {href: "http://x/", origin: "http://x", pathname: "/"}};
// The smallest DOM the builders touch: elements with children, a style bag and textContent, and text nodes.
const makeNode = (nodeType, tagName, text) => ({
    nodeType, tagName, childNodes: [], style: {}, _text: text,
    appendChild(child) { this.childNodes.push(child); return child; },
    set textContent(value) { this.childNodes = [makeNode(3, undefined, String(value))]; },
    get textContent() { return this.nodeType === 3 ? this._text : this.childNodes.map((c) => c.textContent).join(""); },
});
const document = {
    readyState: "complete", addEventListener() {}, querySelectorAll: () => [], documentElement: {},
    createElement: (tag) => makeNode(1, tag.toUpperCase()),
    createTextNode: (text) => makeNode(3, undefined, String(text)),
};
vm.runInNewContext(src, {window, document, history: {}, sessionStorage: {}, console, URL});
const {buildCustomColumns, resolveFieldPaths} = seam;

const cellOf = (value) => ({getValue: () => value});
const TEXT = (escaped) => `<span class="tap-cell-text">${escaped}</span>`;
const render = (spec, value) => buildCustomColumns([spec])[0].formatter(cellOf(value), {}, () => {});

test("the seam exposes the builders", () => {
    assert.equal(typeof buildCustomColumns, "function");
    assert.equal(typeof resolveFieldPaths, "function");
});

test("field_path reaches a key that itself contains a dot", () => {
    const rows = [
        {dimensions: {"dataclass.customer": "high", dataclass: {customer: "WRONG"}}},
        {dimensions: {}},
        {dimensions: null},
        {},
    ];
    const specs = resolveFieldPaths([{field_path: ["dimensions", "dataclass.customer"], title: "T"}], rows);
    const key = specs[0].field;
    assert.ok(key && !key.includes("."), "the synthetic key is dot-free so Tabulator reads it flat");
    assert.deepEqual(rows.map((r) => r[key]), ["high", undefined, undefined, undefined]);
    assert.equal(buildCustomColumns(specs)[0].field, key);
});

test("field_path columns in a group get distinct keys, and plain field columns are untouched", () => {
    const rows = [{a: {"b.c": 1, d: 2}, plain: 3}];
    const specs = resolveFieldPaths(
        [{field: "plain", title: "P"}, {title: "G", columns: [{field_path: ["a", "b.c"], title: "X"}, {field_path: ["a", "d"], title: "Y"}]}],
        rows,
    );
    assert.equal(specs[0].field, "plain");
    const [x, y] = specs[1].columns;
    assert.notEqual(x.field, y.field);
    assert.deepEqual([rows[0][x.field], rows[0][y.field]], [1, 2]);
});

test("a dotted field still resolves as before (no field_path means no change)", () => {
    const specs = [{field: "dimensions.dataclass.customer", title: "T"}];
    assert.deepEqual(resolveFieldPaths(specs, [{}]), specs);
});

test("empty_text replaces a null, missing or empty value for the default formatter, escaped", () => {
    const spec = {field: "f", title: "T", empty_text: "<n/a> & co"};
    for (const v of [null, undefined, ""]) assert.equal(render(spec, v), "&lt;n/a&gt; &amp; co");
    assert.equal(render(spec, "<b>x</b>"), TEXT("&lt;b&gt;x&lt;/b&gt;"), "a real value is still escaped plain text");
    assert.equal(render(spec, 0), TEXT("0"), "zero is a value");
    assert.equal(render(spec, false), TEXT("false"), "false is a value");
});

test("empty_text applies with every declared formatter, never leaving a blank", () => {
    const names = ["toneBadge", "toneThreshold", "percent", "link", "externalLink", "datetime", "capitalized", "json", "tickCross", "arrayCount", "linkList", "ciaLevel", "ellipsisSuffix"];
    for (const formatter of names) {
        for (const v of [null, undefined, ""]) {
            assert.equal(render({field: "f", title: "T", formatter, empty_text: "none yet"}, v), "none yet", `${formatter} ${v}`);
        }
    }
});

test("without empty_text the column is exactly as before", () => {
    const col = buildCustomColumns([{field: "f", title: "T"}])[0];
    assert.equal(col.formatter(cellOf(null)), "");
    const tone = buildCustomColumns([{field: "f", title: "T", formatter: "percent"}])[0];
    assert.notEqual(tone.formatter(cellOf(0.5), {}, () => {}), "none yet");
});

test("empty_text and a non-empty value hand over to the column formatter", () => {
    const out = render({field: "f", title: "T", formatter: "percent", empty_text: "n/a"}, 0.25);
    assert.match(out, /25/);
    assert.doesNotMatch(out, /n\/a/);
});

// Cell alignment (req-web-stdpanel-table-config-25).
test("every column is vertically centred and left-aligned unless its spec says align", () => {
    const [a, b, c] = buildCustomColumns([
        {field: "a", title: "A"},
        {field: "b", title: "B", align: "right"},
        {field: "c", title: "C", align: "center"},
    ]);
    assert.deepEqual([a.vertAlign, a.hozAlign, a.headerHozAlign], ["middle", "left", undefined]);
    assert.deepEqual([b.vertAlign, b.hozAlign, b.headerHozAlign], ["middle", "right", "right"]);
    assert.deepEqual([c.vertAlign, c.hozAlign], ["middle", "center"]);
});

test("the leaves of a grouped header are centred too", () => {
    const [g] = buildCustomColumns([{title: "G", columns: [{field: "a", title: "A"}]}]);
    assert.equal(g.columns[0].vertAlign, "middle");
    assert.equal(g.columns[0].hozAlign, "left");
});

test("plain text is escaped in a shrinkable span, and an empty value stays empty", () => {
    const col = buildCustomColumns([{field: "f", title: "T"}, {field: "f", title: "T", formatter: "capitalized"}]);
    assert.equal(col[0].formatter(cellOf("<i>"), {}), TEXT("&lt;i&gt;"));
    assert.equal(col[1].formatter(cellOf("abc"), {}), TEXT("Abc"));
    assert.equal(col[0].formatter(cellOf(null), {}), "");
});

// Plain links (req-web-stdpanel-table-config-26).
test("formatter_params.style plain adds the plain modifier to every link formatter, default does not", () => {
    const row = {id: "c-1", name: "openssl", u: "https://example.com/x", items: [{id: "c-1", name: "openssl"}]};
    const cell = (value) => ({getValue: () => value, getRow: () => ({getData: () => row})});
    const html = (spec, value) => buildCustomColumns([{field: "f", title: "T", ...spec}])[0].formatter(cell(value), spec.formatter_params, () => {});
    const specs = [
        [{formatter: "link", formatter_params: {href_template: "/c/{id}", external: false}}, "CVE-1"],
        [{formatter: "externalLink"}, "https://example.com/x"],
        [{formatter: "linkList", formatter_params: {href_template: "/c/{id}", external: false}}, row.items],
    ];
    for (const [spec, value] of specs) {
        const plain = html({...spec, formatter_params: {...spec.formatter_params, style: "plain"}}, value);
        assert.match(plain, /class="tap-cell-link tap-cell-link--plain"/, spec.formatter);
        const dflt = html(spec, value);
        assert.match(dflt, /class="tap-cell-link"/, spec.formatter);
        assert.doesNotMatch(dflt, /--plain/, spec.formatter);
    }
});

// field_paths + joiner (req-web-stdpanel-table-config-28).
const joined = (spec, rows) => {
    const [resolved] = resolveFieldPaths([{title: "T", ...spec}], rows);
    return rows.map((r) => r[resolved.field]);
};
const PATHS = [["dimensions", "dataclass.customer"], ["dimensions", "dataclass.infra"]];

test("field_paths joins the non-empty values with the default joiner, in the order given", () => {
    const rows = [
        {dimensions: {"dataclass.customer": "high", "dataclass.infra": "low"}},
        {dimensions: {"dataclass.customer": "", "dataclass.infra": "low"}},
        {dimensions: {"dataclass.customer": "high"}},
        {dimensions: {"dataclass.customer": "  ", "dataclass.infra": null}},
        {dimensions: {}},
        {dimensions: null},
        {},
    ];
    assert.deepEqual(joined({field_paths: PATHS}, rows), ["high, low", "low", "high", null, null, null, null]);
});

test("field_paths honours the joiner, keeps zero and false, and skips lists and objects", () => {
    const rows = [{a: 0, b: false, c: [1], d: {x: 1}, e: "z"}];
    assert.deepEqual(joined({field_paths: [["a"], ["b"], ["c"], ["d"], ["e"]], joiner: " | "}, rows), ["0 | false | z"]);
    assert.deepEqual(joined({field_paths: [["e"], ["a"]], joiner: ""}, [{a: 1, e: "z"}]), ["z1"]);
});

test("field_paths reads own keys only, so a path never reaches the prototype", () => {
    const rows = [{dimensions: {}}];
    assert.deepEqual(joined({field_paths: [["dimensions", "constructor"], ["__proto__", "x"]]}, rows), [null]);
});

test("field_paths gives a dot-free key, works inside a group, and an all-empty cell shows empty_text", () => {
    const rows = [{a: {"b.c": "x"}}, {a: {}}];
    const specs = resolveFieldPaths(
        [{title: "G", columns: [{title: "J", field_paths: [["a", "b.c"], ["a", "d"]], empty_text: "none"}]}],
        rows,
    );
    const leaf = specs[0].columns[0];
    assert.ok(!leaf.field.includes("."));
    assert.deepEqual(rows.map((r) => r[leaf.field]), ["x", null]);
    const col = buildCustomColumns([leaf])[0];
    assert.equal(col.formatter(cellOf(rows[1][leaf.field]), {}, () => {}), "none");
    assert.equal(col.formatter(cellOf(rows[0][leaf.field]), {}, () => {}), TEXT("x"));
});

test("a field_paths column and a field_path column get distinct keys", () => {
    const rows = [{a: 1, b: 2}];
    const specs = resolveFieldPaths([{title: "A", field_path: ["a"]}, {title: "B", field_paths: [["a"], ["b"]]}], rows);
    assert.notEqual(specs[0].field, specs[1].field);
    assert.deepEqual([rows[0][specs[0].field], rows[0][specs[1].field]], [1, "1, 2"]);
});

// Wrapping text column (req-web-stdpanel-table-config-31).
test("wrap: true marks the column's cells, and only that column; the text stays escaped", () => {
    const [a, b, c] = buildCustomColumns([
        {field: "a", title: "A", wrap: true},
        {field: "b", title: "B"},
        {field: "c", title: "C", wrap: false},
    ]);
    assert.equal(a.cssClass, "tap-col-wrap");
    assert.equal(b.cssClass, undefined);
    assert.equal(c.cssClass, undefined);
    assert.equal(a.formatter(cellOf("x <b>y</b>"), {}), TEXT("x &lt;b&gt;y&lt;/b&gt;"));
    assert.equal(a.headerSort, true);
});

// The entityType formatter (req-web-stdpanel-table-config-32). params.types is the server's catalog.
const ET = "aws_core__aws_s3_bucket";
const types = {
    aws_core__aws_ecs_container: {name: "ECS Container", icon: "/static/aws_core/icons/aws-ecs.svg"},
    aws_core__aws_s3_bucket: {name: "S3 Bucket", icon: ""},
    computing_core__file: {name: "", icon: "/static/computing_core/icons/file.svg"},
};
const et = (value, params) => buildCustomColumns([{field: "t", title: "T", formatter: "entityType", formatter_params: params}])[0]
    .formatter(cellOf(value), params, () => {});

test("entityType shows the icon and the name pill for a type that has both, muted by default", () => {
    const out = et("aws_core__aws_ecs_container", {types});
    assert.match(out, /<img src="\/static\/aws_core\/icons\/aws-ecs\.svg" alt="ECS Container"/);
    assert.match(out, /ECS Container<\/span>$/);
    assert.match(out, /--tap-gray-100/, "the default tone is muted");
});

test("entityType show icon is the glyph alone, show name is the pill alone", () => {
    const icon = et("aws_core__aws_ecs_container", {types, show: "icon"});
    assert.match(icon, /^<img /);
    assert.doesNotMatch(icon, /<span/);
    const name = et("aws_core__aws_ecs_container", {types, show: "name"});
    assert.doesNotMatch(name, /<img/);
    assert.match(name, /ECS Container/);
});

test("entityType tone colours the pill", () => {
    assert.match(et(ET, {types, show: "name", tone: "good"}), /--tap-green-100/);
    assert.match(et(ET, {types, show: "name", tone: "nonsense"}), /--tap-gray-100/, "an unknown tone is muted");
});

test("a type with a name but no icon draws no image, and show icon falls back to the name", () => {
    assert.doesNotMatch(et(ET, {types}), /<img/);
    assert.match(et(ET, {types}), /S3 Bucket/);
    assert.equal(et(ET, {types, show: "icon"}), "S3 Bucket");
});

test("a type with an icon but no published name shows the humanised slug", () => {
    const out = et("computing_core__file", {types});
    assert.match(out, /<img src="\/static\/computing_core\/icons\/file\.svg" alt="File"/);
    assert.match(out, />File<\/span>$/);
});

test("an unknown type shows a humanised slug and no broken image", () => {
    const out = et("some_plugin__big_thing", {types});
    assert.doesNotMatch(out, /<img/);
    assert.match(out, />Big Thing<\/span>$/);
    assert.match(et("plain", {}), />Plain<\/span>$/, "no types at all is still safe");
});

test("a row value is only a lookup key: never an image address, never markup, never a prototype member", () => {
    for (const hostile of ["/static/evil.svg", "javascript:alert(1)", "__proto__", "constructor", "<img src=x onerror=1>"]) {
        const out = et(hostile, {types});
        assert.doesNotMatch(out, /<img/, hostile);
        assert.doesNotMatch(out, /<img src=x|onerror=1>/, hostile);
    }
});

test("a registry icon that is not a same-origin path is not drawn", () => {
    for (const bad of ["https://evil.example/x.svg", "//evil.example/x.svg", "javascript:alert(1)"]) {
        assert.doesNotMatch(et("t__x", {types: {t__x: {name: "X", icon: bad}}}), /<img/, bad);
    }
});

test("entityType escapes the published name, and an empty value is a dash or the empty_text", () => {
    assert.match(et("t__x", {types: {t__x: {name: "<b>&", icon: ""}}}), /&lt;b&gt;&amp;/);
    assert.match(et("", {types}), /–/);
    assert.equal(render({field: "t", title: "T", formatter: "entityType", empty_text: "none"}, null), "none");
});

// Every string the table hands Tabulator is written with innerHTML: a formatter's return, a tooltip
// function's return, a column title and a heading pop-over. Text and attribute values that come from a row or
// the panel config are escaped for where they land; only the renderer's own markup (spans, anchors, SVG) is
// markup (req-web-stdpanel-table-config-33 for row data, req-web-stdpanel-table-config-34 for config text).
const HOSTILE = "<img src=x onerror=window.__xss_marker=1>";
const HOSTILE_ATTR = '"><img src=x onerror=window.__xss_marker=1>';
// The renderer builds DOM only from these elements; an element of any other kind came from input.
const RENDERER_ELEMENTS = new Set(["SPAN", "TIME"]);
const nodeIsInert = (node) => {
    if (node.nodeType === 3) return true;
    if (node.nodeType !== 1 || !RENDERER_ELEMENTS.has(node.tagName)) return false;
    return node.childNodes.every(nodeIsInert);
};
// A string result is inert when no input markup survives in it; anything else only when it is a DOM node
// holding the renderer's own elements and text.
const isInert = (out) => {
    if (typeof out === "string") return !/<img/i.test(out);
    return out !== null && typeof out === "object" && typeof out.nodeType === "number" && nodeIsInert(out);
};
const hostileValues = [HOSTILE, HOSTILE_ATTR, {k: HOSTILE}, {[HOSTILE]: "v"}, [HOSTILE], [{name: HOSTILE, id: HOSTILE}]];
const hostileRow = {
    entity_id: HOSTILE, name: HOSTILE, entity_type: HOSTILE, updated_at: HOSTILE,
    dimensions: {"dataclass.customer": HOSTILE}, data: {conclusion: HOSTILE, properties: {k: HOSTILE}},
};
const hostileCell = (value, row = hostileRow, rows = [row]) => {
    const table = {getData: () => rows};
    return {getValue: () => value, getRow: () => ({getData: () => row, getTable: () => table}), getTable: () => table};
};
const defaultColumn = (columns, title) => columns.find((c) => c.title === title);

test("every default node and edge column names its formatter: no column renders by a silent default", () => {
    for (const col of [...seam.COMMON_METADATA_COLUMNS, ...seam.EDGE_COLUMNS]) {
        assert.ok(typeof col.formatter === "function" || col.formatter === "plaintext", `${col.title || col.field}`);
    }
});

test("the default node columns escape a hostile dimension, id and timestamp", () => {
    // The icon column builds an <img> element and sets its src as a property (no markup); its address is the
    // server's catalog, never a row value.
    for (const col of seam.COMMON_METADATA_COLUMNS.filter((c) => c.field !== "display.tap_viz.icon_url")) {
        for (const v of hostileValues) {
            // "plaintext" is Tabulator's own formatter, which escapes the value.
            if (typeof col.formatter === "function") assert.ok(isInert(col.formatter(hostileCell(v), {}, () => {})), `${col.title} formatter ${JSON.stringify(v)}`);
            if (col.tooltip) assert.ok(isInert(col.tooltip({}, hostileCell(v))), `${col.title} tooltip`);
        }
    }
});

test("the ID cell escapes markup in the last eight characters, and its tooltip escapes the whole value", () => {
    const id = defaultColumn(seam.COMMON_METADATA_COLUMNS, "ID");
    assert.equal(id.formatter(cellOf("0123456789<img/>")), "…89&lt;img/&gt;");
    assert.equal(id.formatter(cellOf("<b>")), "&lt;b&gt;");
    assert.equal(id.formatter(cellOf("11111111-2222-3333-4444-555555555555")), "…55555555");
    assert.equal(id.tooltip({}, cellOf(HOSTILE)), "&lt;img src=x onerror=window.__xss_marker=1&gt;");
    assert.equal(id.tooltip({}, cellOf("abc")), "abc");
});

test("Last Edited without the local-time helper shows the raw value as escaped text", () => {
    assert.equal(window.TapLocalTime, undefined, "the helper is absent in this harness");
    const edited = defaultColumn(seam.COMMON_METADATA_COLUMNS, "Last Edited");
    assert.equal(edited.formatter(cellOf(HOSTILE)), "&lt;img src=x onerror=window.__xss_marker=1&gt;");
    assert.equal(edited.formatter(cellOf("2026-12-14T10:00:00Z")), "2026-12-14T10:00:00Z");
    assert.equal(edited.formatter(cellOf("")), "");
});

test("the Dimensions cell shows the same text for a benign map, and a hostile value only as text", () => {
    const dims = defaultColumn(seam.COMMON_METADATA_COLUMNS, "Dimensions");
    assert.equal(dims.formatter(cellOf({env: "prod"})), "{&quot;env&quot;:&quot;prod&quot;}");
    assert.equal(
        dims.formatter(cellOf({tag: HOSTILE})),
        "{&quot;tag&quot;:&quot;&lt;img src=x onerror=window.__xss_marker=1&gt;&quot;}",
    );
    assert.equal(dims.formatter(cellOf(null)), "");
});

test("the default edge columns escape hostile properties", () => {
    for (const col of seam.EDGE_COLUMNS) {
        if (typeof col.formatter !== "function") continue;
        for (const v of hostileValues) assert.ok(isInert(col.formatter(hostileCell(v), {}, () => {})), `${col.title} ${JSON.stringify(v)}`);
    }
});

test("every named formatter escapes a hostile value, with and without params", () => {
    const names = Object.keys(seam.FORMATTERS);
    assert.ok(names.includes("painBadge") && names.includes("json"), "the sweep reaches every formatter");
    for (const name of names) {
        for (const params of [{}, {href_template: "/x/{name}", href_field: "name", label_field: "name", show_text: true}]) {
            for (const v of hostileValues) {
                const out = seam.FORMATTERS[name](hostileCell(v), params, () => {});
                assert.ok(isInert(out), `${name} ${JSON.stringify(params)} ${JSON.stringify(v)}: ${out}`);
            }
        }
    }
});

// Runs with a start, an end and a group, so the sparkline draws its SVG and the baseline reaches its branches.
const runRow = (id, startMin, endMin) => ({
    entity_id: id, g: "grp", data: {conclusion: "success"},
    s: new Date(Date.UTC(2026, 0, 1, 0, startMin)).toISOString(), e: new Date(Date.UTC(2026, 0, 1, 0, endMin)).toISOString(),
});

test("a sparkline's size from the config is read as a number, never written into the SVG as text", () => {
    const rows = [runRow("a", 0, 2), runRow("b", 10, 13), runRow("c", 20, 21)];
    const params = {start: "s", end: "e", group_by: ["g"], width: HOSTILE_ATTR, height: HOSTILE_ATTR};
    const out = seam.FORMATTERS.sparkline(hostileCell(null, rows[0], rows), params, () => {});
    assert.match(out, /^<svg width="120" height="24" viewBox="0 0 120 24"/, "a non-number falls back to the default size");
    assert.ok(isInert(out), out);
    const sized = seam.FORMATTERS.sparkline(hostileCell(null, rows[0], rows), {...params, width: 200, height: "30"}, () => {});
    assert.match(sized, /^<svg width="200" height="30"/, "a number, or a numeric string, is the size");
});

test("a baseline's min_n from the config is read as a number in the thin-history and ratio branches", () => {
    const params = {start: "s", end: "e", baseline: {group_by: ["g"], min_n: HOSTILE_ATTR}};
    const thin = [runRow("a", 0, 2), runRow("b", 10, 13)];
    for (const name of ["baselineRatio", "baselineN"]) {
        const out = seam.FORMATTERS[name](hostileCell(null, thin[0], thin), params, () => {});
        assert.ok(isInert(out), `${name}: ${out}`);
        assert.match(out, /3 needed/, `${name}: a non-number min_n falls back to 3`);
    }
    const enough = [runRow("a", 0, 2), runRow("b", 10, 12), runRow("c", 20, 22), runRow("d", 30, 32)];
    const ratio = seam.FORMATTERS.baselineRatio(hostileCell(null, enough[0], enough), params, () => {});
    assert.match(ratio, /median 2m 00s over 3 comparable run\(s\)/, "the ratio branch is reached");
    assert.ok(isInert(ratio), ratio);
});

test("a group section's header is DOM: the label is a text node and the count a muted span", () => {
    const header = seam.groupHeader(HOSTILE, 4);
    assert.ok(isInert(header));
    assert.equal(header.tagName, "SPAN");
    const [label, tally] = header.childNodes;
    assert.equal(label.nodeType, 3);
    assert.equal(label.textContent, `${HOSTILE} `);
    assert.equal(tally.tagName, "SPAN");
    assert.equal(tally.textContent, "(4)");
    assert.deepEqual({...tally.style}, {color: "rgb(var(--tap-gray-500))", fontWeight: "400", marginLeft: "8px"});
    assert.equal(seam.groupHeader(null, 0).textContent, " (0)");
});

test("a full_value tooltip, a column title and a heading pop-over are escaped text", () => {
    const [col] = buildCustomColumns([{field: "name", title: HOSTILE, header_tooltip: HOSTILE_ATTR, tooltip: "full_value"}]);
    assert.ok(isInert(col.tooltip({}, hostileCell(HOSTILE))));
    assert.equal(col.tooltip({}, hostileCell("a & b")), "a &amp; b");
    assert.ok(isInert(col.title));
    assert.ok(isInert(col.headerTooltip));
    assert.equal(buildCustomColumns([{field: "f", title: "Plain title"}])[0].title, "Plain title");
    const [group] = buildCustomColumns([{title: HOSTILE, columns: [{field: "a", title: "A"}]}]);
    assert.ok(isInert(group.title));
});

test("the inertness check itself refuses input markup, as a string or as an element", () => {
    assert.equal(isInert(HOSTILE), false);
    assert.equal(isInert(document.createElement("img")), false);
    assert.equal(isInert(undefined), false);
    assert.equal(isInert({}), false);
    const span = document.createElement("span");
    span.appendChild(document.createTextNode(HOSTILE));
    assert.equal(isInert(span), true);
});
