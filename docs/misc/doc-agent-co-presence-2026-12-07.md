---
spec: ../../tap_auth/specs/spec-tap-auth-agent-oauth-v0.md
audience: [developer, llm]
covers:
  - ../../tap_auth/specs/spec-tap-auth-agent-oauth-v0.md
  - ../../specs/spec-ai-integration.md
  - req-tap-auth-oauth-delegated-actor
  - req-ai-readonly-v0
update-triggers:
  - George accepts or changes a decision in "Decisions this needs"; this doc becomes the plan skeleton
  - req-ai-readonly-v0 is relaxed, or tap_ai registers its first non-read tool class
  - The web UI gains a server push (SSE or WebSockets); the polling design in section 4 is revisited
  - Bearer credentials are proposed for any page route; this doc's first rule is re-argued, not bypassed
---

# Agent co-presence: an agent working alongside a user in the web UI

**Status: DESIGN ONLY (2026-12-07). Nothing here is built or scheduled.** Owner ruling Q23, relayed by
atc: *"Auth q23 agreed. Put it in docs/misc".* Written by tap-auth with mcp-build (tap_ai / MCP side).

## The idea, and the rule it starts from

George asked whether the OAuth token Claude Code gets could also work on TAP's web UI, so an agent could
open pages and coordinate with a user who is on them. The answer (Q23, accepted):

**OAuth bearer tokens stay off the web UI.** A token is accepted only on API mounts that register the
`oauth_bearer` kind (`tap_auth.route_credentials`), and every page route stays session-only: cookies,
CSRF, passkey or SSO sign-in. Nobody registers a page route for bearer, not even as a shortcut. The reasons:

- The pages are built for a person in a browser: HTMX fragments, forms, CSRF tokens, step-up and sign-in
  redirects. An agent driving them is scraping, and it breaks whenever a template changes.
- Every view would have to be re-proved under a delegated, scope-limited caller. The API was designed for
  that; the UI never was.
- The audit would blur, because a page view by "George's agent" reads as a page view by George.
- Tokens for APIs and cookies for the browser app is the standard split (RFC 6750).

What makes the idea interesting is not the agent seeing pixels. It's **the agent and the person seeing
the same thing**. That needs two small, explicit surfaces, which this note designs.

## 1. What the user is looking at: a read tool

**A presence read tool** (name George's, e.g. `web.presence.current`): "what is my person looking at right now?" It's an ordinary `tap_ai` read tool: `ToolClass.READ`, a declared capability set, described schemas, a projection, the output backstop, and one `tap_ai.tool_call` record (mcp-build).

- **What it returns:** for the calling agent's own human, the most recent *published* context of each open
  page: the page's route name, the entity or Search in view, the selected rows or nodes (all as ids), the
  names of the fields its active filters use, and when it was published. Never a page title, a filter
  value or a search term: those can carry record names and field values, so they're grid data. The agent
  reads everything else through the ordinary grid tools, under its own scopes, so a token holding only
  the presence capability learns ids and nothing more (PR #1849 review).
- **Who publishes:** the page does, from the browser. Whenever its view state changes (navigation,
  selection, filter), it sends that state to a small session-authenticated endpoint, debounced. Pages opt
  in one at a time: a page that doesn't declare what it can publish publishes nothing, rather than
  something inferred.
- **The person's switch:** each page shows when it's sharing with an agent, with one control to stop.
  Sharing is off until the person turns it on for that browser session. Nothing is shared silently.
  Stopping deletes what that session already published, at once: the next presence call returns nothing
  from it, not the last snapshot.
- **Storage:** per person, never in the grid: no history, no GRIFT, not in search. It lives as long as the
  browser session that published it, with no separate timer (no invented limit; a cap, if ever needed,
  goes to George with measurements).
- **Isolation:** an agent sees only its own human's context. The tool takes no user argument; the human
  is the token's.

## 2. The agent suggests, the person decides: a suggestion channel

**A suggest tool** (name George's, e.g. `web.suggest`), plus a **suggestion-status read tool**: the agent proposes, the page shows it, and the agent learns the outcome by reading its status.

- **What a suggestion is:** one of a closed set of kinds, each rendered by the page, never by the agent:
  - *navigate*: open a route or entity (a link the person can follow);
  - *highlight*: mark rows or nodes already on the person's page;
  - *note*: plain text, rendered escaped (never markup or script). No URLs outside the instance in any kind.
- **What it is not:** the agent never acts on the page. It can't click, submit, change filters, or run
  anything in the person's session. A suggestion does nothing until the person accepts it, and accepting
  a *navigate* is the person's own navigation, under their own session and capabilities.
- **Delivery:** the page polls its own session-authenticated endpoint (HTMX `every Ns`; TAP has no server
  push today). The agent sees each suggestion's state (pending, accepted, dismissed, expired) by
  re-reading it, so phase 1 needs no server push to the agent either.
- **Lifetime and volume:** a suggestion lives as long as the page session that can show it. Whether a new
  suggestion replaces the agent's pending one is a design choice for George; no count cap is invented
  (mcp-build).
- **Synchronous:** all three tools act at call time, with nothing queued (the scope ceiling doesn't follow
  queued work, tap#1804).
- **Re-authorized at use:** accepting a *navigate* opens the target as the person, so a target they can't
  open shows them their normal refusal.

## 3. Delegation, scopes and audit

- **Delegation:** all three tools (presence read, suggest, suggestion-status read) need the token's human to hold `ai.delegate`, like every bearer call
  (req-tap-auth-oauth-delegated-actor-3). The person who sees the suggestion is always that human,
  never another user.
- **Scopes:** two new capabilities, so a token gets them only when its client was registered with them
  (`register_oauth_client --scope`) and the human consented:
  - one to read one's own human's published page context (e.g. `web.presence.read`);
  - one to propose to one's own human's open pages, and read those proposals' status (e.g. `web.suggest`).
  The names are George's. Both must be grantable as token scopes: each joins `tool_scopes()` as soon as
  its tool is registered, so `register_oauth_client --scope` and consent can carry it. The suggest tool,
  if it becomes a new class, gets the same once-per-call scope-ceiling check as a read tool (mcp-build).
  Neither grants grid access. Anything the agent then reads still needs its grid scopes, under the
  existing scope ceiling.
- **Audit:** each call of each of the three tools is one `tap_ai.tool_call` record (adapter `mcp`), naming
  the delegated actor and the OAuth client. It holds sizes and identities only (`tap_ai/audit.py`,
  `CallRecord`). Under req-tap-ai-audit-2 the suggestion's text or target never goes in it, nor a hash of
  the input. The link to the person's response uses the identity the record already has: the stored
  suggestion keeps the `correlation_id` of the suggest call that created it. Accepting or dismissing it is
  a web-side event, in that app's own audit, naming the person, the suggestion and that `correlation_id`.
  So "the agent proposed X; the person accepted it" reads as two records joined on `correlation_id`, with
  no new field in `tap_ai.tool_call`, and the person's resulting action is attributed to the person.
- **Read-only, and why it matters:** the suggest tool stores something the person sees. Today `tap_ai` accepts
  read-class tools only (`tap_ai/registry.py:197`, req-ai-readonly-v0), and "adding a write tool is a
  spec change, not a code change". Whether a non-grid, person-gated suggestion counts as a write is the
  first decision below.

## 4. Phase-1 shape and what it builds on

- **Transport:** polling both ways (page → endpoint, agent → tool). TAP has no SSE or WebSocket today,
  and adding one is its own decision; polling at a few seconds is enough for a person-paced loop.
- **Builds on what's there:** `tap_ai`'s registry and audit (tool declarations, capability sets,
  projections, bounds), the OAuth scope ceiling (`tap_auth.policy`), HTMX on the pages, and the session
  auth the pages already use.
- **What it adds:** two capabilities, three tools (presence read, suggest, suggestion-status read), one short-lived per-person store, two small
  session-authenticated endpoints (publish context, poll and accept suggestions), and a per-page opt-in
  declaration with the sharing indicator.

## 5. Non-goals

- No bearer credential on any page route (section "The rule").
- No agent action in the person's session: no clicks, form posts or filter changes on their behalf.
- No cross-user visibility: an agent never sees or suggests to anyone but its own human.
- No grid data in the context tool, and no markup or script in a suggestion.
- No server push in phase 1 (it would need SSE and MCP sessions, a reversal of owner ruling D2).
- No auto-navigate or auto-apply: every suggestion waits for an explicit accept.
- No cross-client visibility either: one OAuth client can't read another client's suggestions.
- No queued work: all three tools are synchronous (tap#1804).
- No invented limits: lifetimes follow the page session, and any cap goes to George with measurements.

## Decisions this needs (George)

1. **The suggest tool and read-only:** a suggestion is a write in `tap_ai`'s taxonomy (section 6). Either
   (a) amend req-ai-readonly-v0 for a narrow new class, "suggest", which writes only to the caller's own
   suggestion inbox and never the grid, or (b) call it a write and lift read-only for that one tool. mcp-build
   lays out both without choosing. tap-auth leans to (a), because it keeps "agents don't write the grid" true.
2. **Names** of the two capabilities and three tools (e.g. `web.presence.read`, `web.suggest`).
3. **Polling interval** for the page's suggestion check. It's a number, so it needs yours, sized from use.
4. **Replace or queue:** does a new suggestion replace the agent's pending one on a page?
5. **Which pages first:** the profile page and Search results are the obvious first publishers.

## 6. tap_ai / MCP side (mcp-build, 2026-12-07)

- **The presence tool is a plain read tool.** Its data isn't grid data, so it needs a capability of its
  own, and it reads only the caller's own presence: the human the token resolves to, never an input
  naming a user.
- **A suggestion is a write** in `tap_ai`'s taxonomy, because it creates state another surface acts on.
  Registration refuses write-class tools while req-ai-readonly-v0 stands (`tap_ai/registry.py`,
  req-tap-ai-read-only-1). mcp-build offers George two options: amend req-ai-readonly-v0 for a narrow new
  class ("suggest": it writes only to the caller's own suggestion inbox, never the grid), or call it a
  write and lift read-only for that tool alone. That is Decision 1.
- **Not an MCP resource or notification.** Resources are server data a client reads, and notifications
  run server→client, the wrong direction. Agent→server is a `tools/call`.
- **mcp-tap today** answers one JSON reply per POST: no SSE, no `Mcp-Session-Id`, no resources, prompts
  or sampling (the mcp-tap plugin's spec-mcp-v0 Backlog: streaming, out by owner ruling D2; resources and prompts;
  write tools). Phase 1 needs none of it, since the agent polls the status tool. Push would need
  SSE and sessions, a reversal of D2; it stays out.
- **Vetoes,** folded into section 5: no agent action on the page, no auto-navigate or auto-apply; no
  cross-user or cross-client visibility; typed, inert payloads; presence isn't grid data; synchronous
  tools only; re-authorization as the human at use; no invented limits.
