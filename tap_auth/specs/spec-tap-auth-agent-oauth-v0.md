# TAP Auth Agent OAuth v0 Specification

## Philosophy

`spec-tap-auth-v0.md` authenticates people: a browser session, reached through a passkey, an identity provider or a local password. An agent running on someone's laptop has no browser session, and `tap_api` accepts nothing else, so today no agent can authenticate at all. This spec adds the missing piece for phase 1 of agent access, whose tools and `/mcp` endpoint live in the core `tap_ai` app (`tap_ai/specs/spec-tap-ai-v0.md`): **TAP becomes an OAuth authorization server for its own users**, so an agent obtains a short-lived, narrowly scoped token by sending its user through TAP's ordinary login.

It does this with the OAuth and OpenID Connect server that ships inside django-allauth (`allauth.idp.oidc`), the library `tap_auth` already builds on. Nothing upstream is required: on a passkey-only instance the authorize step is the passkey ceremony, and Google or GitHub appear only if the install enables them as login methods.

The doctrine:

> An agent's token is the user's consent, narrowed. It is obtained through TAP's own login and policy chokepoint, it never grants more than the user holds, it records both the agent and the person, and it is useless anywhere but this instance.

## Goals

|   |   |   |
| :---: | --- | --- |
| 1. | No New Login | The authorize step is TAP's existing login (passkey, IdP or local) and its existing access policy. |
| 2. | Already A Dependency | The authorization server is django-allauth's built-in one, not a second OAuth stack. |
| 3. | Narrow By Construction | A token's scopes are capability names, intersected with the user's capabilities once, at the top of every tool call, over the full set of capabilities the tool declares (owner ruling 2026-12-05, Q72a; #1711 review). |
| 4. | Both Parties Visible | A token call runs as the human who consented, with the client and the token's scopes recorded beside them (owner ruling 2026-12-05, Q72a). |
| 5. | Bound To This Instance | A token is audience-bound to this instance's `/mcp` endpoint and refused elsewhere; its concrete resource identifier is settled at the start of the OAuth phase. |
| 6. | Revocable | A user sees and revokes what they authorized; deactivation kills every token. |

## Prior Art

- **OAuth 2.1 and the MCP authorization specification** — authorization code with PKCE for public clients, refresh token rotation, protected-resource metadata (RFC 9728) for discovery, resource indicators (RFC 8707) for audience binding, and Client ID Metadata Documents (CIMD) or dynamic registration (RFC 7591) for client registration.
- **django-allauth `allauth.idp.oidc`** — the inventory below was redone on 2026-12-04 against the 65.23.0 source (the sdist whose sha256 `uv.lock` records), read without running it, and replaces the 65.20.1 reading of 2026-11-30 (owner ruling 2026-12-01, Q119c). 65.23.0 reached `uv.lock` through a routine lockfile refresh (5b813168), not a reviewed bump. The reviewed release is **65.23.1** (owner ruling 2026-12-04, Q20a): `pyproject.toml` pins `>=65.23.1,<65.24`, so patch releases arrive through lockfile refreshes and a minor release needs a reviewed bump and a new inventory. The 65.23.1 delta was read in full (10 files, about 180 changed lines, no migration) and is noted where it changes an item; the sdist `uv.lock` records for 65.23.1 is the one read. Upstream supplies:
  - *Grants:* the authorization code, refresh, client credentials, implicit, hybrid and device code grants, each allowed **per client** by the client's grant and response types, with no global switch; the password grant always refused; discovery advertising every grant and the device endpoint whatever a client allows. A CIMD client chooses its own grant and response types in its metadata document.
  - *PKCE:* `S256` only, refused before any `plain` fallback; required for **public** clients only (a confidential client may omit it). CIMD clients are always public.
  - *Codes:* stored in the database, locked and redeemed atomically; a reused code revokes every token of its grant (`grant_id`).
  - *Refresh:* rotated by default; every code, access token and refresh token of one grant carries the same `grant_id`, kept across rotation. No replay detection (a rotated token is deleted, so a replay is just an unknown token), and the refresh lookup takes no lock, so two concurrent refreshes of one token are expected (read, not run) to both succeed.
  - *Revocation:* limited to the calling client's tokens; revoking a refresh token also revokes its grant's access tokens. Introspection is off unless enabled. A deactivated user's tokens fail at use (`is_active` is checked on every bearer and refresh use); 65.23.1 also fails a user's tokens and codes after a password change.
  - *Registration:* dynamic registration off by default (and then only with an initial access token); CIMD off by default, and on only for hosts in `IDP_OIDC_CIMD_ALLOWED_HOSTS` (an exact hostname match, `*` allowing every host). A CIMD client already saved is returned without rechecking that list, and a failed refetch returns the stale row. The fetcher is a plain `requests.get` with no redirects, a 2048-byte response cap and a 1-second per-socket-operation timeout (allauth's constants, not a total time cap), rate-limited per IP and cached for an hour; it does no address check and does not bind resolution to the connection.
  - *Scopes:* any scope string, with `IDP_OIDC_SCOPE_CHOICES` (default openid, profile, email) and default-scope settings; since 65.23.0 a CIMD or dynamically registered client that names no scope gets every supported scope. Authorization checks scopes against the client's own list only; no hook sees the user's capabilities.
  - *Resource indicators:* validated and stored on the code and its tokens, and checked only by the Ninja `TokenAuth` and DRF classes (not by `validate_bearer_token`), by URL prefix with an exact host and port; a token with no resource passes that check everywhere.
  - *Consent:* a screen naming the client, the site and the scope labels (not the client's host), skipped when the client has `skip_consent` or on `prompt=none` when earlier tokens cover the scopes; an anonymous request goes to `LOGIN_URL` and returns.
  - *Storage and signing:* tokens stored as SHA-256 digests; access tokens opaque by default; ID tokens signed RS256 only, with RSA keys whose size is not checked, supplied by settings or by the adapter's `list_private_keys` and `get_signing_key`. Default lifetimes: access 3600 s, refresh never, authorization code 60 s, ID token 300 s, device code 300 s.
  - *Routes:* OpenID discovery (carrying the RFC 8414 fields) and JWKS under `.well-known/`; authorize, device, logout, token, revoke, device code and userinfo always mounted; introspection and registration only when enabled. No RFC 9728 protected-resource metadata and no `/.well-known/oauth-authorization-server`. The issuer defaults to the request's host.
  - *Hooks:* the OIDC adapter covers ids, hashing, the issuer, claims, resource validation, server metadata, the CIMD host check, signing keys, introspection and default scopes. There is no hook for consent, a per-user scope check, refresh, PKCE policy or general client validation.
- **GitHub's fine-grained tokens and OAuth apps** — a user-visible list of authorized applications with per-application revoke.
- **Claude Code's MCP client** (its MCP documentation, read 2026-11-30) — on a 401 it discovers the authorization server through RFC 9728, then RFC 8414 or `WWW-Authenticate`; it registers by dynamic registration, CIMD or a pre-registered client id; it stores and refreshes tokens itself. Its documentation does not state whether it sends PKCE or resource indicators.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-auth-oauth-server | [TAP As Authorization Server](#tap-as-authorization-server) | Proposed | `allauth.idp.oidc` enabled; issuer is the instance's canonical origin; signing key an install secret; FIPS confirmed before enabling |
| req-tap-auth-oauth-grants | [Grants](#grants) | Proposed | Authorization code with PKCE (S256) and refresh with rotation; client credentials, implicit and password grants off |
| req-tap-auth-oauth-clients | [Client Registration](#client-registration) | Proposed | CIMD or admin-registered clients; dynamic registration off; one pre-registered public client for step 2, CIMD the standard from step 3; registered by command or boot profile, none by default, no generic shared client (owner rulings 2026-12-04, D11, Q34a, Q34b, Q35a, Q35b) |
| req-tap-auth-oauth-middleware | [Token Middleware](#token-middleware) | Proposed | Pluggable credentials on `/api/<app_label>/` mounts: `tap_auth.middleware.CredentialMiddleware` resolves an explicit credential (OAuth bearer, signed request) ahead of `CallerContextMiddleware`, and each operation declares the kinds it accepts with `tap_auth.ninja_auth.Accepts` (changed 2026-12-06: receivers became `tap_api` routes, ruling l1; contract #2 on tap#1766) |
| req-tap-auth-oauth-scopes | [Scopes Are Capabilities](#scopes-are-capabilities) | Proposed | Scope strings are capability names; a bearer request's token scopes are a ceiling on its human's live capabilities, carried on `CallerContext.scope_ceiling` and checked in `tap_auth.policy` on every check, with `ai.delegate` required of every bearer caller; `tap_ai.registry.call` keeps its once-per-call check over each tool's required set for the step-up answer (`req-tap-ai-tool-may-require`; the whole declared set for a tool with no `may_require`); default scopes set explicitly; the scopes advertised are the declared capabilities of every registered tool, read and write (`-11`, replacing read scopes only) (owner rulings 2026-12-05 Q72a; 2026-12-06 Q7, Q8a, reversing `-4`; contract amendment SC1-SC6) |
| req-tap-auth-oauth-audience | [Audience-Bound Tokens](#audience-bound-tokens) | Proposed | One audience per instance, `<canonical origin>/api/`, bound at issue and matched exactly on every call (changed 2026-12-06, owner ruling Q8; contract #2 AUD1-AUD6) |
| req-tap-auth-oauth-loopback | [Loopback Origins](#loopback-origins) | Proposed | A record may declare that agent sign-in and bearer routes are also served on loopback (`localhost`, `127.0.0.1`, `[::1]`, any port), for clients that reach the install through a local port forward; loopback only, never a wildcard (owner ruling 2026-12-13, Q80; tap#1907). How the issuer and audience read on loopback is open (D1) |
| req-tap-auth-idp-jwt | [Upstream IdP Tokens](#upstream-idp-tokens) | Proposed | A mount may accept, per request, a JWT an upstream identity provider signed (first case: Teleport MCP access), verified against that issuer's JWKS, mapped to a TAP user by an explicit `ExternalIdentity` link or, where the issuer states it, a verified email on an existing user, and limited to fixed read scopes the boot record states (added 2026-12-15, George via atc2 Q164); write scopes are Proposed in `-12` (2026-12-28) |
| req-tap-auth-signed-request | [Signed Requests](#signed-requests) | Proposed | A mount may accept an HMAC-SHA256 signature over the raw body, in the sender's own header convention, declared field by field by the mount's owner (added 2026-12-06; contract #2 SR1-SR7) |
| req-tap-auth-oauth-delegated-actor | [Delegated Agent Actor](#delegated-agent-actor) | Proposed | A token call runs as the human, made the request user by the credential middleware on `tap_api` routes (changed 2026-12-06, ruling l1; was the receiver gate); the client and scopes are carried as attribution; it never exceeds the human (owner ruling 2026-12-05, Q72a: replaces the delegated program actor built per call) |
| req-tap-auth-oauth-agent-role | [Agent Reader Role](#agent-reader-role) | Proposed | A new human-assignable role holding `grid.read`, `grid.discover`, `plugins.read` and `ai.delegate`; the viewer role is unchanged |
| req-tap-auth-oauth-writer-role | [Grid Writer Role](#grid-writer-role) | Implemented | A human-assignable role holding exactly `grid.read`, `grid.write` and `grid.import_grift`: a person who writes to the grid without administering it (added 2026-12-29, Q425) |
| req-tap-auth-oauth-login-wall | [Machine Endpoints Answer Machines](#machine-endpoints-answer-machines) | Proposed | Discovery, token, JWKS and revocation endpoints and agent endpoints are exempt from the login wall and answer with JSON or 401; an agent endpoint that is not serving is treated as an unmounted path |
| req-tap-auth-oauth-revoke | [See And Revoke](#see-and-revoke) | Proposed | A page listing a user's authorized clients with revoke; admins revoke for anyone; deactivation revokes everything |
| req-tap-auth-oauth-lifetimes | [Lifetimes Measured, Not Defaulted](#lifetimes-measured-not-defaulted) | Proposed | Access and refresh token lifetimes are required settings with no default; the server stays off until both are set |
| req-tap-auth-oauth-phase-order | [OAuth Phase Order And Open Items](#oauth-phase-order-and-open-items) | Proposed | The OAuth phase starts by moving django-allauth to a current reviewed release and redoing the upstream inventory (done 2026-12-04: 65.23.1, Q20a), then proves one real client through OAuth, `/mcp` and one tool before building the rest; open items listed, not designed (added 2026-12-01, Q119c) |

---

### TAP As Authorization Server
----
RID: `req-tap-auth-oauth-server`

Status: `Proposed`

TAP issues tokens to agents through `allauth.idp.oidc`, configured by `tap_auth` like the rest of allauth (`req-tap-auth-allauth-surface`).

#### Implementation

- **Enabled per install,** as an explicit boot-profile setting; an install that does not declare it has no authorization server and no agent endpoints.
- **The issuer** is the instance's single canonical public origin, the same origin passkeys are bound to (`TAP_PASSKEY_ORIGIN`), so a user logs in at the authorize step on the origin their passkey works on. allauth derives the issuer from the request's host, so TAP overrides the adapter's `get_issuer` (inventory 2026-12-04).
- **The signing key** for ID tokens is an install secret resolved through the runtime secrets resolver, never in code or settings files, supplied through the adapter's `list_private_keys` and `get_signing_key`; rotation uses allauth's list of private keys. allauth signs RS256 only and does not check key size, so TAP refuses an RSA key below 2048 bits.
- **Access tokens are opaque** (allauth's default), checked against the stored hash, so revocation takes effect on the next call.
- **The route surface** grows by allauth's idp routes, including the device, logout and userinfo routes allauth always mounts, each given a disposition (TAP keeps a blocked route's name, because allauth's views reverse it); `req-tap-auth-allauth-surface`'s disposition table and route inventory are amended to list them, each with its disposition, and `assert_allauth_apps_accounted()` (which fails closed on any unmounted allauth sub-app) accounts `allauth.idp.oidc` in two steps. Until the authorization server's routes are mounted through that table, it is accounted only while the server is off: installed for its tables, nothing of it mounted, and a server turned on is refused at URL load. Once they are mounted through the table, it is accounted whenever installed.
- **The `iss` authorization-response parameter (RFC 9207).** allauth 65.23.1 does not emit `iss` in the authorization response, which lets a client detect a mix-up between authorization servers. This is accepted for step 2 and tracked in unified-systems-com/tap#1628. If upstream has not added it by step 3, TAP appends `iss` (the issuer above) to every authorization response, success and error, and advertises `authorization_response_iss_parameter_supported: true` in its server metadata (the OpenID discovery document, and the OAuth authorization-server metadata if TAP serves it) (owner ruling 2026-12-04, D12).
- **Discovery under `/.well-known/`.** While the server is on, it answers RFC 8414 authorization-server metadata at `/.well-known/oauth-authorization-server`, the same document as `/.well-known/openid-configuration` (allauth's discovery view, trimmed by the adapter to what is served), because an MCP client asks for the RFC 8414 document first (the X2 local proof failed on it, 2026-12-07). The issuer has no path, so that one URL is its metadata (RFC 8414 §3.1). Every other `/.well-known/` path answers a JSON `404` to `GET` and `HEAD` (and `405` to any other method), whether or not the server is on: `/.well-known` is `tap_auth`'s reserved prefix, and an unknown route never reaches the page catch-all, whose redirect to sign in a client would try to parse as JSON.
- **FIPS first.** Before the server is enabled on any instance, its signing and hashing are confirmed under `TAP_FIPS=1`: ID tokens signed with an approved algorithm and key size, and token hashing on an approved digest. This was not run when the spec was written.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-server-1 | Off Unless Declared | Proposed | Without the boot-profile setting, no idp route resolves and no agent endpoint answers. | |
| req-tap-auth-oauth-server-2 | One Issuer | Proposed | The discovery documents name the canonical origin as issuer, and it equals the passkey origin on an install that has passkeys. | |
| req-tap-auth-oauth-server-3 | FIPS Confirmed | Proposed | Under `TAP_FIPS=1`, a full authorization code flow completes and ID tokens verify with an approved algorithm. | Unverified when written. |
| req-tap-auth-oauth-server-4 | Route Inventory Updated | Proposed | The allauth route-inventory test lists every idp route the server mounts. | |
| req-tap-auth-oauth-server-5 | Issuer In The Authorization Response | Proposed | From step 3, every authorization response, success and error, carries `iss` equal to the issuer, and the server metadata TAP serves advertises `authorization_response_iss_parameter_supported: true`, whether allauth or TAP supplies the parameter. | Owner ruling 2026-12-04, D12; accepted absent in step 2; tracked in unified-systems-com/tap#1628. |
| req-tap-auth-oauth-server-6 | RFC 8414 Metadata | Implemented | While the server is on, `GET /.well-known/oauth-authorization-server` answers `200` JSON equal to the OpenID discovery document, whose `issuer` is the canonical origin, with `authorization_endpoint`, `token_endpoint`, `response_types_supported` and `code_challenge_methods_supported: ["S256"]`; an MCP client following 401 → RFC 9728 → RFC 8414 → authorize and token with the mount as `resource` gets a token for the instance audience. | X2 local proof, 2026-12-07. |
| req-tap-auth-oauth-server-7 | Unknown Well-Known Is 404 | Implemented | A `GET` or `HEAD` of any other `/.well-known/` path answers a JSON `404`, never a redirect to sign in, with the server on or off; any other method answers `405`, as a well-known document is only ever read. | Method policy stated after the PR# 1838 review (round 3). |

---

### Grants
----
RID: `req-tap-auth-oauth-grants`

Status: `Proposed`

#### Implementation

- **Authorization code with PKCE** is the only way to obtain a token. PKCE is required for every client, with the `S256` method only. allauth supplies `S256`-only but requires PKCE of public clients only, so TAP adds the requirement for confidential clients, or admits public clients only; which is settled in step 3 (inventory 2026-12-04).
- **Refresh tokens** are issued with the access token and rotated on every use.
- **Replay revokes the family.** Presenting a refresh token that has already been rotated revokes every access and refresh token descended from it, so a thief who refreshed first loses the stolen successor when the real client next refreshes. A read of allauth 65.20.1's `validate_refresh_token` found no lineage tracking, and the 65.22 and 65.23 changelogs list code-replay revocation but not refresh-token replay, and the 65.23.0 inventory confirms it: no replay detection, and a refresh lookup with no lock. So TAP adds it, with a wrapper around the token view, since no adapter hook reaches refresh. allauth's `grant_id`, which every token of one grant carries across rotation, is the candidate family key. What counts as replay evidence, how rotation is made atomic so two concurrent refreshes are not mistaken for a replay or both honoured, and whether the family is one grant or every grant of the user and client pair are OAuth-phase open items (`req-tap-auth-oauth-phase-order`), settled against the upgraded release.
- **Off:** client credentials (its tokens carry no user, and every TAP call needs a named one), implicit, hybrid and resource-owner password. allauth refuses only the password grant itself; the others are allowed per client, and a CIMD client sets its own, so TAP enforces this list for every client, CIMD clients included, and trims discovery to the grants it allows (inventory 2026-12-04).
- **Device code is off in phase 1.** It would let an agent on a machine without a browser log in, but whether the MCP clients TAP targets use it is unconfirmed; it is a backlog item with that reason. allauth always mounts the device routes, so TAP blocks them.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-grants-1 | PKCE Required | Proposed | An authorization request without a `S256` code challenge is refused; a token request with a wrong verifier is refused. | |
| req-tap-auth-oauth-grants-2 | Refresh Rotates | Proposed | Using a refresh token returns a new one, and the old one is refused afterwards. | |
| req-tap-auth-oauth-grants-4 | Replay Revokes The Family | Proposed | Attacker first: refresh token A yields B; when A is then replayed, A fails and B and every access token of A's family are revoked. | Review finding, PR 1453. Changed 2026-12-01 (Q119c): "family" is defined in the OAuth phase, no longer fixed here as the user and client pair. |
| req-tap-auth-oauth-grants-3 | Other Grants Off | Proposed | Client credentials, implicit, password and device code requests are refused. | |

---

### Client Registration
----
RID: `req-tap-auth-oauth-clients`

Status: `Proposed`

An agent is an OAuth client. TAP learns about it in one of two ways, and neither is an open registration endpoint.

#### Implementation

- **By step: one pre-registered client first, CIMD the standard from step 3.** Step 2 (the thin slice, `req-tap-auth-oauth-phase-order`) uses exactly one admin-registered **public** client per instance, with a loopback redirect URI and read scopes only (the step 2 rule; write scopes arrive with `req-tap-auth-oauth-scopes-11`, Proposed 2026-12-28); every user still consents to it individually (owner ruling 2026-12-04, D11). From step 3, CIMD with a declared vendor-host allowlist and TAP's address guard (both below) is the standard way agents connect, and pre-registration stays for agents that do not support CIMD (owner ruling 2026-12-04, Q35a).
- **CIMD only with a declared host allowlist.** A client identified by an `https` URL is accepted by fetching its metadata document, which is a server-side fetch to an address the requester chose. So CIMD is on only when the install declares the hosts allowed to identify clients; with no list declared, CIMD is off. The declared list is allauth's `IDP_OIDC_CIMD_ALLOWED_HOSTS` with `IDP_OIDC_CIMD_ENABLED` (confirmed in 65.23.0: an exact hostname match, where `*` allows every host). allauth does not recheck the list for a CIMD client already saved, so TAP refuses a saved CIMD client whose host is no longer declared, and retires saved CIMD clients when CIMD is turned off.
- **No private addresses, and no second lookup.** The host must resolve only to global addresses, and the fetch must connect to an address that was checked, by validating the destination before any connection is opened and connecting to that validated address (changed 2026-12-13, AI review of PR# 1908 - tap: a check of the peer after connecting cannot meet `-4`), so a host that resolves globally when checked and to loopback or private space when fetched (DNS rebinding) is refused. allauth's fetcher (65.23.0) does neither: it checks no address and does not bind resolution to the connection, so TAP supplies both. It refuses redirects and caps the response at 2048 bytes with a 1-second per-socket-operation timeout, which is not a total time cap; TAP relies on those and records them as allauth's, not TAP's, numbers.
- **Admin-registered clients.** An admin registers a client (name, redirect URIs, public or confidential) with a management command; a client may also be declared in the boot profile, so a rebuilt instance gets the same client id. An admin page comes later (owner ruling 2026-12-04, Q34a). An agent configured with that client id uses it.
- **No client by default.** An install registers no client unless an admin registers one or its boot profile declares one (owner ruling 2026-12-04, Q34b).
- **One client per real agent.** A single generic client record shared by several agent products is refused: the consent screen and every record must name the real agent (owner ruling 2026-12-04, Q35b). A registration names one agent product.
- **Dynamic client registration off.** An open registration endpoint lets anyone who can reach the instance create clients, a known abuse path.
- **PARKED on the tap#1452 roadmap, with its guards, not rushed** (Owner ruling 2026-12-13, Q85, verbatim: "85 a yes, b yes, c yes, d yes, e yes", item c). What follows is kept as the record of the ruling and of what must exist before CIMD serves: the address guard (D2a), an explicit default scope set checked at boot (D4), a host check on every lookup and a longest age for an unfetchable client (D2c). None of the D2 or D4 choices is asked of the owner now.
- **CIMD is ruled on (owner ruling 2026-12-13, Q79d), to be built on that roadmap.** Owner ruling 2026-12-13, Q79, verbatim: "Q79: a yes, b yes, c yes, d yes, e explain more about what this entails? are we weakening / bypassing any security here?" Item d, as put to the owner: client metadata documents are turned on, so the user approves on the consent screen instead of pre-registration (tap#1906). This starts step 3 for CIMD and changes no rule of it. Step 2's proof is the run recorded at `req-tap-auth-oauth-server-6` ("X2 local proof, 2026-12-07": a real client through discovery, authorize and token to the mount); it was not re-run for this change, and no phase is skipped. CIMD first serves only when the address guard and the explicit default scopes below are built, and `req-tap-auth-oauth-phase-order-3` still requires each open item settled here first. Every rule above stands: a declared host list, the address guard, consent always shown with the client's host, dynamic registration off. The host list is a record field, so a record-defined install declares it (`req-boot-record-operator`). `tap/settings.py` holds CIMD off today.
- **SECURITY DECISIONS, for the owner, before CIMD serves anywhere.** Read by the tap-auth session from allauth 65.23.0 (`allauth/idp/oidc/internal/cimd.py`, `adapter.py`, `app_settings.py`), to be confirmed against the pinned copy when built:
  - **D2a. The fetch has no address guard.** allauth fetches the client's URL over HTTPS and follows no redirect, but checks no resolved address and does not pin the connection. Its only check is the hostname against the declared list (`adapter.is_cimd_url_allowed`; an empty list refuses all, `*` allows all). So a client id could make the server request an internal address (server-side request forgery), directly or by a name that resolves globally when checked and privately when fetched. **TAP must add:** refuse any host that resolves to a loopback, private, link-local or otherwise non-global address, and connect to the very address that was checked. This is already required above ("No private addresses, and no second lookup", `-4`); the reading confirms that all of it is TAP's to write. **Proposed: build it as written, and refuse to enable CIMD without it.**
  - **D4. A document that names no scope gets every scope.** allauth's default for such a client is `IDP_OIDC_CIMD_DEFAULT_SCOPES`, which defaults to all supported scopes. Claude Code sends no `scope`. `req-tap-auth-oauth-scopes-6` already forbids relying on that default. **TAP must add:** an explicit default set, and a server that does not start with it unset. **Proposed:** a scopeless client is offered the read scopes phase 1 advertises (`grid.read`, `grid.discover`, `grid.read_history`, `plugins.read`), never `health.read` or any other admin capability unless asked for by name, and its token carries no scope beyond what the user approves on the consent screen. The declared set is checked at boot against the scopes the registered tools declare: allauth raises a configuration error at sign-in for a default scope it does not know, which would show the user a server error. allauth's consent form shows one ticked box per requested scope and lets the user untick any but the last (`idp/oidc/forms.py`, read by the tap-auth session from 65.23.0; TAP does not override it), so for a scopeless client the boxes are the default set.
  - **D2b. The existing numbers, each the owner's to keep or replace.** They are allauth's, and the first two are module constants, not settings, so changing either means overriding the fetch:
    - response size limit: 2048 bytes (`MAX_RESPONSE_SIZE`);
    - timeout: 1 second per socket operation (`FETCH_TIMEOUT`), with no limit on the fetch as a whole;
    - fetch rate: 3 per minute per requesting address (`cimd_fetch`), with one fetch at a time per client id;
    - how long a fetched document is kept: 3600 seconds (`IDP_OIDC_CIMD_CACHE_TIMEOUT`, a setting, to be set explicitly whatever its value).
    **Proposed:** keep all four, set the cache lifetime explicitly, and add one TAP number, a limit of 5 seconds on the fetch as a whole, because a per-operation timeout lets a slow sender hold a worker for as long as it keeps sending. That fifth number is new and is the owner's to set.
  - **D2c. A saved client outlives its document and its host's permission.** Within the cache lifetime allauth returns the saved client with no check. After it, a refetch that fails for any reason, the document gone, the host no longer declared, the rate limit, an address refusal, is caught and the saved client is returned. So there is no longest time a stale client keeps working, and a host removed from the declared list keeps its saved clients (read by the tap-auth session, review of PR# 1908 - tap). **TAP must add:** a check of the client's host against the declared list on every lookup, refusing a saved client whose host is no longer declared (already required above; allauth does none of it), and a longest age for a saved client whose document cannot be fetched again. **Proposed:** 86400 seconds since the last successful fetch, after which the client is refused until a fetch succeeds. That number is new and is the owner's to set.
  - **D2d. Which hosts a record declares** depends on the address each agent product publishes its document at, which is read from a real client run. `*` is allowed by allauth and not proposed for any committed record.
- **OPEN, for the owner (D7): build the record-declared client first?** A client declared in the boot profile is already ruled (Q34a, `-6`) and not built. It would let a record-defined install name one agent product with a fixed client id and loopback redirect addresses, with no fetch at all. Proposed: build it with CIMD, not before, since the owner ruled CIMD on and a declared client still makes the visitor copy a client id into the agent.
- **Consent always shown** for every client, admin-registered or CIMD: the consent screen names the client, its host and the capabilities it asks for. Phase 1 has no first-party client that skips consent. allauth skips consent for a client with `skip_consent` and on `prompt=none`, and its screen does not show the host, so TAP refuses both skips and overrides the template.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-clients-1 | CIMD Accepted | Proposed | A client whose id is an `https` metadata URL on a declared host completes the authorization code flow. | |
| req-tap-auth-oauth-clients-4 | CIMD Fetch Constrained | Proposed | With no host list declared CIMD is refused; a client id on an undeclared host, or on a host resolving to `127.0.0.1`, an RFC 1918 or a link-local address, is refused before any fetch; a redirect is not followed; with a resolver that answers a global address at the check and `127.0.0.1` at the fetch, no connection to `127.0.0.1` is made. | Review finding, PR 1453. Changed 2026-12-01: rebinding case added (AI review of 0ef9423f). |
| req-tap-auth-oauth-clients-2 | Registration Closed | Proposed | The dynamic registration endpoint does not exist or refuses every request. | |
| req-tap-auth-oauth-clients-3 | Consent Names The Client | Proposed | The consent screen shows the client's name, host and requested capabilities, and no client, admin-registered or CIMD, skips it. | Changed 2026-12-01: was CIMD clients only (AI review of 0ef9423f). |
| req-tap-auth-oauth-clients-5 | Step 2 Client | Proposed | In step 2 an instance has exactly one admin-registered public client, with a loopback redirect URI and read scopes only; two users authorizing it each see and complete their own consent. | Owner ruling 2026-12-04, D11. |
| req-tap-auth-oauth-clients-6 | Registered By Command Or Profile | Proposed | A client registered by the management command, and one declared in the boot profile, can each complete the flow; rebuilding an instance from the same boot profile yields the same client id. | Owner ruling 2026-12-04, Q34a. |
| req-tap-auth-oauth-clients-7 | None By Default | Proposed | A fresh install with no client declared in its boot profile, and CIMD not enabled, has no registered client, and an authorization request for any client id is refused. | Owner ruling 2026-12-04, Q34b. |
| req-tap-auth-oauth-clients-8 | No Generic Shared Client | Proposed | Registering or declaring a client that does not name one agent product is refused; the consent screen and the call records show that product's name. | Owner ruling 2026-12-04, Q35b. How a registration names its product is settled with the command. |

---

### Token Middleware

RID: `req-tap-auth-oauth-middleware`

Status: `Proposed`

`CallerContextMiddleware` binds the caller from `request.user` before any view runs, and Ninja's authentication runs inside the view, after that bind. So an explicit credential is resolved by a middleware of its own, `tap_auth.middleware.CredentialMiddleware`, directly after `AuthenticationMiddleware`, and each Ninja operation then states which credential kinds it accepts with `tap_auth.ninja_auth.Accepts`. Since 2026-12-06 agent endpoints are `tap_api` routes, not CARES receivers (ruling l1). The working contract between `tap_auth` and `tap_api` is contract #2 on unified-systems-com/tap#1766; this section is its canonical statement.

#### Implementation

- **Mounts.** `tap_api` mounts one router per app at `/api/<app_label>/`. An app whose operations accept any kind besides `session` registers the union of its kinds and its live on/off reader with `tap_auth.route_credentials.register_mount_credentials`; a bearer mount is also registered in `tap_auth.bearer_routes`. A session-only app registers nothing. The kinds are `session`, `oauth_bearer`, `signed_request` and `idp_jwt` (added 2026-12-15, `req-tap-auth-idp-jwt`), closed in code.
- **Explicit credentials.** Any `Authorization` header, whatever its scheme and even when empty (a Bearer JWT naming a configured upstream issuer is `idp_jwt`, every other one `oauth_bearer`), an `access_token` query parameter or form-encoded body field, and a mount's signed-request header are explicit credentials. An explicit credential is never ignored in favour of the session cookie: it is resolved, or refused.
- **On a serving mount**, the middleware resolves an explicit credential before anything evaluates the lazy session user. Success makes the credential's principal `request.user`, ignores the session for the request, turns CSRF off for that request only, and sets `request.tap_credential`. A kind the mount does not accept, or a credential that fails, is answered by the middleware and no view runs. With no explicit credential the request continues on the session path, cookies and CSRF unchanged.
- **Per operation.** `Accepts(*kinds)` admits the resolved credential only when its kind is one the operation accepts, and otherwise refuses it. With no explicit credential, an operation that accepts `session` runs Ninja's session check with CSRF; one that does not answers `401` with its kind's challenge. For a bearer operation that challenge names the mount's protected-resource metadata and carries no `error` (RFC 6750 §3.1), which is how an MCP client discovers the authorization server.
- **A mount that is off** answers `404` to everything except a session caller of an operation that accepts the session. An explicit credential sent to a session-only operation there, or anywhere no mount resolved it, is refused `401`.
- **Refusals** carry no detail in the body and set no cookie: `400` for a malformed bearer header or a token in a query or body, `401` with the challenge for every other `oauth_bearer` failure (an `idp_jwt` failure is answered as `req-tap-auth-idp-jwt` says: `401` with a metadata-free challenge, or `503` when the issuer's keys cannot be fetched), `413` for an oversize signed body, and a sanitized `500` for an infrastructure fault, which logs only the exception's class.
- **Audit.** Every refused presented credential writes one log record, message code `tap_auth.auth_failed` (owner ruling 2026-12-06, TA-Q2: a log record, no table): request id, method, path, mount, kind, reason, credential handle and status. It never carries the token, the signature or the body. An anonymous request to a session route is not audited, because nothing was presented.
- **Scopes.** How a token's scopes limit the operations it reaches is `req-tap-auth-oauth-scopes`. Owner rulings 2026-12-06, Q7 and Q8a: the token's scopes are a ceiling on the human's capabilities, checked in `tap_auth.policy` on every check, with `ai.delegate` required for every bearer caller (contract amendment SC1-SC6 on unified-systems-com/tap#1766). That section is amended, and the ceiling built, in the authorization-server change, which is the first that can issue a token; until it lands no token exists for this middleware to admit.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-middleware-1 | Credential Before Session | Proposed | On a serving mount, a valid explicit credential makes the request's user the credential's principal without the session user ever being evaluated, and CSRF is not enforced for that request. | Changed 2026-12-06: middleware on `/api` mounts (ruling l1). |
| req-tap-auth-oauth-middleware-2 | Never Ignored | Proposed | An explicit credential that no mount resolves, or that the operation does not accept, is refused `401` and audited; it never falls back to the session cookie. | Changed 2026-12-06: replaces "Scoped Paths Only". |
| req-tap-auth-oauth-middleware-3 | Typed Refusals | Proposed | A malformed bearer header or a query or body token gets `400`; an expired, revoked, wrong-audience or unknown-principal `oauth_bearer` token gets `401` with a challenge naming the mount's resource metadata; an anonymous request to a bearer operation gets `401` with that metadata and no `error`. | Changed 2026-12-06. |
| req-tap-auth-oauth-middleware-4 | Session API Unchanged | Proposed | A cookie-only request behaves exactly as before, CSRF included, and the middleware does nothing on a path under no registered mount. | Review finding, PR 1453. |
| req-tap-auth-oauth-middleware-5 | Off Mount | Proposed | On a mount that is off, an operation that does not accept the session answers `404`, a session caller of one that does is served, and an explicit credential on a session-only operation gets `401`. | Added 2026-12-06 (contract #2 AM1, AM2). |
| req-tap-auth-oauth-middleware-6 | Audited Without Secrets | Proposed | Each refused presented credential writes exactly one `tap_auth.auth_failed` record that carries no token, signature or body. One exception: on a mount that is off, an explicit credential sent to an operation that accepts a kind besides the session gets the `404` an unmounted path gets, unaudited, because the credential is not judged there (contract #2 AM1, AM2). | Added 2026-12-06 (TA-Q2). The off-mount exception stated 2026-12-06 (PR #1785 review round 4). |

---

### Upstream IdP Tokens

RID: `req-tap-auth-idp-jwt`

Status: `Proposed`

A front door that authenticates the user itself and forwards a token it signed, rather than sending the user through TAP's own authorization server. First case (George, via atc2 Q164, 2026-12-15): Teleport MCP access forwards `Authorization: Bearer {{internal.id_token}}`, an RS256 JWT its cluster signed, to `/api/mcp/`; TAP read it as an OAuth token it had never issued and refused it as `revoked`. OAuth through Teleport, a shared static token, and exposing TAP's OAuth endpoints outside Teleport were ruled out in the issue.

#### Implementation

- **A credential kind, opted into per mount.** `idp_jwt` sits beside `oauth_bearer` in `tap_auth.route_credentials.CREDENTIAL_KINDS`, with its resolver in `tap_auth.idp_jwt` and its refusals audited as `tap_auth.auth_failed` like the others. A plugin opts in on its own mount with `Accepts("oauth_bearer", "idp_jwt")`; core records nothing about which plugin does.
- **Routed by issuer, never trusted by it.** The peek never raises: a value whose payload cannot be read, including one nested too deeply to decode, is not this kind's and goes on to `oauth_bearer`. A Bearer value shaped like a compact JWT whose unverified `iss` exactly equals a configured issuer is `idp_jwt`; every other `Authorization` value stays `oauth_bearer`, so OAuth callers are unchanged. The unverified read only chooses the resolver: a token routed here is verified in full or refused as `idp_jwt`, and never retried as another kind.
- **Verification.** RS256 only: the header's `alg` never chooses, and `none`, HMAC and every other algorithm are refused before any key is used. The key is the one the header's `kid` names in the issuer's JWKS. `exp`, `iss` and `aud` are required; `aud` must contain the configured audience exactly; `nbf` is honoured when present; the configured leeway applies to `exp` and `nbf`.
- **Keys.** A warm key is read under a lock that guards only the cache; a refresh holds the issuer's own lock, so the network is never waited on under a shared lock and one issuer's slow JWKS never delays another's (PR #1991 review, round 1). Fetched only from the configured `jwks_url`, with `requests`, the 10 s timeout `openid_connect` already uses, and redirects refused, not followed. Only RSA signing keys with a `kid` are kept; a key whose published `key_ops` does not include `verify` is not (RFC 7517 §4.3). A key set is reused for `jwks_cache_seconds`; a `kid` not in a fresh set refetches at once, but at most once per `jwks_cache_seconds` window (owner ruling Q167c, 2026-12-15), one fetch at a time per process, so tokens naming keys that do not exist cost one fetch per window. A key set that cannot be fetched refuses the request `503` (`jwks_unavailable`): not the caller's fault, and worth retrying. A `kid` absent after the refetch is `unknown_key`.
- **Who the caller is** (owner ruling Q166b, 2026-12-15). First, an explicit link: the value of the configured `user_claim` is the subject of an `ExternalIdentity` row with `provider_type` `idp_jwt` and `provider_id` `<issuer id>@<12 hex of SHA-256(issuer URL, user claim name)>`, so a record that points an id at a different issuer, or reads the subject from a different claim, never carries old links over (PR #1991 review, rounds 1 and 3), made by `manage.py link_external_identity`, or by the first admitted email match below (idp-jwt-10) (one command for `idp_jwt` issuers and `saml` providers, acting as an administrator holding `auth.manage_users`, every link audited; owner ruling Q181c). The row's user, if active and the link active, is the request's user. A link always wins. A subject whose link was deactivated, or whose linked user is inactive, is refused and never falls through to an email match: unlinking someone must stop them. Second, only where there is no link and the issuer states `email_match`: the email in the stated `email_claim`, when it counts as verified, which the record states one way or the other (owner ruling Q178a, never inferred, Q85c): either the stated `email_verified_claim` is true (a JSON `true` or the string `"true"`, as `openid_connect` reads it), or the record states `issuer_vouches_for_email: true`, that this issuer only ever puts an email it has itself verified in that claim, and no flag is read (idp-jwt-11). Then the email, whose domain is in `allowed_domains` and, when `allowed_emails` is non-empty, which is on it, names the one existing active user with that email. The claim names are stated, never guessed; unless the issuer vouches, a token without the verified flag true gets no email match; `issuer_vouches_for_email` is for an issuer known to put only emails it has verified in that claim, never a way around a missing flag; an email two active users share matches neither. No user is ever created. **The first email match writes the link** (owner rulings Q184d and Q216, 2026-12-17, the same rule as a `saml` provider's `email_match`). That call writes an active `ExternalIdentity` link for the subject to the matched user, audited like a manual link (`[e3a3]`, reason `email_match`). Every later call uses only the link, so the email is not read again for that subject. The email match is tried only for a subject with no link row at all: a deactivated link (an unlink) is never bypassed, so an unlinked caller is never re-joined. Otherwise the call is `401 unknown_principal`. The credential handle records which path matched: `link`, `email` or `none`.
- **What it may do.** The issuer's fixed `scopes` are the request's scope ceiling, exactly as an OAuth token's are (`req-tap-auth-oauth-scopes-10`), so `ai.delegate` is required of the user and the call can never exceed the human. Boot refuses any scope that is not a capability a registered agent tool declares, read or write (`tap_auth.idp_adapter.tool_scopes`, the one OAuth scope vocabulary; `req-tap-auth-idp-jwt-12`, built 2026-12-29). Until then boot refused every write capability. A user without `ai.delegate` is refused at resolution, `401 not_delegated`.
- **Boot record.** `auth.idp_jwt` is a list of issuers, each stating `id`, `description`, `issuer`, `jwks_url`, `audience`, `user_claim`, `scopes`, `leeway_seconds`, `jwks_cache_seconds` and `email_match` (`null` to declare it off, or an object stating `email_claim`, a non-empty `allowed_domains`, `allowed_emails`, and exactly one of `email_verified_claim` and `issuer_vouches_for_email: true`). Every field is required and none is defaulted (Q85c); `issuer` and `jwks_url` are `https`. Boot also refuses a repeated id or issuer, and an id that is also an `auth.providers` id, because both key `ExternalIdentity` rows. There are no secrets: an issuer's keys are public.
- **Numbers** (owner ruling Q167, 2026-12-15). The leeway and the cache lifetime are stated per install, as the agent-token lifetimes are (Q3a). TAP's conventions: `leeway_seconds` 0, the leeway allauth applies to the ID tokens TAP already verifies (Q167a); `jwks_cache_seconds` 300, PyJWT's `PyJWKClient` default (Q167b). The unknown-`kid` refetch bound reuses the cache window, so it adds no number (Q167c).
- **Refusals**, for a token routed to `idp_jwt` (one whose payload cannot be read is not routed here; `oauth_bearer` answers it, tap#1998). `400` for a malformed token, a missing required claim or user claim, or a token also sent in a query or body; `401` with `Bearer error="invalid_token"` for `bad_algorithm`, `unknown_key`, `bad_signature`, `expired`, `not_yet_valid`, `wrong_audience`, `unknown_principal` and `not_delegated`; `503` for `jwks_unavailable`. The audit's handle is the issuer id and, once the subject is known, the match path and the first 16 hex of the subject's SHA-256: never the token, the subject or the email.
- **Spoofing.** The token is trusted because its signature verifies against the configured issuer's keys, never because a header is present or because of the path it came by. Reaching the box only through the proxy is defence in depth, not the control.
- **Not in scope.** OIDC discovery for the JWKS URL (it is configured), Teleport's `Teleport-Jwt-Assertion` header, and the advertised OAuth metadata being built from the request host Teleport rewrites (the issue's point 7, not blocking).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-idp-jwt-1 | Verified Token Runs As The Linked User | Implemented | On a mount accepting `idp_jwt`, an RS256 token signed by a key in the configured JWKS, carrying the configured issuer and audience (as a string or in a list) and an unexpired `exp`, whose user claim is linked to an active user holding `ai.delegate`, runs as that user with `request.tap_credential` kind `idp_jwt`, client id the issuer id, and the issuer's scopes. | |
| req-tap-auth-idp-jwt-2 | Routed By Issuer, Verified Regardless | Implemented | A Bearer JWT whose unverified `iss` is a configured issuer is classified `idp_jwt`, also when unsigned, and is then verified or refused; on a mount that does not accept `idp_jwt` it is refused `401 kind_not_accepted` without any JWKS fetch. | |
| req-tap-auth-idp-jwt-3 | Typed Refusals, Audited Once | Implemented | A wrong audience, an expired or not-yet-valid token, a bad signature, an unknown or missing `kid`, `HS256` or `none`, a missing `exp`, `aud` or user claim, an unlinked subject, and a token also in the query are each refused with their status and reason and exactly one `tap_auth.auth_failed` record, and neither the token nor the subject appears in any log; the configured leeway, and only it, admits a slightly expired token. | |
| req-tap-auth-idp-jwt-4 | Explicit Links | Implemented | With `email_match` off, without an active `ExternalIdentity` link of type `idp_jwt` under the issuer's id, or with an inactive user, the call is refused `unknown_principal`; a user without `ai.delegate` is refused `not_delegated`; `link_external_identity --provider <issuer id> --subject --user-id --as <admin> --reason` links only to an existing active user, requires `--as` to hold `auth.manage_users`, writes an audit record naming the administrator and the reason, and refuses an id that is not exactly one of an issuer or a `saml` provider, or a subject already linked to someone else; `unlink_external_identity` stops the next call; v0.8.0's `--issuer`, `--user` and `--unlink` are refused, each naming its replacement. | Q166b keeps links and adds `-9`. Q181c: one command for `idp_jwt` and `saml`, every link audited, old flags removed in v0.8.1. |
| req-tap-auth-idp-jwt-5 | Fixed Scopes Are The Ceiling | Implemented | A capability the linked user holds but the issuer's scopes do not name is refused `403 insufficient_scope`; one the scopes name is allowed. | |
| req-tap-auth-idp-jwt-6 | Keys From The Configured URL Only | Implemented | The JWKS is fetched only from `jwks_url`, with redirects refused and the stated timeout; it is fetched once for repeated calls, again at once for an unknown `kid`, and again after `jwks_cache_seconds`; a second unknown `kid` inside the same window is refused without a fetch (Q167c); a failing or redirecting fetch refuses `503 jwks_unavailable`. | |
| req-tap-auth-idp-jwt-7 | OAuth Callers Unchanged | Implemented | On the same mount, an OAuth access token TAP issued is resolved as `oauth_bearer` exactly as before, and a JWT naming an issuer nobody configured stays `oauth_bearer`. | |
| req-tap-auth-idp-jwt-8 | Every Field Stated | Implemented | An `auth.idp_jwt` issuer missing any field, an `email_match` missing any of its fields or with no allowed domain, with a non-`https` issuer or JWKS URL, no scopes, a negative leeway or a zero cache lifetime fails schema validation; boot refuses a scope outside the scope vocabulary (`-12`), a repeated id or issuer, and an id shared with `auth.providers`; the settings reader trusts no issuer that fails the schema, types included (tap#1998). | Reworded 2026-12-29 when `-12` was built: this row said "boot refuses a write scope". |
| req-tap-auth-idp-jwt-9 | Verified Email Match | Implemented | With `email_match` stated and no link, a token whose stated email claim names an existing active user and whose stated verified claim is true runs as that user and creates no user (it writes the link, `-10`); a missing or non-true verified flag (where the issuer states `email_verified_claim`; an issuer stating `issuer_vouches_for_email` reads no flag, `-11`), a missing email, a domain outside `allowed_domains`, an email outside a non-empty `allowed_emails`, claim names other than the stated ones, or an email two active users share is refused `unknown_principal` with handle path `none`; a link wins over a matching email, and a deactivated link is refused with path `link` and never falls through. | Owner ruling Q166b, 2026-12-15. |
| req-tap-auth-idp-jwt-10 | First Email Match Writes The Link | Implemented | The first call that an email match admits writes one active, audited `ExternalIdentity` link (type `idp_jwt`, under the issuer's link id) to that user. A later call for the same subject runs as that user through the link, with handle path `link`, even after the user's email changes or the issuer's `email_match` is removed. After `unlink_external_identity`, a token for that subject whose email still matches is refused `unknown_principal` with path `link`. | Q184d, Q216b; v0.8.1 upgrade note |
| req-tap-auth-idp-jwt-11 | Issuer Vouches For The Email | Implemented | An `email_match` states exactly one of `email_verified_claim` and `issuer_vouches_for_email: true`; boot refuses both, neither, `false` or a non-boolean. With `issuer_vouches_for_email: true` a token whose stated email claim names one existing active user matches it with no verified flag read, and every other rule of `-9` and `-10` holds (its first match writes the link): a domain outside `allowed_domains` or a missing email is refused, an email two active users share matches neither, a link wins, and a deactivated link is refused. | Owner ruling Q178a, 2026-12-16. For an issuer whose tokens carry no verified flag. |
| req-tap-auth-idp-jwt-12 | Issuer Scopes May Name A Write Capability | Implemented | An `auth.idp_jwt` issuer whose scopes name a capability a registered write tool declares boots; one naming a capability outside the scope vocabulary is still refused. A call with that issuer's token is bounded by the human's own capabilities and `ai.delegate` as before. | Owner ruling 2026-12-28, Q354 ("we're turning this on everywhere"). Replaces the write-scope refusal of `-8` when built; the schema's "read capabilities only" text changes with it. An issuer's scopes reach every user linked to it, with no per-client grant, so the reviewed boot record is where that choice is made. |

---

### Signed Requests

RID: `req-tap-auth-signed-request`

Status: `Proposed`

#### Implementation

- **What it is.** The webhook convention: the sender signs the raw body with HMAC-SHA256 under a shared key and sends `<prefix><64 lowercase hex>` in a header of its own naming, as GitHub's `X-Hub-Signature-256` does. TAP verifies what the sender's convention sends and adds nothing of its own.
- **Declared by the owner, every field.** A mount that accepts `signed_request` declares one `tap_auth.signed_request.SignedRequestScheme`: the header, the prefix, the `WWW-Authenticate` challenge, the install secret holding the key (`scope:key`) with its envelope kind and field, the largest body accepted, and the built-in program actor a verified request runs as. None has a default.
- **Bounded read.** A declared `Content-Length` over the cap is refused before the body is read, and the read itself never takes more than the cap plus one byte, so a chunked body or an understated header cannot exceed it.
- **What the signature covers.** The body only, not the method, the path or the time. A signed-request key therefore belongs to one mount, whose operations act only on the signed body. Replay protection is not built (owner ruling 2026-12-06, Q5: a TAP-made window would be bespoke); a sender that needs it brings a published scheme.
- **Refusals.** A missing, malformed or wrong signature is `401` with the scheme's challenge; an oversize body is `413`; a key or actor that cannot be used is a sanitized `500`. Each is audited with the key's secret reference as its handle, never the key.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-signed-request-1 | Verified As The Declared Actor | Proposed | A request whose header carries the HMAC-SHA256 of its raw body under the declared key runs as the scheme's built-in actor, with no CSRF check. | |
| req-tap-auth-signed-request-2 | Bounded Before And During The Read | Proposed | A body over the cap is refused `413` whether its length is declared, absent or understated, and no more than the cap plus one byte is read. | hard-things' condition on SR. |
| req-tap-auth-signed-request-3 | Unusable Key Fails Closed | Proposed | A missing key secret, one of the wrong kind, or an empty key answers a sanitized `500` and never verifies a request. | |

---

### Scopes Are Capabilities
----
RID: `req-tap-auth-oauth-scopes`

Status: `Proposed`

#### Implementation

- **Scope strings are TAP capability names** (`grid.read`, `grid.discover`, `plugins.read`), so the consent screen and the policy speak the same vocabulary.
- **Effective permission** on every tool call is the human's live capabilities intersected with the token's scopes, gated by the human's `ai.delegate`, enforced by the server (owner ruling 2026-12-05, Q72a). This is what the MCP authorization specification (https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and OAuth delegation practice describe: the user's permissions, intersected with the client's policy and the token's scopes. The client's policy is the receiver's bound tool list (`req-tap-cares-receiver-mcp`).
- **A ceiling on every check** (owner rulings 2026-12-06, Q7 and Q8a, knowingly reversing the 2026-12-05 model of `-4`; contract amendment SC1-SC6 on unified-systems-com/tap#1766). `CallerContextMiddleware` sets `CallerContext.scope_ceiling` from a bearer request's token scopes; it is `None` for every other caller (session, CLI, program actors, signed requests), and an empty set is a token that grants nothing; no code tests it by truthiness. `tap_auth.policy` checks the human's own grant first (`CapabilityDenied`), then refuses a capability outside the ceiling with `ScopeDenied` (`insufficient_scope`, naming it). It requires `ai.delegate` of every bearer caller, and never applies the ceiling to `ai.delegate` itself. Every place that rebuilds a context from another caller's identity carries the ceiling forward, and a test fails any that drops it. This covers every `/api` operation, which declares no capability set, and every nested call.
- **The registry keeps its once-per-call check.** `tap_ai.registry.call` still checks a tool's required set and `ai.delegate` once, before the tool runs, reading the ceiling from the context (it takes no scopes parameter), so it can name every missing scope in the step-up answer and apply the disclosure rule below. The required set is the admitting capability and `also_requires` (`req-tap-ai-tool-may-require`, built 2026-12-29; before it this check covered the whole declared set). For a tool with no `may_require` the required set is its whole declared set. For a tool that declares `may_require`, this check does not cover those capabilities, and the tool authorizes the ones its input needs itself before it writes.
- **Nested calls stay inside the checked set, except for a `may_require` capability; the ceiling is the backstop** (#1711 review, Codex 1; owner ruling 2026-12-05, Q72a, and the owner's 2026-12-05 direction to check permissions once at the top). Because a tool declares every capability it needs, a service call or batch made by a tool with no `may_require` never needs a capability the top check did not cover, so such a tool, correctly declared, never meets the ceiling below its entry. A tool that declares `may_require` may meet it for one of those capabilities, which is expected and answered `insufficient_scope` (`req-tap-ai-tool-may-require` rules 5 and 6). Nested calls are authorized at their own tops as the human, with the token's ceiling still in force (owner rulings 2026-12-06, Q7 and Q8a): the human is the outer bound on everything a call does (Q72a), and the token's scopes bound every check inside it, not only which tools are admitted. A tool whose code needs a capability its declaration omits is a declaration defect, found by `req-tap-ai-tool-capabilities-2`'s test, and at run time it fails closed rather than running on the human's wider rights. Two layers name that failure differently, and they are not the same answer. Inside, `tap_auth.policy` refuses the check with its scope refusal (`ScopeDenied`). To the caller, `tap_ai.registry` answers `execution_failed`, because the caller cannot fix a declaration and must not be told to obtain a scope the tool does not declare. `insufficient_scope` is the caller-facing answer only for a capability the tool declares: at the top check for the required set, and from a nested check only for a `may_require` capability (`req-tap-ai-tool-may-require` rule 6). (Reworded 2026-12-29, PR #2145 review round 5: this sentence said the undeclared case fails with `insufficient_scope`.) The residual risk is the same class as a plugin tool's own code (`req-tap-cares-receiver-mcp`, Q39b).
- **A denied call** is answered by the disclosure rule of `req-tap-ai-mcp` (*One disclosure set*; #1711 review, Codex 2). A tool whose required set the human holds (`req-tap-ai-tool-may-require`), but some of which the token's scopes omit, is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="<the missing scopes>"` (space-separated, RFC 6750 §3), the step-up signal of RFC 6750 §3.1 (https://www.rfc-editor.org/rfc/rfc6750#section-3.1) that the MCP authorization specification adopts; the tool error names the same capabilities. That is the one named answer for a tool the caller cannot list: step-up needs it, and it discloses nothing beyond the human's own rights, since the human already holds every capability it names. A tool any of whose required capabilities the human lacks is, through `/mcp`, answered exactly as an unknown tool is (`unknown_tool`, its name not in `known`), since no new scope would help and naming it would disclose a tool the human cannot use. A human without `ai.delegate` is refused every call `capability_denied` naming `ai.delegate` before the tool name is resolved, and lists no tools.
- **Phase 1 offered read capabilities only (historical; replaced 2026-12-29 by `-11`).** A client asking for a write capability was refused at authorization until the first write tool was built.
- **Write capabilities, amendment of 2026-12-28** (owner ruling 2026-12-28, Q354: the human's own capabilities decide, the token's scopes cap them, and this holds for every credential kind; `req-ai-readonly-v0`, amendment of the same date). The two rules beside this one, "Phase 1 offers read capabilities only" and "Only read scopes advertised", described the code until the first write tool was built (2026-12-29) and are replaced by `-11`. One function stays the whole vocabulary (`tap_auth.idp_adapter.tool_scopes`), so authorization, both metadata documents, client registration and the `auth.idp_jwt` boot check change together. There is no install-wide switch. **Nothing lifts on this amendment alone:** "while `req-ai-readonly-v0` stands" in the rule beside this one meant until `req-tap-ai-write-tools` was Implemented (2026-12-29); until then a write capability was refused at authorization and absent from the metadata. What bounds a write is unchanged: the human must hold the capability and `ai.delegate`, and the ceiling applies to every nested check (`-10`). What sets the ceiling differs by credential kind. For an OAuth token it is the scopes the client was registered with and the user consented to. A client that sends no `scope` is offered for consent the scopes it was registered with, and its token carries those the user consents to (`-13`, `-15`; owner ruling 2026-12-28, Q363), so an administrator who registers a client with a write capability has decided that its users' tokens may write. For an `auth.idp_jwt` token there is no client and no consent: the issuer's scopes, stated in the reviewed boot record, are the ceiling for every user linked to it (`req-tap-auth-idp-jwt-12`). The denied-call rule above names a tool's required set; before `req-tap-ai-tool-may-require` was built it said the full declared set. The nested-calls rule above, and `-9`, say that no capability checked inside a call is outside the set checked at the top. `req-tap-ai-tool-may-require` amends that for a tool that declares `may_require`: such a tool authorizes the `may_require` capabilities its input needs itself, before it writes, and a nested check of one of them is expected and is no declaration defect. For every other tool the rule holds as written.
- **Default scopes set explicitly.** Since django-allauth 65.23.0, a CIMD or dynamically registered client that names no scope gets every supported scope (*Prior Art*). TAP therefore sets allauth's default-scope settings explicitly, never relying on the library's default: a client that names no scope is offered for consent exactly the declared default set, a subset of the read scopes, never every supported scope, and its token carries what the user consents to. The values are set with the owner when built; none is chosen here. **Which client this rule covers (stated 2026-12-28, owner ruling Q363; PR #2145 review round 2).** It covers a client TAP did not register: a CIMD document or a dynamically registered client that declares no scopes. Nobody chose that client's scopes, so it is offered the declared default set, which holds no write capability; both kinds are off today. It does not cover a pre-registered client, whose scopes an administrator chose at registration: a pre-registered client whose authorization request omits `scope` is offered the scopes it was registered with (`-13`). In both cases that is the set put to the user for consent; the token carries what the user consents to (`-15`). The consent boundary differs with it. For a pre-registered client the administrator's registration bounds what any user can be asked to consent to, and each user still consents. For a CIMD or dynamically registered client no administrator bounded it, so the declared default set does.
- **Only read scopes were advertised (historical; replaced 2026-12-29 by `-11`).** `scopes_supported` in the protected-resource metadata and the server metadata listed only the read capability scopes phase 1 offered. It now lists the declared capabilities of every registered tool, read and write.
- **The challenge names the scope.** The `401` challenge on an agent endpoint carries `scope=` with the scopes its tools need (`req-tap-auth-oauth-middleware`), as the MCP authorization specification asks, so a client requests a narrow set.
- **Per-grant downscoping is Phase B.** Narrowing a grant below the human's capabilities by data dimension, per grant, is tracked as unified-systems-com/tap#1710 under the dimensional-permissions epic unified-systems-com/tap#1704; it is not built here. Tokens are audience-bound by resource indicators (RFC 8707, https://www.rfc-editor.org/rfc/rfc8707; `req-tap-auth-oauth-audience`). Token exchange (RFC 8693, https://www.rfc-editor.org/rfc/rfc8693) is for chains only, a call that must reach another service on the human's behalf, and no phase 1 call does; TAP never forwards a token.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-scopes-1 | Intersection Enforced | Proposed | A token scoped to `grid.read` held by a user without `grid.read` is denied; a user's capability removed after consent is denied to the token. | Changed 2026-12-05: checked once at the top of each tool call (owner ruling Q72a). Changed 2026-12-06: on every check, through the ceiling (owner rulings Q7, Q8a; `-10`). |
| req-tap-auth-oauth-scopes-2 | Named Denial | Implemented | A call to a tool whose required capabilities the human all holds, needing one outside the token's scopes, returns `insufficient_scope` naming it; a tool for which the human lacks a capability of that set is answered through `/mcp` as an unknown tool. The set is the tool's required set (`req-tap-ai-tool-may-require`), as in `-5`: a human who lacks only a `may_require` capability sees the tool, and an input that needs it is refused `capability_denied` by the tool's own pre-check, not hidden. | Changed 2026-12-05: the step-up answer is for a tool the human holds only (#1711 review, Codex 2; `req-tap-ai-mcp-7`). Set named 2026-12-29 (PR #2175 review round 1): `-5` cites this row, which did not say which set. Built 2026-12-31: the registry half is core's (PR #2181), the `/mcp` half is the MCP plugin's from mcp-tap v0.1.4 (its write-tools requirement and tests). On a running stack through `/api/mcp/` the `403` for a missing scope and the named `capability_denied` were exercised; the `unknown_tool` answer is tested in core and over the route in the plugin, and was not part of that check. |
| req-tap-auth-oauth-scopes-3 | Read Scopes Only | Superseded | An authorization request for a write capability is refused in phase 1. | Superseded 2026-12-29 by `-11`, built with the first write tool. |
| req-tap-auth-oauth-scopes-4 | Once Per Call, By Parameter | Deprecated | Through `/mcp`, the capability, scope and `ai.delegate` checks for a tool call run once, in `tap_ai.registry.call`, before the tool runs, with the scopes passed as a parameter of `call`; `CallerContext` gains no scopes field, and `tap_auth.policy` intersects no scopes on any check. | Owner ruling 2026-12-05, Q72a. **Superseded 2026-12-06** by owner rulings Q7 and Q8a (contract amendment SC1-SC6 on unified-systems-com/tap#1766): the token's scopes are a ceiling carried on `CallerContext` and checked in `tap_auth.policy` on every check; the registry keeps its once-per-call check without a scopes parameter. Rewritten with the authorization-server change. |
| req-tap-auth-oauth-scopes-10 | Ceiling On Every Check | Proposed | With a bearer request, `CallerContext.scope_ceiling` holds the token's scopes and `tap_auth.policy` refuses any capability outside it with `insufficient_scope` after the human's own grant passes, and refuses a caller without `ai.delegate`; a session's ceiling is `None` and changes nothing; an empty ceiling grants nothing; a context rebuilt from another caller's identity keeps the ceiling. | Added 2026-12-06 (owner rulings Q7, Q8a; SC1-SC6), replacing the deprecated `-4`. |
| req-tap-auth-oauth-scopes-5 | Step-Up Is 403 | Implemented | A call to a listed tool whose required capability set the human holds (`req-tap-ai-tool-may-require`; for a tool with no `may_require` it is the whole declared set), but which the token's scopes do not all cover, is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope"` and `scope=` naming the missing scopes; the tool does not run. A call to a tool for which the human lacks any capability of that same set is answered as an unknown tool (`unknown_tool`) instead, under the one disclosure rule (`-2`; `req-tap-ai-mcp-7`), whatever the token's scopes. A human who lacks only a `may_require` capability is not in this branch: they see and call the tool (`req-tap-ai-tool-may-require-1`, `-2`). | Owner ruling 2026-12-05, Q72a. RFC 6750 §3.1; the MCP authorization specification 2026-07-28. Aligned with the disclosure rule 2026-12-05 (tap#1718, point 4). A receiver other than `/mcp` that authenticates by bearer token has no scope rule specified yet; one is specified with the first such receiver (tap#1718, point 7). Second branch moved to the required set 2026-12-29 (PR #2145 review round 5): it still said any capability. Built 2026-12-31: the `403` form is the MCP plugin's, tested there since its first release and for a `may_require` scope from mcp-tap v0.1.4 (its write-tools requirement and tests); core has no HTTP route of its own that answers it, so no core test carries this criterion's marker. Seen on a running stack: a token without `grid.write` calling `grid.grift.submit` was answered `403` naming `grid.write`, and nothing landed. |
| req-tap-auth-oauth-scopes-6 | Default Scopes Explicit | Proposed | allauth's default-scope settings are set explicitly; a CIMD or dynamically registered client that names no scope is offered for consent exactly the declared default set, which holds no write capability, never every supported scope, and the server does not start with them unset. The token carries what the user consents to, never more than was offered (`-15`). | Owner ruling 2026-12-05, Q72a. allauth 65.23.0 grants every supported scope to a client naming none. Scoped 2026-12-28 to clients TAP did not register; a pre-registered client is `-13` (Q363). |
| req-tap-auth-oauth-scopes-7 | Only Read Scopes Advertised | Superseded | `scopes_supported` in the protected-resource metadata and the server metadata lists only read capability scopes; no write capability appears. | Owner ruling 2026-12-05, Q72a. RFC 9728. Superseded 2026-12-29 by `-11`, built with the first write tool. |
| req-tap-auth-oauth-scopes-8 | Challenge Names The Scope | Proposed | The `401` an agent endpoint answers to a request without a valid token carries `scope=` naming the scopes its tools need, beside `resource_metadata`. | Owner ruling 2026-12-05, Q72a. The MCP authorization specification 2026-07-28. |
| req-tap-auth-oauth-scopes-9 | Whole Declared Set Checked | Proposed | With a human holding `grid.read_history` and `grid.read` and a token scoped to `grid.read_history` only, a `grid.history.timeline` call is answered `403 insufficient_scope` with `scope="grid.read"` and the tool does not run; with the token scoped to both it runs, and no capability checked inside it is outside the set checked at the top. | #1711 review, Codex 1. Owner ruling 2026-12-05, Q72a; check-at-the-top direction 2026-12-05. `req-tap-ai-tool-capabilities`. Amended by `req-tap-ai-tool-may-require` (built 2026-12-29) for a tool that declares `may_require`: the set checked at the top is its required set, and a nested check may reach a `may_require` capability. |
| req-tap-auth-oauth-scopes-11 | Scopes Of Every Registered Tool | Implemented | The scope vocabulary is the union of the declared capability sets (the admitting capability, `also_requires` and `may_require`, `req-tap-ai-tool-may-require`) of every tool in the `tap_ai` registry, read and write. A capability of a registered write tool is accepted at authorization, by `register_oauth_client` and in an `auth.idp_jwt` issuer's scopes, and appears in `scopes_supported` in both metadata documents; a capability no registered tool declares is refused in all of them. | Owner ruling 2026-12-28, Q354. Replaces `-3` and `-7` when built. |
| req-tap-auth-oauth-scopes-12 | A Token Lacking A Scope Stays Refused | Implemented | After a write tool is registered, with a human holding its capabilities: a token whose scopes lack a capability in the tool's required set is refused the tool with `insufficient_scope`, whether it was issued before the tool was registered, refreshed from such a grant, or issued to a client registered without that scope. A token that already holds every capability in the required set may call the tool: a scope is a capability, not a tool (`-14`). | A human lacking the capability is answered by the disclosure rule instead (`req-tap-ai-mcp-7`). Narrowed 2026-12-28 (PR #2145 review round 1): the first wording promised this of every earlier token. Retitled in round 2, from "A Wider Vocabulary Widens No Token", which `-14` contradicts. |
| req-tap-auth-oauth-scopes-14 | A Scope Reaches Every Tool Its Capability Admits | Implemented | A token holding a capability may call every listed tool whose required set its scopes cover, read or write, including a tool registered or listed after the token was issued. `grid.grift.validate` and `grid.grift.submit` are both admitted by `grid.import_grift`, and each also requires more: validate requires `grid.read`, submit requires `grid.read` and `grid.write`. A token reaches whichever of them its scopes cover in full, so a token granted for validation does not reach submission without `grid.write`. Registering or listing a write tool whose required set is made only of capabilities already grantable therefore widens what existing tokens holding them can do; the requirement that specifies such a tool says so. | PR #2145 review round 1. For the first write tool no earlier token holds `grid.import_grift`: no read tool declares it today, so it was never grantable. |
| req-tap-auth-oauth-scopes-13 | A Scopeless Client Is Offered Its Registered Scopes | Implemented | A pre-registered client that sends no `scope` is offered for consent exactly the scopes it was registered with, a write capability among them if the administrator registered it so, and never a scope it was not registered with. The token carries the scopes the user consents to, which may be fewer (`-15`), and a call still needs the human's own capability and `ai.delegate`. | Owner ruling 2026-12-28, Q363: registering the client with a write scope is the explicit decision. This is what `register_oauth_client` and `get_default_scopes` do today for read scopes. `-6` covers the other kinds of client. "Granted" became "offered for consent" in PR #2145 review round 3. |
| req-tap-auth-oauth-scopes-15 | A Declined Write Scope Is Not Issued | Implemented | A pre-registered client registered with `grid.read` and `grid.import_grift` sends no `scope`; the user consents to `grid.read` and declines `grid.import_grift`. The issued token carries `grid.read` only, a refresh of it carries no more, and a call to `grid.grift.submit` under it is refused `insufficient_scope`. | PR #2145 review round 3. The offered set (`-6`, `-13`) and the issued set are different things: consent narrows, and nothing widens what was consented to. |

---

### Audience-Bound Tokens

RID: `req-tap-auth-oauth-audience`

Status: `Proposed`

#### Implementation

- **One audience per instance** (owner ruling 2026-12-06, Q8; contract #2 AUD1-AUD6): every access token's audience is `<canonical origin>/api/`, the origin being `TAP_PASSKEY_ORIGIN`, never the request's host. The instance is the token boundary; capabilities and scopes are the permission system. A token for any other instance or server is refused everywhere.
- **Matched exactly.** The middleware checks every call with the instance audience by exact element match against the token's stored resources, never by prefix (allauth's own check matches by prefix and passes a token with no resource).
- **Bound at issue.** A client names the mount it discovered as its `resource` (RFC 8707), and the authorization server issues the token with the instance audience; a request naming no resource is bound to it too. A `resource` that is not a serving bearer mount is refused with `invalid_target`.
- **Discovery is per mount.** Each serving bearer mount has its RFC 9728 document at `/.well-known/oauth-protected-resource<mount>`, whose `resource` is the mount the client asked about; an unknown or switched-off mount answers `404`.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-audience-1 | Bound At Issue | Proposed | Every issued code, access and refresh token carries exactly `<canonical origin>/api/` as its resource, also when the client named a mount or none, and also after a refresh that re-sends the mount. | Changed 2026-12-06 (Q8): was this instance's `/mcp` identifier. |
| req-tap-auth-oauth-audience-2 | Refused Elsewhere | Proposed | A token whose resources do not include the instance audience exactly is refused `401` (`wrong_audience`). | |

---

### Loopback Origins
----
RID: `req-tap-auth-oauth-loopback`

Status: `Proposed`

> **PARKED, not to be built.** Owner ruling 2026-12-13, Q85, verbatim: "85 a yes, b yes, c yes, d yes, e yes". Item b: loopback sign-in is parked, and MCP inside a Codespace is not supported for now; agents connect to the local compose stack. This section is kept so the ruling (Q80), the measurements and the review's findings are not lost. Before it is built, two findings of the AI review of PR# 1908 - tap (round 2) must be settled here: (1) a literal `Host` is not evidence that a request arrived over a local forward, since any client that can reach the listener can send `Host: 127.0.0.1`, so the rule below needs a trusted-listener or ingress condition and a criterion that a public listener can never select loopback behaviour; (2) browser cookies are not scoped by port, so two loopback ports share cookies and the per-port token rule (`-4`) says nothing about browser sessions.

A Codespace's forwarded address is private: GitHub's own sign-in answers before TAP for any client that does not hold GitHub's cookie or token. Measured 2026-12-13 on a real Codespace: a request with no GitHub credential got `302` to `github.dev/pf-signin`, a `POST` got `401` with `WWW-Authenticate: tunnel`, the `/.well-known/` discovery address was redirected the same way, and a request carrying only a TAP bearer token fared no better. `gh codespace ports forward 8000:<port>` reached TAP at `http://127.0.0.1:<port>` with no gate on each request (GitHub still decides who may open the forward). So an agent reaches such an install on loopback, while the install's canonical origin is the forwarded address.

Owner ruling 2026-12-13, Q80, verbatim: "Q80 yes". As put to the owner: for MCP over `gh codespace ports forward`, TAP also accepts a loopback address (http://localhost, any port) as a sign-in and redirect origin beside its public address; only when the boot record says so; loopback only, never a wildcard host. That is the loopback pattern of RFC 8252 (tap#1907).

#### Implementation

- **Declared by the record:** `auth.agent_oauth.loopback_origins: true`. Absent or false, nothing here applies and a loopback request is treated as today (`req-boot-record-operator`).
- **Loopback means the literal hosts** `localhost`, `127.0.0.1` and `[::1]`, with any port, over `http`. Never a wildcard, never another private address, never a name that merely resolves to loopback (a DNS rebinding request carries the attacker's name in `Host`, and is refused by this rule).
- **What is served there:** the discovery documents, the authorize, token and revocation endpoints, and every serving bearer mount. Nothing else changes for a loopback request: the login wall, CSRF and the route switch behave as on the canonical origin.
- **TAP's checks are unchanged:** the same token validation, scope ceiling, `ai.delegate` requirement and consent. What changes is which addresses answer.
- **OPEN, for the owner (D1): the issuer and audience on loopback.** Today the issuer is the one canonical origin and the audience is `<canonical origin>/api/`, "never the request's host" (owner ruling 2026-12-06, Q8; `req-tap-auth-oauth-server-2`, `req-tap-auth-oauth-audience`). A client that connects on loopback compares the issuer in the metadata with the address it fetched it from, and names the mount it discovered as its `resource`. Three ways to make that agree:
  - **(a) Per origin.** On a loopback request, the metadata's issuer, the RFC 9728 resource and the token audience are that loopback origin, port included. A token minted there is valid only on that origin; a token minted on the canonical origin is refused there. It amends Q8 for loopback requests only: the request's host is used when, and only when, it is a literal loopback host under a record that declares this.
  - **(b) One issuer, a second audience.** The issuer stays canonical and loopback is added as an accepted resource. Keeps Q8 whole. A client that checks the issuer against the address it fetched refuses the metadata, which the MCP authorization specification requires clients to do.
  - **(c) Loopback metadata, canonical authorize.** Metadata is served on loopback but sends the browser to the canonical origin to authorize, where the user already has a session. Mixes two origins in one flow; each client's handling would have to be tested.
  - **Proposed: (a), for installs whose sign-in works on loopback, with (c) tested beside it.** (a) is the only one a specification-following client accepts with no special case, and a token never becomes valid on more origins than the one it was minted for. In code it is small: allauth's issuer is already per request and the audience is stored on the token (tap-auth's review of PR# 1908 - tap).
  - **Its real cost is the browser sign-in on loopback.** A session cookie does not cross origins, so the user signs in to TAP again there, and not every method works there: a passkey is bound to the canonical origin and cannot be used on loopback; a redirect provider may refuse a `localhost` callback; whether a secure cookie is kept on `127.0.0.1` depends on the browser. The GitHub device flow has no callback and works on any origin, which is what a Codespace record uses. So (a) serves an install with the device flow or local passwords, and does not serve a passkey-only install. (c) keeps the user's existing session and so would serve those; whether clients accept it is what the real run has to show.
- **OPEN, for the owner (D5): refuse the field on production records?** Not proposed. The Codespace record's `profile_kind` is `deploy`, the same kind a real server's record has, so a refusal by kind would refuse the case this exists for. The field's schema description carries the warning instead: on a shared machine every local user can reach a loopback port.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-loopback-1 | Off Unless Declared | Proposed | Without `loopback_origins: true`, a request with `Host: localhost:<port>` gets no discovery document naming loopback and no token valid for a loopback audience. | Owner ruling 2026-12-13, Q80. |
| req-tap-auth-oauth-loopback-2 | Literal Loopback Only | Proposed | With it declared, `localhost`, `127.0.0.1` and `[::1]` on any port are served; a `Host` that is any other name or address, including one resolving to `127.0.0.1`, is not. | RFC 8252 §7.3, §8.3. |
| req-tap-auth-oauth-loopback-3 | A Real Client Completes | Proposed | A real MCP client, connected through a local port forward to an install whose canonical origin is another address, completes sign-in and calls one tool, on an install that signs in by the GitHub device flow; the same run is tried under option (c), and the result on an install with passkeys only is recorded, working or refused. | Not run when written. Settles D1. AI review and tap-auth's review of PR# 1908 - tap. |
| req-tap-auth-oauth-loopback-4 | Tokens Do Not Travel | Proposed | Under option (a), a token minted on a loopback origin is refused on the canonical origin and on a loopback origin with another port, and the reverse. | Applies only if D1 is settled as (a). |

---

### Delegated Agent Actor
----
RID: `req-tap-auth-oauth-delegated-actor`

Status: `Proposed`

This specifies the delegation `req-tap-auth-ai-placeholder` reserved. That placeholder pictured a delegated AI actor that is not the human user, carries explicit on-behalf-of context, and never exceeds the delegating user. Owner ruling 2026-12-05, Q72a, settles it more simply for receiver calls: the call runs as the human (the identity delegation `acting_as` is kept for, `req-tap-auth-actor-model`), the on-behalf-of context (the client and the token's scopes) is carried as attribution, and it never exceeds the human because the human is the actor.

#### Implementation

- **Bind the human** (owner ruling 2026-12-05, Q72a; since 2026-12-06 on `tap_api` routes, ruling l1). `tap_auth.middleware.CredentialMiddleware` makes the token's human `request.user` before `CallerContextMiddleware` binds the caller (`req-tap-auth-oauth-middleware`), so every service call and batch in the request is authorized as the human, at its top, with the human's live capabilities. There is no agent actor, stored or built per call. It reuses what exists: the request user, `CallerContextMiddleware` and the ordinary policy.
- **Carry the client and scopes as attribution.** The OAuth client and the token's scopes are on `request.tap_credential` for the route, the `tap_ai` call record (`req-tap-ai-audit`) and any batch the request writes, beside the human.
- **The token's scopes cap the human.** User capability ∩ token scope ∩ `ai.delegate` holds on every check, through `CallerContext.scope_ceiling` and `tap_auth.policy` (`req-tap-auth-oauth-scopes`; owner rulings 2026-12-06, Q7 and Q8a), and the registry still checks a tool's required set once at the top for the step-up answer (`req-tap-ai-tool-may-require`). The call can never pass a check the human would fail, because the human is the actor.
- **Restrictions that survive rebuilt contexts** (2026-12-04; deferred 2026-12-05): the receiver role's ceiling, held where a helper that rebuilds `CallerContext` cannot drop it, stays Backlog in the receiver spec (`req-tap-cares-receiver-lockdown`, owner direction 2026-12-05: get the receiver working first, then lock down the security). A rebuilt context still names the human, so it cannot widen the call beyond the human. Lockdown is not a precondition of activating a receiver (owner ruling 2026-12-05, Q71, which Q72a otherwise replaces for user-yielding receivers).
- **Attribution.** `CallerContext` names the human as the actor; logs record the human, the client and the scopes (`req-tap-auth-logging`); a phase 2 write would record the same on its batch.
- **Standards.** The MCP authorization specification (https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization), protected-resource metadata (RFC 9728, https://www.rfc-editor.org/rfc/rfc9728), resource indicators (RFC 8707, https://www.rfc-editor.org/rfc/rfc8707), the `insufficient_scope` step-up (RFC 6750 §3.1, https://www.rfc-editor.org/rfc/rfc6750#section-3.1), and token exchange (RFC 8693, https://www.rfc-editor.org/rfc/rfc8693) for chains only. OWASP's Agentic Top 10 (2026, ASI03) warns against "unscoped privilege inheritance", which running every agent call as one shared actor would be. Per-grant downscoping is Phase B, unified-systems-com/tap#1710 under the dimensional-permissions epic unified-systems-com/tap#1704.
- **Gate.** Delegation requires the human to hold `ai.delegate`, checked at consent and again on every delegated call and every refresh, separately from the token's scopes. Removing `ai.delegate` from a user stops their existing tokens at the next call even if their read capabilities remain.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-delegated-actor-1 | Both Recorded | Proposed | A token call's `CallerContext` names the human as the actor, and its log records carry the human, the client and the token's scopes. | Changed 2026-12-05: no agent actor; the human is bound (owner ruling Q72a). |
| req-tap-auth-oauth-delegated-actor-2 | Never Exceeds The Human | Proposed | No combination of scopes lets a token call pass a check the human would fail. | |
| req-tap-auth-oauth-delegated-actor-4 | Restrictions Survive Rebuilt Contexts | Backlog | Inside a request through a receiver, the token's scopes, the delegator, the client and the receiver's ceiling are enforced so that a helper that rebuilds `CallerContext` from the actor (GRIFT's importer does) or binds another actor cannot drop or widen them. | Round 6 of PR #1619. Deferred with `req-tap-cares-receiver-lockdown-6`, `-8` (owner direction 2026-12-05). |
| req-tap-auth-oauth-delegated-actor-3 | Delegation Gated | Proposed | A user without `ai.delegate` cannot complete consent; removing `ai.delegate` after consent makes the user's existing tokens fail on the next call and the next refresh. | Review finding, PR 1453. |
| req-tap-auth-oauth-delegated-actor-5 | Runs As The Human | Proposed | On a bearer mount, a valid token's call runs with the token's human as the request user and the bound caller: a grid read in it is authorized as the human, a human lacking `grid.read` is refused it, and grid history attributes any write to the human. | Owner ruling 2026-12-05, Q72a. Changed 2026-12-06: bound by the credential middleware (ruling l1). |

---

### Agent Reader Role
----
RID: `req-tap-auth-oauth-agent-role`

Status: `Proposed`

`grid.discover` is on no human role but admin today, deliberately, because there was no non-admin discovery consumer. Agents are that consumer. Rather than widen `tap_viewer`, a new role carries what an agent reader needs.

#### Implementation

- **`tap_agent_reader`** in `tap_auth.roles.json`: `grid.read`, `grid.discover`, `plugins.read` and `ai.delegate`; assignable to humans only.
- **`tap_viewer` is unchanged.** A person who only browses keeps exactly the capabilities they had.
- **The `grid.discover` description** in the capability registry is updated to name this role as its first non-admin holder.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-agent-role-1 | Role Defined | Proposed | `tap_agent_reader` exists with exactly `grid.read`, `grid.discover`, `plugins.read` and `ai.delegate`, assignable to humans only. | |
| req-tap-auth-oauth-agent-role-2 | Viewer Untouched | Proposed | `tap_viewer`'s capabilities are the same before and after. | |

---

### Grid Writer Role
----
RID: `req-tap-auth-oauth-writer-role`

Status: `Implemented`

Until this role, the only human role that could write to the grid was `tap_admin`, which holds every capability. A person who submits GRIFT documents, by hand or through an agent, needs three capabilities and none of the rest. This role carries those three (owner ruling 2026-12-29, Q425).

#### Status Details
Built 2026-12-29. Additive: no existing role changes, and nobody holds the new role until an administrator grants it, with one exception. Boot sync adopts an existing group that has a built-in role's name, members included, as it does for every built-in role; an install that already has an ordinary group named `tap_grid_writer` must rename or empty it before upgrading, and `docs/UPGRADING.md` says so (owner ruling 2026-12-30, Q451: warn in the upgrade notes, no change to sync).

#### Implementation

- **`tap_grid_writer`** in `tap_auth.roles.json`: `grid.read`, `grid.write` and `grid.import_grift`, which together are what importing a GRIFT document asks of every actor (`req-grid-import-grift-required-capabilities`); assignable to humans only. It is a protected group like the other human roles, and a value of both grantable-role lists in the boot record's auth section.
- **What it leaves out, deliberately.** No `grid.delete`, so a writer's document cannot carry a `deletes` section: the role does not grant retiring. Submitted through the agent tool (`grid.grift.submit`), such a document is refused whole, because the tool checks what the whole document asks for before the first batch (`req-grid-import-grift-agent-tools`). Imported directly, the batch that carries the deletes is refused and rolls back, and batches that committed before it stay (`req-grid-import-grift-permission-denied`). No `grid.purge`, `grid.reconcile` or `grid.admin`. No `grid.read_history` and no `grid.discover`: a person who needs history also holds `tap_viewer`, and one who needs the schema catalog also holds `tap_agent_reader`. No `auth`, `config`, `plugins`, `cares`, `files` or `ai` capability.
- **Writing through an agent takes two roles.** `ai.delegate` is required of every bearer caller (`req-tap-auth-oauth-scopes`) and this role does not hold it, so a person who writes through an agent holds `tap_agent_reader` as well. The writer role alone writes only from a session or the command line.
- **What the role does not limit.** The role has no node-type allowlist: nothing in it limits which node or edge types a writer's document may carry. Restricting a role to named node types is backlog and not built (unified-systems-com/tap#2190). A check that a service applies to its own types still applies, whatever the role: a schedule or a run configuration is a grid node, and writing one still needs its `cares` capability, which this role does not hold (criterion 2). Per-key ownership on the grid is provenance, a record of which batch last set a value, and not protection: a writer can change a value another actor set (unified-systems-com/tap#1341). What a writer did is answered by the batch: every batch they land names them as its actor, and the grid's history shows it.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-writer-role-1 | Role Defined | Implemented | `tap_grid_writer` exists with exactly `grid.read`, `grid.write` and `grid.import_grift`, assignable to humans only, and is a protected group and a grantable role in the boot record. | |
| req-tap-auth-oauth-writer-role-2 | No Scheduling Or Configuration | Implemented | A person holding only this role is refused `cares.manage_schedules` and `cares.configure`, and a GRIFT document of theirs that creates or changes a schedule, or changes a run configuration, is refused naming the capability with nothing changed. | |
| req-tap-auth-oauth-writer-role-3 | No Deletes | Implemented | A document with a `deletes` section submitted through `grid.grift.submit` by a person holding only this role is refused whole, naming `grid.delete`; nothing it describes is written and the target stays live. Imported directly, the batch carrying the deletes is refused with `permission_denied` naming `grid.delete`, and the target stays live. | |
| req-tap-auth-oauth-writer-role-4 | The Batch Names The Writer | Implemented | A batch a writer lands has the writer as its actor, the node it wrote points at that batch as the source of its values, and the node's history record names that batch. | |
| req-tap-auth-oauth-writer-role-5 | Not A Bearer Caller Alone | Implemented | A bearer call by a person holding only this role is refused for lack of `ai.delegate`. | |
| req-tap-auth-oauth-writer-role-6 | With The Reader Role, Writes Through An Agent | Implemented | A bearer call by a person holding this role and `tap_agent_reader`, with the three scopes, lands an add-only document as that person. | |

---

### Machine Endpoints Answer Machines
----
RID: `req-tap-auth-oauth-login-wall`

Status: `Proposed`

The login wall redirects an anonymous request to the login page. A machine endpoint must instead answer a machine.

#### Implementation

- **Exempt:** the authorization server and protected-resource discovery documents, the token, JWKS, revocation and introspection endpoints (introspection stays off unless an install turns it on), and `tap_ai`'s agent endpoints. The agent endpoints are receivers, so their exemption is derived from the receiver registry after app initialisation, never typed into `TAP_LOGIN_EXEMPT_PREFIXES` (`req-tap-cares-receiver-node-3`, `-node-5`).
- **Protected-resource metadata is TAP's.** allauth serves OpenID discovery and JWKS but no RFC 9728 protected-resource metadata and no `/.well-known/oauth-authorization-server`, so TAP serves the first and adds the second only if a targeted client needs it.
- **Answers:** discovery and JWKS return JSON to anyone; token and revocation follow OAuth's error format; a serving agent endpoint without a valid token returns `401` with `WWW-Authenticate`, never a redirect. An agent endpoint that is not serving is not exempt: it is treated exactly as an unmounted path, so it reveals nothing about the receiver.
- **Not exempt:** the authorize and consent pages, which are where the user logs in.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-login-wall-1 | No Redirects For Machines | Proposed | Anonymous requests to each exempt endpoint, serving agent endpoints included, get JSON or `401`, never a redirect to login, from the first request after a cold boot; an anonymous request to an agent endpoint that is not serving gets a response byte-identical to an anonymous request to an unmounted path. | Changed 2026-12-04: agent endpoints are receivers; not-serving case round 4 of PR #1619 (`req-tap-cares-receiver-gate-1`). |
| req-tap-auth-oauth-login-wall-2 | Authorize Behind The Wall | Proposed | An anonymous authorize request redirects to the login page and returns to the authorize request after login. | |

**Note, 2026-12-04 (owner rulings Q24c, Q26a, Q28b):** agent endpoints are receivers whose exemption the receiver registry derives (`tap_cares/specs/spec-tap-cares-receiver.md`).

---

### See And Revoke
----
RID: `req-tap-auth-oauth-revoke`

Status: `Proposed`

Logging out of an agent clears its copy of the token but does not revoke it at TAP. The user needs a place to see and revoke what they authorized.

#### Implementation

- **A page** under `/auth/` lists the signed-in user's authorized clients with their capabilities, first and last use, and a revoke action that revokes every token for that client.
- **Admins** can list and revoke any user's clients, capability-gated and audited like session invalidation (`req-tap-auth-sessions`).
- **Deactivation** of a user revokes all of their tokens (`req-tap-auth-deactivation`). allauth already refuses a deactivated user's tokens at use; TAP's deactivation also deletes them, so the page shows nothing live.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-revoke-1 | User Revokes | Proposed | After a user revokes a client on the page, that client's access and refresh tokens are refused. | |
| req-tap-auth-oauth-revoke-2 | Deactivation Revokes | Proposed | Deactivating a user makes every token they authorized fail on its next use. | |

---

### Lifetimes Measured, Not Defaulted
----
RID: `req-tap-auth-oauth-lifetimes`

Status: `Proposed`

allauth defaults access tokens to an hour, refresh tokens to never expiring, authorization codes to 60 seconds and ID tokens to 300 seconds (65.23.0). Those are allauth's numbers, not TAP's, and no limit is set here without the owner's approval.

#### Implementation

- **Access token lifetime and refresh token lifetime** are required settings with no TAP default; the server refuses to enable while either is unset, naming it.
- **Where they are set.** Both lifetimes, `enabled` and the signing key's name (`signing_key_ref`; renamed from `signing_key_secret`, owner ruling Q215a, 2026-12-17, [`req-boot-variable-resolution-10`](../../specs/spec-tap-boot-v0.md#boot-variable-resolution)) ride the boot ladder: the environment (`TAP_BOOT_AUTH__AGENT_OAUTH__<NAME>`) over the record's `auth.agent_oauth`, each recorded with its source ([`req-boot-variable-resolution-9`](../../specs/spec-tap-boot-v0.md#boot-variable-resolution)). Unset by every layer is still unset: no layer supplies a default.
- **The values** are brought to the owner with their trade-off stated: a shorter access lifetime narrows a leaked token's window at the cost of more refreshes; a refresh lifetime decides how often a user logs in again.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-lifetimes-1 | No Silent Defaults | Proposed | With either lifetime unset, enabling the server fails and names the missing setting. | |

---

### OAuth Phase Order And Open Items
----
RID: `req-tap-auth-oauth-phase-order`

Status: `Proposed`

This spec was written against django-allauth 65.20.1, and two later releases changed what upstream supplies (see *Prior Art*). The Codex review of PR 1453 also found the delegated execution context and the `/mcp` audience under-specified. The owner deferred both to the OAuth phase and fixed its order (ruling 2026-12-01, Q119c). This requirement records the order and the open items; it does not design them.

#### Implementation

- **Step 1: upgrade, then re-inventory.** *Done 2026-12-04:* django-allauth is pinned to the reviewed release line `>=65.23.1,<65.24` (Q20a), and *Prior Art* holds the inventory redone against 65.23.0 plus the 65.23.1 delta. A later minor release repeats this step. As written on 2026-12-01: move django-allauth from 65.20.1 to a current reviewed release (65.23.0 was the latest on 2026-12-01) as a reviewed dependency change, then redo this spec's "upstream supplies / TAP adds" inventory against it: grants, PKCE, code and refresh rotation and replay, revocation scope, CIMD host allowlisting and fetch behaviour, scope configuration and its changed defaults, resource indicators. Each requirement here that says TAP adds something is amended to say whether it still does.
- **Step 2: one real client, end to end.** Before the rest of the OAuth surface is built and before the other tools are carried over `/mcp`, one real MCP client completes the authorization code flow, reaches `/mcp` with its token, calls one registry tool, and the call reaches the service layer as the token's human (`req-tap-ai-mcp-3`; changed 2026-12-05 from "the delegated agent actor", owner ruling Q72a). This settles the client questions this spec leaves unverified: PKCE, resource indicators, and how the client registers.
- **Step 3: the rest,** with the open items below settled first, each by amending this spec.
- **Open items, to be settled in the OAuth phase:**
  - *Delegated execution context.* Partly settled by owner ruling 2026-12-05, Q72a: the call runs as the human (since 2026-12-06 the request user set by the credential middleware, no longer `acting_as` in a receiver gate), so nested service calls see the human, and the client and scopes are attribution (`req-tap-auth-oauth-delegated-actor`). Still open: how the human, the client and the scopes carry through nested service calls' records; whether and how they cross a worker boundary (a task enqueued during a delegated call); what concurrent calls on one token share; and how revocation, or loss of `ai.delegate`, reaches a call already in flight.
  - *Settled 2026-12-06:* the resource identifier is the instance audience `<canonical origin>/api/` (`req-tap-auth-oauth-audience`, Q8), and any `/api/` mount may accept a bearer token once the authorization server serves (`req-tap-auth-oauth-middleware`, Q8b).
  - *Refresh-token family revocation* (`req-tap-auth-oauth-grants`): what counts as replay evidence, how rotation is made atomic, and whether a family is one grant or the user and client pair.
  - *CIMD fetch binding* (`req-tap-auth-oauth-clients`): whether the upgraded fetcher binds resolution to connection, or TAP must.
  - *Raised 2026-12-13 with the record-defined install (tap#1903).* Decided by the owner (Q86): D3, a record's route list is the whole truth (`req-boot-api-routes`); D6, minted keys are not rotated, and D8, a damaged stored secret stops the start ([`req-tap-bake-minted-secrets`](../../specs/spec-tap-baked-instance.md#the-install-mints-what-it-can-generate)). Parked with their sections (Q85), each marked where it sits, and asked of nobody now: D1 the issuer and audience on loopback and D5 no refusal of loopback by record kind (`req-tap-auth-oauth-loopback`); D2a to D2d, D4 and D7 on client metadata documents (`req-tap-auth-oauth-clients`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-phase-order-1 | Upgrade First | Proposed | No OAuth-phase code merges before django-allauth is on the reviewed release and this spec's inventory names that release. | 2026-12-04: met for 65.23.1 (`pyproject.toml` `>=65.23.1,<65.24`; inventory in *Prior Art*). |
| req-tap-auth-oauth-phase-order-2 | One Client Before The Rest | Proposed | The first OAuth-phase change that exposes `/mcp` carries one tool, and its test or recorded run shows a real client's token reaching the service layer as the token's human. | Changed 2026-12-05: was "as the delegated agent actor" (owner ruling Q72a). |
| req-tap-auth-oauth-phase-order-3 | Open Items Settled In The Spec | Proposed | Each open item above is resolved by an amendment to this spec before the code it governs merges. | |

---

## Backlog

- **Personal access tokens.** Deferred until a non-interactive caller such as CI needs one. allauth has no personal-token type and no public way to mint a token outside a grant, so when they come they are a small `tap_auth` model of their own (hashed, prefixed for leak scanning, expiring, scoped), checked by the same middleware.
- **Device code grant**, for agents on machines without a browser, once a targeted client is confirmed to use it.
- **An external identity provider as authorization server** (Keycloak, Okta, Entra), with TAP validating its tokens in the same middleware, for enterprises that require it.

## Relationship To Other Specs

- **`spec-tap-auth-v0.md`** — the actor model, capabilities, policy, allauth surface and the AI placeholder this spec fulfils.
- **`spec-tap-auth-passkey-v0.md`** — the passkey login that is the authorize step on a passkey-only instance, and the origin the issuer must match.
- **`tap_ai/specs/spec-tap-ai-v0.md`** — the tools a token reaches and the adapters that carry them; its build order places this spec's OAuth phase after the CLI tools.
- **`specs/spec-ai-integration.md`** — `req-ai-readonly-v0`, which keeps phase 1 read only (amended 2026-12-28: the write phase opens one tool at a time).

## Status Vocabulary

| Status States |  |
| --- | --- |
| Proposed | Requirement has been designed but not yet accepted for implementation. |
| Approved for Development | Requirement is accepted and ready to be implemented. |
| In Development | Actively being worked on. |
| Implemented | Has been written. |
| Verified | Has met the acceptance criteria. |
| Refactoring | In the process of being re-worked. |
| Deprecating | In the process of being deprecated. |
| Deprecated | No longer part of the current architecture. |
