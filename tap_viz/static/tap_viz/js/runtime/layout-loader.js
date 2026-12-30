/**
 * tap_viz runtime: dynamic loader for tap layout modules.
 *
 * A tap layout is a JS file exporting `async function execute(context)`. A Layout's
 * `definition.js_file` names it as the file sits in its package, for example
 * `tap_plugin/<plugin>/static/<plugin>/js/projections/foo.js`, and the server hands that value to
 * the runtime in each elevation's `tap_layouts[i].js_file`.
 *
 * The value is grid data and the module it names is run, so it takes one form and this loader
 * builds the URL itself (req-viz-layout-dual-mode-5, -6). Native ES dynamic import is used so a
 * layout can itself `import` runtime modules directly.
 */

const moduleCache = new Map();

// Any character a segment may not hold. Written as "one outsider anywhere" so the check does not
// rest on where an anchor matches.
const outsideLayoutModuleSegment = /[^A-Za-z0-9._-]/;

/**
 * Whether `value` is a layout module path in the one accepted form: one or more segments (none of
 * them `static`), a `static` segment, one or more segments, ending `.js`. A segment is one or more
 * of `A-Z a-z 0-9 . _ -` and is never `.` or `..`.
 *
 * The same rule, read the same way (segment by segment, one pass), as is_layout_module_path in
 * tap_viz/layout_module_path.py, which the server applies when a Layout is written.
 * tap_viz/tests/test_layout_module_path.py fails if this function's text changes without it, and
 * tap_viz/tests/js/layout_loader.test.mjs runs both over one table of cases.
 */
export function isLayoutModulePath(value) {
    if (typeof value !== "string" || !value.endsWith(".js")) return false;
    const segments = value.split("/");
    const firstStatic = segments.indexOf("static");
    if (firstStatic < 1 || firstStatic === segments.length - 1) return false;
    for (const segment of segments) {
        if (segment === "" || segment === "." || segment === ".." || outsideLayoutModuleSegment.test(segment)) return false;
    }
    return segments[segments.length - 1].length > ".js".length;
}

/**
 * Convert a layout module path to its same-origin /static/ URL.
 *
 * Accepted, and nothing else:
 *   - "tap_plugin/aws_core/static/aws_core/js/projections/aws-estate.js"
 *   - "tap_viz/static/tap_viz/js/projections/foo.js"
 *
 * Everything through the first "/static/" is the package's path on disk and is dropped; the rest
 * is the path under /static/. A value in any other form throws, naming the value: a scheme, a
 * leading "/" (so "//host/x.js" and an already-built "/static/..." too), a backslash, a "." or
 * ".." segment, a query or fragment, percent-encoding, whitespace, or no "static" segment.
 */
export function resolveLayoutUrl(jsFile) {
    if (!isLayoutModulePath(jsFile)) {
        throw new Error(
            `resolveLayoutUrl: layout js_file ${JSON.stringify(jsFile)} is not a relative static path ` +
                "(<package path>/static/<path>.js, segments of A-Z a-z 0-9 . _ - only, never '.' or '..')"
        );
    }
    return `/static/${jsFile.slice(jsFile.indexOf("/static/") + "/static/".length)}`;
}

/**
 * Dynamically import a tap layout module. Caches by resolved URL.
 *
 * @param {string} jsFile Layout path from the projection definition.
 * @returns {Promise<{execute: Function}>}
 */
export async function loadLayoutModule(jsFile) {
    // Throws before any import for a value that is not a layout module path.
    const url = resolveLayoutUrl(jsFile);
    if (moduleCache.has(url)) return moduleCache.get(url);

    const promise = import(url).then((mod) => {
        if (typeof mod.execute !== "function") {
            throw new Error(`Layout module ${url} does not export execute()`);
        }
        return mod;
    });
    moduleCache.set(url, promise);
    return promise;
}

export function clearLayoutCache() {
    moduleCache.clear();
}
