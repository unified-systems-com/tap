# tap_api Design

## Purpose

tap_api owns the one Django Ninja API under `/api/`: it mounts each app's router at `/api/<app_label>/`, checks every operation's credential declaration, registers switched mounts with `tap_auth`, and owns the route switch (`ApiRoute`). The canon is `tap_api/specs/spec-tap-api-v0.md`; where this file and the spec disagree, the spec wins.

## Key Decisions

**One API, built with the URLconf.** `api.py` builds the NinjaAPI (`new_api`); `urls.py` calls `build_api()` once, when the URLconf is built, never at import of an app and never in `ready()`. Tests build a second API from the same factory to mount fixture apps (`tests/fixture_api.py`).

**One router per app, label verbatim.** Any installed app whose `AppConfig` defines `get_api_router()` (core or plugin) is mounted at `/api/<app_label>/`. `mounts.resolve_mounts` is the one resolver: the URLconf and boot's reconcile (`switched_labels()`, for tap_cares' Receiver nodes) both read it. `docs`, `openapi.json` and `v1` are reserved (`mounts.RESERVED_LABELS`).

**Core reads belong to tap_grid.** Entity types, Searches and Gryphon live in `tap_grid/api/` and are served at `/api/tap_grid/...`; the tap_viz runtime and the tap_health probe call those paths. There are no generic entity or edge endpoints (Issue# 957 - tap); a graph write over HTTP, when something needs one, is a new endpoint built on the pipeline verbs.

**Credentials are tap_auth's.** The API's default auth is `tap_auth.ninja_auth.SESSION`. An operation that takes more declares exactly one `Accepts(*kinds)`. `auth=None`, `auth=[]`, a foreign callable, an `Accepts` subclass, or several callbacks refuse boot. A mount whose operations accept a non-session kind is registered with `tap_auth.route_credentials` (contract #2, tap#1766), with its live switch reader and, for `signed_request`, the app's `api_signed_request_scheme()`.

**The route switch.** One `ApiRoute` row per switched mount, with simple-history; no row means off, and a read fault means off. Flipped only by `manage.py api_route on|off <label> --as <user>` (capability `cares.activate_receivers`: routes replaced receiver activation, and the capability kept its name with a new description, so it now switches API routes); `on` runs the app's required `api_route_preflight()` first. The admin shows it read-only.

**The description is not public.** `/api/docs` and `/api/openapi.json` take a session or a valid instance bearer token (`docs_access.py`; owner ruling Q9).

**`/api/v1/` for one release.** `transition.v1_dispatch` maps old paths to new ones and calls the new view in-process: session-only, with deprecation headers. Removed in the next release.

**Deprecation is one decorator.** `deprecation.deprecated(...)` sets the headers and, at mount, the OpenAPI `deprecated` flag.

**ModelSchema for output schemas.** `EntityTypeOut` derives from its Django model, which eliminates drift between models and API responses. Input schemas are hand-written, since they intentionally differ from model shape.

**All mutations go through the write pipeline.** An endpoint that writes calls a `tap_grid.services` pipeline verb (`write_batch` and the verbs built on it), never an ORM write, so every write carries its batch, provenance and history.

## What Lives Here vs Other Apps

- **tap_api**: the NinjaAPI, mounting and its checks, the route switch, the description's access, the v1 transition
- **tap_auth**: every credential kind, `Accepts`, the credential middleware, the mount registry
- **tap_grid**: models, the service layer, and the core read routers (`tap_grid/api/`)
- **Any app**: `get_api_router()` to expose its own endpoints

## Backlog

**Headless API disable.** Support standing up an instance with the **API surface mounted off entirely** — for web-only or minimal deployments, and the reciprocal of the web-disable toggle (`tap_web` `req-web-rendering-headless`). Today `/api/` is mounted unconditionally in `tap/urls.py`, and `tap_api.urls` always builds the API from every app's router. A headless-API toggle makes both conditional on a settings flag, ultimately driven by the boot profile (`spec-tap-boot-v0`, config-as-code), so a profile can declare "no API surface" — e.g. the minimal `boot/gryphon.boot.json` playground, which only needs to exercise the Gryphon engine, not serve an API. The flag is a shared **surface-toggle** mechanism living in settings / `tap` and consumed where surfaces mount — not `tap_api` depending on `tap_web` or vice-versa (`avoid tap_* app interdependencies`). Web-disable and API-disable are independent: either surface can be off without the other.
