# TAP API v0 Specification

## Philosophy

`/api/` is how anything other than a page reaches TAP over HTTP: the graph UI's own JavaScript, a
plugin's JavaScript, an outside system pushing data in, and an agent over MCP. It used to be one
versioned surface (`/api/v1/`) with plugin routers tucked under `/api/v1/plugins/<label>/`, session
cookies as the only credential, and a separate receiver layer in `tap_cares` for everything that
could not carry a cookie. Owner rulings on 2026-12-06 fold all of that into one shape (rulings f,
n, i and l1, recorded on unified-systems-com/tap#1766 and in
`handoffs/2026-12-06-mcp-x6/ALIGNMENT.md`):

> Every route is `/api/<app_label>/...`, core and plugins alike, one router per app, mounted at its
> Django app label verbatim. The API only grows; a break that cannot be avoided is versioned by its
> owner alone, never globally. A route says which credentials it accepts, and `tap_auth` decides
> whether the caller presented one.

`tap_api` owns the assembly: the one NinjaAPI instance, the mount rule, the hook through which an
app hands over its router, the operator switch for routes that accept credentials other than a
session, and the registration of those routes into `tap_auth`. It does not authenticate anyone, and
it does not own any domain route. A route belongs to the app that owns the data it serves.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | One Shape | Every API route is `/api/<app_label>/...`, so a path names its owner and no two apps can collide. |
| 2. | Only Grows | A client written against today's API keeps working; a break is the owner's, named and versioned, with notice. |
| 3. | Declared Credentials | Each route declares the credential kinds it accepts; nothing authenticates a route that did not ask for it. |
| 4. | Operator Holds The Door | A route reachable without a session is off until an operator turns it on, and off looks like absent. |

## Prior Art

- **Django Ninja** (1.6.2, the locked version): one `NinjaAPI` per URL prefix, `Router`s attached
  with `add_router(prefix, router, auth=...)`, auth callbacks run inside the view, and a router can be
  attached to one API only. These facts shape `req-tap-api-v1-transition` and
  `req-tap-api-credentials`.
- **GitHub REST API breaking-change policy**
  (https://docs.github.com/en/rest/about-the-rest-api/breaking-changes): the definition of a breaking
  change ruled for this API (ruling n).
- **RFC 9745** (https://www.rfc-editor.org/rfc/rfc9745), the `Deprecation` response header, and
  **RFC 8594** (https://www.rfc-editor.org/rfc/rfc8594), the `Sunset` response header and the
  `sunset` link relation.
- **RFC 9728** protected-resource metadata and **RFC 8707** resource indicators, which `tap_auth`
  serves and checks (`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`). `tap_api` only supplies the
  routes.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-api-route-shape | [Route Shape](#route-shape) | Approved for Development | `/api/<app_label>/...`, verbatim labels, one router per app (rulings f, n) |
| req-tap-api-reserved-labels | [Reserved Labels](#reserved-labels) | Approved for Development | `docs`, `openapi.json`, `v1`; boot refuses an app that takes one |
| req-tap-api-router-hook | [Router Hook](#router-hook) | Approved for Development | Respecified: any installed app may hand over one router; replaces `/plugins/<label>/` |
| req-tap-api-core-routes | [Core Routes](#core-routes) | Approved for Development | Core's reads move to `/api/tap_grid/{searches,gryphon,entity-types}` |
| req-tap-api-v1-transition | [The v1 Transition Mount](#the-v1-transition-mount) | Retired | `/api/v1/...` served the new paths' views in v0.7.0 and v0.7.1; removed 2026-12-08 once every plugin caller had released its move |
| req-tap-api-compat | [Additive-Only Compatibility](#additive-only-compatibility) | Approved for Development | GitHub's list defines breaking; RFC 9745/8594 deprecation; per-owner `/vN` only |
| req-tap-api-credentials | [Declared Credentials](#declared-credentials) | Approved for Development | Routes declare kinds with `tap_auth` `Accepts`; registered into `tap_auth` at mount (contract #2, tap#1766, agreed 2026-12-06) |
| req-tap-api-route-switch | [Route Switch](#route-switch) | Approved for Development | Operator on/off for mounts accepting a non-session kind; installs off; off answers 404 (l1) |
| req-tap-api-bearer-audience | [Bearer Audience](#bearer-audience) | Approved for Development | One exact instance audience `<origin>/api/` for every bearer route; capabilities and scopes are the boundary (Q8) |
| req-tap-api-body-bound | [Request Body Bound](#request-body-bound) | Approved for Development | One explicit site-wide bound, 2,621,440 bytes, in Django settings and nginx; no per-route limit in v0 |
| req-tap-api-headless | [Headless API Disable](#headless-api-disable) | Proposed | Backlog: the API surface mounted off entirely |

### Route Shape
----
RID: `req-tap-api-route-shape`

Status: `Approved for Development`

Every operation served under `/api/` sits at `/api/<app_label>/<path within the app's router>`.

- **The label is the Django app label, verbatim.** No slug, no rewriting of `_` to `-`, no plugin
  prefix. Django guarantees labels are unique across installed apps, so two apps can never claim the
  same mount and `tap_api` no longer needs a duplicate-mount check of its own.
- **One router per app.** An app hands `tap_api` at most one `ninja.Router`, mounted at
  `/api/<app_label>/`. An app that wants structure inside its mount nests routers inside that one.
- **Core and plugins alike.** A core app's routes follow the same rule as a plugin's
  (`req-tap-api-core-routes`); there is no unprefixed core surface.
- **No global version segment.** There is no `/api/v1/`: the one-release transition
  (`req-tap-api-v1-transition`, Retired) is removed, and `/api/v1/<anything>` answers 404. A version segment exists only inside one owner's mount, and only
  under `req-tap-api-compat`.
- **What stays outside `/api/`:** the OAuth authorization-server endpoints and `/.well-known/...`
  (owned by `tap_auth`), and every page.
- **What `tap_api` itself serves:** the API root `GET /api/` (version metadata, public), the
  interactive docs at `/api/docs` and the schema at `/api/openapi.json`, which is why those names are
  reserved (`req-tap-api-reserved-labels`).
- **Who may read the description** (owner ruling 2026-12-06, tap-api Q9a/b): `/api/docs` and
  `/api/openapi.json` follow the same credential rule as an operation. They accept a logged-in
  session or a valid instance bearer token, and an anonymous request gets 401. Agents read the
  description to discover routes, so the token is accepted (Q6a). Until now both were public: the
  login wall exempts `/api/` and Ninja's docs take no credential, so they exposed every route,
  including token, signed and switched-off ones. The tightening lands in the build PR (Q9b).
- **How the description resolves a token:** the two paths belong to no registered mount, so
  `tap_auth`'s credential middleware does nothing on them. `tap_api`'s docs decorator (Ninja's
  `docs_decorator`) calls `tap_auth.agent_tokens.validate_access_token` itself, with the instance
  audience `<origin>/api/`. A token that fails answers 401 `Bearer error="invalid_token"` (400 if
  malformed) with one failed-auth record naming the mount `/api/`. Any other explicit credential (a
  non-bearer `Authorization` header, a signed-request header, `access_token` outside the header) is
  refused 401 through `refuse_explicit_credential`. Neither ever falls back to the session cookie.
  An anonymous request answers 401 `WWW-Authenticate: Bearer`, with no error code (RFC 6750 §3.1).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-route-shape-1 | Mounted At Label | Proposed | An app whose label is `x` and which hands over a router has every operation of that router served under `/api/x/`, and under no other prefix. | AI review round 2 |
| req-tap-api-route-shape-2 | Label Verbatim | Proposed | A label containing `_` is mounted with the `_`; no hyphenated alias answers. | |
| req-tap-api-route-shape-4 | Description Not Public | Proposed | An anonymous `GET /api/openapi.json` or `/api/docs` answers 401. With a session, or a valid instance token, both answer 200. | Owner ruling Q9 |
| req-tap-api-route-shape-3 | No Global Version | Proposed | A request to `/api/v1` or `/api/v1/<anything>` by any standard method (`GET`, `HEAD`, `OPTIONS`, `POST`, `PUT`, `PATCH`, `DELETE`, `TRACE`) answers 404 with no `Deprecation` header. It answers 404 also with CSRF enforced and no token, and with a bearer token, never 403 or 405. `tap_api` answers it from hidden API operations, so Django's CSRF middleware does not run first. | The transition served v0.7.0 and v0.7.1. It was removed after the last plugin callers released their moves: github-core-tap v0.15.5, rampart-20x-playground-tap v0.9.3 and git-serious-double-tap v0.3.1 (tap#1760). |

### Reserved Labels
----
RID: `req-tap-api-reserved-labels`

Status: `Approved for Development`

`docs`, `openapi.json` and `v1` are reserved, because `tap_api` serves the first two at the API's
root and the third was the transition mount, so that a removed `/api/v1/` can never come back as an
app's routes. Boot refuses an installed app whose label is one of
them, whether or not it hands over a router, so a later router cannot change whether the instance
boots. The refusal is an `AppFlaw` with `invariant_id="api_reserved_label"` and refuse-boot
handling (`spec-tap-flaw-v0.md`). (`openapi.json` cannot be a Python app label today; it stays on
the list so the rule names every path segment `tap_api` itself owns.)

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-reserved-labels-1 | Refuse Boot | Proposed | An installed app labelled `docs` or `v1` stops boot with the `api_reserved_label` flaw naming the app and the label. | |
| req-tap-api-reserved-labels-2 | One List | Proposed | The reserved set is one constant in `tap_api`, and the boot check and the URLconf both read it. | |

### Router Hook
----
RID: `req-tap-api-router-hook`

Status: `Approved for Development`

The hook through which an app hands over its router, respecified (ruling n keeps it, with a new
mount rule).

- **Who:** any installed app whose `AppConfig` defines `get_api_router()`, core or plugin. It was
  `TapPluginConfig` only; core apps used `tap_api`-owned routers instead. `TapPluginConfig` keeps its
  default `get_api_router()` that returns `None`, and a core app opts in by defining the method.
- **What:** `get_api_router()` returns one `ninja.Router` or `None`. It imports the router lazily so
  that defining the hook never imports Ninja or the app's views at app-load time.
- **When:** `tap_api` collects routers when its URLconf is built, after the app registry is ready,
  never at import and never in `ready()` of another app. Collection order is the installed-app order,
  which only decides the order of the OpenAPI document. Django builds the URLconf lazily, on the first request it
  resolves, which is after the credential middleware has looked that request's mount up. So
  `tap_api`'s `ready()` connects a one-shot `request_started` hook that builds the URLconf before any
  middleware runs. Without it, a fresh worker's first token to a switched-on mount would be refused.
- **Mount:** each router at `/api/<label>/` with `tags=[<verbose_name or label>]` and the default
  credential declaration of `req-tap-api-credentials` (session only).
- **Refused at mount** (boot stops with an `AppFlaw`, refuse-boot): a reserved label
  (`req-tap-api-reserved-labels`); an operation whose auth callback is not a `tap_auth` credential
  class, or that declares `auth=None` (`req-tap-api-credentials`).
- **Removed:** the `/plugins/<label>/` prefix, `resolve_plugin_mounts`' duplicate-prefix check and its
  `plugin_mount_collision` flaw, since a label cannot repeat.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-router-hook-1 | Core Or Plugin | Proposed | A non-plugin app that defines `get_api_router()` is mounted exactly as a plugin is. | |
| req-tap-api-router-hook-2 | None Mounts Nothing | Proposed | An app whose hook returns `None` adds no path and no OpenAPI tag. | |
| req-tap-api-router-hook-3 | Lazy | Proposed | Loading an app that defines the hook imports nothing from `ninja`; the router module is imported only when the URLconf is built. | |

### Core Routes
----
RID: `req-tap-api-core-routes`

Status: `Approved for Development`

The graph reads move under the app that owns them (ruling f):

| Before | After |
| --- | --- |
| `GET /api/v1/entity-types/` | `GET /api/tap_grid/entity-types/` |
| `POST /api/v1/searches/{id}/execute` | `POST /api/tap_grid/searches/{id}/execute` |
| `POST /api/v1/gryphon/execute` | `POST /api/tap_grid/gryphon/execute` |
| `GET /api/v1/` | `GET /api/` |

Request and response bodies do not change; only the path does. Core's own callers move in the same
change: `tap_viz`'s runtime JavaScript (`search.js`, `arrangement.js`, `info-window.js`,
`status-badges.js`) and `tap_health`'s serving probe. Plugin JavaScript moves in the fleet
housekeeping bump (unified-systems-com/tap#1760), served meanwhile by `req-tap-api-v1-transition`.
Done 2026-12-08: the last plugin callers released their moves, and the transition is removed.

The routers move into `tap_grid`, and `tap_grid`'s `AppConfig.get_api_router()` hands them over
(`req-tap-api-router-hook`; owner ruling 2026-12-06, tap-api Q4). The path names the owner, so the
code sits with the owner. `tap_grid` imports Ninja only lazily, inside the hook.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-core-routes-1 | New Paths Answer | Proposed | Each "After" path answers with the body its "Before" path answered on the same fixture grid. | |
| req-tap-api-core-routes-2 | Core Callers Moved | Proposed | No runtime call site in core (`.py`, `.js` or `.html` outside the tests) names `/api/v1/`. Specs and docs may name it. | A guard test greps the runtime files. |

### The v1 Transition Mount
----
RID: `req-tap-api-v1-transition`

Status: `Retired`

> **Retired 2026-12-08.** The transition shipped in v0.7.0 and v0.7.1 (tap#1797). It was removed once
> every plugin caller of `/api/v1/` had released its move to `/api/tap_grid/...`: github-core-tap
> v0.15.5, rampart-20x-playground-tap v0.9.3 and git-serious-double-tap v0.3.1, in the tap#1760 fleet
> pass. `req-tap-api-route-shape-3` now holds. The text below is kept as the record; nothing in it is
> to be built.

`/api/v1/` stays reachable for exactly one release after the route moves ship, so a plugin whose
JavaScript has not moved yet keeps working until the housekeeping bump moves it.

- **How:** mounted, not redirected (ruling n: a `POST` through a redirect is not trusted to keep its
  body). Ninja attaches a router to one API only, and mounting the operations twice would list
  every route twice in the OpenAPI document. So two hidden operations of the API itself
  (`include_in_schema=False`, methods `GET`, `POST`, `PUT`, `PATCH`, `DELETE`) under `/api/v1/` map
  the old path to its new path, sets `request.path_info` to the new path, and calls the new path's view
  in-process. This happens only after the session-only refusal below has passed: a request with an
  explicit credential never reaches the rewrite. For the session requests that remain, the method,
  body, CSRF check and `tap_auth` `Accepts` checks then run exactly as they would on the new path. The view adds no OpenAPI entry.
- **The mapping:** `/api/v1/entity-types/`, `/searches/...` and `/gryphon/...` to `/api/tap_grid/...`;
  `/api/v1/plugins/<label>/<rest>` to `/api/<label>/<rest>`; `/api/v1/` to `/api/`. Anything else
  under `/api/v1/` answers 404.
- **Notice:** every transition response carries `Deprecation: @<epoch seconds of the release that moved the
  routes>` (RFC 9745) and `Link: </api/docs>; rel="deprecation"`. No `Sunset` header: removal is tied
  to a release, not a date, and a guessed date would be false.
- **Removed:** the unversioned catch-all redirect (`/api/<anything>` to `/api/v1/<anything>`), in the
  same change. It would otherwise capture every `/api/<app_label>/` path.
- **Logged:** each transition request logs the mount it reached (`tap_grid`, a plugin label or
  `/api/`, all from fixed or installed lists, never the request path, CWE-117) and the authenticated
  user at `INFO`, so the operator can see what still calls the old surface before it goes.
- **Credentials:** the transition paths are session-only, and the dispatch view enforces that itself,
  before it rewrites anything. When `tap_auth.ninja_auth.has_explicit_credential(request)` is true (any
  `Authorization` header, an `access_token` query parameter, or the signed-request header of any
  registered mount), the view raises `refuse_explicit_credential(request, mount="/api/v1/")`. That
  answers 401 `invalid_token` with one failed-auth audit record, and the destination view never runs.
  The dispatch view takes `auth=None` and makes this decision itself, so it builds the refusal
  directly, the same way `tap_api`'s `CredentialRefused` handler does (the status, the
  `WWW-Authenticate` challenge, an empty body, no cookie), and adds the transition's `Deprecation`
  and `Link` headers. This holds even when the destination operation accepts
  that credential kind. The transition paths register nothing with `tap_auth`. Bearer on `/api` is new
  (`req-tap-api-bearer-audience`) and never reaches a destination through `/api/v1/`.
- **Installed mounts only:** `/api/v1/plugins/<label>/...` dispatches only when `<label>` is an
  installed app that handed over a router; otherwise it answers 404. Within that mount, every
  operation of the current router is reachable for the one transition release, including any added
  after the move. That is acceptable because the alias is session-only and the human's capabilities
  still apply.
- **End:** the next release removes the transition mount, and `req-tap-api-route-shape-3` holds.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-v1-transition-1 | Served, Not Redirected | Proposed | A session `POST /api/v1/searches/{id}/execute` with a CSRF header answers 200 with the same body as the new path, with no 3xx, and executes the search once. | |
| req-tap-api-v1-transition-2 | Plugin Paths Follow | Proposed | `/api/v1/plugins/x/a?b=1` is answered by the view of `/api/x/a?b=1`, query string kept. | |
| req-tap-api-v1-transition-6 | CSRF Parity | Proposed | A session `POST` with a missing or wrong CSRF token is refused with 403 on both `/api/v1/searches/{id}/execute` and `/api/tap_grid/searches/{id}/execute`, and the search does not execute on either. | AI review round 2. The session check with CSRF runs inside the destination's `Accepts`, so in-process dispatch keeps it. |
| req-tap-api-v1-transition-4 | Session Only, Enforced | Proposed | `POST /api/v1/plugins/x/...` carrying `Authorization: Bearer` answers 401 with `WWW-Authenticate: Bearer error="invalid_token"`, the `Deprecation` header, an empty body and exactly one failed-auth record. The destination view does not run, even when `/api/x/...` accepts `oauth_bearer`. | AI review rounds 1 and 3 |
| req-tap-api-v1-transition-5 | Unknown Label | Proposed | `/api/v1/plugins/<label>/...` for a label with no mounted router answers 404. | AI review round 1 |
| req-tap-api-v1-transition-3 | Deprecation Header | Proposed | Every transition response carries an RFC 9745 `Deprecation` header and a `rel="deprecation"` link. | |

### Additive-Only Compatibility
----
RID: `req-tap-api-compat`

Status: `Approved for Development`

The API only grows (ruling n).

- **Breaking** means what GitHub's REST policy lists: removing or renaming an operation or a
  parameter, adding a required parameter, removing or renaming a response field, changing a field's
  type, adding validation that refuses previously valid input, changing an auth requirement in a way
  that refuses a previously accepted caller, and changing a documented error. Adding an operation, an
  optional parameter or a response field is not breaking.
- **Deprecation:** an operation being phased out keeps working and answers with `Deprecation`
  (RFC 9745) from the day it is deprecated, `Sunset` (RFC 8594) once a removal date is fixed, and a
  `Link` with `rel="deprecation"` to what replaces it. Its OpenAPI entry is marked `deprecated`. A
  route declares this through one `tap_api` decorator, so the headers and the schema cannot disagree.
- **Headers only on what the view produced:** the notice is added to each response the deprecated
  operation's view returns. A refusal raised before the view runs (a 401, or an off mount's 404)
  carries none, so an off mount never reveals a deprecated operation.
- **One-time security exception (owner ruling 2026-12-06, tap-api Q9b):** making `/api/docs` and
  `/api/openapi.json` require a session or an instance token refuses a previously accepted anonymous
  caller, which is breaking under the list above. The owner ruled it as a security fix, made once, in
  the build PR, with no deprecation period: a deprecation window would keep every route's description
  public for that window. It is called out in that PR's body. Any later tightening of an auth
  requirement follows the rules above.
- **Unavoidable break:** the owner adds `/api/<app_label>/v2/...` beside the old paths, deprecates the
  old ones, and removes them only after their `Sunset`. There is never a global `/api/v2/`.
- **Checked by review, for now:** no automated compatibility guard is built in v0. A committed snapshot
  guard was judged overkill (owner ruling 2026-12-06, tap-api Q6). What goes to the backlog instead
  is a live description that follows the route switch (`req-tap-api-route-switch`, Future; Q6a). A
  guard against a committed or live baseline is not planned (Q6b).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-compat-1 | Deprecation Headers | Proposed | An operation marked deprecated answers `Deprecation` on every response its view produces and is `deprecated: true` in `/api/openapi.json`; with a sunset date it also answers `Sunset`. On an off mount its 404 carries none of them. | Build PR: deferred item 5 of #1783 |
| req-tap-api-compat-2 | Per-Owner Version | Proposed | A router may contain a `v2/` sub-router; nothing in `tap_api` adds a version segment above the label. | |

### Declared Credentials
----
RID: `req-tap-api-credentials`

Status: `Approved for Development`

Each operation declares the credential kinds it accepts. `tap_auth` owns every kind and checks every
credential (ruling k; `tap_auth/specs/spec-tap-auth-v0.md`). `tap_api` reads the declarations at mount
and tells `tap_auth` which mounts accept what. The interface between the two is **contract #2 on
unified-systems-com/tap#1766** (https://github.com/unified-systems-com/tap/issues/1766#issuecomment-7462514241), agreed by tap-auth and tap-api. This section and that comment state the
same rules, and neither may change without the other: a change to the interface is made to the
comment, with both parties agreeing, and to this spec in the same round.

- **Declaring:** an operation or router sets Ninja's `auth=` to `tap_auth.ninja_auth.Accepts(*kinds)`,
  where the kinds are drawn from `session`, `oauth_bearer` and `signed_request`. With no
  declaration, `tap_api` applies `tap_auth.ninja_auth.SESSION` at mount, so the default is
  session-only.
- **Refusal answer:** `tap_api` registers the exception handler for
  `tap_auth.ninja_auth.CredentialRefused`. It answers the exception's status with its
  `WWW-Authenticate` challenge, gives a body with no detail, and sets no cookie.
- **Only `tap_auth` classes:** the effective auth of every operation is checked after Ninja's
  router and operation inheritance has been resolved. It must be exactly one callback, and that
  callback must be exactly `tap_auth.ninja_auth.Accepts` (`type(cb) is Accepts`, so no subclass can
  replace its checks). One `Accepts(*kinds)` names every kind the operation takes: Ninja tries
  several callbacks in turn, and a session callback can refuse an explicit credential before a
  bearer callback is reached, so several callbacks are refused too. An empty declaration (`auth=[]`), which Ninja treats as "no auth", is
  refused like `auth=None`. So is any other callable, even one that carries a `credential_kind`
  attribute (`req-tap-api-router-hook`). Otherwise an ad hoc Ninja auth could accept a
  credential the early credential middleware never saw.
- **No public operations:** an operation that declares `auth=None` is refused at mount (owner
  ruling 2026-12-06, tap-api Q3). A public route would bypass both the credential middleware and the
  route switch. The one public operation is `tap_api`'s own `GET /api/`, which is not handed over
  through the hook.
- **Ships with the switch:** registration and the route switch (`req-tap-api-route-switch`) ship
  in the same change. No non-session mount serves without the switch. `is_serving` reads off when no
  switch row exists, and off fails closed.
- **Signed-request scheme:** an app whose router declares `signed_request` provides its scheme
  (header, prefix, challenge, key reference, key kind and field, body cap, program actor) through
  `AppConfig.api_signed_request_scheme()`, and `tap_api` passes it at registration. Boot is refused
  when a router declares `signed_request` without the hook, or when the hook exists without such an
  operation (contract #2, M4 and SR1–SR7).
- **Registering:** for each app whose router has an operation accepting a kind other than session,
  `tap_api` calls `tap_auth.route_credentials.register_mount_credentials("/api/<app_label>/", ...)`,
  with the mount exact and its trailing slash kept. It passes the union of kinds and a zero-argument `is_serving` that reads `req-tap-api-route-switch`
  live. A mount that accepts `oauth_bearer` appears in `tap_auth.bearer_routes` through that same
  registration. This happens when the URLconf is built, never at import. A second registration of
  the same mount raises.
- **Where each check runs:** the early credential middleware sees only the mount. For an off mount it
  does nothing at all. The per-operation decisions below are made by the matched operation's own
  `tap_auth` `Accepts` instance, which runs inside the view and knows that operation's kinds. That is
  how an off mount can answer one operation 404 and another 401 (contract #2 §4).
- **Precedence:** the switch is checked first. On an off mount, an explicit credential to an
  operation that accepts any non-session kind answers 404, with no audit, before any credential rule
  below. An explicit credential to a session-only operation answers 401 `invalid_token` with an
  audit, whether the mount is on or off, because that operation never accepts the credential. A
  credential is never ignored and never falls back to a cookie. The credential and bearer criteria
  below describe a serving mount unless they say otherwise.
- **The interface, as merged** (contract #2 with amendments M4, M7, SR1–SR7 and AUD1–AUD6, copied
  here so canon is not only issue comments; the code is `tap_auth` P1, tap#1785):
  - `tap_auth.ninja_auth.Accepts(*kinds)`: kinds from `session`, `oauth_bearer`,
    `signed_request`, at least one, none repeated; `Accepts.credential_kinds` is the frozenset.
    `SESSION = Accepts("session")`.
  - `tap_auth.ninja_auth.CredentialRefused(status, challenge)`: raised by `Accepts`; answered by
    `tap_api`'s handler with the status, `WWW-Authenticate: challenge`, an empty body, no cookie.
  - `tap_auth.ninja_auth.has_explicit_credential(request)` and
    `refuse_explicit_credential(request, *, mount) -> CredentialRefused` (audits
    `kind_not_accepted`): used by the description, and by the `/api/v1/` dispatch while it existed.
  - `tap_auth.route_credentials.register_mount_credentials(mount, *, kinds, is_serving,
    signed_request)`: `mount` is `/api/<label>/`; `kinds` must include a non-session kind;
    `is_serving` is a zero-argument callable; `signed_request` is a `SignedRequestScheme` exactly
    when `signed_request` is among the kinds, else `None`; a duplicate mount, or a signing key
    shared with another mount, raises. A mount accepting `oauth_bearer` also lands in
    `tap_auth.bearer_routes`.
  - `tap_auth.signed_request.SignedRequestScheme(header, prefix, challenge, key_secret, key_kind,
    key_field, max_body_bytes, actor)`: what `AppConfig.api_signed_request_scheme()` returns.
  - `request.tap_credential`: a `ResolvedCredential(kind, mount, user, client_id, scopes,
    credential_handle)`, set only after an explicit credential succeeds.
  - `tap_auth.agent_tokens.instance_audience()` = `<TAP_PASSKEY_ORIGIN>/api/` (AUD1).
- **Enforcing:** the early credential middleware resolves an explicit credential for a mount that
  accepts its kind. The operation's `tap_auth` class then checks that the resolved kind is one *this
  operation* accepts. An explicit credential on an operation that does not accept its kind answers
  401 `invalid_token`. It is never ignored, and it never falls back to a cookie.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-credentials-1 | Default Session | Proposed | An operation with no declaration accepts a session and refuses an `Authorization: Bearer` request with 401. | |
| req-tap-api-credentials-2 | Foreign Auth Refused | Proposed | A router with an operation whose auth callable is not an `Accepts` instance stops boot naming the app and the operation. That includes a foreign callable that declares its own `credential_kind`. | AI review round 3 |
| req-tap-api-credentials-3 | Registered At Mount | Proposed | A router with one bearer operation registers exactly `/api/<label>/` with `tap_auth`; a session-only router registers nothing. | |
| req-tap-api-credentials-5 | No Empty Auth | Proposed | A router with an operation whose effective auth is an empty list, contains a subclass of `Accepts`, or holds more than one callback, stops boot naming the app and the operation. | AI review round 6, fail-open; one callback: deferred item 2 of #1783 |
| req-tap-api-credentials-4 | No Public Operations | Proposed | A router with an operation declaring `auth=None` stops boot naming the app and the operation; `GET /api/` still answers without a credential. | Owner ruling 2026-12-06, Q3. |

### Route Switch
----
RID: `req-tap-api-route-switch`

Status: `Approved for Development`

An operator switch for each mount that accepts a credential other than a session (ruling l1, which
keeps this flag and drops the rest of the receiver activation machinery).

- **Scope:** one switch per app mount registered under `req-tap-api-credentials`. It gates that
  mount's non-session access. A request on the session path (no explicit credential) to an
  operation that accepts session is not gated, whether the operation is session-only or mixed: that
  caller already passed the login wall and CSRF. What the switch holds at the door is everything
  else that the operation could accept: an explicit credential to an operation that accepts a
  non-session kind, and any request with no credential to an operation that does not accept session.
  An explicit credential to a session-only operation is not held at the door, because that operation
  never accepts it: it answers 401 `invalid_token` with an audit whether the mount is on or off
  (Precedence in `req-tap-api-credentials`). That reveals nothing about the switch.
- **Installs off:** a mount with no recorded state is off. Turning it on is an operator act, recorded
  with who and when. On an install nobody logs in to, the boot record is that operator (owner ruling
  2026-12-13, Q79c; `req-boot-record-operator`): a record that names the mount in `api.routes` has it
  switched on at boot through this same preflight, recorded with the record as the actor
  (`req-boot-api-routes`, `specs/spec-tap-boot-v0.md`). Where no layer supplies a route list, boot changes nothing:
  stored state stays as it is. Where one does, it is the whole truth, and a mount it omits is switched
  off (D3, owner ruling 2026-12-13, Q86). The row stores whose act its last flip was (`record_act`: null
  for a person; the profile id, the record's digest, the boot run and the list's source for a record), and
  the row's history keeps it for every flip beside the user.
- **Off answers 404:** a gated operation of an off mount answers Ninja's plain `404 Not Found`, before
  any credential is looked at. That covers an explicit credential to an operation that accepts a
  non-session kind, and also a request with no credential at all to an operation that does not accept
  session (token-only or signature-only). The 404 carries no deprecation headers
  (`req-tap-api-compat`). In
  neither case does an off mount reveal that the operation exists. No failed-auth audit is written, `tap_auth`'s middleware resolves
  nothing, and its RFC 9728 metadata for the mount answers 404 too (through the same `is_serving`).
- **Operator settings, one home for every route** (owner ruling 2026-12-06, tap-api Q7; "origins ok"):
  a route with real operator settings (MCP's `allowed_origins`, for example) keeps them on
  a `RunConfiguration` whose `CONFIGURES` edge points at that mount's slimmed `Receiver` node. The
  app declares the schema, and required fields have no default. The route reads its configuration
  live on each request. A route with no settings has no configuration. The switch never carries
  settings, and settings never carry the switch. No route keeps its settings in a home of its own.
- **Preflight before on:** every app with a switched mount must declare `api_route_preflight()` on
  its `AppConfig`, returning a list of problems (for example, a required setting on its run
  configuration is unset). An app with nothing to check returns an empty list, and that is a
  declaration, not a silent default. Boot is refused for a registered non-session mount whose app
  lacks the hook. `manage.py api_route on <label>` calls it and refuses to switch on while any
  problem remains, naming each one. Turning a mount off never runs
  the preflight.
- **Read live:** `is_serving` reads the current state on every request, so switching off takes effect
  on the next request, with no restart and no reload.
- **Storage and the operator surface** (owner ruling 2026-12-06, tap-api Q2): a `tap_api` model with
  one row per app label and simple-history, so every flip records who and when. It is switched by
  `manage.py api_route on|off <app_label>` and shown in the admin. A missing row means off.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-route-switch-1 | Installs Off | Proposed | On a fresh grid, a signed or bearer request to a gated operation answers 404 and writes nothing. | |
| req-tap-api-route-switch-2 | Live | Proposed | Turning a mount on, then off, changes the answer of the next request each time, with no restart. | |
| req-tap-api-route-switch-5 | Settings Have One Home | Proposed | A mount with required settings and no `RunConfiguration` on its `Receiver` node fails its preflight, so `api_route on` refuses it. Once the configuration is saved, the next request reads it with no restart. | Q7; "origins ok" |
| req-tap-api-route-switch-7 | Preflight Required | Proposed | An app whose router registers a non-session mount but whose `AppConfig` has no `api_route_preflight()` stops boot naming the app. | AI review round 5 |
| req-tap-api-route-switch-4 | Preflight Refuses On | Proposed | With the app's preflight reporting a problem, `api_route on <label>` exits non-zero naming it and changes no stored state: a mount that was off stays off. Boot's own handling of a mount that was already on is `req-boot-api-routes-6`. | hard-things, r3. Reworded 2026-12-13 (AI review of PR# 1908 - tap, round 2): the command refuses before it writes. |
| req-tap-api-route-switch-6 | Anonymous Off Is Absent | Proposed | On an off mount, a request with no credential to a token-only or signature-only operation answers 404, with no challenge header and no audit record. | AI review round 4 |
| req-tap-api-route-switch-8 | On By The Record | Proposed | A mount named in the effective route list (the record's `api.routes`, or the environment's list where one is set) is on after boot with the record named as the actor, only when its preflight passes; on a fresh grid booted with no effective route list, no mount has recorded state. | Owner ruling 2026-12-13, Q79c. `req-boot-api-routes`. |
| req-tap-api-route-switch-3 | Session Path Ungated | Proposed | In an off mount, a logged-in human with no explicit credential still reaches a session-only or mixed operation. A mixed operation called with a bearer or signed credential answers 404 and writes no audit. A session-only operation called with one answers 401 `invalid_token` and writes one audit record. | Precedence per `req-tap-api-credentials`; AI review round 1 |

#### Future

- **Live description follows the switch** (owner ruling 2026-12-06, tap-api Q6a; backlog):
  `/api/openapi.json` and `/api/docs` leave out the gated operations of a mount that is switched off,
  so an agent reading the description sees only what it can call right now. Ninja already builds the
  description live from the routers this instance mounted, and this adds the switch state.

### Bearer Audience
----
RID: `req-tap-api-bearer-audience`

Status: `Approved for Development`

Owner rulings 2026-12-06 (tap-api Q8a/b/c) replace the audience split in ruling i. Capabilities and
scopes are the security boundary. A bearer request runs as the token's human, bounded by that human's
live capabilities and narrowed by the token's scopes (Q72a). The audience only says which instance a
token belongs to. This settles the open item "does `/api` ever accept bearer" in
`spec-tap-auth-agent-oauth-v0.md` (`req-tap-auth-oauth-middleware`, `req-tap-auth-oauth-audience`).
That spec still describes the earlier `/mcp`-only audience. It is tap-auth's to amend, and the
amendment lands in tap-auth's authorization-server PR, before any bearer route serves. Until then,
this requirement and the amendment on tap#1766 state the ruled behaviour, and no code relies on
the old text.

- **One instance audience:** every access token's audience is `<canonical origin>/api/`, where the
  canonical origin is `TAP_PASSKEY_ORIGIN` (never the Host header). It is matched exactly. A token
  issued for any other server or instance is refused everywhere, which is what stops token passthrough
  and cross-server replay (RFC 8707; the MCP authorization specification).
- **Valid on every bearer route:** any `/api` operation that declares `oauth_bearer` accepts any valid
  token for the instance audience, `/api/mcp/` included. There is no per-app and no per-endpoint
  audience.
- **Discovery is unchanged:** each serving bearer mount still has its RFC 9728 metadata at
  `/.well-known/oauth-protected-resource<mount>`, so an MCP client can discover the authorization
  server from `/api/mcp/`. The authorization server accepts a `resource=` naming any serving bearer
  mount, refuses any other value with `invalid_target`, and stores every code, access and refresh
  token with exactly `<origin>/api/` (an absent `resource` binds the same). A refresh that re-sends
  `resource=<origin>/api/mcp/` is normalized the same way, so it still succeeds (AUD6 of the contract
  amendment, https://github.com/unified-systems-com/tap/issues/1766#issuecomment-7463453967).
- **Not gated on MCP:** `/api` routes may declare `oauth_bearer` as soon as `tap_auth`'s OAuth lands.
  There is no mount-time refusal for apps other than `mcp`.
- **Per-endpoint restriction is backlog:** an opt-in that binds a token to named mounts, for
  webhook-like clients, is recorded under Future and not built. Signed-request (HMAC) routes are
  already bound to their own mount by their key's configuration.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-bearer-audience-1 | Instance Audience | Proposed | On serving mounts, a valid token issued for this instance's `<origin>/api/` is accepted on `/api/mcp/` and on another app's bearer operation alike; a token whose audience is any other value answers 401 `invalid_token` on both. | Q8a |
| req-tap-api-bearer-audience-3 | Scopes Narrow | Proposed | A valid instance token whose human holds an operation's capability, but whose scopes do not grant it, is refused 403 with `WWW-Authenticate: Bearer error="insufficient_scope"`, and the operation does not run. | AI review round 2. The owner says a token comes in "on a given tap permission scope". How scopes map to `/api` operations is tap_auth's (`req-tap-auth-oauth-scopes`), and the mapping is settled in tap-auth's AS PR. |
| req-tap-api-bearer-audience-2 | Capabilities Still Bound | Proposed | A valid instance token whose human lacks an operation's capability is refused 403, the same as that human's session would be. | Q8a |

#### Future

- **Opt-in per-endpoint tokens** (Q8c): a token or client marked to reach only named mounts, refused
  elsewhere with 401 `invalid_token`.

### Request Body Bound
----
RID: `req-tap-api-body-bound`

Status: `Approved for Development`

Owner ruling 2026-12-06 ("body limit ok", relayed by mcp-build-support): `/api` request bodies,
`/api/mcp/` included, get no per-route limit in v0. They are bounded by the site-wide value,
2,621,440 bytes. nginx bounds the total body, and Django bounds what a view reads (detailed below):

- **What each layer bounds:** nginx is the layer that bounds the total request body, file uploads
  included, for all traffic that reaches TAP through it, which is every deployed instance. Django's
  setting bounds what a view can read through `request.body` and non-file form data. That covers
  every JSON operation, but not the total bytes of a multipart file upload. A direct-to-Django
  request (development only) is bounded for JSON, not for multipart files. An `/api` operation that
  accepts file uploads must therefore bound them itself, and none does today.
- **Django:** `DATA_UPLOAD_MAX_MEMORY_SIZE = 2621440`, declared explicitly in `tap/settings.py`. Today
  TAP leaves it unset and runs on Django's default, which happens to be the same number. A silent
  default is not a declaration, so the setting is written down where the next reader sees it.
- **nginx:** `client_max_body_size`, required by `docker/nginx/entrypoint.sh`, deploy value
  `2621440`.
- **Tighter limits:** a smaller per-route bound comes only from measured traffic and needs the
  owner's approval. The one existing tighter bound is the signed-request scheme's own
  `max_body_bytes`, declared by the app that owns the mount (contract #2, SR2) and checked against
  the bytes actually read.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-api-body-bound-1 | Declared In Settings | Proposed | `tap/settings.py` assigns `DATA_UPLOAD_MAX_MEMORY_SIZE = 2621440` explicitly, and a test asserts the effective setting equals the nginx deploy value. | |
| req-tap-api-body-bound-2 | Over The Bound | Proposed | A session `POST` to an `/api` operation with a body over 2,621,440 bytes is refused, and the operation does not run. | |

### Headless API Disable
----
RID: `req-tap-api-headless`

Status: `Proposed`

Backlog, carried from `tap_api/DESIGN.md`. Be able to stand up an instance with the API surface
mounted off entirely. The flag is a shared surface toggle in settings, driven by the boot profile,
and independent of the web-disable toggle.
