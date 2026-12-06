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
| req-tap-auth-oauth-middleware | [Token Middleware](#token-middleware) | Proposed | The token step ahead of `CallerContextMiddleware`, on `tap_ai`'s token-only agent endpoints: since 2026-12-04 the CARES receiver gate with `tap_auth.oauth_bearer`; whether bearer tokens reach `/api/` is an OAuth-phase open item, and until it is ruled `/api/` stays session-only; Ninja auth runs too late (changed 2026-12-01) |
| req-tap-auth-oauth-scopes | [Scopes Are Capabilities](#scopes-are-capabilities) | Proposed | Scope strings are capability names; effective permission is the user's live capabilities intersected with the token's scopes and `ai.delegate`, checked once at the top of each tool call over the full capability set the tool declares, `403 insufficient_scope` naming the missing scopes only for a tool the user holds; default scopes set explicitly, only read scopes advertised (owner ruling 2026-12-05, Q72a) |
| req-tap-auth-oauth-audience | [Audience-Bound Tokens](#audience-bound-tokens) | Proposed | Tokens bound to this instance's `/mcp` endpoint through resource indicators and refused outside it; the concrete resource identifier is an OAuth-phase open item (changed 2026-12-01, Q119c) |
| req-tap-auth-oauth-delegated-actor | [Delegated Agent Actor](#delegated-agent-actor) | Proposed | A token call runs as the human, bound by the receiver gate; the client and scopes are carried as attribution; it never exceeds the human (owner ruling 2026-12-05, Q72a: replaces the delegated program actor built per call) |
| req-tap-auth-oauth-agent-role | [Agent Reader Role](#agent-reader-role) | Proposed | A new human-assignable role holding `grid.read`, `grid.discover`, `plugins.read` and `ai.delegate`; the viewer role is unchanged |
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
- **The route surface** grows by allauth's idp routes, including the device, logout and userinfo routes allauth always mounts, each given a disposition (TAP keeps a blocked route's name, because allauth's views reverse it); `req-tap-auth-allauth-surface`'s disposition table and route inventory are amended to list them, each with its disposition, and `assert_allauth_apps_accounted()` (which today fails closed on any unmounted allauth sub-app) learns `allauth.idp.oidc` as accounted, installed only when the server is enabled.
- **The `iss` authorization-response parameter (RFC 9207).** allauth 65.23.1 does not emit `iss` in the authorization response, which lets a client detect a mix-up between authorization servers. This is accepted for step 2 and tracked in unified-systems-com/tap#1628. If upstream has not added it by step 3, TAP appends `iss` (the issuer above) to every authorization response, success and error, and advertises `authorization_response_iss_parameter_supported: true` in its server metadata (the OpenID discovery document, and the OAuth authorization-server metadata if TAP serves it) (owner ruling 2026-12-04, D12).
- **FIPS first.** Before the server is enabled on any instance, its signing and hashing are confirmed under `TAP_FIPS=1`: ID tokens signed with an approved algorithm and key size, and token hashing on an approved digest. This was not run when the spec was written.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-server-1 | Off Unless Declared | Proposed | Without the boot-profile setting, no idp route resolves and no agent endpoint answers. | |
| req-tap-auth-oauth-server-2 | One Issuer | Proposed | The discovery documents name the canonical origin as issuer, and it equals the passkey origin on an install that has passkeys. | |
| req-tap-auth-oauth-server-3 | FIPS Confirmed | Proposed | Under `TAP_FIPS=1`, a full authorization code flow completes and ID tokens verify with an approved algorithm. | Unverified when written. |
| req-tap-auth-oauth-server-4 | Route Inventory Updated | Proposed | The allauth route-inventory test lists every idp route the server mounts. | |
| req-tap-auth-oauth-server-5 | Issuer In The Authorization Response | Proposed | From step 3, every authorization response, success and error, carries `iss` equal to the issuer, and the server metadata TAP serves advertises `authorization_response_iss_parameter_supported: true`, whether allauth or TAP supplies the parameter. | Owner ruling 2026-12-04, D12; accepted absent in step 2; tracked in unified-systems-com/tap#1628. |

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

- **By step: one pre-registered client first, CIMD the standard from step 3.** Step 2 (the thin slice, `req-tap-auth-oauth-phase-order`) uses exactly one admin-registered **public** client per instance, with a loopback redirect URI and read scopes only; every user still consents to it individually (owner ruling 2026-12-04, D11). From step 3, CIMD with a declared vendor-host allowlist and TAP's address guard (both below) is the standard way agents connect, and pre-registration stays for agents that do not support CIMD (owner ruling 2026-12-04, Q35a).
- **CIMD only with a declared host allowlist.** A client identified by an `https` URL is accepted by fetching its metadata document, which is a server-side fetch to an address the requester chose. So CIMD is on only when the install declares the hosts allowed to identify clients; with no list declared, CIMD is off. The declared list is allauth's `IDP_OIDC_CIMD_ALLOWED_HOSTS` with `IDP_OIDC_CIMD_ENABLED` (confirmed in 65.23.0: an exact hostname match, where `*` allows every host). allauth does not recheck the list for a CIMD client already saved, so TAP refuses a saved CIMD client whose host is no longer declared, and retires saved CIMD clients when CIMD is turned off.
- **No private addresses, and no second lookup.** The host must resolve only to global addresses, and the fetch must connect to an address that was checked, either by pinning the connection to the validated address or by verifying the connected peer, so a host that resolves globally when checked and to loopback or private space when fetched (DNS rebinding) is refused. allauth's fetcher (65.23.0) does neither: it checks no address and does not bind resolution to the connection, so TAP supplies both. It refuses redirects and caps the response at 2048 bytes with a 1-second per-socket-operation timeout, which is not a total time cap; TAP relies on those and records them as allauth's, not TAP's, numbers.
- **Admin-registered clients.** An admin registers a client (name, redirect URIs, public or confidential) with a management command; a client may also be declared in the boot profile, so a rebuilt instance gets the same client id. An admin page comes later (owner ruling 2026-12-04, Q34a). An agent configured with that client id uses it.
- **No client by default.** An install registers no client unless an admin registers one or its boot profile declares one (owner ruling 2026-12-04, Q34b).
- **One client per real agent.** A single generic client record shared by several agent products is refused: the consent screen and every record must name the real agent (owner ruling 2026-12-04, Q35b). A registration names one agent product.
- **Dynamic client registration off.** An open registration endpoint lets anyone who can reach the instance create clients, a known abuse path.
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
| req-tap-auth-oauth-clients-7 | None By Default | Proposed | A fresh install with no client declared in its boot profile has no registered client, and an authorization request for any client id is refused. | Owner ruling 2026-12-04, Q34b. |
| req-tap-auth-oauth-clients-8 | No Generic Shared Client | Proposed | Registering or declaring a client that does not name one agent product is refused; the consent screen and the call records show that product's name. | Owner ruling 2026-12-04, Q35b. How a registration names its product is settled with the command. |

---

### Token Middleware
----
RID: `req-tap-auth-oauth-middleware`

Status: `Proposed`

`CallerContextMiddleware` binds the caller from `request.user` before any view runs. Ninja's authentication, including allauth's `TokenAuth`, runs inside the view, after that bind, so the service layer would see an anonymous caller. The token step therefore runs ahead of `CallerContextMiddleware`. Since 2026-12-04 it is not a middleware of its own: it is the CARES receiver gate (`req-tap-cares-receiver-gate`) calling `tap_auth`'s OAuth bearer authenticator, `tap_auth.oauth_bearer` (`req-tap-cares-receiver-authenticators`). The authenticator is `tap_auth`'s; the gate is `tap_cares`'.

#### Implementation

- **Where:** the agent endpoints, which are CARES receivers that name `tap_auth.oauth_bearer` as their authenticator (`/mcp`, served by the planned MCP plugin on `tap_ai`'s registry, and any later agent route). Everywhere else, `/api/` included, a bearer token is ignored and the request is handled exactly as today.
- **Not serving first:** an agent endpoint whose receiver is not serving (inactive, stale, or on a serving layer that lacks a required feature) is treated exactly as an unmounted path, before any authentication: it is not login-wall exempt, so an anonymous request gets the login redirect any unmatched path gets, and an authenticated one gets what an unmatched path gets; the token is not examined.
- **`/api/` is an open item, not a phase 1 route.** An earlier draft also authenticated bearer tokens on `/api/`. The tool bounds, schema validation and one-record-per-call log of `spec-tap-ai-v0.md` apply to registry tools, not to `/api/` routes, and a token's audience was never defined for `/api/`, so admitting it there would widen what a token reaches beyond the bounded, audited surface (AI review of 0ef9423f). Whether any `/api/` route ever accepts a bearer token, under which resource identifier and with which bounds and audit, is decided in the OAuth phase with the resource identifier (`req-tap-auth-oauth-phase-order`). Until then `/api/` is session-only, and its session authentication and CSRF are unchanged.
- **Agent routes are token-only:** on an active agent endpoint, a request without a bearer token is refused, whatever cookies it carries.
- **What the authenticator does with a bearer token:** validate it through allauth's server (the same check `TokenAuth` makes), check its resource against the receiver's own (`req-tap-auth-oauth-audience`), resolve its user and client, and report the token's human as caller (`principal_kind = tap_user`; `req-tap-auth-oauth-delegated-actor`), with the OAuth client as client and the token's scopes. The gate binds `acting_as(<the human>)` around the handler (`req-tap-cares-receiver-gate`, step 4), so the service layer sees the human, and records the client and the scopes as attribution; no new `CallerContext` field carries them (owner ruling 2026-12-05, Q72a). `CallerContextMiddleware` leaves the gate's binding alone on receiver paths. A request is authenticated by its token alone: session cookies are not consulted, so an invalid token never falls back to a cookie. Receiver paths are not subject to CSRF.
- **Refusals:** on an active agent endpoint, an expired, revoked, malformed or wrong-audience bearer token gets `401`, and so does a missing one. Each `401` carries a `WWW-Authenticate` header pointing at the protected-resource metadata (`resource_metadata`, RFC 9728, https://www.rfc-editor.org/rfc/rfc9728) and naming, in `scope=`, the scopes the endpoint's tools need, so a client asks for them at authorization rather than for every supported scope (`req-tap-auth-oauth-scopes`; owner ruling 2026-12-05, Q72a). A token in a query parameter is refused.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-middleware-1 | Caller Bound Before Views | Proposed | On an active agent endpoint, a valid token makes the service layer see the token's human as the actor, not an anonymous caller and not `tap_cares.receiver`, after `CallerContextMiddleware` has run; the client and the token's scopes are on the request's record. | Changed 2026-12-04: bound by the receiver gate. Changed 2026-12-05: the human, not a delegated agent actor, and no scopes on `CallerContext` (owner ruling Q72a). |
| req-tap-auth-oauth-middleware-2 | Scoped Paths Only | Proposed | A valid bearer token on any path outside the agent endpoints (receivers using `tap_auth.oauth_bearer`), `/api/` included, authenticates nothing: an `/api/` request carrying only that token is anonymous. | Changed 2026-12-01: `/api/` removed from the covered paths pending the OAuth-phase open item. Changed 2026-12-04: agent endpoints are receivers. |
| req-tap-auth-oauth-middleware-3 | Typed 401, Not Serving Unmounted | Proposed | On a serving agent endpoint, an expired, revoked, wrong-audience or missing bearer token gets `401` with a `WWW-Authenticate` header naming the resource metadata, and no cookie fallback; a query-parameter token is refused. On one that is not serving, every request, valid token or not, gets a response byte-identical to the same request to an unmounted path, and the token is not examined. | Changed 2026-12-01: agent routes only. Changed 2026-12-04: the not-serving case (round 4 of PR #1619: was `404`). |
| req-tap-auth-oauth-middleware-4 | Session API Unchanged | Proposed | A cookie-authenticated `/api/` request behaves exactly as before, CSRF included, with or without a bearer header; the receiver gate does nothing on paths no receiver owns. | Review finding, PR 1453. Changed 2026-12-01: holds with a bearer header too, since `/api/` ignores it. |

**Note, 2026-12-04 (owner rulings Q24c, Q26a, Q28b):** agent endpoints are receivers; the token step is the receiver gate with `tap_auth.oauth_bearer` (`tap_cares/specs/spec-tap-cares-receiver.md`).

---

### Scopes Are Capabilities
----
RID: `req-tap-auth-oauth-scopes`

Status: `Proposed`

#### Implementation

- **Scope strings are TAP capability names** (`grid.read`, `grid.discover`, `plugins.read`), so the consent screen and the policy speak the same vocabulary.
- **Effective permission** on every tool call is the human's live capabilities intersected with the token's scopes, gated by the human's `ai.delegate`, enforced by the server (owner ruling 2026-12-05, Q72a). This is what the MCP authorization specification (https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and OAuth delegation practice describe: the user's permissions, intersected with the client's policy and the token's scopes. The client's policy is the receiver's bound tool list (`req-tap-cares-receiver-mcp`).
- **Checked once, at the top of each tool call, not per operation.** The intersection is checked once, in `tap_ai.registry.call`, before the tool runs: the human (bound by the receiver gate, `req-tap-auth-oauth-delegated-actor`) must hold every capability in the tool's declared set and `ai.delegate`, and the token's scopes must include every capability in that set. The set is the full set of capabilities the tool needs, not one entry capability (`req-tap-ai-tool-capabilities`): `grid.history.timeline` declares both `grid.read_history` and `grid.read`, because `tap_grid.history.timeline` requires both (#1711 review, Codex 1; owner ruling 2026-12-05, Q72a). The scopes reach the registry as a parameter of `tap_ai.registry.call` (beside its existing `delegator` and `client` parameters), not as a new `CallerContext` field, because `tap_auth/enforcement.py`'s `_resolve_caller_context` rebuilds a context from `user` and `batch_id` only, so a new field would be dropped at the first rebuilt context. The tool then proceeds; its own service calls and batches are authorized as the human at their tops, and nothing intersects scopes inside `policy.can` or its backstop. Owner constraints hold: permissions are checked once at the top of a batch or call (PR #1695's per-check intersection in policy was rejected), no bespoke policy machinery, existing patterns reused. A capability the human loses after consenting is refused on the next call, since the human's capabilities are looked up live.
- **Nested calls stay inside the checked set** (#1711 review, Codex 1; owner ruling 2026-12-05, Q72a, and the owner's 2026-12-05 direction to check permissions once at the top). Because a tool declares every capability it needs, a service call or batch the tool makes never needs a capability the top check did not cover, so the token's scopes bound the whole call, not only its entry, without a check per operation. No nested check intersects scopes. Nested calls run with the human's live permissions, which hold every capability in the checked set (and may hold more); they are authorized at their own tops as the human, as any caller's are. This is the accepted model: the human is the outer bound on everything a call does (Q72a), and the token's scopes bound which tools, with their declared sets, are admitted. A tool whose code needs a capability its declaration omits is a declaration defect, found by `req-tap-ai-tool-capabilities-2`'s test, not caught at run time; the residual risk is the same class as a plugin tool's own code (`req-tap-cares-receiver-mcp`, Q39b).
- **A denied call** is answered by the disclosure rule of `req-tap-ai-mcp` (*One disclosure set*; #1711 review, Codex 2). A tool whose full declared set the human holds, but some of which the token's scopes omit, is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="<the missing scopes>"` (space-separated, RFC 6750 §3), the step-up signal of RFC 6750 §3.1 (https://www.rfc-editor.org/rfc/rfc6750#section-3.1) that the MCP authorization specification adopts; the tool error names the same capabilities. That is the one named answer for a tool the caller cannot list: step-up needs it, and it discloses nothing beyond the human's own rights, since the human already holds every capability it names. A tool any of whose capabilities the human lacks is, through `/mcp`, answered exactly as an unknown tool is (`unknown_tool`, its name not in `known`), since no new scope would help and naming it would disclose a tool the human cannot use. A human without `ai.delegate` is refused every call `capability_denied` naming `ai.delegate` before the tool name is resolved, and lists no tools.
- **Phase 1 offers read capabilities only.** A client asking for a write capability is refused at authorization while `req-ai-readonly-v0` stands.
- **Default scopes set explicitly.** Since django-allauth 65.23.0, a CIMD or dynamically registered client that names no scope gets every supported scope (*Prior Art*). TAP therefore sets allauth's default-scope settings explicitly, never relying on the library's default: a client that names no scope is granted exactly the declared default set, a subset of the read scopes, never every supported scope. The values are set with the owner when built; none is chosen here.
- **Only read scopes advertised.** `scopes_supported` in the protected-resource metadata and the server metadata lists only the read capability scopes phase 1 offers (`grid.read`, `grid.discover`, `plugins.read`, `grid.read_history`, as the listed tools need), never a write capability.
- **The challenge names the scope.** The `401` challenge on an agent endpoint carries `scope=` with the scopes its tools need (`req-tap-auth-oauth-middleware`), as the MCP authorization specification asks, so a client requests a narrow set.
- **Per-grant downscoping is Phase B.** Narrowing a grant below the human's capabilities by data dimension, per grant, is tracked as unified-systems-com/tap#1710 under the dimensional-permissions epic unified-systems-com/tap#1704; it is not built here. Tokens are audience-bound by resource indicators (RFC 8707, https://www.rfc-editor.org/rfc/rfc8707; `req-tap-auth-oauth-audience`). Token exchange (RFC 8693, https://www.rfc-editor.org/rfc/rfc8693) is for chains only, a call that must reach another service on the human's behalf, and no phase 1 call does; TAP never forwards a token.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-scopes-1 | Intersection Enforced | Proposed | A token scoped to `grid.read` held by a user without `grid.read` is denied; a user's capability removed after consent is denied to the token. | Changed 2026-12-05: checked once at the top of each tool call (owner ruling Q72a). |
| req-tap-auth-oauth-scopes-2 | Named Denial | Proposed | A call to a tool whose declared capabilities the human all holds, needing one outside the token's scopes, returns `insufficient_scope` naming it; a tool needing a capability the human lacks is answered through `/mcp` as an unknown tool. | Changed 2026-12-05: the step-up answer is for a tool the human holds only (#1711 review, Codex 2; `req-tap-ai-mcp-7`). |
| req-tap-auth-oauth-scopes-3 | Read Scopes Only | Proposed | An authorization request for a write capability is refused in phase 1. | |
| req-tap-auth-oauth-scopes-4 | Once Per Call, By Parameter | Proposed | Through `/mcp`, the capability, scope and `ai.delegate` checks for a tool call run once, in `tap_ai.registry.call`, before the tool runs, with the scopes passed as a parameter of `call`; `CallerContext` gains no scopes field, and `tap_auth.policy` intersects no scopes on any check. | Owner ruling 2026-12-05, Q72a. |
| req-tap-auth-oauth-scopes-5 | Step-Up Is 403 | Proposed | A call to a listed tool whose whole declared capability set the human holds, but which the token's scopes do not all cover, is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope"` and `scope=` naming the missing scopes; the tool does not run. A call to a tool any of whose capabilities the human lacks is answered as an unknown tool (`unknown_tool`) instead, under the one disclosure rule (`-2`; `req-tap-ai-mcp-7`), whatever the token's scopes. | Owner ruling 2026-12-05, Q72a. RFC 6750 §3.1; the MCP authorization specification 2026-07-28. Aligned with the disclosure rule 2026-12-05 (tap#1718, point 4). A receiver other than `/mcp` that authenticates by bearer token has no scope rule specified yet; one is specified with the first such receiver (tap#1718, point 7). |
| req-tap-auth-oauth-scopes-6 | Default Scopes Explicit | Proposed | allauth's default-scope settings are set explicitly; a CIMD client that names no scope is granted exactly the declared default set, never every supported scope, and the server does not start with them unset. | Owner ruling 2026-12-05, Q72a. allauth 65.23.0 grants every supported scope to a client naming none. |
| req-tap-auth-oauth-scopes-7 | Only Read Scopes Advertised | Proposed | `scopes_supported` in the protected-resource metadata and the server metadata lists only read capability scopes; no write capability appears. | Owner ruling 2026-12-05, Q72a. RFC 9728. |
| req-tap-auth-oauth-scopes-8 | Challenge Names The Scope | Proposed | The `401` an agent endpoint answers to a request without a valid token carries `scope=` naming the scopes its tools need, beside `resource_metadata`. | Owner ruling 2026-12-05, Q72a. The MCP authorization specification 2026-07-28. |
| req-tap-auth-oauth-scopes-9 | Whole Declared Set Checked | Proposed | With a human holding `grid.read_history` and `grid.read` and a token scoped to `grid.read_history` only, a `grid.history.timeline` call is answered `403 insufficient_scope` with `scope="grid.read"` and the tool does not run; with the token scoped to both it runs, and no capability checked inside it is outside the set checked at the top. | #1711 review, Codex 1. Owner ruling 2026-12-05, Q72a; check-at-the-top direction 2026-12-05. `req-tap-ai-tool-capabilities`. |

---

### Audience-Bound Tokens
----
RID: `req-tap-auth-oauth-audience`

Status: `Proposed`

#### Implementation

- **Resource indicators.** A token is issued for this instance's `/mcp` endpoint, named as its resource, and its stored resources are checked on every call. allauth's check lives only in its Ninja and DRF classes, matches by URL prefix, and passes a token that has no resource, so TAP's middleware makes the check itself and refuses a token with no resource (inventory 2026-12-04).
- **The concrete identifier is settled in the OAuth phase** (owner ruling 2026-12-01, Q119c): the exact resource URI for `/mcp` (scheme, origin, path, trailing slash, which 65.21.1 began accepting), what the protected-resource metadata advertises, and whether any later agent route shares it or has its own. This spec says only that there is one and that a token is refused outside it.
- **Refused elsewhere.** A token presented to a resource it was not issued for is refused with `401`, so a token leaked from one instance or endpoint cannot be replayed at another.
- **Unverified:** whether the targeted MCP clients send resource indicators is not documented; the thin-slice step of the OAuth phase confirms it against a real client, and if one does not, the instance binds the token to `/mcp` at issue.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-audience-1 | Bound At Issue | Proposed | Every issued access token carries this instance's `/mcp` resource identifier as its resource. | Changed 2026-12-01 (Q119c): was "agent endpoints"; the identifier itself is fixed in the OAuth phase. |
| req-tap-auth-oauth-audience-2 | Refused Elsewhere | Proposed | A token presented outside its resources is refused with `401`. | |

---

### Delegated Agent Actor
----
RID: `req-tap-auth-oauth-delegated-actor`

Status: `Proposed`

This specifies the delegation `req-tap-auth-ai-placeholder` reserved. That placeholder pictured a delegated AI actor that is not the human user, carries explicit on-behalf-of context, and never exceeds the delegating user. Owner ruling 2026-12-05, Q72a, settles it more simply for receiver calls: the call runs as the human (the identity delegation `acting_as` is kept for, `req-tap-auth-actor-model`), the on-behalf-of context (the client and the token's scopes) is carried as attribution, and it never exceeds the human because the human is the actor.

#### Implementation

- **Bind the human** (owner ruling 2026-12-05, Q72a; replaces the earlier design of a `program` actor built per call from the token). The OAuth bearer authenticator reports the token's human as the caller, and the receiver gate binds `acting_as(<the human>)` around the handler (`req-tap-cares-receiver-gate`, step 4; `req-tap-cares-receiver-actor`), so every service call and batch in the request is authorized as the human, at its top, with the human's live capabilities. There is no agent actor, stored or built per call, and the shared `tap_cares.receiver` actor is not the caller. It reuses what exists: `acting_as` and the ordinary policy, with no new `CallerContext` field.
- **Carry the client and scopes as attribution.** The OAuth client and the token's scopes go on the request's reception record and the `tap_ai` call record (`req-tap-ai-audit`), and on any batch the request writes, beside the human.
- **Intersect once at the top of each tool call.** User capability ∩ token scope ∩ `ai.delegate` is checked once at the top of each tool call, over the full capability set the tool declares (`req-tap-ai-tool-capabilities`; #1711 review), by passing the scopes as a parameter to `tap_ai.registry.call` (`req-tap-auth-oauth-scopes`), never as a new `CallerContext` field: `tap_auth/enforcement.py`'s `_resolve_caller_context` rebuilds the context from `user` and `batch_id` only, so a new field would be dropped. The call can never pass a check the human would fail, because the human is the actor.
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
| req-tap-auth-oauth-delegated-actor-5 | Runs As The Human | Proposed | Through a receiver using `tap_auth.oauth_bearer`, a valid token's call runs with the token's human bound by `acting_as`: a grid read in it is authorized as the human, a human lacking `grid.read` is refused it although `tap_cares.receiver` holds it, and grid history attributes any write to the human. | Owner ruling 2026-12-05, Q72a. |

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
  - *Delegated execution context.* Partly settled by owner ruling 2026-12-05, Q72a: the call runs as the human, bound by `acting_as`, so nested service calls see the human, and the client and scopes are attribution (`req-tap-auth-oauth-delegated-actor`). Still open: how the human, the client and the scopes carry through nested service calls' records; whether and how they cross a worker boundary (a task enqueued during a delegated call); what concurrent calls on one token share; and how revocation, or loss of `ai.delegate`, reaches a call already in flight.
  - *The `/mcp` resource identifier* (`req-tap-auth-oauth-audience`), and whether any `/api/` route ever accepts a bearer token, under what identifier and with what bounds and audit (`req-tap-auth-oauth-middleware`).
  - *Refresh-token family revocation* (`req-tap-auth-oauth-grants`): what counts as replay evidence, how rotation is made atomic, and whether a family is one grant or the user and client pair.
  - *CIMD fetch binding* (`req-tap-auth-oauth-clients`): whether the upgraded fetcher binds resolution to connection, or TAP must.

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
- **`specs/spec-ai-integration.md`** — `req-ai-readonly-v0`, which keeps phase 1 read only.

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
