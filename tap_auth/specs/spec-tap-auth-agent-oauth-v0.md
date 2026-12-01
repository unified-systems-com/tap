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
| 3. | Narrow By Construction | A token's scopes are capability names, intersected with the user's capabilities at every call. |
| 4. | Both Parties Visible | A token call runs as a delegated agent actor that records the agent, the client and the human. |
| 5. | Bound To This Instance | A token is audience-bound to this instance's agent endpoints and refused elsewhere. |
| 6. | Revocable | A user sees and revokes what they authorized; deactivation kills every token. |

## Prior Art

- **OAuth 2.1 and the MCP authorization specification** — authorization code with PKCE for public clients, refresh token rotation, protected-resource metadata (RFC 9728) for discovery, resource indicators (RFC 8707) for audience binding, and Client ID Metadata Documents (CIMD) or dynamic registration (RFC 7591) for client registration.
- **django-allauth `allauth.idp.oidc`** — read in the stack's installed 65.20.1 on 2026-11-30: it supports the authorization code (with `code_challenge`), device code, refresh token (rotated by default) and client credentials grants; token introspection and revocation; dynamic client registration and CIMD (both off by default); resource indicators; tokens stored as hashes; and a Ninja `TokenAuth` class. Its token types are initial access, access, refresh and authorization code only, tokens are minted only inside a grant (`save_bearer_token`), and `validate_bearer_token` refuses a token with no client.
- **GitHub's fine-grained tokens and OAuth apps** — a user-visible list of authorized applications with per-application revoke.
- **Claude Code's MCP client** (its MCP documentation, read 2026-11-30) — on a 401 it discovers the authorization server through RFC 9728, then RFC 8414 or `WWW-Authenticate`; it registers by dynamic registration, CIMD or a pre-registered client id; it stores and refreshes tokens itself. Its documentation does not state whether it sends PKCE or resource indicators.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-auth-oauth-server | [TAP As Authorization Server](#tap-as-authorization-server) | Proposed | `allauth.idp.oidc` enabled; issuer is the instance's canonical origin; signing key an install secret; FIPS confirmed before enabling |
| req-tap-auth-oauth-grants | [Grants](#grants) | Proposed | Authorization code with PKCE (S256) and refresh with rotation; client credentials, implicit and password grants off |
| req-tap-auth-oauth-clients | [Client Registration](#client-registration) | Proposed | CIMD or admin-registered clients; dynamic registration off |
| req-tap-auth-oauth-middleware | [Token Middleware](#token-middleware) | Proposed | One middleware ahead of `CallerContextMiddleware`, on `/api/` (session auth unchanged without a bearer header) and `tap_ai`'s token-only agent endpoints; Ninja auth runs too late |
| req-tap-auth-oauth-scopes | [Scopes Are Capabilities](#scopes-are-capabilities) | Proposed | Scope strings are capability names; effective permission is scopes intersected with the user's capabilities, enforced in policy |
| req-tap-auth-oauth-audience | [Audience-Bound Tokens](#audience-bound-tokens) | Proposed | Tokens bound to this instance's agent endpoints through resource indicators; refused outside them |
| req-tap-auth-oauth-delegated-actor | [Delegated Agent Actor](#delegated-agent-actor) | Proposed | A token call runs as a delegated program actor that records the agent, the client and the human, and never exceeds the human |
| req-tap-auth-oauth-agent-role | [Agent Reader Role](#agent-reader-role) | Proposed | A new human-assignable role holding `grid.read`, `grid.discover`, `plugins.read` and `ai.delegate`; the viewer role is unchanged |
| req-tap-auth-oauth-login-wall | [Machine Endpoints Answer Machines](#machine-endpoints-answer-machines) | Proposed | Discovery, token, JWKS and revocation endpoints and agent endpoints are exempt from the login wall and answer with JSON or 401 |
| req-tap-auth-oauth-revoke | [See And Revoke](#see-and-revoke) | Proposed | A page listing a user's authorized clients with revoke; admins revoke for anyone; deactivation revokes everything |
| req-tap-auth-oauth-lifetimes | [Lifetimes Measured, Not Defaulted](#lifetimes-measured-not-defaulted) | Proposed | Access and refresh token lifetimes are required settings with no default; the server stays off until both are set |

---

### TAP As Authorization Server
----
RID: `req-tap-auth-oauth-server`

Status: `Proposed`

TAP issues tokens to agents through `allauth.idp.oidc`, configured by `tap_auth` like the rest of allauth (`req-tap-auth-allauth-surface`).

#### Implementation

- **Enabled per install,** as an explicit boot-profile setting; an install that does not declare it has no authorization server and no agent endpoints.
- **The issuer** is the instance's single canonical public origin, the same origin passkeys are bound to (`TAP_PASSKEY_ORIGIN`), so a user logs in at the authorize step on the origin their passkey works on.
- **The signing key** for ID tokens is an install secret resolved through the runtime secrets resolver, never in code or settings files; rotation uses allauth's list of private keys.
- **Access tokens are opaque** (allauth's default), checked against the stored hash, so revocation takes effect on the next call.
- **The route surface** grows by allauth's idp routes; `req-tap-auth-allauth-surface`'s disposition table and route inventory are amended to list them, each with its disposition, and `assert_allauth_apps_accounted()` (which today fails closed on any unmounted allauth sub-app) learns `allauth.idp.oidc` as accounted, installed only when the server is enabled.
- **FIPS first.** Before the server is enabled on any instance, its signing and hashing are confirmed under `TAP_FIPS=1`: ID tokens signed with an approved algorithm and key size, and token hashing on an approved digest. This was not run when the spec was written.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-server-1 | Off Unless Declared | Proposed | Without the boot-profile setting, no idp route resolves and no agent endpoint answers. | |
| req-tap-auth-oauth-server-2 | One Issuer | Proposed | The discovery documents name the canonical origin as issuer, and it equals the passkey origin on an install that has passkeys. | |
| req-tap-auth-oauth-server-3 | FIPS Confirmed | Proposed | Under `TAP_FIPS=1`, a full authorization code flow completes and ID tokens verify with an approved algorithm. | Unverified when written. |
| req-tap-auth-oauth-server-4 | Route Inventory Updated | Proposed | The allauth route-inventory test lists every idp route the server mounts. | |

---

### Grants
----
RID: `req-tap-auth-oauth-grants`

Status: `Proposed`

#### Implementation

- **Authorization code with PKCE** is the only way to obtain a token. PKCE is required for every client, with the `S256` method only.
- **Refresh tokens** are issued with the access token and rotated on every use.
- **Replay revokes the family.** Presenting a refresh token that has already been rotated revokes every access and refresh token of that grant (the user and client pair), so a thief who refreshed first loses the stolen successor when the real client next refreshes. allauth rotates but a read of its `validate_refresh_token` found no lineage tracking, so TAP adds this; the build confirms against the installed version.
- **Off:** client credentials (its tokens carry no user, and every TAP call needs a named one), implicit and resource-owner password.
- **Device code is off in phase 1.** It would let an agent on a machine without a browser log in, but whether the MCP clients TAP targets use it is unconfirmed; it is a backlog item with that reason.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-grants-1 | PKCE Required | Proposed | An authorization request without a `S256` code challenge is refused; a token request with a wrong verifier is refused. | |
| req-tap-auth-oauth-grants-2 | Refresh Rotates | Proposed | Using a refresh token returns a new one, and the old one is refused afterwards. | |
| req-tap-auth-oauth-grants-4 | Replay Revokes The Family | Proposed | Attacker first: refresh token A yields B; when A is then replayed, A fails and B and every access token of that grant are revoked. | Review finding, PR 1453. |
| req-tap-auth-oauth-grants-3 | Other Grants Off | Proposed | Client credentials, implicit, password and device code requests are refused. | |

---

### Client Registration
----
RID: `req-tap-auth-oauth-clients`

Status: `Proposed`

An agent is an OAuth client. TAP learns about it in one of two ways, and neither is an open registration endpoint.

#### Implementation

- **CIMD only with a declared host allowlist.** A client identified by an `https` URL is accepted by fetching its metadata document, which is a server-side fetch to an address the requester chose. So CIMD is on only when the install declares the hosts allowed to identify clients; with no list declared, CIMD is off. allauth's `is_cimd_url_allowed` accepts every structurally valid URL by default, so TAP's adapter overrides it with the declared list.
- **No private addresses.** The adapter also refuses a host that resolves to a loopback, private, link-local or otherwise non-global address, checked at fetch time. allauth's fetcher already refuses redirects and caps the response size and fetch time (its constants, read in 65.20.1); TAP relies on those and records them as allauth's, not TAP's, numbers.
- **Admin-registered clients.** An admin registers a client (name, redirect URIs, public or confidential) through the admin or a management command; an agent configured with that client id uses it.
- **Dynamic client registration off.** An open registration endpoint lets anyone who can reach the instance create clients, a known abuse path.
- **Consent always shown** for CIMD clients: the consent screen names the client, its host and the capabilities it asks for.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-clients-1 | CIMD Accepted | Proposed | A client whose id is an `https` metadata URL on a declared host completes the authorization code flow. | |
| req-tap-auth-oauth-clients-4 | CIMD Fetch Constrained | Proposed | With no host list declared CIMD is refused; a client id on an undeclared host, or on a host resolving to `127.0.0.1`, an RFC 1918 or a link-local address, is refused before any fetch; a redirect is not followed. | Review finding, PR 1453. |
| req-tap-auth-oauth-clients-2 | Registration Closed | Proposed | The dynamic registration endpoint does not exist or refuses every request. | |
| req-tap-auth-oauth-clients-3 | Consent Names The Client | Proposed | The consent screen shows the client's name, host and requested capabilities, and no CIMD client skips it. | |

---

### Token Middleware
----
RID: `req-tap-auth-oauth-middleware`

Status: `Proposed`

`CallerContextMiddleware` binds the caller from `request.user` before any view runs. Ninja's authentication, including allauth's `TokenAuth`, runs inside the view, after that bind, so the service layer would see an anonymous caller. The token step is therefore middleware of its own, placed ahead of `CallerContextMiddleware`.

#### Implementation

- **Where:** `/api/` and `tap_ai`'s agent endpoints (`/mcp`, and any later agent route). Everywhere else a bearer token is ignored.
- **Two kinds of route.** `/api/` is shared: a request **without** an `Authorization: Bearer` header keeps today's session authentication and CSRF unchanged, so the UI's own API calls keep working. Agent routes are token-only: a request without a bearer token is refused there, whatever cookies it carries.
- **What it does with a bearer token:** validate it through allauth's server (the same check `TokenAuth` makes), resolve its user and client, build the delegated agent actor (`req-tap-auth-oauth-delegated-actor`), and set it as `request.user` with the token's scopes attached. A request carrying a bearer token is authenticated by that token alone: session cookies are not consulted, so an invalid token never falls back to a cookie. Bearer requests are not subject to CSRF.
- **Refusals:** an expired, revoked, malformed or wrong-audience bearer token gets `401` on any covered route; a missing token gets `401` on an agent route. Each `401` carries a `WWW-Authenticate` header pointing at the protected-resource metadata. A token in a query parameter is refused.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-middleware-1 | Caller Bound Before Views | Proposed | On an agent endpoint, a valid token makes the service layer see the delegated agent actor, not an anonymous caller. | |
| req-tap-auth-oauth-middleware-2 | Scoped Paths Only | Proposed | A bearer token on a path outside `/api/` and the agent endpoints authenticates nothing. | |
| req-tap-auth-oauth-middleware-3 | Typed 401 | Proposed | On any covered route, an expired, revoked or wrong-audience bearer token gets `401` with a `WWW-Authenticate` header naming the resource metadata, and no cookie fallback; on an agent route, a missing token gets the same; a query-parameter token is refused. | |
| req-tap-auth-oauth-middleware-4 | Session API Unchanged | Proposed | A cookie-authenticated `/api/` request with no bearer header behaves exactly as before, CSRF included. | Review finding, PR 1453. |

---

### Scopes Are Capabilities
----
RID: `req-tap-auth-oauth-scopes`

Status: `Proposed`

#### Implementation

- **Scope strings are TAP capability names** (`grid.read`, `grid.discover`, `plugins.read`), so the consent screen and the policy speak the same vocabulary.
- **Effective permission** on every call is the token's scopes intersected with the user's current capabilities, enforced inside `policy.can` and its backstop (`req-tap-auth-policy`). A capability the user loses after consenting is lost to the token at once.
- **A denied call** returns `insufficient_scope` naming the missing capability, the step-up pattern MCP describes.
- **Phase 1 offers read capabilities only.** A client asking for a write capability is refused at authorization while `req-ai-readonly-v0` stands.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-scopes-1 | Intersection Enforced | Proposed | A token scoped to `grid.read` held by a user without `grid.read` is denied; a user's capability removed after consent is denied to the token. | |
| req-tap-auth-oauth-scopes-2 | Named Denial | Proposed | A call needing a capability outside the token's scopes returns `insufficient_scope` naming it. | |
| req-tap-auth-oauth-scopes-3 | Read Scopes Only | Proposed | An authorization request for a write capability is refused in phase 1. | |

---

### Audience-Bound Tokens
----
RID: `req-tap-auth-oauth-audience`

Status: `Proposed`

#### Implementation

- **Resource indicators.** A token is issued for this instance's agent endpoints, named as resources, and its stored resources are checked on every call, as allauth's resource check does.
- **Refused elsewhere.** A token presented to a resource it was not issued for is refused with `401`, so a token leaked from one instance or endpoint cannot be replayed at another.
- **Unverified:** whether the targeted MCP clients send resource indicators is not documented; the build confirms it against a real client, and if one does not, the instance binds the token to its agent endpoints at issue.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-audience-1 | Bound At Issue | Proposed | Every issued access token carries this instance's agent endpoints as its resources. | |
| req-tap-auth-oauth-audience-2 | Refused Elsewhere | Proposed | A token presented outside its resources is refused with `401`. | |

---

### Delegated Agent Actor
----
RID: `req-tap-auth-oauth-delegated-actor`

Status: `Proposed`

This specifies the delegation `req-tap-auth-ai-placeholder` reserved: a delegated AI actor is not the human user, carries explicit on-behalf-of context, and never exceeds the delegating user.

#### Implementation

- **The actor** is a `program` actor built per call from the token: it carries the human user it acts for, the OAuth client, and the token's scopes. It is not a stored user row per agent.
- **Authorization** is the human's capabilities intersected with the token's scopes (`req-tap-auth-oauth-scopes`); the actor can never hold a capability the human lacks.
- **Attribution.** `CallerContext` exposes both the actor and the human; logs record both and the client (`req-tap-auth-logging`); a phase 2 write would record both on its batch.
- **Gate.** Delegation requires the human to hold `ai.delegate`, checked at consent and again on every delegated call and every refresh, separately from the token's scopes. Removing `ai.delegate` from a user stops their existing tokens at the next call even if their read capabilities remain.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-delegated-actor-1 | Both Recorded | Proposed | A token call's `CallerContext` and log records carry the human, the client and the agent actor. | |
| req-tap-auth-oauth-delegated-actor-2 | Never Exceeds The Human | Proposed | No combination of scopes lets a token call pass a check the human would fail. | |
| req-tap-auth-oauth-delegated-actor-3 | Delegation Gated | Proposed | A user without `ai.delegate` cannot complete consent; removing `ai.delegate` after consent makes the user's existing tokens fail on the next call and the next refresh. | Review finding, PR 1453. |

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

- **Exempt:** the authorization server and protected-resource discovery documents, the token, JWKS, revocation and introspection endpoints (introspection stays off unless an install turns it on), and `tap_ai`'s agent endpoints.
- **Answers:** discovery and JWKS return JSON to anyone; token and revocation follow OAuth's error format; an agent endpoint without a valid token returns `401` with `WWW-Authenticate`, never a redirect.
- **Not exempt:** the authorize and consent pages, which are where the user logs in.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-login-wall-1 | No Redirects For Machines | Proposed | Anonymous requests to each exempt endpoint get JSON or `401`, never a redirect to login. | |
| req-tap-auth-oauth-login-wall-2 | Authorize Behind The Wall | Proposed | An anonymous authorize request redirects to the login page and returns to the authorize request after login. | |

---

### See And Revoke
----
RID: `req-tap-auth-oauth-revoke`

Status: `Proposed`

Logging out of an agent clears its copy of the token but does not revoke it at TAP. The user needs a place to see and revoke what they authorized.

#### Implementation

- **A page** under `/auth/` lists the signed-in user's authorized clients with their capabilities, first and last use, and a revoke action that revokes every token for that client.
- **Admins** can list and revoke any user's clients, capability-gated and audited like session invalidation (`req-tap-auth-sessions`).
- **Deactivation** of a user revokes all of their tokens (`req-tap-auth-deactivation`).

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

allauth defaults access tokens to an hour and refresh tokens to never expiring. Those are allauth's numbers, not TAP's, and no limit is set here without the owner's approval.

#### Implementation

- **Access token lifetime and refresh token lifetime** are required settings with no TAP default; the server refuses to enable while either is unset, naming it.
- **The values** are brought to the owner with their trade-off stated: a shorter access lifetime narrows a leaked token's window at the cost of more refreshes; a refresh lifetime decides how often a user logs in again.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-auth-oauth-lifetimes-1 | No Silent Defaults | Proposed | With either lifetime unset, enabling the server fails and names the missing setting. | |

---

## Backlog

- **Personal access tokens.** Deferred until a non-interactive caller such as CI needs one. allauth has no personal-token type and no public way to mint a token outside a grant, so when they come they are a small `tap_auth` model of their own (hashed, prefixed for leak scanning, expiring, scoped), checked by the same middleware.
- **Device code grant**, for agents on machines without a browser, once a targeted client is confirmed to use it.
- **An external identity provider as authorization server** (Keycloak, Okta, Entra), with TAP validating its tokens in the same middleware, for enterprises that require it.

## Relationship To Other Specs

- **`spec-tap-auth-v0.md`** — the actor model, capabilities, policy, allauth surface and the AI placeholder this spec fulfils.
- **`spec-tap-auth-passkey-v0.md`** — the passkey login that is the authorize step on a passkey-only instance, and the origin the issuer must match.
- **`tap_ai/specs/spec-tap-ai-v0.md`** — the tools a token reaches and the adapters that carry them.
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
