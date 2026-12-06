---
name: drive-browser
description: Drive the running TAP web app in a real headless browser (Playwright + Chromium) to verify client-side behavior an HTTP fetch can't see — JS rendering, viewer-local time localization (spec-web-time-display), Tabulator formatters, HTMX swaps. Reaches auth-walled pages by injecting a minted Django session cookie; sets the browser timezone so local-time rendering is deterministic. Use to confirm a web change actually renders in the browser, not just in tests. NOT for pure server logic (a test is faster) and NOT for a real Google sign-in.
allowed-tools: Read Bash(scripts/drive-browser probe) Bash(scripts/drive-browser drive *) Bash(scripts/drive-browser fetch *) Bash(scripts/drive-browser graph-nodes *) Bash(scripts/dc up -d web) Bash(scripts/dc logs *)
argument-hint: "[page path to verify, e.g. /administrivia/batches]"
metadata:
  tap-audience: development
---

# Drive the TAP web app in a browser

> **Skill source-of-truth.** Canonical location: `tap_web/skills/drive-browser/SKILL.md`. `.claude/skills/…` is a wiring symlink (`scripts/wire-skills.sh`). Edit the canonical. The canon is `tap_web/specs/spec-web-time-display.md` (the local-time proof this skill was built for; the older playwright-refresh spec is retired and archived); where this skill and a spec disagree, the spec wins and this skill is the bug.

You are verifying a web change **as a browser meets it** — after the JavaScript
runs. A plain HTTP fetch of a TAP page only proves the server-rendered HTML; it cannot see
Tabulator formatting, HTMX-swapped fragments, or the client-side local-time pass
(`localtime.js`, `spec-web-time-display`) that rewrites `<time>` elements to the
viewer's zone. This skill launches a headless Chromium against the running dev
server, reaches auth-walled pages via an injected session cookie, and dumps what
actually rendered.

**What it pre-approves, and why that little.** Four subcommands of one wrapper, each by exact name
(`scripts/drive-browser probe`, `drive`, `fetch`, `graph-nodes`), plus `scripts/dc up -d web` and
`scripts/dc logs *` (owner ruling 2026-12-04, Q58c). The wrapper does the session mint and the drive
in one reviewed file, so the grant no longer needs bare `Bash` or `curl *`. It writes only new files
in `.drive-browser/` (never through a symlink, never over a file), never prints the session key, and
`drive` refuses a venv that is not the stamped, pinned install. `drive.py` holds the browser's HTTP(S)
and WebSocket requests to the `http://localhost:<WEB_PORT>` origin with Playwright routes and a dead
proxy (refusals are listed as `blocked_requests`; the run exits 3), and sets Chromium's WebRTC policy
to `disable_non_proxied_udp` so WebRTC can use only that dead proxy. These are in-browser controls,
**not OS-level egress control**: traffic outside HTTP(S), WebSockets and WebRTC is not confined, and
the WebRTC policy is Chromium's, not checked by the driver (`drive.py`'s docstring says exactly what
each layer covers). `scripts/drive-browser install`, the one step that downloads code, is **not**
pre-approved: it prompts. Anything else prompts too. `allowed-tools` pre-approves and never restricts.

Four committed helpers:

- **`scripts/drive-browser`** — the boundary. `install`, `probe`, `drive`, `fetch`, `graph-nodes`;
  its header says what each may and may not do.
- **`requirements.txt`** (next to this file) — the exact Playwright and greenlet releases, with every
  published file's sha256, installed with `pip --require-hashes`.
- **`drive.py`** (next to this file) — the Playwright driver. Injects the stack's session cookie,
  sets the browser's IANA timezone (`--tz`), loads a URL, and prints the `text`/`title`/`datetime`
  of every matched element (default selector `time`) plus any console errors and an optional
  full-page screenshot.
- **`mint_session.py`** (next to this file) — mints a real Django DB session for a user, so you
  skip the Google OIDC login wall. It refuses unless `settings.DEBUG` is on.

## Best practices for TAP

The shared list is [AGENTS.md § Best practices for TAP](../../../AGENTS.md#best-practices-for-tap). For this skill, lead with:

- **Name the evidence behind every claim** (12): read, grepped, ran or inferred, with the file:line, output or commit.


## When to use

- Confirming a template / panel / JS change **renders** (blank frame = failure).
- Verifying viewer-local time display: render as two zones and watch the display
  shift while the UTC `title`/`datetime` stay fixed (the `spec-web-time-display`
  proof).
- Any "does this actually work in the app" check the test suite can't make
  because the behavior is client-side.

Not for: pure server logic (a test is faster), or anything that needs
a real logged-in Google identity (this uses a synthetic session).

## One-time install (a human approves it)

No browser tooling ships with the repo. `install` creates a persistent venv **outside** the worktree
(`~/.cache/tap-playwright/venv`, or `$TAP_PLAYWRIGHT_VENV`; Chromium is ~150 MB, never commit it),
installs the pinned, hash-checked Playwright from `requirements.txt` into it, stamps it
(`venv_check.py` records the requirements hash and each installed distribution's `RECORD`), and then
installs the Chromium build that Playwright release names. It downloads and runs new code on the host,
so it is never pre-approved and `drive` never runs it for you: `drive` refuses until the venv exists
and still matches its stamp and the current `requirements.txt` (a pin, a version, a file's RECORD hash
or a `.pth` file that moved). A venv left from the older, unpinned setup, or a hand-made one named by
`TAP_PLAYWRIGHT_VENV`, has no stamp and is refused; `install` refuses to reuse it too, so remove it and
install again. Bump Playwright by editing `requirements.txt` (version and hashes together) in a
reviewed change, then reinstall into a fresh venv.

```bash
scripts/drive-browser install     # prompts
```

## Procedure

**Step 1 — app up + this session's web port.** The port is per-worktree in `.env.local`
(`WEB_PORT`); the wrapper reads it. Confirm the server answers:

```bash
scripts/drive-browser probe
```

If it doesn't answer, start it and wait for it:

```bash
scripts/dc up -d web
```

**Step 2 and 3 — mint a session and drive it.** `drive` mints a session for `admin` (set
`TAP_DRIVE_USER=<username>` to change it, e.g. `tap_viewer` to test a `grid.read`-only actor), then
points the venv's Python at `drive.py` with the stack's cookie name (`sessionid_<label>` when
`TAP_SESSION_LABEL` is set, tap#773; a cookie under the wrong name loads the login wall, not an
error). `--public` skips the mint for pages like `/auth/login/`.

```bash
scripts/drive-browser drive /administrivia/batches --tz America/New_York --shot batches-ny.png
```

Then **look at the screenshot** (`.drive-browser/batches-ny.png`) with the Read tool — a blank frame
is a failed launch, not a pass. `console_errors=[]` in the output means nothing threw, and
`blocked_requests=[]` means the page stayed on the stack; a non-empty list is a finding (a template
loading from a CDN, a redirect off the origin), and the run exits 3.

**Verify by presence, never by absence.** A `--select` for error markup that matches zero
elements is not a pass — on 2026-09-02 a graph-panel fix was reported green on exactly that
check while the panel was still throwing (`NameError` → `UnboundLocalError`; the peer session read
the server log). Select for the thing that must be *there* (rows, nodes, a value) and count it.
For a panel that mounts through HTMX, the surest check is the fragment itself: `graph-nodes` fetches
the page, follows its first `/panel/` fragment and counts the nodes in its data script.

```bash
scripts/drive-browser graph-nodes /<page>
scripts/dc logs --since 1m web     # then look for the failure path's log site: 0 lines after the fetch
```

A data script with N > 0 and zero failure-site log lines after the fetch is the pass; "no error
selector matched" is not. `scripts/drive-browser fetch /<page> <name>.html` saves the server HTML
into `.drive-browser/` for a closer read.

## Worked example — verifying viewer-local time (spec-web-time-display)

Render the same page in two zones. The **display + zone abbrev shift**; the
**UTC `title` and `datetime` attribute do not** — that's the proof localization
is genuine and non-destructive, not a hardcoded string:

```bash
scripts/drive-browser drive /administrivia/batches --tz America/New_York
scripts/drive-browser drive /administrivia/batches --tz America/Los_Angeles
# NY  -> text '… 16:00 EDT', title '… 20:00:48 UTC'
# LA  -> text '… 13:00 PDT', title '… 20:00:48 UTC'   (same instant, shifted display)
```

The **server path** (a `<time data-tap-localtime>` emitted by the `tap_localtime`
filter / `timefmt.render_local_time`, then localized by `localtime.js`'s DOM
pass) is visible on an object viewer, e.g. `/object/batch/<slug>--<uuid>/`: the
raw HTML body reads `… UTC` (the no-JS fallback) and the browser rewrites it to
local. The **client path** (`panel-table.js` → `TapLocalTime.formatEl`) is the
Tabulator tables under `/administrivia/…`.

## Cleanup

- The venv persists across sessions by design — leave it.
- Screenshots and fetched pages land in `.drive-browser/` (gitignored); the wrapper never overwrites
  one, so delete old ones yourself or pick a new name.
- Each `drive`, `fetch` or `graph-nodes` mints a real DB session row. It's harmless on a local dev
  stack; to tidy up, `manage.py clearsessions` in the stack removes the expired ones (it prompts).

## Failure modes

- **`playwright install chromium` slow/failing** — it downloads from Microsoft's
  CDN (~150 MB) the first time; re-run `install`, it resumes/caches. Nothing lands in the
  repo.
- **`error while loading shared libraries: libnspr4.so`** (or another `lib*.so`) — the host is
  missing Chromium's system libraries. `"$VENV/bin/python" -m playwright install-deps chromium`
  installs them with the system package manager; it needs root, so it is the human's to run.
- **`mint_session.py refuses to run: settings.DEBUG is False`** — the guard
  fired: the target isn't a dev system. This is by design (the mint is DEV
  ONLY). Point it at a dev stack, or don't bypass auth on a hardened box.
- **Page loads but is the login wall** — the session cookie didn't take. Check
  `mint_session.py`'s `_auth_user_backend` still matches
  `settings.AUTHENTICATION_BACKENDS` and that the user exists.
- **`match_count[time]=0` on a page you expected timestamps** — the data may be
  empty, or the timestamps render through Tabulator only after the fragment
  loads; bump `--wait-ms`, or confirm rows exist. Parameterized viewer pages
  (`/object/<type>/<id>/`) are not in `/__nav-index.json` — navigate to them by
  built path, not by crawling the index.
- **Blank screenshot / timeout** — the server wasn't up or the path 404s; verify
  Step 1 and the path.
- **`match_count[<error selector>]=0` read as a pass** — the failure may render with
  different markup (the graph panel's error block is not `.tap-panel-error`), or not render at
  all. See *Verify by presence* above.
- **The dev server is mid-reload.** A Python change restarts runserver; a fetch during the
  restart returns the pre-change behaviour or a connection error. Read
  `scripts/dc logs --since 1m web` for `Starting development server` and fetch after it.

## References

- [`tap_web/specs/spec-web-time-display.md`](../../specs/spec-web-time-display.md) — the local-time convention this skill was built to verify.
- [`scripts/drive-browser`](../../../scripts/drive-browser) — the wrapper and its limits.
