# tap-cares Receiver Specification

## Philosophy

A receiver is the R in CARES and the last of its components. It is a dedicated endpoint on TAP's internet-facing surface that receives data over a declared protocol, authenticates the sender, and then acts on what it received. The first protocol is `https`, served by the existing web service. Other ports and protocols come later, each through its own protocol handler, which core or a plugin may ship (`req-tap-cares-receiver-protocol`). A receiver is self-contained: it ships all the code it needs to process what it receives, and writes the result to the grid itself.

A receiver is different from the other components in one way that shapes everything below: **it listens.** A collector, an emitter and an action run when a person or a schedule starts them. A receiver is switched `active` or `inactive` by an operator, and while active it answers whoever reaches it. So the question an operator asks is not "should this run now" but "should this door be open", and the answer survives a deploy only if the code behind the door did not change; configuration changes wait for an operator's reload.

**A receiver is narrow and definite** (owner concept, 2026-12-04). An action is unconfined by ruling, because the range of useful actions is not yet known. A receiver is the opposite: its protocol, its path, its methods, its authenticator, the role that will cap what a call through it may do (`req-tap-cares-receiver-lockdown`), and its limits are all declared, checked at registration, and recorded on every request. That is what lets security guarantees be mapped onto receivers later, one declared property at a time.

The MCP endpoint `/mcp` is the intended first receiver. Its requirements move to the MCP plugin's own spec when that is written; until then they are kept here, in Backlog, as the contract that spec inherits (`req-tap-cares-receiver-mcp`; owner ruling 2026-12-04, owner review of #1619). A sample receiver, in a test profile only, is the consumer that proves the core layer works on its own and is not shaped around MCP.

## Goals

|    |              |                                                                 |
| :---: | ---       | ---                                                             |
| 1. | Closed By Default | A receiver installs `inactive`; nothing but an operator's activation opens it; a code change closes it again, and every other change waits for an operator's reload |
| 2. | Declared     | Protocol, path, methods, authenticator, role, limits, configuration, secrets and self-test are declared in the class; registration refuses a class missing any |
| 3. | One Gate     | Every request to every receiver, whatever its protocol and whoever ships the handler, passes the same core gate, in the same order: active, limits, authenticate, handle, record |
| 4. | Checked At The Top | A receiver's work runs, bound only after authentication, as the TAP user its authenticator yields, or as the shared receiver actor when it yields none (owner ruling 2026-12-05, Q72a); permissions are checked once at the top of each batch or call, as a collector's are, never per operation; capping each call by the receiver's role comes later (`req-tap-cares-receiver-lockdown`, owner direction 2026-12-05) |
| 5. | Recorded     | Exactly one log record per request, whatever happened; a run only when the request writes to the grid |
| 6. | A Mirror     | Registration, the on-grid node, configuration, activation and the run record reuse the collector's and emitter's machinery |

## Prior Art

Surveyed 2026-12-04 from documentation; no code copied.

- **OpenTelemetry Collector receivers.** Defining a receiver in configuration does not enable it; only listing it in a pipeline does. Its component status vocabulary separates "starting / ok / recoverable error / permanent error" from configuration. Borrowed: registration never activates, and health is reported separately from the desired state (Q23a).
- **Kafka Connect.** A connector has a desired state (`RUNNING`, `PAUSED`, `STOPPED`) set by the operator and an observed task status reported by the worker, kept apart; KIP-980 added `initial_state` so a connector can be created stopped. Borrowed: the two fields, and installing `inactive`.
- **Splunk HTTP Event Collector.** Each token is enabled or disabled on its own, and the token routes the event. Borrowed: per-credential enablement, kept for Backlog (several configurations per receiver, routed by credential).
- **Elastic `http_endpoint` input and Vector `http_server` source.** One HTTP source type configured per instance, with authentication as configuration, and documented answers for an oversized body (`413`), too many requests (`429`) and a full buffer (`503`). Borrowed: one `https` handler for every HTTP receiver, and those status codes.
- **Zulip incoming-webhook bots.** A dedicated bot user per integration, whose key is accepted only on webhook endpoints. Kept for Backlog: one program actor per receiver, refused everywhere but its own receiver (Q28a, `req-tap-cares-receiver-lockdown`).
- **Saleor Apps.** Deactivating an app strips its permissions at once, and actions an app performs on behalf of a user record the app beside the user. Borrowed: an inactive receiver answers nothing, and the record carries the receiver actor beside the caller.
- **authentik outposts and events.** Each outpost runs as its own service account; `Event` / `EventAction` give one typed record per security-relevant act. CVE-2025-64521: a deactivated service account could still authenticate. Borrowed: the typed record (the per-receiver actor is kept for Backlog); the CVE is why activation is checked on every request before authentication, not only at token issue.
- **Nautobot Jobs.** A newly installed job is `enabled = False` until an administrator enables it. Borrowed: installs `inactive`.
- **dj-stripe `WebhookEventTrigger`.** Every inbound webhook request is recorded, invalid ones included, in a `finally`. Borrowed: one record per request, written in `finally`, including refusals.
- **django-anymail.** Its webhook views accept unsigned requests when no secret is configured; its own documentation warns against running that way. Anti-pattern, rejected: a receiver with no authenticator cannot be registered or activated.
- **Standard Webhooks, Stripe, GitHub.** HMAC over `id.timestamp.raw_body` (Standard Webhooks; Stripe signs `timestamp.payload`, GitHub the raw body), constant-time comparison, a timestamp tolerance against replay, several signatures in one header for rotation, unknown schemes ignored. Borrowed as the second authenticator (Backlog until a consumer needs it).
- **MCP security best practices** (specification 2025-06-18 and later). Token passthrough is forbidden: the server validates a token issued for itself and never forwards it; sessions are not authentication; the `Origin` header is validated; the server is an OAuth protected resource (RFC 9728 metadata) and tokens are audience-bound (RFC 8707 resource indicators). Borrowed: the authenticator validates audience against the receiver's own resource, and the gate ignores session cookies.

**Anti-patterns rejected throughout:** a URL as the credential (a secret path segment); authentication off by default; an IP allowlist as the only control; parsing the body before verifying the sender; passing the caller's token through to another service.

## Requirements

| RID | Name | Status | Notes |
| --- | --- | :---: | --- |
| req-tap-cares-receiver-shape | [What A Receiver Is](#what-a-receiver-is) | In Development | A listening endpoint, narrow and definite; its own registry, beside the collector, emitter and action registries |
| req-tap-cares-receiver-class | [The Receiver Class](#the-receiver-class) | Implemented | `ReceiverBase` with `handle(self, ctx)`; version, protocol, protocol configuration, authenticator, role, configuration, secrets and self-test all declared |
| req-tap-cares-receiver-protocol | [Protocol Handlers](#protocol-handlers) | In Development | Pluggable protocol handlers in a registry of their own, registered by core or plugins through `register_protocol_handler`; an explicit contract (schemas, listening, labels, one core gate sequence); handler code is served code; core ships only `https`, on the existing web service |
| req-tap-cares-receiver-node | [Registration And The `Receiver` Node](#registration-and-the-receiver-node) | Implemented | `register_receiver`, `reconcile_receiver_nodes`; the URL include, reserved prefixes and login-wall exemptions derived from the registry |
| req-tap-cares-receiver-gate | [The Receiver Gate](#the-receiver-gate) | In Development | One core middleware on receiver paths: active, limits, authenticate, bind, handle, record; CSRF follows the authenticator: cookies consulted and CSRF checked only for `tap_auth.session`, otherwise ignored and exempt (owner ruling 2026-12-04, Q45) |
| req-tap-cares-receiver-limits | [Limits Required, Values Measured](#limits-required-values-measured) | In Development | Limits are required settings with no default; in this version `https` has one, the body size, and a slow client is bounded by the worker timeout. In-flight, rate and deadline limits, admission and leases are Backlog (owner ruling 2026-12-05, Q70) |
| req-tap-cares-receiver-authenticators | [Authenticators](#authenticators) | In Development | A small core library, the OAuth bearer authenticator first; a receiver names one or supplies its own; core records what it reported |
| req-tap-cares-receiver-actor | [The Receiver Actor](#the-receiver-actor) | In Development | After authentication the gate binds, through `acting_as`, the TAP user the authenticator yields (`tap_auth.oauth_bearer`, `tap_auth.session`), so the request runs with that user's permissions (owner ruling 2026-12-05, Q72a); otherwise, and for core's reception bookkeeping, the shared `tap_cares.receiver` program actor, copied from collectors and minted by auth sync; permissions checked at the top of each batch or call (owner direction 2026-12-05) |
| req-tap-cares-receiver-context | [The Reception Context](#the-reception-context) | Implemented | Core-owned per request: `authenticated`, `authn_failed`, `authorize`, `operation`, `payload_rejected`, `answer`, `respond`, `submit_grift` |
| req-tap-cares-receiver-record | [One Record Per Request, A Run Only For Writes](#one-record-per-request-a-run-only-for-writes) | In Development | One structured log record per request; a `ReceptionJob` only for requests that write to the grid |
| req-tap-cares-receiver-activation | [Activation And Health](#activation-and-health) | Proposed | Operator-set desired state on the run configuration, bound like emitter arming; system-reported health kept apart |
| req-tap-cares-receiver-actions | [Handing Work To An Action](#handing-work-to-an-action) | Backlog | Receivers are self-contained in this version; hand-off through `ctx.start_action` and `run_action`, with an edge from the `ReceptionJob`, is kept as unbuilt design (owner ruling 2026-12-04, owner review of #1619) |
| req-tap-cares-receiver-mcp | [The `/mcp` Receiver](#the-mcp-receiver) | Backlog | The intended first receiver (`https`, `/mcp`, the OAuth bearer authenticator, a read-only role, listed tools only); each `tools/call` runs as the token's human, the tool's whole declared capability set, the token's scopes and `ai.delegate` checked once per call (owner ruling 2026-12-05, Q72a; #1711 review); moves to the MCP plugin's own spec, kept here until then as the contract it inherits (owner ruling 2026-12-04, owner review of #1619) |
| req-tap-cares-receiver-sample | [The Sample Receiver](#the-sample-receiver) | Proposed | A second HTTP receiver in a test profile only, writing to the grid through its own authenticator |
| req-tap-cares-receiver-amendments | [Amendments To Other Specs](#amendments-to-other-specs) | Proposed | The run and run-configuration specs name receivers; the scheduler is not amended, because receivers are not schedulable |
| req-tap-cares-receiver-lockdown | [Locking Down Receivers](#locking-down-receivers) | Backlog | Per-receiver actors, the role ceiling and the bookkeeping path, kept unbuilt: lock down after receivers work (owner direction 2026-12-05) |
| req-tap-cares-receiver-backlog | [Deferred Receiver Work](#deferred-receiver-work) | Backlog | Other protocols, signed webhooks, several configurations per receiver, operator pages; the serving lockdown of admission, leases, deadlines, disconnects and serving guarantees (owner ruling 2026-12-05, Q70) |

## What A Receiver Is
----
RID: `req-tap-cares-receiver-shape`

Status: `In Development`

A receiver is plugin or core code that core calls once per inbound request, after core has decided the request may reach it.

| | Collector | Emitter | Receiver |
| --- | --- | --- | --- |
| Registration (read-only, at `ready()`) | `register_collector(...)` | `register_emitter(...)` | `register_receiver(...)` |
| Registry | `collector_registry` | `emitter_registry` | `receiver_registry` |
| On-grid component node | `Collector` | `Emitter` | `Receiver` |
| Materialization (bound actor, boot) | `reconcile_collector_nodes()` | `reconcile_emitter_nodes()` | `reconcile_receiver_nodes()` |
| What starts it | a person or a schedule | a person or a schedule | an inbound request, while active |
| The method core calls | `run(self, ctx)` | `emit(self, ctx)` | `handle(self, ctx)` |
| Run record | `CollectionJob`, every run | `EmissionJob`, every run | `ReceptionJob`, only for a request that writes; a log record for every request |
| Component → run edge | `HAS_COLLECTION_JOB` | `HAS_EMISSION_JOB` | `HAS_RECEPTION_JOB` |
| Run configuration | `CONFIGURES --> Collector` | `CONFIGURES --> Emitter` | `CONFIGURES --> Receiver` |
| Operator switch | `arm_reconcile` | `arm_emitter` | `activate_receiver` |
| Authored version | `COLLECTOR_VERSION` | `EMITTER_VERSION` | `RECEIVER_VERSION` |
| Program actor | `tap_cares.collector` (shared) | `tap_cares.emitter` (shared) | `tap_cares.receiver` (shared), when the authenticator yields no TAP user, and for reception bookkeeping; otherwise the request runs as the authenticated user (Q72a) |
| Schedulable | yes | yes | no |

**The registry is the receivers' own** (owner note 2026-12-04). There is one receiver registry for every protocol; collectors, emitters and actions keep their own registries, and nothing here merges them.

**Narrow and definite.** Every property in `req-tap-cares-receiver-class` is declared and checked. Core confines a receiver to its declared path and methods, its authenticator and its limits, and records each request against them; its declared role is checked at registration and confines nothing until lockdown (`req-tap-cares-receiver-lockdown`; tap#1718, point 6). What a receiver's handler does with a payload it has accepted is its own code, run as the authenticated TAP user when the authenticator yields one and otherwise as the shared receiver actor (`req-tap-cares-receiver-actor`, owner ruling 2026-12-05, Q72a); the role's ceiling is Backlog (`req-tap-cares-receiver-lockdown`).

**Content is data.** A receiver treats every inbound string and payload as data, never as instructions to an agent or to TAP (`req-tap-cares-v0-receiver-3`, which stands).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-shape-1 | A Fourth Component | Proposed | A registered receiver is materialized as one `Receiver` node, is reached only through the receiver gate, and its requests leave the records of `req-tap-cares-receiver-record`. | |
| req-tap-cares-receiver-shape-2 | Its Own Registry | Implemented | `register_receiver` writes only to `receiver_registry`; no collector, emitter or action registry lists a receiver, and the receiver registry lists nothing else. | Owner note 2026-12-04. |
| req-tap-cares-receiver-shape-3 | Not Schedulable | Proposed | A `SCHEDULED_TARGET` edge to a configuration that `CONFIGURES` a `Receiver` is refused at the close of the write. | |

## The Receiver Class
----
RID: `req-tap-cares-receiver-class`

Status: `Implemented`

```python
class ReceiverBase(ABC):
    RECEIVER_VERSION: ClassVar[int]                # 1 or more, in the class's own body
    PROTOCOL: ClassVar[str]                        # a registered protocol handler's name, core's or a plugin's: "https"
    PROTOCOL_CONFIG: ClassVar[dict]                # validated against that handler's schema at registration
    AUTHENTICATOR: ClassVar[str | type[Authenticator]]  # a core authenticator's name, or the receiver's own class
    ROLE: ClassVar[str]                            # a program-assignable role in tap_auth.roles.json: the ceiling, once locked down

    # run configuration: exactly one of
    CONFIG_SCHEMA: ClassVar[dict]; CONFIG_SCHEMA_VERSION: ClassVar[int]
    RUN_CONFIGURATION = NOT_CONFIGURABLE

    # secrets: exactly one of
    SECRET_KINDS: ClassVar[dict[str, str]]         # kind -> "package:relative/path.schema.json"
    SECRETS = NO_SECRETS

    # self-test: exactly one of
    @classmethod
    def self_test(cls, config: ReceiverConfig) -> SelfTestResult: ...
    SELF_TEST = NO_SELF_TEST

    # settings outside its configuration it depends on: exactly one of
    @classmethod
    def required_settings(cls) -> dict[str, object]: ...   # name -> effective value, UNSET when unset
    REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS

    # code it serves beyond its own class: exactly one of
    @classmethod
    def served_code(cls, config: ReceiverConfig) -> list[CodeIdentity]: ...  # owner, release, source hash
    SERVED_CODE = NO_SERVED_CODE

    LABELS: ClassVar[frozenset[str]]               # every operation label and failure / rejection reason it may report

    def __init__(self, config: ReceiverConfig) -> None: ...

    @abstractmethod
    def handle(self, ctx: ReceptionContext) -> None: ...
```

**Every choice is declared.** Registration refuses a class missing any declaration above, or making both halves of a choice, and the error names every problem at once. There is no "no authenticator" choice: a class without `AUTHENTICATOR` is refused, and so is one naming an authenticator core does not know (Q26a). `ROLE` must name a role that exists and is `assignable_to` `program`.

- `RECEIVER_VERSION` follows the emitter's rule (`req-tap-cares-v0-emitter-20`).
- The configuration choice and its schema rules are `req-tap-cares-runconfig-schema`, unchanged. A not-configurable receiver's one configuration is seeded by its plugin (`req-tap-cares-runconfig-not-configurable`).
- The secrets choice mirrors the collector's `SECRET_KINDS` (`req-tap-cares-runconfig-credential`); a receiver declaring `NO_SECRETS` has configurations with an empty `secret_ref`, and one naming a ref is refused at save.
- The self-test is the envelope-only liveness check of `req-tap-cares-runconfig-self-test`. It gates activation (`req-tap-cares-receiver-activation`).
- `required_settings` names the settings outside the receiver's configuration that it cannot serve without (for `/mcp`, the `tap_ai` bounds, read from `tap_ai.bounds`), with their effective values. Activation is refused while any is `UNSET`, and binds a digest of them (`req-tap-cares-receiver-activation`).
- `LABELS` is the finite vocabulary of `operation` labels and `authn_failed` / `payload_rejected` reasons the receiver (and its own authenticator) may report, each matching the label pattern; core's own conventions are always allowed besides it (`req-tap-cares-receiver-context`). An empty set is a valid declaration; a missing one is not.
- `served_code` names the code the receiver serves beyond its own class, for the configuration being activated, as one code identity per piece: the owning app or plugin, its release, and the source hash of the module that implements it. Core adds the receiver's protocol handler to every receiver's served code (`req-tap-cares-receiver-protocol`), whatever the class declares. For example, for `/mcp` it is every tool in the bound tool list (`req-tap-ai-plugin-tools`) and every stored `module`-mode Search `grid.search.run` can dispatch to (`req-tap-cares-receiver-mcp`); a receiver that serves only its own class says `SERVED_CODE = NO_SERVED_CODE`. Activation binds a digest of it (`req-tap-cares-receiver-activation`).

**What `source_hash` covers.** The receiver's `source_hash` is computed as for collectors and emitters (`tap_cares/run_record.py`, `source_hash`; `req-tap-cares-collector-version` rule 4): SHA-256 over every file in the package directory that holds the class's module, recursively, when that module is in a package, or over the module's one file otherwise, excluding bytecode, caches and run output. It does not cover code in other packages that the class calls, such as tools another app or plugin implements; that is what `served_code` is for. Each served piece's source hash is computed the same way, from the module that implements it.

**The unit of served-code identity is the package** (round 7 of PR #1619). Because the hash covers the whole package directory holding the implementing module, a change anywhere in that package changes the served piece's identity. So a change anywhere in a listed tool's package, or in a `module` Search's package, stales `/mcp`, including a change to an unlisted tool that happens to share a package with a listed one. Only a change in a package that holds no listed tool and no dispatchable `module` Search leaves `/mcp` serving.

A receiver declares no `DEADLINE` of its own: in this version a request is bounded by the serving layer's worker timeout, and a request deadline as a limit is Backlog (`req-tap-cares-receiver-limits`, `req-tap-cares-receiver-backlog`). It declares no overlap: a concurrency limit is Backlog with it.

`ReceiverConfig` is frozen and carries the receiver's entity id, the configuration's entity id, `history_id` and version, its settings, its `secret_ref` and `secret_data` (never in `repr`, never persisted), as `ActionConfig` does in `spec-tap-cares-action.md`. Core builds it once per activation binding, not per request, and rebuilds it when the binding changes.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-class-1 | Missing Declaration Refused | Implemented | A class missing `RECEIVER_VERSION`, `PROTOCOL`, `PROTOCOL_CONFIG`, `AUTHENTICATOR`, `ROLE`, the configuration choice, the secrets choice, the self-test choice, the required-settings choice, the served-code choice or `LABELS` is refused at registration, and the error names every missing one; so is a `LABELS` entry that does not match the label pattern. | Explicit over silent defaults. Required-settings choice added in review round 2, served-code choice in round 5, `LABELS` in round 8, PR #1619. |
| req-tap-cares-receiver-class-2 | Both Halves Refused | Implemented | A class declaring both `SECRET_KINDS` and `SECRETS = NO_SECRETS`, both a `self_test` and `SELF_TEST = NO_SELF_TEST`, both `required_settings` and `REQUIRED_SETTINGS = NO_REQUIRED_SETTINGS`, or both `served_code` and `SERVED_CODE = NO_SERVED_CODE`, is refused at registration. | |
| req-tap-cares-receiver-class-3 | Unknown Names Refused | Implemented | A `PROTOCOL` with no registered handler, an `AUTHENTICATOR` name core does not ship, and a `ROLE` that is unknown or not assignable to programs are each refused at registration. | This version ships `tap_auth.session` only; `tap_auth.oauth_bearer` is refused until the OAuth bearer validation lands. |
| req-tap-cares-receiver-class-4 | Protocol Configuration Validated | Implemented | A `PROTOCOL_CONFIG` that fails its handler's schema is refused at registration with the schema path that failed. | Q24c. |

## Protocol Handlers
----
RID: `req-tap-cares-receiver-protocol`

Status: `In Development`

A **protocol handler** is the code that listens for one protocol and hands each request to the core gate. Protocol handlers are **pluggable** (owner ruling 2026-12-04, owner review of #1619: "protocol handlers will eventually need to be pluggable and can be shipped in plugins, let's plan the affordances for that now"). This version plans the affordances; core ships only `https`.

**A registry of their own.** Protocol handlers live in a protocol-handler registry, separate from the receiver registry. Core and plugins both register into it from `AppConfig.ready()`, through one call:

```python
def register_protocol_handler(name: str, cls: type[ProtocolHandler], *, scope: str, description: str) -> None: ...
```

It writes no grid node, and it refuses, naming every problem at once, a handler missing any declaration below, a `name` already registered, or a `name` that does not match the label pattern. A receiver names its protocol by that registered name in `PROTOCOL` (`req-tap-cares-receiver-class`), and registration refuses a receiver naming a protocol no handler has registered. The receiver registry, the class contract, activation, the context and the record are the same for every protocol; adding a protocol adds a registered handler and changes none of them (Q24c, Q28b).

**The handler contract.** Every handler, core's or a plugin's, declares:

| Declaration | What it is |
| --- | --- |
| `PROTOCOL_CONFIG_SCHEMA` | The JSON Schema a receiver's `PROTOCOL_CONFIG` is validated against at registration |
| `LIMITS_SCHEMA` | The JSON Schema for the operator-set limits on the receiver's configuration (`req-tap-cares-receiver-limits`); every limit required, none with a default |
| `listen` | How it listens. `https` mounts on the existing web service. A non-web handler (a syslog or SMTP listener) runs its own listener process, declares how that process is supervised (started, restarted, stopped with the stack, and how its liveness is seen), and listens only for receivers that are serving |
| `LABELS` | The outcome and reason labels the handler itself may report, under the label rule (`req-tap-cares-receiver-context`) |

A fifth declaration, `serving_guarantees()` (what a handler reports about the layer it runs on: a read deadline, a disconnect signal, the worker timeout and the kill latency), is Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later" (`req-tap-cares-receiver-backlog`).

**One gate sequence for every protocol.** A handler does not authenticate, admit, record or bind on its own. It drives the same core gate sequence and the same `ReceptionContext` as `https`: started record, serving check, limits, authenticate, bind the authenticated user or the receiver actor, handle, finished record (`req-tap-cares-receiver-gate`). A non-web handler maps its protocol's units onto that sequence (a syslog message or an SMTP transaction is one request), and its listener calls core for each step rather than reimplementing it.

**A handler is served code.** The handler's code identity (its owning app or plugin, its release and its package's source hash, `req-tap-cares-receiver-class`) is part of every receiver's served code, so a change to the handler's package stales every receiver that names that protocol until reload (`req-tap-cares-receiver-activation`).

Building any non-web handler is Backlog (`req-tap-cares-receiver-backlog`); this version specifies the contract it will meet.

**`https`, the first handler.** It listens by mounting on TAP's existing web service; it is not a transport library and adds no dependency. Its `PROTOCOL_CONFIG` schema requires:

| Key | Meaning |
| --- | --- |
| `path` | The receiver's own top-level path, such as `/mcp`: one segment, lowercase, not a prefix another app or receiver reserves. A receiver answers on that path and below it |
| `methods` | The HTTP methods it accepts, a non-empty list; any other method gets `405` |
| `resource` | `true` when the path is an OAuth protected resource whose identifier the authenticator checks audience against (`req-tap-auth-oauth-audience`); `false` otherwise |

The `https` limits schema requires `max_body_bytes`, a positive integer with no default, and admits no other limit in this version.

**Body size, and the worker timeout as the time bound** (owner ruling 2026-12-05, Q70: "working first, lock down later"). The `https` handler refuses a body over `max_body_bytes` with `413`, outcome `too_large`: a declared `Content-Length` over the limit is refused before anything is read, and otherwise the input stream is read, through any short reads, until `max_body_bytes` plus one byte is in hand or the stream ends, and a body that fills it is refused. That bounds the bytes returned to the application from `wsgi.input`, not what the serving layer reads or buffers below it: the pinned gunicorn's length reader may read ahead up to the declared `Content-Length` (#1699 review, round 2). The unread rest of a refused body is left on the connection. The pinned gunicorn (27.0.1) sync worker calls `force_close()` on every response, so there it is not read as a next request; that is the pinned server's behaviour, which a change of server or worker class would have to re-check, not a guarantee of this handler (#1699 review, round 2). The handler sets no time bound of its own: a slow or stalled client is bounded by the serving layer's existing worker timeout (`req-tap-serving-budgets`, budget 2), which kills the worker, and it places no requirement on the serving layer beyond the stock sync worker (`req-tap-serving-server`). The serving-layer lockdown, a per-request read deadline, a disconnect signal and the kill latency, is Backlog (`req-tap-cares-receiver-backlog`).

**Later handlers** (`syslog`, `smtp`, a raw TCP port) are registered handlers, from a plugin or from core, under the contract above; building one is Backlog (`req-tap-cares-receiver-backlog`). Core ships no transports: a handler that needs a library beyond what TAP already runs brings it through its own plugin's dependencies, a decision for that plugin's spec.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-protocol-1 | Handler Declares Its Schemas | Implemented | Each registered protocol handler exposes a configuration schema and a limits schema, both valid JSON Schema, and the registry validates against them; no receiver-specific code in the registry names a protocol. | `tap_cares/receivers/protocols.py`; tests in `tap_cares/tests/test_receiver_protocols.py`. |
| req-tap-cares-receiver-protocol-2 | https Mounts On The Web Service | Proposed | An active `https` receiver is answered by the existing web processes on its declared path; no new port, process or HTTP library is added. | |
| req-tap-cares-receiver-protocol-3 | Methods Enforced | Implemented | A request to an active receiver with a method outside `methods` gets `405` and is recorded with outcome `method_not_allowed`; the authenticator and handler are not called. | |
| req-tap-cares-receiver-protocol-4 | Serving Layer Confirmed | Backlog | On TAP's serving profile the `https` handler reports both the per-request body-read timeout (settable before each read, so the deadline is absolute across reads) and the disconnect signal as provided; on a serving profile made to lack either, activating an `https` receiver is refused naming the missing one. | Codex review round 3, PR #1619. Confirmed before any `https` receiver is first activated. Absolute deadline, round 6. Moved to Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later". |
| req-tap-cares-receiver-protocol-5 | Plugin Handler Accepted | Proposed | A handler a test plugin registers from its `ready()` with every declaration is listed in the protocol-handler registry, and a receiver naming its registered name registers and validates its `PROTOCOL_CONFIG` against that handler's schema. | Owner ruling 2026-12-04, owner review of #1619. Built so far: registering a handler directly and validating a configuration against its schema (`protocol_config_errors`). `register_receiver` now validates a receiver's `PROTOCOL_CONFIG` against its handler's schema (`-class-4`). Not built: registration of a handler from a test plugin's `ready()`. |
| req-tap-cares-receiver-protocol-6 | Incomplete Handler Refused | Implemented | A handler missing any declaration of the contract (either schema, `listen`, `LABELS`), or registered under a name already taken, is refused at registration, the error naming every problem. | Owner ruling 2026-12-04, owner review of #1619. `serving_guarantees` left the contract for Backlog, owner ruling 2026-12-05, Q70. A schema is refused too when a `$ref` in it does not resolve, or resolves to anything but a schema: a target inside the schema must sit at a schema position (never inside `default`, `examples`, `enum`, `const` or a custom annotation's data), and one outside it (a metaschema) must itself be a valid schema (#1699 review, round 2; #1741 review). |
| req-tap-cares-receiver-protocol-7 | Unregistered Protocol Refused | Implemented | A receiver whose `PROTOCOL` names no registered handler is refused at registration, naming the protocol. | Owner ruling 2026-12-04, owner review of #1619. |
| req-tap-cares-receiver-protocol-8 | Handler Code Bound | Proposed | Activation binds the handler's code identity as served code; deploying a change to the handler's package, with the receiver and its configuration unchanged, makes every receiver naming that protocol stale until reload. | Owner ruling 2026-12-04, owner review of #1619. |

## Registration And The `Receiver` Node
----
RID: `req-tap-cares-receiver-node`

Status: `Implemented`

```python
def register_receiver(key: str, cls: type[ReceiverBase], *, scope: str, name: str, description: str) -> None: ...
def reconcile_receiver_nodes() -> dict[str, int]: ...
```

`register_receiver` is called at app `ready()`, validates the class and writes no grid node (`req-tap-plugin-load-v0-ready-readonly`). It refuses a second receiver claiming a path another receiver, or any app's `reserved_url_prefixes`, already holds. `reconcile_receiver_nodes()` is the sole writer of `Receiver` rows, as the shared receiver actor authorized once at its top for `cares.record_receptions` (core's own bookkeeping, `req-tap-cares-receiver-actor`; boot calls it beside the other components' reconciles), through the trusted-internal batch path, on the dual-existence pattern (`tap_grid/specs/spec-grid-dual-existence.md`); each `Receiver` row names the shared receiver actor, which auth sync mints (`req-tap-cares-receiver-actor`). Unlike the other components, a receiver class is registered under one key only, because its path is its own.

`Receiver` is a standard `BaseModel` (via `add-model`), `INTERNAL_ONLY`, `NATURAL_KEY = (receiver_registry,)`, with an assigned id. Default dimension `{"tap.cares": "receiver"}`. The CARES dimension key is `tap.cares`, not `tap_cares` (owner ruling 2026-12-04, unified-systems-com/tap#1659); every other CARES model (`Collector`, `Emitter`, `Action`, their jobs, `Schedule`, `ScheduleFire` and `RunConfiguration`) moved from `tap_cares` to `tap.cares` in tap#1659. The app label `tap_cares`, the program actor name (`tap_cares.receiver`) and the logger names are unchanged.

| Field | Notes |
| --- | --- |
| `name`, `description` | From registration |
| `receiver_registry` | `scope:key`, unique per grid |
| `protocol`, `protocol_config` | As declared; `protocol_config` holds no secret by schema |
| `authenticator` | The authenticator's name, or the dotted path of the receiver's own class |
| `role` | The declared role (the ceiling once locked down, `req-tap-cares-receiver-lockdown`) |
| `receiver_version` | The class's `RECEIVER_VERSION` |
| `actor_username` | The program actor its bookkeeping, and every request whose authenticator yields no TAP user, runs as: `tap_cares.receiver` in this version (a request whose authenticator yields a TAP user runs as that user, Q72a) |
| `observed_health`, `health_reason`, `health_checked_at` | Written by core only (`req-tap-cares-receiver-activation`) |

**What the registry derives for `https` receivers** (Q24c, Q28b), so no list is edited by hand:

- **the receiver route**: one URL entry, inserted in `tap/urls.py` before the `tap_web` catch-all, whose resolver reads the request's serving snapshot (below; `req-tap-cares-receiver-gate`, "One serving decision per request"): the snapshot carries the receiver's path and whether it authenticates by session, so resolution never reads the registry (#1741 review). A path that belongs to a serving receiver resolves to that receiver's view, served only through the gate, and wrapped `csrf_exempt` unless the receiver's authenticator is the session authenticator (`tap_auth.session`, `req-tap-cares-receiver-authenticators`); a path that belongs to no serving receiver does not match, and resolution continues exactly as if no receiver were registered. `csrf_exempt` therefore applies only on the serving branch, and only for receivers that do not authenticate by session cookie (owner ruling 2026-12-04, Q45);
- **the reserved URL prefixes**: the path of **every registered** receiver, serving or not, joins the set `tap_web.reserved.get_reserved_url_prefixes()` returns, so no Page slug can take it, even while the receiver is inactive (`req-tap-auth-app-4` describes the mechanism);
- **the login-wall exemptions**: the path of each **serving** receiver (below) is exempt from the login wall, never typed into `TAP_LOGIN_EXEMPT_PREFIXES`. Receivers register in `AppConfig.ready()`, after settings are loaded, so the exemption cannot be a value computed at settings import. The login-wall middleware asks the receiver registry at request time, after app initialisation, whether the path belongs to a serving receiver. The gate, not the login wall, refuses an unauthenticated request there. A receiver whose authenticator is `tap_auth.session` is the exception: it keeps the normal login-wall behaviour and is not exempt (owner ruling 2026-12-04, Q45).

**Serving, before activation is built.** The gate takes its serving decision from one resolver in `tap_cares.receivers.serving`. Until `req-tap-cares-receiver-activation` is built, that resolver answers every receiver not serving (reason `inactive`), which is how a receiver installs; the activation build replaces the resolver's body with the read of the run configuration's desired state and bound revision, and nothing else in the gate changes. Tests make a receiver serve by replacing the resolver; no production path can.

**Only a serving receiver is routed, exempt or CSRF-exempt** (round 4 and 5 of PR #1619). A receiver is *serving* when its desired state is `active` and its binding is not stale (`req-tap-cares-receiver-activation`). A serving-layer check beside these is Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`). Every registered receiver's path is reserved; only a serving receiver's path is routed to the gate, exempt from the login wall and exempt from CSRF, and the two exemptions apply only when its authenticator is not the session authenticator (CSRF follows the authenticator, owner ruling 2026-12-04, Q45). A request to the path of a receiver that is not serving gets exactly the routing, login-wall and CSRF decisions it would get if no receiver were registered: an anonymous request gets what any unmatched path gets (the login redirect today), and an authenticated one gets the answer of the handler an unmatched path reaches. The registry still knows the receiver; as a side effect, before normal handling continues, the gate writes that request's records with outcome `inactive`. Nothing of the request is read, authenticated or handled by the receiver.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-node-1 | Registration Writes Nothing | Implemented | `register_receiver` performs no grid write; after `reconcile_receiver_nodes()` each registered receiver has one `Receiver` node with the fields in the table, its `actor_username` the shared `tap_cares.receiver`. | |
| req-tap-cares-receiver-node-2 | Reconcile Is Idempotent | Implemented | A second reconcile with nothing changed writes nothing; a changed name, version, protocol configuration, authenticator or role updates the one row. | |
| req-tap-cares-receiver-node-3 | Paths Derived, Not Listed | Implemented | Every registered `https` receiver's path appears in the reserved prefixes, serving or not; a serving receiver's path is routed to the gate before the catch-all and, unless its authenticator is `tap_auth.session`, is login-wall and CSRF exempt, and the same path stops matching, and stops being exempt, on the request after the receiver stops serving; a source scan finds no receiver path written into `tap/urls.py`, an app's `reserved_url_prefixes` or `TAP_LOGIN_EXEMPT_PREFIXES`. | Changed in round 5, PR #1619: was "every registered receiver routed and exempt". |
| req-tap-cares-receiver-node-4 | Path Collisions Refused | Implemented | Registering a receiver whose path equals or is under another receiver's path or a reserved prefix is refused, naming both. | |
| req-tap-cares-receiver-node-5 | Exempt From The First Request | Implemented | On a cold boot, the first anonymous request to a serving receiver gets that receiver's own answer (for `/mcp`, `401` with `WWW-Authenticate`), never a redirect to the login page; the first anonymous request to a receiver that is not serving gets the login redirect, byte-identical to the same request with no receiver registered; no receiver path is read from a value fixed at settings import. | Codex review, PR #1619; inactive case, round 4. |

## The Receiver Gate
----
RID: `req-tap-cares-receiver-gate`

Status: `In Development`

One core middleware, `tap_cares.receivers.ReceiverGateMiddleware`, sits after `AuthenticationMiddleware` and before `CallerContextMiddleware`. On a path no registered receiver owns it does nothing. On a non-serving receiver's path it only writes the `inactive` records (steps 0 and 1) and lets normal handling continue. On a serving receiver's path it does every step below, in this order, and answers the request itself, so no inner middleware or view runs for it:

0. **Started record.** Write a short *started* record (`req-tap-cares-receiver-record`): correlation id, receiver, time. Nothing about the caller is known yet.
1. **Resolve and check serving.** Resolve the receiver from the path. If it is not serving (`req-tap-cares-receiver-node`): its configuration is not `active` or its binding is stale, the gate passes the request on untouched, to the routing, login-wall and CSRF handling it would get with no receiver registered, and records outcome `inactive` (with the reason: `inactive` or `stale`). This is decided before anything is read or authenticated, so a receiver that is not serving reveals nothing, not even that it exists (Q23c).
2. **Limits.** Read the body through the protocol handler's body-size limit: for `https`, refuse with `413` when the declared `Content-Length` exceeds `max_body_bytes`, and otherwise take at most `max_body_bytes` plus one byte from `wsgi.input` and refuse a body that fills it (`req-tap-cares-receiver-protocol`). Nothing of a refused body is parsed. A slow or stalled body is bounded by the serving layer's worker timeout. In-flight and rate limits (`503`, `429`) and a request deadline (`408`) are Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`).
3. **Authenticate.** Call the authenticator with the request's method, path, headers and raw body bytes (`req-tap-cares-receiver-authenticators`). Session cookies are consulted only through the session authenticator, `tap_auth.session`, for a receiver that names it (owner ruling 2026-12-04, Q45). For every other authenticator they are never consulted: the lazy session user `AuthenticationMiddleware` placed on the request is replaced, never evaluated, so the session is not loaded. A failure answers as the authenticator says (`401` by default, with its `WWW-Authenticate`).
3a. **Session checks, for a session receiver only.** Because the gate answers the request itself, no inner middleware runs, so the login wall and CSRF have no place to run unless the gate runs them. For a receiver whose authenticator is `tap_auth.session`, the gate itself runs them here, after step 3 and before step 4, so before `handle`: first Django's login check (an anonymous request gets the same login redirect the login wall gives any protected path), then Django's CSRF check (the check `CsrfViewMiddleware` makes for a cookie-authenticated view; a failure answers Django's CSRF failure). The gate has already drained `wsgi.input` at step 2, so it hands the bytes it read back to the request as its body before the check: a token in the standard form field (`csrfmiddlewaretoken`) is read from them, exactly as a token in the `X-CSRFToken` header is (#1741 review). A request that fails either is recorded (`unauthenticated` or `denied`) and never reaches steps 4 and 5. This is the enforcement point `req-tap-cares-receiver-gate-12` tests. For every other authenticator the step does nothing.
4. **Bind the caller.** Only after the authenticator reported success, bind who the request runs as around the next step, as a collector run binds its actor (`req-tap-cares-receiver-actor`; owner ruling 2026-12-05, Q72a). When the authenticator yields a TAP user (`principal_kind = tap_user`: `tap_auth.oauth_bearer`, the token's human; `tap_auth.session`, the logged-in user), the gate binds `acting_as(<that User>)`, so the handler runs with that user's live permissions. When it yields no TAP user (`principal_kind = external`: a signed webhook, a shared-secret sender), the gate binds the shared receiver actor with `acting_as(get_builtin_actor(RECEIVER))`. The caller, delegator, client, scopes and external principal the authenticator reported go on the request's record and on the batches it writes (on a batch inside `metadata.reception`, beside the actor the handler ran as, `receiver_actor`; never a new top-level key). The scopes do not narrow anything at the gate: a handler that dispatches calls applies them once at the top of each call (for `/mcp`, `req-tap-cares-receiver-mcp`).
5. **Handle.** Call the receiver's `handle(ctx)` inside that binding. The handler sees the body only now, after the sender is verified.
6. **Finished record.** When the request's lifetime ends, write the full *finished* record (`req-tap-cares-receiver-record`), whatever happened above, exactly once, from the response's `close()` (below).

**One serving decision per request** (round 6 of PR #1619). At step 1 the gate takes one request-local snapshot of the receiver's serving state and its binding (the bound revision, dependency values and served-code digest) and attaches it to the request. **Pinning a stored `module` Search's resolved runner callable in the snapshot is deferred** (owner ruling 2026-12-04, Q51, moving Q39a to Backlog: "we don't need to pin the search at this time, it's a backlog item for a future super duper paranoid security pass"). In this version the snapshot pins no runner: a `grid.search.run` dispatch inside a receiver request resolves the Search's `runner_key` as any dispatch does, and a changed dispatch mapping stales the receiver at the next request through its served code (`req-tap-cares-receiver-activation`). Pinning, and refusing a run whose mapping changed mid-request, is `req-tap-cares-receiver-gate-11`, in Backlog. The receiver route's resolver, the login-wall exemption, the CSRF branch and every later gate step read that snapshot, never the registry again, for the whole life of the request. A receiver activated, deactivated, reloaded or made stale while a request is in flight therefore changes nothing about that request: the next request takes a new snapshot. This is also what lets a reload let in-flight requests finish on the old binding (`req-tap-cares-receiver-activation`).

**When the lifetime ends.** It ends when the server has finished with the response: the body has been sent or the server has seen the client disconnect. It does not end when `handle` returns, nor in the middleware's own `finally`, which runs before the server sends anything. The layer that marks the end is the WSGI response's `close()`, which the server calls after sending the body or on a disconnect, and from which Django fires `request_finished`. The gate attaches the record to that `close()`, for an ordinary response and for a streaming or iterator response alike; an iterator response is wrapped so the gate counts what it yields. `close()` alone does not say why it was called: telling a client that went away from a response that completed, through a serving-layer disconnect signal, is Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`).

**Byte counts.** `out_bytes` is what the gate's wrapper handed to the server, an upper bound on what reached the client, since the server may have buffered bytes it never delivered. `in_bytes` is what the gate read from the input stream.

**The time bound.** The serving process's own worker timeout (`req-tap-serving-budgets`, budget 2) is the bound on any request in this version, a slow upload and a slow client included (owner ruling 2026-12-05, Q70). It is a serving-profile setting with its value set there; this spec names it as the bound and sets none.

**CSRF follows the authenticator** (owner ruling 2026-12-04, Q45). A serving receiver whose authenticator is `tap_auth.session` gets Django's CSRF check, as any cookie-authenticated view does, run by the gate itself at step 3a, with the login check, before `handle`. Every other serving receiver's path is CSRF-exempt, because no cookie authenticates there. There is no separate CSRF switch, so cookie authentication with CSRF off cannot be configured. A non-serving receiver's path is not exempt (`req-tap-cares-receiver-node`). An uncaught exception in the handler answers `500` with no exception text and is recorded with outcome `error`.

**A safe method never writes** (#1741 review). Django's CSRF check exempts the safe methods (`GET`, `HEAD`, `OPTIONS`, `TRACE`, RFC 9110), so a session receiver's write on one would be a cross-site write. `ctx.submit_grift` therefore refuses, before any `ReceptionJob` opens, while handling a request whose method is safe, for every receiver whatever its authenticator; a handler that tries raises, and the request answers `500` with outcome `error`. A receiver that writes declares an unsafe method (`POST`, say) in `methods`.

**A failure keeps no request content** (#1741 review). An exception the authenticator or the gate itself raises answers `500`, outcome `error`, and is logged with its class, where it was raised (file, line and function only), the receiver key and the correlation id; never its message or arguments, which may hold a header value or the body. An `InboundRequest`'s repr names its headers and the body's size and shows no header value or body byte. A handler's exception is kept on its `ReceptionJob` as its class only.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-gate-1 | Not Serving Is Unmounted | Implemented | A request to an inactive or stale receiver gets a response byte-identical to the same request with no receiver registered: an anonymous one the same login redirect, an authenticated one (session or bearer) the same answer, and a cookie-authenticated POST without a CSRF token the same CSRF refusal; the receiver's authenticator and handler are not called and it reads nothing of the body; the finished record carries outcome `inactive`. | Q23c; anonymous case made identical in round 4, routing and CSRF in round 5, PR #1619. |
| req-tap-cares-receiver-gate-2 | Order Holds | Implemented | A test receiver whose authenticator and handler count their calls shows: an over-limit request reaches neither; a failed authentication never reaches the handler; every request writes exactly one started and one finished record. | |
| req-tap-cares-receiver-gate-3 | Cookies Ignored | Implemented | A request to a serving receiver whose authenticator is not `tap_auth.session`, carrying only a valid session cookie, is refused as unauthenticated, and the session store is not read. | Session authenticator excepted, owner ruling 2026-12-04, Q45. |
| req-tap-cares-receiver-gate-4 | No CSRF On Non-Session Receivers, Unchanged Elsewhere | Implemented | A POST to a serving receiver whose authenticator is not `tap_auth.session`, with valid receiver credentials and no CSRF token, succeeds; the same POST to that path while the receiver is not serving gets the CSRF decision it would get with no receiver registered; a cookie-authenticated POST to any other path behaves exactly as before. | Not-serving case, round 5, PR #1619. Session authenticator excepted, owner ruling 2026-12-04, Q45. |
| req-tap-cares-receiver-gate-12 | Session Receiver Checks CSRF | Implemented | A serving test receiver whose authenticator is `tap_auth.session` refuses a session-authenticated POST without a CSRF token with Django's CSRF failure, before its handler runs, and accepts the same POST with a valid token, whether the token is sent in the `X-CSRFToken` header or in the `csrfmiddlewaretoken` form field of the body the gate read (the handler still gets that body whole); an anonymous request to it gets the normal login redirect. | Owner ruling 2026-12-04, Q45. Form-field token, #1741 review. |
| req-tap-cares-receiver-gate-13 | Bearer Receiver Ignores The Session | Proposed | A serving test receiver whose authenticator is `tap_auth.oauth_bearer`, sent a request carrying a valid session cookie and no bearer token, refuses it `401` with `WWW-Authenticate`, never treating the session's user as the caller, and the session store is not read; with a valid bearer token and a session cookie for a different user, the caller is the token's. | Owner ruling 2026-12-04, Q45. |
| req-tap-cares-receiver-gate-5 | Body Unread Until Verified | Implemented | A request whose authentication fails does not cause the handler, or any JSON or form parser, to read its body. | Parse-before-verify rejected. |
| req-tap-cares-receiver-gate-6 | Stalled Upload Freed | Backlog | Over a real socket against the real serving profile (not a test client), a request that sends its headers and then stalls mid-body, with the read blocked on the socket, is answered `408` at `request_deadline_seconds` after it entered the gate because the read's socket timeout fires, its in-flight slot is free for the next request, and one finished record with outcome `deadline_exceeded` is written; the authenticator and handler are not called. A request whose body keeps arriving, a few bytes at a time, slower than it would take to finish before the deadline, is likewise answered `408` at `request_deadline_seconds` after it entered the gate: progress does not extend the deadline. | Codex review, PR #1619; slow-progress case, round 6. Moved to Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later"; until then the worker timeout bounds a stalled upload. |
| req-tap-cares-receiver-gate-7 | Disconnected Stream Recorded Once | Backlog | Over a real socket against the real serving profile (not a test client), with the client closing its socket mid-response, a handler returning an iterator response whose client disconnects mid-stream holds its in-flight slot (renewing its lease, past the request deadline if need be) until the server calls the response's `close()`, then frees it and writes exactly one finished record with outcome `client_disconnected` and the bytes the wrapper yielded; an ordinary or streamed response that completes writes its record from `close()`, after the last byte was handed to the server, not when `handle` returned nor in the middleware's `finally`. A response to a client that stops reading without closing keeps its slot past `request_deadline_seconds`, bounded only by the serving layer's send or worker timeout, and its finished record, written at `close()`, carries the outcome reported then. | Codex review, PR #1619; blocked-write case, round 6. Moved to Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later". |
| req-tap-cares-receiver-gate-10 | One Snapshot Per Request | Implemented | With a receiver deactivated (or reloaded) by a test hook after the gate's step 1 but before URL resolution and the login wall run, that request is still routed, exempted and handled under the snapshot taken at step 1, and the next request is decided under the new state; no step of one request sees a different serving decision from another. With the receiver unregistered, or its authenticator changed, after step 1, URL resolution still matches its path and chooses its CSRF branch from the snapshot. | Round 6, PR #1619. Registry-change case, #1741 review: the route read the live registry. |
| req-tap-cares-receiver-gate-11 | Pinned Runner Or Refused | Backlog | With a stored `module` Search's `runner_key` changed by a test hook after a request's gate entry and before its `grid.search.run` dispatch, the request either runs the approved, pinned callable or is refused before any runner executes; the newly mapped callable never runs inside that request. | Round 9, PR #1619. Owner ruling 2026-12-04, Q39a. Moved to Backlog by owner ruling 2026-12-04, Q51: "we don't need to pin the search at this time, it's a backlog item for a future super duper paranoid security pass." |
| req-tap-cares-receiver-gate-8 | Serving Layer Lost After Activation | Backlog | A receiver activated on a serving profile that provides both features, then restarted into one that lacks either, answers every request as an unmounted path, never reads a request body or calls its authenticator, records outcome `inactive` with reason `serving_layer`, and reports health `failed`. Likewise a receiver activated under one worker timeout and restarted onto a longer one (longer than `activated_worker_timeout`, or long enough that `slot_lease_seconds` is no longer strictly greater than the timeout plus kill latency) is not serving from the first request after the restart, with the same answer and record, until a reload re-checks and binds the new timeout. | Round 4, PR #1619; worker timeout, round 8. Moved to Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later". |
| req-tap-cares-receiver-gate-9 | Worker Death Leaves A Started Record | Proposed | With a worker killed mid-request on the real serving profile, the log holds that request's started record and no finished record; every request that completes holds exactly one of each. | Round 4, PR #1619. |

## Limits Required, Values Measured
----
RID: `req-tap-cares-receiver-limits`

Status: `In Development`

A receiver's limits are those its handler's limits schema names. In this version the `https` handler names one, `max_body_bytes` (owner ruling 2026-12-05, Q70: "working first, lock down later"). Limits are **required settings with no default**: core sets no value, minimum or maximum, and nothing in code supplies one. The values are measured on the receiver's real traffic shape and brought to the owner, with what breaks if each is wrong in either direction.

Limits are operator settings, so they live on the receiver's run configuration, in a core-owned field `receiver_limits` beside the receiver's own `settings`, validated at save against the handler's limits schema. A receiver whose configuration does not set every limit cannot be activated (`req-tap-cares-receiver-activation`). The gate serves the limits of the bound revision, so a changed limit is staged and takes effect at the next reload (owner ruling 2026-12-04, Q32a). Limits on the configuration and per-receiver limits checked before authentication are owner ruling 2026-12-04, Q31.

**The body-size limit.** A body over `max_body_bytes` is answered `413` with outcome `too_large`. The handler refuses a declared `Content-Length` over the limit before reading anything, and otherwise takes at most `max_body_bytes` plus one byte from `wsgi.input` and refuses a body that fills it; what the serving layer buffers below `wsgi.input` is the server's (`req-tap-cares-receiver-protocol`; #1716 review). A slow or stalled client is bounded by the serving layer's existing worker timeout, not by a limit of its own.

**Backlog** (owner ruling 2026-12-05, Q70: "working first, lock down later"): the in-flight, rate, request-deadline and lease limits (`max_in_flight`, `requests_per_window`, `window_seconds`, `request_deadline_seconds`, `slot_lease_seconds`), the admission tables they are counted in, lease renewal and its per-worker fail-closed rule, rate history across reloads, and the kill latency that bounds a lease. Their design is kept, unbuilt, in `req-tap-cares-receiver-backlog`, and their criteria below are Backlog.

The receiver's limits are per receiver. A consumer's own bounds apply on top: `/mcp` also enforces `tap_ai`'s per-caller bounds (`req-tap-ai-bounds`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-limits-1 | No Defaults | Proposed | No limit has a value in code; a test asserts the handler's limits schema has no `default` and that a configuration missing any limit is reported unset. | Built so far, the schema half: the `https` limits schema carries no default and validation names each missing limit; registration refuses any handler's limits schema with a default, an unrequired limit or `patternProperties`. Not built: the configuration's `receiver_limits` field, which comes with activation. |
| req-tap-cares-receiver-limits-11 | Body Size Bounded | Implemented | The `https` handler's body reader refuses a declared `Content-Length` over `max_body_bytes` with a `413` refusal labelled `too_large` before reading any byte of the body, and refuses a body without one, or a `wsgi.input` that yields more than it declared, after taking at most `max_body_bytes` plus one byte from `wsgi.input`; a body within the limit is returned whole. The bound is on bytes returned to the application; the tests use synthetic streams and claim nothing about HTTP framing or server buffering. | Owner ruling 2026-12-05, Q70. The gate's answer and record are `-limits-2`. Wording narrowed 2026-12-05 to what the tests show (#1699 review, round 2). |
| req-tap-cares-receiver-limits-2 | Body Limit Answers | Implemented | A request to a serving receiver whose body is over `max_body_bytes` is answered `413` and recorded with outcome `too_large` and the limit's name; the authenticator and handler are not called. | Elastic, Vector. The `429`, `503` and `408` answers moved to `-limits-12`, owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-12 | Other Limits Answer | Backlog | Over the rate answers `429` with `Retry-After`, at `max_in_flight` `503`, a body still arriving at `request_deadline_seconds` `408`; each is recorded with its own outcome and the limit's name. | Split from `-limits-2`; Backlog by owner ruling 2026-12-05, Q70: "working first, lock down later". |
| req-tap-cares-receiver-limits-3 | Deadline Bounds The Request | Backlog | A handler still running past `request_deadline_seconds` has its `ReceptionJob`, if any, closed `abandoned` / `deadline_exceeded` by the mop-up, and any later `ctx.submit_grift` from it is refused; a handler that returned before its deadline is never abandoned, however long its response takes to deliver. | Core cannot stop the thread, as for actions. Delivery case, round 7. Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-4 | Same Caps On Every Worker | Backlog | On the real serving profile with several web workers, requests to one receiver spread across the workers are refused `503` once `max_in_flight` are open in total and `429` once `requests_per_window` arrive in total; a worker killed while holding a slot leaves it free once its lease lapses, `slot_lease_seconds` after the last renewal. | Round 4, PR #1619; lease, round 5; admission table, round 6. Runs on the stack. Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-5 | Live Overrun Keeps Its Slot | Backlog | On the real serving profile, with `max_in_flight` slots held and one handler running past `request_deadline_seconds` in a live worker, a new request is still refused `503`; after that worker is killed, the slot frees once renewals stop and `slot_lease_seconds` passes, and the next request is admitted. | Round 5, PR #1619. Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-6 | Exactly The Cap Under Contention | Backlog | With `max_in_flight` = N and N + k requests arriving simultaneously across several workers, exactly N are admitted and k refused `503`; with `requests_per_window` = M and M + k requests in one window, exactly M are admitted. | Round 6, PR #1619 (external review). Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-9 | Lease Outlasts Confirmed Termination | Backlog | Activating or reloading a receiver whose `slot_lease_seconds` is below, or exactly equal to, the serving layer's worker timeout plus its kill latency is refused, the refusal naming all three values; so is one whose serving integration reports no kill latency. On the real serving profile, with worker A holding a slot and its renewals made to fail while its handler keeps running, worker B refuses new requests at the cap until A's worker timeout plus kill latency has passed and A is gone, and only then admits into that slot. | Round 7, PR #1619; kill latency and the equal boundary, round 9. Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-10 | Rate History Survives Reload | Backlog | With a receiver bound to a short `window_seconds`, then reloaded onto a longer one, requests admitted before the reload that fall inside the longer window still count against `requests_per_window` after it, and where the history kept is shorter than the new window the old window and rate keep applying until it is whole; a request in flight under the old binding prunes no admission event. | Round 9, PR #1619. Retention and the raised-window rule, Q48c (#1662). Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-7 | Nothing Culled | Backlog | Leases and admission events are not cache entries: filling the Django cache past its cull threshold leaves every live lease and in-window event counted, and admission unchanged. | Round 6, PR #1619. Moved to Backlog by owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-limits-8 | Failed Renewal Fails Admission Closed | Backlog | With a handler holding a slot in one worker and that worker's lease renewal made to fail, every new request that worker receives for that receiver is refused `503` and the running handler continues, while another worker still admits under the cap; once a renewal or lease reconciliation succeeds in the first worker, it admits again under the cap. | Round 6, PR #1619. Scoped to the worker that saw the failure (#1662). Moved to Backlog by owner ruling 2026-12-05, Q70. |


## Authenticators
----
RID: `req-tap-cares-receiver-authenticators`

Status: `In Development`

An **authenticator** decides who sent a request. It receives the request's method, path, headers, raw body bytes and the receiver's `ReceiverConfig`, and reports through the context, exactly once: `ctx.authenticated(...)` or `ctx.authn_failed(reason)`. Core always calls it, records what it reported, and treats one that reports neither or both as `authn_failed("no_verdict")`. A receiver names a core authenticator in `AUTHENTICATOR` or supplies its own `Authenticator` subclass; either way core calls it the same way and records it the same way (Q26a).

**The core library**, small by intent:

- **`tap_auth.oauth_bearer`** (first). It is `tap_auth`'s, not `tap_cares`': it validates the bearer token as `spec-tap-auth-agent-oauth-v0.md` requires, including that the token's resource is this receiver's resource (`req-tap-auth-oauth-audience`), refuses a token in a query parameter, and reports the token's human as caller (`principal_kind = tap_user`), with the OAuth client as client and the token's scopes, so the gate runs the request as that human (`req-tap-auth-oauth-delegated-actor`; owner ruling 2026-12-05, Q72a). Its `401` carries `WWW-Authenticate` naming the protected-resource metadata. It never forwards the token.
- **`tap_auth.session`** (owner ruling 2026-12-04, Q45). Also `tap_auth`'s: it reads TAP's normal login session cookie and reports the logged-in user as caller (`principal_kind = tap_user`), with no delegator, client or scopes. It is the only authenticator through which a receiver consults cookies. A receiver that names it gets Django's CSRF check and the normal login-wall behaviour (`req-tap-cares-receiver-gate`, `req-tap-cares-receiver-node`). **CSRF follows the authenticator:** every other authenticator, `tap_auth.oauth_bearer`, signed webhooks and a receiver's own, never consults cookies and is CSRF-exempt, and there is no separate CSRF switch, so cookie authentication with CSRF off cannot be configured.
- **`signed_webhook`** (Backlog until a consumer needs it). Standard Webhooks: HMAC over `id.timestamp.raw_body` with the secret from the receiver's envelope, constant-time comparison, a timestamp tolerance that is a required setting, several signatures accepted for rotation, unknown signature schemes ignored. The caller is not a TAP user; the claimed sender is recorded as the external principal.

**No authenticator but `tap_auth.session` can read a cookie** (tap#1662 review, final AI review: "forbid cookie reads by any authenticator except `tap_auth.session`, or apply CSRF whenever an authenticator reads a cookie"; this spec chose to forbid, 2026-12-05). The gate hands every other authenticator, core's or a receiver's own, the request's headers with the `Cookie` header removed, and no session user, so a custom authenticator cannot authenticate by cookie and CSRF never has to follow it. Only `tap_auth.session` is handed a way to read the logged-in user, and it is the one authenticator CSRF is checked for.

**In this version** core ships `tap_auth.session` only. `tap_auth.oauth_bearer` lands with the OAuth bearer validation of `spec-tap-auth-agent-oauth-v0.md`; until then a receiver naming it is refused at registration as an authenticator core does not ship (`-class-3`). An authenticator that fails a request may name its challenge (`WWW_AUTHENTICATE`), which the gate sends with the `401`; a session receiver's failure is answered with the login wall's own redirect instead (step 3a).

**Failure reasons** are an open list with documented conventions: `missing`, `malformed`, `expired`, `revoked`, `wrong_audience`, `bad_signature`, `replay`, `unknown_principal`, and core's own `no_verdict`. A receiver's own authenticator may report another reason only if the receiver's `LABELS` declares it, under the label rule of `req-tap-cares-receiver-context`; anything else is recorded as `invalid_label`, never as given.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-authenticators-1 | Always Called, Always Recorded | Implemented | For every request that passes the limits, the authenticator is called once and the record carries its verdict, principal kind and reason; a verdict of neither or both is recorded `no_verdict` and answered `401`. | |
| req-tap-cares-receiver-authenticators-2 | OAuth Bearer Checks Audience | Proposed | Through the OAuth bearer authenticator, a token issued for another resource, one with no resource, an expired or revoked token and a query-parameter token are each refused `401` with `WWW-Authenticate`, and recorded with the matching reason. | `req-tap-auth-oauth-middleware-3`. |
| req-tap-cares-receiver-authenticators-3 | Own Authenticator Treated Alike | Implemented | A receiver's own `Authenticator` subclass is called and recorded exactly as a core one is. | The sample receiver proves it end to end; a test receiver's own authenticator proves it at the gate. |
| req-tap-cares-receiver-authenticators-4 | No Credential In The Record | Implemented | No token, signature, secret or authorization header value appears in any record or log line; only the credential handle the authenticator reports (an id, never the secret) is kept. This holds when the authenticator raises with the `Authorization` value, and the `InboundRequest` itself, in its exception: the request answers `500`, outcome `error`, and neither the log (message or traceback) nor the record holds the value. | Raising case, #1741 review. |

## The Receiver Actor
----
RID: `req-tap-cares-receiver-actor`

Status: `In Development`

**Receivers run as one shared program actor, copied from collectors.** Owner direction, George, 2026-12-05: *"receivers should get grid read at the start. We don't need to do fancy things like you're describing. We want to get the receiver working first then we can sort out locking down the security. Also checking permissions on each operation has already been ruled against and we accept batches test permissions at the top then proceed. Same rules apply here. Don't recreate the wheel look at what collectors already have for this."*

**A request whose authenticator yields a TAP user runs as that user** (owner ruling, George, 2026-12-05, Q72a: "yes"). An MCP call, and any receiver request whose authenticator reports a TAP user (`principal_kind = tap_user`: `tap_auth.oauth_bearer` and `tap_auth.session` today), runs with the permissions of that user. This follows the MCP authorization specification (https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization) and OAuth delegation practice, where what a delegated call may do is the user's live permissions intersected with the client's policy and the token's scopes, enforced by the server; and it avoids the "unscoped privilege inheritance" OWASP's Agentic Top 10 (2026, ASI03) warns against, which a shared actor holding more than the caller is. It reuses what exists: `acting_as` binds a user exactly as it binds a program actor, and the user's capabilities are checked once at the top of each batch or call, as a collector's are; there is no per-operation check and no new policy machinery (PR #1695's per-check intersection in policy stays rejected).

- **Bound by the gate after authentication.** When the authenticator reports a TAP user, the gate binds `acting_as(<that User>)` around `handle` (`req-tap-cares-receiver-gate`, step 4), and the handler's reads and batches are authorized as that user, once at the top of each, through the ordinary service layer. A user lacking a capability a batch or call needs is refused it, exactly as in the UI. What the user may do is looked up live at each check, so a capability removed is refused on the next call.
- **The shared actor is for no-user senders and bookkeeping.** The shared `tap_cares.receiver` actor is bound only when the authenticator yields no TAP user (a signed webhook, a shared-secret sender, `principal_kind = external`), and for core's own reception bookkeeping, the `ReceptionJob` records and the `Receiver` health, whoever the caller is.

The shared actor copies the collector's exactly:

- **The actor and its group.** Auth sync mints one protected program actor, `tap_cares.receiver`, a member of exactly one protected group of the same name, whose role in `tap_auth/tap_auth.roles.json` holds `grid.read`, `grid.write`, `grid.import_grift` and `cares.record_receptions` (`tap_auth/sync.py`: `GROUP_RECEIVER`, `ACTOR_RECEIVER`, and `_ensure_program_actor(ACTOR_RECEIVER, GROUP_RECEIVER)` in `sync_builtin_actors`), as it mints `tap_cares.collector` and `tap_cares.emitter`. `tap_auth.actors.RECEIVER` names it for `get_builtin_actor`. The role is program-only, so login configuration cannot grant it to a person, and the actor has no usable password, so it cannot log in (`req-tap-auth-builtins`). The grant is interim and deliberately global, like the collector's: every receiver shares it.
- **Bound by the gate after authentication, for a no-user sender.** Once an authenticator that yields no TAP user reports success (`req-tap-cares-receiver-gate`, step 3), the gate binds the actor with `acting_as(get_builtin_actor(RECEIVER))` (`tap_auth/actors.py`) and calls the handler inside that block, as a collector run binds `tap_cares.collector` (`tap_cares/tasks.py`, `run_collector`). Nothing runs as the receiver actor before authentication succeeds, and `acting_as` restores the prior context when the handler returns. The authenticated caller, delegator, client, scopes and external principal are recorded (`req-tap-cares-receiver-record`).
- **The role does not narrow anything until lockdown.** Until `req-tap-cares-receiver-lockdown` is built, what a request through a receiver whose authenticator yields no TAP user may do is what `tap_cares.receiver` holds, and what a request whose authenticator yields a TAP user may do is what that user holds (and, for `/mcp`, what the token's scopes allow, `req-tap-cares-receiver-mcp`). The receiver's `ROLE` does not narrow either. This replaces the interim of owner ruling 2026-12-05, Q71, under which every receiver, `/mcp` included, ran as `tap_cares.receiver` whoever the caller was; Q71's other holding, that lockdown is not a precondition of activating a receiver, stands (owner ruling 2026-12-05, Q72a).
- **Permissions checked at the top, as for batches.** The handler reads the grid and writes through the ordinary service layer as the bound caller, the user or the receiver actor. Each batch (`write_batch`, `grift_import`, and `ctx.submit_grift`, which imports through `grift_import`) is authorized once at its top and then proceeds, exactly as a collector's is; there is no per-operation check and nothing receiver-specific in `tap_auth.policy`. The receiver's own records (its `ReceptionJob` lifecycle and its `Receiver` health) are always written as the shared receiver actor, whoever the caller is, on a batch authorized at its top for `cares.record_receptions`, so a user needs no bookkeeping capability to use a receiver.
- **`ROLE` is declared, not yet enforced.** A receiver class still declares its `ROLE` and registration still checks it (`req-tap-cares-receiver-class`), so the ceiling can be added later without changing any receiver.

The per-receiver actor, the role ceiling with its request-restriction scope, and the bookkeeping marker (owner rulings 2026-12-04, Q24b, Q28a, Q31, Q41; rounds 6 to 9 of PR #1619) are not built. They are kept as unbuilt design in `req-tap-cares-receiver-lockdown`, to be taken up once receivers work.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-actor-4 | Who Ran It Is Recorded | Implemented | Every request's record carries the receiver key, the actor the handler ran as (the authenticated TAP user, or `tap_cares.receiver`), the caller actor, the delegator, the client, the scopes the authenticator reported (`null` when its credential carries none) and, for a non-TAP caller, the claimed external principal; a batch written by the request carries the same in its `metadata.reception`. | Changed 2026-12-05: the actor the handler ran as may be the user (owner ruling Q72a). Scopes and the batch's actor added, #1741 review. |
| req-tap-cares-receiver-actor-11 | Shared Actor After Sync | Implemented | After auth sync, one protected program actor `tap_cares.receiver` exists, a member of exactly the protected group `tap_cares.receiver`, whose grants are exactly `grid.read`, `grid.write`, `grid.import_grift` and `cares.record_receptions`; a second sync creates no second actor or group and changes no grant, and a stray grant or group membership is removed. | Owner direction 2026-12-05. |
| req-tap-cares-receiver-actor-12 | Program-Only | Implemented | The receiver actor is `program`-kind with no usable password; a password set on it is repaired by the next sync; a password login as it fails; its role is assignable to programs only and is not login-grantable. | Mirrors `tap_cares.collector`. |
| req-tap-cares-receiver-actor-13 | Reads And Writes Under acting_as | Implemented | With no other actor bound, `acting_as` the receiver actor reads a node, writes a small batch through `write_batch` and imports one through `grift_import`, each batch authorized once at its top and attributed to `tap_cares.receiver`. | Owner direction 2026-12-05. |
| req-tap-cares-receiver-actor-14 | Bound Only After Authentication | Implemented | Through a test receiver whose authenticator yields no TAP user, a request whose authentication fails runs nothing as `tap_cares.receiver` (no read, no batch); one that authenticates runs its handler with `tap_cares.receiver` bound, and no actor binding from the request survives the handler's return. | Needs the gate. Changed 2026-12-05: scoped to no-user authenticators (owner ruling Q72a; the user case is `-15`). |
| req-tap-cares-receiver-actor-15 | A User-Yielding Authenticator Runs As The User | Proposed | Through a test receiver whose authenticator is `tap_auth.oauth_bearer`, and through one whose authenticator is `tap_auth.session`, an authenticated request runs its handler with the authenticated TAP user bound (the policy sees that user as the actor, not `tap_cares.receiver`), a request whose authentication fails runs nothing as anyone, and no actor binding from the request survives the handler's return. | Owner ruling 2026-12-05, Q72a. Built so far: the `tap_auth.session` half. Not built: the `tap_auth.oauth_bearer` half, which waits for that authenticator. |
| req-tap-cares-receiver-actor-16 | A User Lacking The Capability Is Refused | Implemented | Through a user-yielding test receiver whose handler reads the grid, a TAP user lacking `grid.read` is refused that read, checked once at its top, with the policy's ordinary denial, and the same request from a user holding `grid.read` succeeds; the shared receiver actor's own `grid.read` never stands in for the user's. The request's reception bookkeeping is still written, as `tap_cares.receiver`. | Owner ruling 2026-12-05, Q72a. |
| req-tap-cares-receiver-actor-17 | Attribution Names The User | Implemented | A batch written by a user-yielding receiver's handler is attributed in grid history to the authenticated TAP user, and the request's finished record names that user as the actor the handler ran as; the `ReceptionJob`'s lifecycle batch is attributed to `tap_cares.receiver`. | Owner ruling 2026-12-05, Q72a. |

**Retired IDs.** `-1`, `-2`, `-3` and `-5` to `-10` are not reused. They carried the per-receiver and ceiling design and moved, with their meaning, to `req-tap-cares-receiver-lockdown` (owner direction 2026-12-05): `-1` is now `lockdown-1`, `-2` is `lockdown-2`, `-5` is `lockdown-3`, `-3` is `lockdown-4`, and `-6` to `-10` are `lockdown-5` to `lockdown-9`. The shared-actor criteria take fresh IDs from `-11`; the run-as-the-user criteria (owner ruling 2026-12-05, Q72a) continue from `-15`.

## The Reception Context
----
RID: `req-tap-cares-receiver-context`

Status: `Implemented`

`ReceptionContext` is core-owned, one per request, and kept in core's frame. Its calls are the vocabulary every receiver and authenticator uses; their names are fixed so records read the same for every receiver.

| Call | What it does |
| --- | --- |
| `ctx.authenticated(principal_kind, principal, *, delegator=None, client=None, scopes=None, credential_handle=None)` | The authenticator's success verdict. `principal_kind` is `tap_user` or `external`. `scopes` is optional, set by an authenticator whose credential carries them (the OAuth bearer authenticator passes the token's scopes); `None` means the credential carries no scopes, not "no access". `credential_handle` identifies the credential (a token id, a signing key id), never the secret |
| `ctx.authn_failed(reason)` | The authenticator's failure verdict, with a reason from the open list |
| `ctx.authorize(operation, capability)` | Authorizes the bound caller (the authenticated TAP user, or the shared receiver actor, Q72a) through `tap_auth.policy`; a denial raises and shares the request's correlation id with the policy's own denial log line |
| `ctx.operation(label)` | Names what the request is doing (`tools_call.grid.query`, `ingest`); an identifier under the label rule below, recorded in order |
| `ctx.payload_rejected(reason)` | The handler refuses the payload's shape or content; recorded, and the handler answers `400` or `422` |
| `ctx.answer(status, body, *, content_type)` | The handler's reply, given once; the protocol handler sends it after `handle` returns. A handler that returns without answering is answered `500` and recorded `error` with reason `no_answer` (added 2026-12-05: the handler needs a way to reply that is the same for every receiver; approved as receiver vocabulary, owner ruling 2026-12-05, Q84c) |
| `ctx.body` | The raw body bytes, set by the gate only after authentication succeeded (step 5); approved as receiver vocabulary, owner ruling 2026-12-05, Q84c |
| `ctx.respond(status, in_bytes, out_bytes)` | What was answered, as sizes; called by the protocol handler, not by plugin code |
| `ctx.submit_grift(document, ...)` | The only grid-write path: opens the request's `ReceptionJob` on first use, then imports one batch as `CollectorBase.submit_grift` does, stamped with `metadata.receiver` and `metadata.reception`. Refused on a safe method (`req-tap-cares-receiver-gate`, "A safe method never writes"). With `on_rejection="return"` the handler gets the import's errors, and a rejection still fails the reception (`req-tap-cares-receiver-record`) |
| `ctx.reception_job_id` | The open `ReceptionJob`'s id, or `None` when the request has written nothing |

**Validate before writing.** A handler validates a payload before calling `ctx.submit_grift`; a payload that fails is `payload_rejected` and writes nothing (`req-tap-cares-v0-receiver-2`, carried here).

**Labels come from a declared vocabulary, never from request text** (rounds 7 and 8 of PR #1619). An `authn_failed` reason, an `operation` label and a `payload_rejected` reason are recorded as given only when both hold:

- it is in the receiver's declared `LABELS` (`req-tap-cares-receiver-class`) or among core's own conventions (the authentication reasons `missing`, `malformed`, `expired`, `revoked`, `wrong_audience`, `bad_signature`, `replay`, `unknown_principal`, `no_verdict`, and the outcomes and reasons this spec names, such as `origin_not_allowed`, `header_body_mismatch` and `unknown_tool`);
- it matches `^[a-z][a-z0-9_.]{0,63}$`.

Any other value is recorded as `invalid_label`, never as given, whether or not the secrets masker knows it. The pattern constrains only a value's shape. Identifier-shaped request text (a token id, a user name, a tool name an attacker made up) would pass the pattern; the vocabulary is what stops it. So no request content can reach a record through these three calls.

A receiver whose operations name entries of a registry builds its labels from the registry's own names, never from request text. For example, for `/mcp` (Backlog, `req-tap-cares-receiver-mcp`), the operation label is built from the registry's own name for the tool the call resolved to (`tools_call.<registered tool name>`), never from the request's text. A tool name that resolves to no registered, listed tool is labelled `unknown_tool` (a core convention; the `tap_ai` call record names it `<unknown>`) and refused `unknown_tool`. The MCP plugin's `LABELS` enumerates `tools_call.` plus each registered tool name, which the registry, not the request, supplies.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-context-1 | Standard Calls Recorded | Implemented | A test receiver that calls each context method once produces one finished record carrying the verdict, the operation labels, the rejection reason and the sizes, in order. | |
| req-tap-cares-receiver-context-2 | Denial Shares The Id | Implemented | A denial raised by `ctx.authorize` and the `tap_auth.policy` denial log line for it carry the same correlation id as the request's record. | The policy's denial line carries it as its `resource` (resource type `tap_cares.reception`); policy is unchanged. |
| req-tap-cares-receiver-context-3 | Rejected Payload Writes Nothing | Implemented | A request whose handler calls `payload_rejected` and returns opens no `ReceptionJob` and imports no batch. | |
| req-tap-cares-receiver-context-4 | Labels Never Carry Request Text | Implemented | A test receiver passes an arbitrary sensitive value, not registered with the secrets masker, as an `authn_failed` reason, an `operation` label and a `payload_rejected` reason, once shaped to fail the label pattern and once identifier-shaped (matching the pattern) but not in its `LABELS` or core's conventions; every time it is recorded as `invalid_label`, and the value appears in no record or log line. A value in its `LABELS` is recorded as given. A test receiver that labels its operations by a registry's names, given an identifier-shaped name the registry does not hold, labels it `unknown_tool`, never with the given name (the `/mcp` case, when built). | Round 7, PR #1619; vocabulary, round 8. |

## One Record Per Request, A Run Only For Writes
----
RID: `req-tap-cares-receiver-record`

Status: `In Development`

**Every request writes one started record and at most one finished record** (Q23d; the started record added in round 4 of PR #1619), both with message code `tap_cares.reception` (`req-tap-logging-message-object`), through the secrets masker, and sharing the correlation id. The *started* record is written as the request enters the gate and carries only the correlation id, the receiver and the time. The *finished* record is the request's record proper, shaped like `tap_ai.audit.CallRecord` (`req-tap-ai-audit`) and written once, when the request's lifetime ends (`req-tap-cares-receiver-gate`). A started record with no finished record means the worker died mid-request. The finished record carries identities and sizes, never content: correlation id, receiver key, protocol, receiver actor, caller actor, delegator, client, principal kind, external principal, credential handle, scopes (as the authenticator reported them, `null` when its credential carries none), authentication verdict and reason, method, operation labels, rejection reason, `in_bytes`, `out_bytes`, status, duration, outcome, and the `ReceptionJob` id when there is one. Outcomes are an open list with conventions: `ok`, `inactive`, `method_not_allowed`, `too_large`, `rate_limited`, `busy`, `unauthenticated`, `denied`, `rejected`, `deadline_exceeded`, `client_disconnected`, `error`. `in_bytes` is what the gate read; `out_bytes` is what it handed to the server, an upper bound on what reached the client (`req-tap-cares-receiver-gate`). The outcomes `rate_limited`, `busy`, `deadline_exceeded` and `client_disconnected` are reported once the lockdown that produces them is built (Backlog, owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`).

**Reads are logged, not stored.** A request that writes nothing to the grid has no run node, consistent with `tap_ai`'s ruling that reads are logged rather than stored. This amends `req-tap-cares-v0-run-record-1` ("Every Execution Has A Run Node"), whose text stands; the amendment is the new `req-tap-cares-v0-run-record-5`.

**A request that writes gets one short run.** The first `ctx.submit_grift` opens a `ReceptionJob` through `open_run`. `ReceptionJob` is a `BaseModel` that carries `RunMixin`, is `KEYLESS`, `INTERNAL_ONLY`, has default dimension `{"tap.cares": "reception_job"}` (the `tap.cares` key, tap#1659), and owns itself, like `EmissionJob` (`req-tap-cares-run-node-5`). It records the receiver's code identity (`receiver_version`, `source_hash`, build stamp), the configuration revision the activation bound, the correlation id, the caller, delegator, client and external principal. Its lifecycle is written by the shared receiver actor on its own lifecycle batch, authorized at its top for `cares.record_receptions` (`req-tap-cares-receiver-actor`); edge `Receiver --HAS_RECEPTION_JOB--> ReceptionJob`. It closes **when the handler returns** (or raises), not at the response's `close()` (round 7 of PR #1619): its processing facts are durable from that moment, before any byte of the response is sent. A job already closed is never abandoned, however long the response takes to deliver. A `deadline_at` on the job, and the mop-up closing `abandoned` a job left `running` past it, are Backlog with the request deadline (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-limits-3`, `req-tap-cares-receiver-backlog`). Until then a reception's run has no task to judge and no deadline, so a job a dead web worker left `running` is closed `abandoned` by the reaper's existing 30-minute flat-age fallback from `started_at`, the one the mop-up applies to a run whose owner does not resolve, with no number of its own; a younger running one is left alone (owner ruling 2026-12-05, Q84a; `req-tap-cares-run-mopup-8`). Results it mints carry its id as `run_id` (`req-tap-cares-run-id`).

**The row lock is held through the commit** (tap#1662 review, round 10). `ctx.submit_grift` locks the `ReceptionJob`'s row before the import and holds it through the batch's commit, as the run helper's `submit_grift` does (`req-tap-cares-run-helper-5`), so neither the mop-up nor any other close can close the job mid-commit; a close waits until the batch has committed and its rows are counted. The count of rows landed (`results_written`, owner ruling 2026-12-05, Q78a) is raised inside each batch's own transaction, as the receiver actor, on the job's lifecycle batch.

**Effects and abort clean-up** (tap#1662 review). A `ReceptionJob`'s `recorded_effects` is the run convention's default: `results_written > 0`, a committed batch of the request that wrote a row (`req-tap-cares-run-results-written`). A receiver has no `on_abort` hook, so a reception is excluded from abort clean-up: the mop-up never sets its `cleanup_status`, whatever it wrote.

**Core owns the reception's report** (round 6 of PR #1619). The handler does not declare scopes for a `ReceptionJob`: core declares one scope, the receiver key, when it opens the job, and writes the run report (`req-tap-cares-run-report`) at the close, when the handler returns, from what core itself saw. The job and its report record the processing facts:

- the batches committed, by id, and the batches rejected, each with its reason;
- the **handler outcome**, `handler_outcome`: `ok` or `error`. Closing an overrun handler's job `abandoned` / `deadline_exceeded` is Backlog (`req-tap-cares-receiver-limits-3`); the batches such a handler committed are found by their `metadata.reception`.

**Delivery is not a fact of the job.** `out_bytes` is known only at `close()`, after the job has closed; it is recorded on the request's finished log record (`out_bytes`, outcome), never on the job or its report. A `delivery` field telling a response `sent` from a client that disconnected needs the serving layer's disconnect signal and is Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`). The run's `conclusion` speaks only for processing. The conclusions:

- every batch committed and the handler returned `ok`: `complete`. Nothing that happens to the delivery afterwards changes it;
- a batch committed and then the handler raised: `failed` with `conclusion_reason = partial_effect`, the committed batch listed. It is never claimed undone: each batch commits when submitted (`req-tap-cares-run-partial`);
- a batch committed and a later batch rejected: `failed` with `conclusion_reason = partial_effect`, naming both the committed and the rejected batch;
- nothing committed and the handler failed: `failed` with the handler's outcome as the reason;
- nothing committed and an import rejected: `failed` with `conclusion_reason = batch_rejected`. A rejection is tracked whether or not a batch id names it: one the importer refuses whole, before any batch can be named (an unparsable document), is listed with an empty batch id and its reason (#1741 review).

**A rejected import is never an `ok` reception** (#1741 review). With `on_rejection="abort"` the rejection raises into the handler; with `"return"` the handler gets the import's errors and answers as it chooses, and the request's finished record carries outcome `error` with reason `batch_rejected`, whatever the handler answered, and its job concludes as above. A handler's exception is kept on the job as its class only, never its message, which may carry payload text.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-record-1 | One Started, At Most One Finished | Implemented | Every request, refused at any step or handled, writes exactly one started record and at most one finished `tap_cares.reception` record, and exactly one finished record whenever its worker survives; a test drives one request to each outcome this version reports (not the Backlog ones) and counts. | dj-stripe. Changed in round 4, PR #1619: the started record; worker death is `-gate-9`. |
| req-tap-cares-receiver-record-2 | No Content Kept | Implemented | A request carrying a secret-shaped body, header and query string leaves none of them, nor a hash of the body, in the record or any log line. | |
| req-tap-cares-receiver-record-3 | Reads Leave No Run | Implemented | A request that writes nothing opens no `ReceptionJob` and writes no node or edge. | Q23d. |
| req-tap-cares-receiver-record-4 | Writes Leave One Run | Implemented | A request that submits two batches opens one `ReceptionJob`, linked `HAS_RECEPTION_JOB` from its `Receiver`, owning itself, closed `complete`; both batches carry `metadata.reception`, and the record carries the job id. | |
| req-tap-cares-receiver-record-6 | Committed Then Raised | Implemented | A handler that commits one batch and then raises leaves its `ReceptionJob` `failed` / `partial_effect`, with the committed batch id in the report and the batch's writes still on the grid. | Round 6, PR #1619 (external review). |
| req-tap-cares-receiver-record-7 | Committed Then Rejected | Implemented | A handler whose first batch commits and whose second is rejected leaves its `ReceptionJob` `failed` / `partial_effect`, the report naming the committed batch and the rejected batch with its reason. | Round 6, PR #1619. |
| req-tap-cares-receiver-record-8 | Processing Apart From Delivery | Implemented | A handler that commits a batch and returns `ok` leaves its `ReceptionJob` closed `complete` with `handler_outcome = ok` before the response is sent; the job carries no delivery field, and the request's finished log record carries the bytes handed to the server. | Round 6, PR #1619. Changed in round 7: the job closes when the handler returns; delivery is on the log record only. The blocked-response-across-a-mop-up-tick and client-disconnect cases (the job never `abandoned`, the record saying `client_disconnected`) moved to `req-tap-cares-receiver-backlog`, owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-record-5 | Lifecycle By The Receiver Actor | Implemented | The `ReceptionJob`'s creates and close are attributed to `tap_cares.receiver`; the request's grid writes are attributed to the actor the handler ran as (the authenticated TAP user, or `tap_cares.receiver` for a no-user sender); the caller, delegator, client and external principal are on the batch metadata. | Q28a; shared actor, owner direction 2026-12-05. Changed 2026-12-05: a user-yielding request's writes are the user's (owner ruling Q72a). |
| req-tap-cares-receiver-record-9 | Lock Held Through The Commit | Implemented | `ctx.submit_grift` holds the `ReceptionJob`'s row lock from before the import through the batch's commit: with a submission paused mid-commit, a mop-up tick closes nothing, and the mop-up's close of that job waits until the batch has committed and been counted. | tap#1662 review, round 10. |
| req-tap-cares-receiver-record-10 | Orphan Closed By The Flat-Age Fallback | Implemented | A `ReceptionJob` left `running` and older than the reaper's existing flat-age fallback (read from the reaper, not restated) is closed `abandoned` by the next mop-up of `ReceptionJob`; a younger running one in the same sweep is left `running`. | Owner ruling 2026-12-05, Q84a. `req-tap-cares-run-mopup-8`. |
| req-tap-cares-receiver-record-11 | Rejected Import Is Not Complete | Implemented | A handler that submits a document the importer refuses whole (no batch id recoverable) with `on_rejection="return"`, sees the errors and answers, leaves its `ReceptionJob` `failed` / `batch_rejected` with the rejection listed, and its finished record carries outcome `error`, reason `batch_rejected`. | #1741 review. |
| req-tap-cares-receiver-record-12 | Safe Methods Never Write | Implemented | `ctx.submit_grift` on a `GET`, `HEAD`, `OPTIONS` or `TRACE` request is refused before any `ReceptionJob` opens; a session-authenticated `GET` whose handler tries to write answers `500`, outcome `error`, with no job and no batch. | #1741 review: Django's CSRF check exempts safe methods. |

## Activation And Health
----
RID: `req-tap-cares-receiver-activation`

Status: `Proposed`

Two fields, never one mixed status (Q23a):

- **Desired state**, set by an operator: `active` or `inactive`, in the `desired_state` field of the receiver's run configuration. A receiver installs `inactive`, and seeding never activates.
- **Observed health**, reported by the system: `ok`, `degraded` or `failed`, with a reason, on the `Receiver` node, and beside it the flag `pending_reload` (below).

**Activation is modelled on emitter arming** (`req-tap-cares-runconfig-emitter-arming`, Q23b). `manage.py activate_receiver <run configuration entity id> --on|--off|--reload --as <username>` calls `activate_receiver` / `deactivate_receiver` / `reload_receiver`, the one writer of the activation fields. All three are gated by a new capability, `cares.activate_receivers`, that no program actor holds, and each writes on a batch of its own whose metadata is the audit record (operator, shell OS user, receiver, before, after). Activating binds:

- the code identity: `RECEIVER_VERSION` and `source_hash` (`activated_receiver_version`, `activated_source_hash`);
- the configuration revision: `activated_history_id`, with `activated_version` for display, by the same prior-row rule arming uses;
- the secret ref: `activated_secret_ref`;
- the settings it depends on: the effective values of the settings outside its configuration that the receiver declares it depends on (`REQUIRED_SETTINGS`, `req-tap-cares-receiver-class`; for `/mcp`, the `tap_ai` bounds), stored with their digest `activated_dependencies_digest`. None of these values is secret;
- the code it serves beyond its own class: `activated_tools_digest`, a digest over the code identity of the receiver's protocol handler and of every piece `served_code` names for the bound configuration (for `/mcp`, each tool in the bound tool list and each stored `module`-mode Search it can dispatch to: its owning app or plugin, its release, and the source hash of its implementing module, and for each such Search its dispatch mapping, the Search's name, its `runner_key` and the dotted path of the callable it resolves to); empty for a receiver that declares `NO_SERVED_CODE`.

`REQUIRED_SETTINGS` with the two digests, and every other choice this spec made that the rulings had left open, are owner ruling 2026-12-04, Q31.

**The gate serves the binding, not the latest edit** (owner ruling 2026-12-04, Q32a, Q32b). It reads the receiver's settings, limits, tool list (for `/mcp`) and secret ref from the configuration's history row at `activated_history_id`, never from the latest row, and it serves the bound dependency values (for `/mcp`, the bound `tap_ai` bounds). So every change of these kinds is **staged** and takes effect only at the next reload:

- an edit to the configuration (a setting, a limit, the tool list, the name, the `secret_ref`);
- a change to a declared required setting, which changes the dependencies digest: the receiver keeps serving under the bound values until reload.

While any of these is staged, `pending_reload` is true and names what differs. The receiver keeps serving.

**A code change still stops the receiver.** A `RECEIVER_VERSION`, `source_hash` or served-code digest different from the bound one makes the receiver **stale**. For `/mcp`, a deploy that changes the implementation of any listed tool, in core or in a plugin, is a code change of `/mcp` even when the receiver class and its configuration are untouched. A stale receiver is not serving: its path is treated as unmounted (`req-tap-cares-receiver-node`), its requests are recorded `inactive` with reason `stale`, and health is `failed` / `activation_stale`, until a reload binds the new code. It fails closed. Accepted cost: a deploy that changes `/mcp`'s code, or the code of any tool it lists, takes it offline until reloaded.

**Reload** (owner ruling 2026-12-04, Q32a) re-runs every activation check below against the present: the latest configuration revision, the current code identity, the current required settings and their digest, and the current served code and its digest. If every check passes, it moves the whole binding in one write: requests already in flight finish on the old binding, and every request that enters the gate afterwards gets the new one. If any check fails, nothing changes: the old binding keeps serving (unless it is stale), and the refusal names each reason. Reload is the only way a staged change, or new code, reaches a serving receiver.

**Activation is refused** when the source hash cannot be computed; when any required limit is unset; when any setting the receiver's `required_settings` names is unset (for `/mcp`, any `tap_ai` bound, `req-tap-ai-bounds`); when the authenticator does not resolve; or when the self-test, which `activate_receiver --on` and `--reload` run first, reports the receiver not runnable. The refusal names each reason. The same checks govern activation and reload. Binding the serving layer's worker timeout and kill latency, and refusing activation on a serving profile that lacks a protocol handler's serving guarantees or on a lease that does not outlast them, are Backlog (owner ruling 2026-12-05, Q70; `req-tap-cares-receiver-backlog`).

**Observed health** is written by core only, as the shared receiver actor (`req-tap-cares-receiver-actor`), on change: at reconcile, at activation, reload and deactivation, when a configuration edit or a setting change leaves a change staged, and when the gate first meets a stale binding. `failed`: the receiver cannot serve (stale, a required setting unset, the authenticator or class does not resolve, the last self-test misconfigured or unconfigured). `pending_reload` is a separate flag, true while a staged change waits for reload. `degraded`: it serves, but its last self-test reported `error`. `ok`: none of these. An inactive receiver still has a health, so an operator sees whether it is ready before activating it.

A receiver has one run configuration in this version; several per receiver, routed by credential, are Backlog.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-activation-1 | Installs Inactive | Proposed | After boot with a receiver's plugin installed, its configuration is `inactive`, and a seed carrying any activation field is refused. | Nautobot, KIP-980. |
| req-tap-cares-receiver-activation-2 | One Writer, Gated, Audited | Proposed | Only `activate_receiver --on`, `--off` and `--reload`, under `cares.activate_receivers`, write the activation fields, each on its own audit batch; no program actor holds the capability. | |
| req-tap-cares-receiver-activation-3 | Code Change Stops, Other Changes Stage | Proposed | After activation, a changed `RECEIVER_VERSION`, `source_hash` or served-code digest makes the next request be treated as an unmounted path and sets health `failed` / `activation_stale`; a changed configuration revision (a limit, a setting, the name, the `secret_ref`) or effective value of a declared required setting (for `/mcp`, a `tap_ai` bound) leaves the receiver serving under the bound revision and values, with `pending_reload` true naming the change. | Changed in round 4 of PR #1619 by owner ruling 2026-12-04, Q32a, Q32b: was "any change deactivates". |
| req-tap-cares-receiver-activation-6 | Reload Moves The Binding Atomically | Proposed | With a staged edit, `--reload` whose checks pass moves every bound field in one write: a request in flight at the reload finishes under the old binding and the next request runs under the new one; `pending_reload` clears. With a staged edit that fails a check (an unset limit, a failing self-test), `--reload` changes nothing, the old binding keeps serving, and the refusal names the reason. | Owner ruling 2026-12-04, Q32a. |
| req-tap-cares-receiver-activation-7 | Gate Reads The Bound Row | Proposed | After an edit to a serving receiver's settings, limits or `secret_ref` without reload, the gate's requests use the values in the history row at `activated_history_id`, not the latest row. | Owner ruling 2026-12-04, Q32b. The `ROLE` grant cases moved to `req-tap-cares-receiver-lockdown-10` with the ceiling (owner direction 2026-12-05). |
| req-tap-cares-receiver-activation-4 | Refused While Unready | Proposed | Activation is refused, naming each reason, when a limit or required setting is unset, the self-test is not runnable, or the source hash is empty. | The serving-profile refusal moved to Backlog with `-protocol-4`, owner ruling 2026-12-05, Q70. |
| req-tap-cares-receiver-activation-8 | Served Code Bound | Proposed | With a test receiver serving that declares served code in another package, deploying a change anywhere in that package (its module changed, its release bumped), with the receiver class and its configuration unchanged, makes the receiver stale: the next request is treated as an unmounted path and health is `failed` / `activation_stale` until `--reload`; a change in a package the receiver's served code does not name does not. | Round 5, PR #1619. Generalised from `/mcp`'s listed tools when `req-tap-cares-receiver-mcp` moved to Backlog (owner ruling 2026-12-04, owner review of #1619); the `/mcp` case (listed tools, an unlisted tool sharing a package) is the plugin spec's to inherit. |
| req-tap-cares-receiver-activation-5 | Two Fields Apart | Proposed | Desired state and observed health are separate fields, each readable on its own; no field combines them; `pending_reload` is a third, separate flag. | Q23a. |

## Handing Work To An Action
----
RID: `req-tap-cares-receiver-actions`

Status: `Backlog`

**Backlog by owner ruling 2026-12-04, owner review of #1619** ("we aren't planning to implement that just yet. receivers can be self-contained and perform the equivalent of actions themselves … receivers should ship with all the code that they need to execute their receipt of their payload"). In this version a receiver is self-contained: its own handler validates and processes its payload and writes to the grid through `ctx.submit_grift`; it starts no action, and core offers it no hand-off. The design below is kept, unbuilt, for when hand-off is taken up with the chains between components that the action spec backlogs (`spec-tap-cares-action.md`, "Chains between components").

A receiver would hand work to an action only through its context: `ctx.start_action(action, *, run_configuration=None)`, which wraps the action spec's sole entry point, `run_action`. Handler code never calls `run_action` directly, never enqueues the action's task and never writes its job (settled with the action spec, `spec-tap-cares-action.md`).

**A late hand-off is refused.** Before it calls `run_action`, `ctx.start_action` checks that the reception is still live: the request is within its deadline, the gate has not ended or abandoned it, and its `ReceptionJob`, if one is open, is still `running` (checked under a lock on that row, as `record_send` checks an emission). A hand-off that fails the check raises `ReceptionClosed`, and no `ActionJob` and no queued task are created. A handler thread still running after its request was abandoned therefore cannot start work.

**The hand-off is one transaction** (round 6 of PR #1619). Once the `ReceptionJob` is open, `ctx.start_action` takes the lock on its row and holds it, in a single transaction, through the liveness check, `run_action`'s creation of the `ActionJob` and its queued task (the existing transactional enqueue, `req-tap-cares-runconfig-concurrency-11`), and the `STARTED_ACTION` edge. If any of them fails, the edge write included, the transaction rolls back and nothing survives: no `ActionJob`, no queued task, no edge. Because the lock is held to the commit, the mop-up cannot abandon the reception between the check and the commit. This spec adds no dedupe or loop control; those stay with the later workflow spec.

The hand-off opens the request's `ReceptionJob` if it is not open, and core writes `ReceptionJob --STARTED_ACTION--> ActionJob` on the reception's lifecycle batch, as the receiver's actor on the bookkeeping path once that exists, whose only edge grant of this kind is to the `ActionJob` `run_action` returned in this same request (`req-tap-cares-receiver-lockdown`): the inbound edge that records what started a run. Handler code does not write it. `run_action` authorizes the request's principal for `cares.run_actions` under the ceiling (`req-tap-cares-receiver-lockdown`), so a receiver whose role lacks it cannot start actions.

A receiver does not rely on an action being confined: what the action does is the action's, and the receiver's guarantees end at the hand-off. Chain semantics (dedupe, loop control) belong to the later workflow spec.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-actions-1 | Through The Entry Point | Backlog | A receiver's hand-off produces an `ActionJob` through `run_action` and a `STARTED_ACTION` edge from the `ReceptionJob` to exactly that job, written by core as the receiver's actor on the bookkeeping path (`req-tap-cares-receiver-lockdown`); an attempt in the same request to write `STARTED_ACTION` to any other `ActionJob` is refused; no code path in a receiver enqueues an action task. | Codex review round 2, PR #1619. |
| req-tap-cares-receiver-actions-2 | Ceiling Applies | Backlog | A hand-off from a receiver whose role lacks `cares.run_actions` is denied and writes no `ActionJob`. | |
| req-tap-cares-receiver-actions-4 | Nothing Survives A Failed Edge | Backlog | With the `STARTED_ACTION` edge write made to fail, `ctx.start_action` raises and leaves no `ActionJob`, no queued task and no edge; with it succeeding, all three are committed together. | Round 6, PR #1619 (external review). |
| req-tap-cares-receiver-actions-3 | Live Reception Only | Backlog | A `ctx.start_action` made while the reception is live creates one `ActionJob` and its task; one made after the request's deadline has passed, or after its `ReceptionJob` was closed `abandoned` by the mop-up, raises `ReceptionClosed` and leaves no `ActionJob` and no queued task. A source scan finds no direct `run_action` call in receiver handler code. | Codex review round 3, PR #1619. |

## The `/mcp` Receiver
----
RID: `req-tap-cares-receiver-mcp`

Status: `Backlog`

**Moves to the MCP plugin's own spec** (unified-systems-com/mcp-tap) **when that spec is written; kept here until then as the contract that spec inherits** (owner ruling 2026-12-04, owner review of #1619: "the mcp receiver should be split into its own plugin spec later on"). Nothing live in this spec depends on it; `/mcp` appears elsewhere here only as an example. Its RIDs stay, because `tap_ai/specs/spec-tap-ai-v0.md` and `tap_auth/specs/spec-tap-auth-agent-oauth-v0.md` cite them. Both named residual risks below stand as written for whichever spec carries them.

`/mcp` is the intended first receiver. Its handler lives in the planned MCP plugin (repository `unified-systems-com/mcp-tap`), whose own spec owns its MCP library, its protocol revision and the single-tool first step; this spec references them and decides none. For the record, the owner has ruled the revision for step 2: MCP 2026-07-28 only, one JSON reply per POST (owner ruling 2026-12-04, D2). The plugin's spec carries that ruling once it exists; until then `req-tap-ai-mcp` records it.

| Declaration | Value |
| --- | --- |
| `PROTOCOL` | `https` |
| `PROTOCOL_CONFIG` | `path = /mcp`, the methods MCP Streamable HTTP uses, `resource = true` |
| `AUTHENTICATOR` | `tap_auth.oauth_bearer` |
| `ROLE` | a new read-only, program-assignable agent role holding exactly the read capabilities the listed tools need (owner ruling 2026-12-04, Q31; `tap_agent_reader` is assignable to humans only) |
| Tools exposed | only those named by the `tools` setting in `/mcp`'s own run configuration, the install's configured tool list (`req-tap-ai-mcp`, owner ruling 2026-12-04, Q27) |
| `served_code` | every tool in the bound tool list, and every stored Search in `module` mode that `grid.search.run` can dispatch to (below) |

**The handler checks the request's origin and its MCP headers** (round 6 of PR #1619). These checks belong to the MCP plugin's handler, which knows MCP; core's gate does not parse MCP. The handler:

- rejects with `403` a request whose `Origin` header is present and not in the allowed origins, an `allowed_origins` setting in `/mcp`'s run configuration, required, with no default (a request with no `Origin` header, as a non-browser client sends, is not refused for it; only a present but unlisted `Origin` is, owner ruling 2026-12-04, Q36b);
- rejects with `400` a request whose MCP protocol headers (`MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name`) disagree with its body (a different protocol revision, method or tool or resource name than the JSON-RPC message carries).

Both are recorded through `ctx.payload_rejected` with the reason `origin_not_allowed` or `header_body_mismatch`. Step 2's real-client proof (`req-tap-ai-mcp-3`) also exercises both refusals.

**The `module` Search code `/mcp` can reach is served code.** `grid.search.run` dispatches to stored Searches, and a Search in `module` mode runs a Python implementation. `/mcp`'s `served_code` therefore includes, beside the listed tools, the code identity of every stored Search in `module` mode that `grid.search.run` can dispatch to: its implementing package, its release, and its source hash, computed as for any served piece; and also its **dispatch mapping** (round 8 of PR #1619). A stored `module` Search names its runner in `Search.definition["runner_key"]`, which `tap_grid.search._execute_module_search` resolves through the search runner registry (`tap_grid.registry.get_search_runner`) to a callable. For each such Search, the served code binds the Search's name, its `runner_key` and the dotted path (module and qualified name) of the callable that key resolves to. So retargeting a stored Search to another runner, even one in the same unchanged package, changes the binding. A changed module implementation stales `/mcp` until reload, as any served code does (`req-tap-cares-receiver-activation`). This binds which module code the operator approved; it does not change that modules may run (owner ruling 2026-12-04, Q30d).

**The tool list is configuration.** The install's configured tool list is the `tools` setting in `/mcp`'s own run configuration (the MCP plugin's `CONFIG_SCHEMA` declares it, required, with no default). Activation binds that configuration's revision and the gate serves the bound row, so an edit to the list is staged: `/mcp` keeps exposing the bound list, `pending_reload` is true, and the new list takes effect at the next reload (`req-tap-cares-receiver-activation`; owner ruling 2026-12-04, Q32a, Q32b). The tool list on the configuration is owner ruling 2026-12-04, Q31.

It reaches tools only through `tap_ai.registry`. **Each `tools/call` runs as the token's human** (owner ruling 2026-12-05, Q72a). `tap_auth.oauth_bearer` yields a TAP user, so the gate binds `acting_as(<the token's human>)` around the handler (`req-tap-cares-receiver-actor`), and the tool runs with that human's live permissions, never the shared receiver actor's. The OAuth client and the token's scopes are carried as attribution, on the request's record and the `tap_ai` call record, not as a second actor (`req-tap-auth-oauth-delegated-actor`).

**Checked once per tool call.** At the top of each `tools/call`, before the tool runs, the registry checks, once, that the human holds every capability in the tool's declared set, that the token's scopes include every one, and that the human holds `ai.delegate` (`req-tap-auth-oauth-scopes`, `req-tap-auth-oauth-delegated-actor`); the handler passes the scopes to `tap_ai.registry.call` as a parameter. A tool declares the full set of capabilities its service calls need (`req-tap-ai-tool-capabilities`; #1711 review, Codex 1), so a nested call never needs a capability this check did not cover. Then the tool proceeds; nothing re-checks the scopes per operation inside it, and its own service calls and batches are authorized as the human at their tops, with the human's live permissions, which hold the whole checked set: the accepted model (owner ruling 2026-12-05, Q72a; owner direction 2026-12-05, check once at the top). What `/mcp` answers follows the one disclosure rule of `req-tap-ai-mcp` (#1711 review, Codex 2): `tools/list` shows the bound tools whose whole set the human holds and the token's scopes cover; a call to any other tool is refused as an unknown tool (`unknown_tool`), except a bound tool whose whole set the human holds but the token's scopes do not cover, which is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="<the missing scopes>"`, the step-up signal of RFC 6750 §3.1 (https://www.rfc-editor.org/rfc/rfc6750#section-3.1) that the MCP authorization specification adopts. That exception discloses nothing beyond the human's own rights, since the human holds every capability it names. A human without `ai.delegate` lists nothing and is refused `capability_denied` naming only `ai.delegate`. The bound tool list still applies: `/mcp` exposes only the listed tools, whatever the human and the token hold, and Phase 1's listed tools are all read-only.

**This replaces the Q71 interim.** Owner ruling 2026-12-05, Q71, had `/mcp`, like every receiver, run as the shared receiver actor until lockdown, with the bound tool list the only limit on a call. Under Q72a a call never exceeds the human, and the tool list limits it as well; Q71's holding that lockdown is not a precondition of activating `/mcp` stands. The read-only role ceiling is still lockdown's job: once built, the role is a ceiling on every policy-mediated check and write, whatever the token and the human hold (Q24b), so no tool call, service call or batch through `/mcp` passes a write check, except that a `module` Search's own code (owner ruling 2026-12-04, Q30d; tap#1454) and a plugin tool's own code (owner ruling 2026-12-04, Q39b) can write outside policy and the write pipeline, which no check sees (the residual risks below). While not serving, its path is treated as unmounted; while serving, it answers an unauthenticated request `401` with `WWW-Authenticate`. The `tap_ai` bounds are its required settings, so it cannot be activated while any is unset. Each `tools/call` writes its `tap_ai` call record as well as the request's reception records, sharing the correlation id (owner ruling 2026-12-04, Q31).

**Named residual risk: `module` Searches.** An authenticated caller may run stored Searches of every mode through `/mcp`, `module` included (owner ruling 2026-12-04, Q30d). A `module` Search runs its own Python, and that code can write outside the policy (a raw connection, an ORM call that skips the service layer) until tap#1454 enforces read-only module execution. The ceiling does not cover such a write. This is the accepted trade-off of Q30d: restricting modes would block nearly every good use to guard against a potentially bad module, and module Searches are installed, reviewed code inside the perimeter. Such a write is also outside the reception record: that record keeps no content, and a `ReceptionJob` opens only through `ctx`, so the write leaves no run and no reception trace of its own. What remains is partial. The `tap_ai` call record shows that the Search ran, with its resolved stored name and mode, its caller and its outcome (`req-tap-ai-audit-search-1`). A write that goes through TAP's service layer is still attributed in grid history to the bound caller (and is policy-checked as the human, so the ceiling will apply to it once lockdown is built; until then it is bounded by the human's permissions, #1711 review). A raw database write is attributed to no one. The protection until tap#1454 is review of each plugin's module Searches (`req-sec-honest-risk`).

**Named residual risk: plugin tools** (owner ruling 2026-12-04, Q39b). A plugin may register tools that `/mcp` exposes once listed (`req-tap-ai-plugin-tools`). A plugin tool's `read` class and its required core capability are declarations the registry checks at registration; they are not an enforced read-only execution path. A plugin tool's own code can write outside policy, through a write path no check mediates (a raw connection, an ORM call that skips the service layer), and the ceiling does not cover such a write. Such a write is also outside the reception record, for the same reason as a `module` Search's: the record keeps no content, and a `ReceptionJob` opens only through `ctx`. This is accepted by owner ruling 2026-12-04, Q39b, on the same grounds as Q30d: callers are authenticated and inside the perimeter, plugin code is reviewed code, and the operator must list a tool in `/mcp`'s `tools` setting before `/mcp` exposes it (and its package is bound as served code, `req-tap-cares-receiver-activation`). What remains: the `tap_ai` call record names the tool, the caller and the outcome (`req-tap-ai-audit`); a write through the service layer is attributed in grid history to the bound caller and is bounded by the human's permissions, and by the ceiling once lockdown is built (#1711 review); a raw database write is attributed to no one. The protection is review of each plugin's tools before the operator lists them (`req-sec-honest-risk`).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-mcp-1 | Registered As A Receiver | Backlog | The MCP plugin registers `/mcp` through `register_receiver` with the declarations in the table; it reserves no prefix and edits no list by hand. | |
| req-tap-cares-receiver-mcp-2 | Read-Only Ceiling On Policy Checks | Backlog | A token call through `/mcp` from a human holding write capabilities, with a token scoped to them, cannot pass any policy write check or write backstop. | Lockdown's job (`req-tap-cares-receiver-lockdown`); not a precondition of activation (owner ruling 2026-12-05, Q71). Covers policy-mediated checks and writes only; a `module` Search's own code (owner ruling 2026-12-04, Q30d; tap#1454) and a plugin tool's own code (owner ruling 2026-12-04, Q39b) are the named residual risks above. |
| req-tap-cares-receiver-mcp-3 | Unlisted Tools Absent | Backlog | A registered tool not named in the `tools` setting of `/mcp`'s run configuration is absent from `tools/list`, refused by `tools/call` as an unknown tool, and absent from that error's `known` list. | Q27; one disclosure set, `req-tap-ai-mcp-7`. |
| req-tap-cares-receiver-mcp-5 | Disallowed Origin Refused | Backlog | A request to `/mcp` with a valid token and an `Origin` header not in `allowed_origins` is refused `403` and no tool runs; the same request with an allowed `Origin`, or with none, is served; `/mcp` cannot be activated while `allowed_origins` is unset. | Round 6, PR #1619. Handler-owned (the MCP plugin). |
| req-tap-cares-receiver-mcp-6 | Headers Agree With The Body | Backlog | A request to `/mcp` whose `MCP-Protocol-Version`, `Mcp-Method` or `Mcp-Name` header disagrees with its JSON-RPC body is refused `400` and no tool runs; a request whose headers agree is served. | Round 6, PR #1619. Handler-owned (the MCP plugin). |
| req-tap-cares-receiver-mcp-8 | Search Dispatch Mapping Bound | Backlog | With `/mcp` serving, editing only a stored `module` Search's `definition["runner_key"]` to name another registered runner whose callable lives in the same, unchanged package makes `/mcp` stale until `--reload`; so does re-registering the same `runner_key` to a different callable. | Round 8, PR #1619. |
| req-tap-cares-receiver-mcp-7 | Module Search Code Bound | Backlog | With `/mcp` serving, deploying a change to the implementation of a stored `module`-mode Search that `grid.search.run` can dispatch to, with `/mcp`, its tools and its configuration unchanged, makes `/mcp` stale until `--reload`. | Round 6, PR #1619. Modules still run (owner ruling 2026-12-04, Q30d). |
| req-tap-cares-receiver-mcp-4 | Tool List Edit Staged Until Reload | Backlog | With `/mcp` serving, a configuration edit that changes only its `tools` setting leaves `/mcp` serving the bound list, with `tools/list` unchanged and `pending_reload` true; after `activate_receiver --reload`, `tools/list` shows the new list. | Codex review round 3, PR #1619. Changed in round 4 by owner ruling 2026-12-04, Q32a, Q32b: was "answers `404` until re-activation". |
| req-tap-cares-receiver-mcp-9 | Runs As The Token's Human | Backlog | A `tools/call` through `/mcp` runs its tool with the token's human bound as the actor: a human lacking a listed tool's capability is refused it, answered as an unknown tool (`unknown_tool`, its name not in `known`), even though `tap_cares.receiver` holds the capability, and the call record names the human, the client and the scopes. | Owner ruling 2026-12-05, Q72a. Changed 2026-12-05: was `capability_denied`; one disclosure set, `req-tap-ai-mcp-7`, `-9` (#1711 review, Codex 2). |
| req-tap-cares-receiver-mcp-10 | Scope Checked Once, Step-Up Answered | Backlog | With a human holding `grid.discover` and a token whose scopes omit it, a `tools/call` of a listed tool needing `grid.discover` is answered `403` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="grid.discover"` and the tool does not run; the scope, capability and `ai.delegate` checks run once, at the top of the call, and no per-operation check is added inside the tool. This named `403` is the one exception to the one disclosure set: the tool is absent from `tools/list` (`-11`), and the answer names only capabilities the human holds. | Owner ruling 2026-12-05, Q72a. RFC 6750 §3.1. Exception made explicit 2026-12-05 (#1711 review, Codex 2; `req-tap-ai-mcp-9`). |
| req-tap-cares-receiver-mcp-11 | Listing Is The Intersection | Backlog | `tools/list` through `/mcp` shows exactly the listed tools whose whole declared capability set the human holds and the token's scopes include, and nothing for a human without `ai.delegate`; a registered tool outside the bound tool list is absent whatever the human and the token hold. | Owner ruling 2026-12-05, Q72a. Changed 2026-12-05: whole declared set, and `ai.delegate` (#1711 review, Codex 1 and 2; `req-tap-ai-tool-capabilities`, `req-tap-ai-mcp-7`). |

## The Sample Receiver
----
RID: `req-tap-cares-receiver-sample`

Status: `Proposed`

Core's fixture vocabulary ships one small HTTP receiver, enabled only by a test profile (Q26b). It accepts `POST` on its own path, supplies its own `Authenticator` (an HMAC over the raw body with a key from its envelope, compared in constant time) so the own-authenticator path is exercised, declares a role holding `grid.write` (which narrows nothing until lockdown; its writes run as the shared receiver actor, tap#1718, point 6), validates a small JSON body, and writes one run-minted node per accepted request through `ctx.submit_grift`. It is the second consumer that proves the layer is not shaped around `/mcp`, and the reference an author copies.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-sample-1 | End To End | Proposed | On a stack booted with the test profile and the sample activated, a signed POST answers `2xx`, leaves one `ReceptionJob` `complete` and one node stamped with its id; an unsigned POST answers `401` and writes nothing; before activation the same POST gets what an unmounted path gets. | The done-test for the subsystem. |
| req-tap-cares-receiver-sample-2 | Not In A Production Profile | Proposed | No shipped production boot profile registers or enables the sample receiver. | |

## Amendments To Other Specs
----
RID: `req-tap-cares-receiver-amendments`

Status: `Proposed`

The change that lands this spec amends, in the same pull request, the specs below, naming receivers in each list the way the action spec named actions (owner ruling 2026-12-04, Q29a: there is no registry or table of component-kind properties; each list names its kinds). Criteria already built keep their text, and new criteria extend them.

| Spec | Amendment |
| --- | --- |
| `spec-tap-cares-run.md` | The `owner_job_id` meaning and the owner-job rule (`req-tap-cares-run-node-2`, and the overlap paragraph that restates it) name `ReceptionJob` beside `CollectionJob`, `EmissionJob` and `ActionJob`; a new criterion after the action's grants `ReceptionJob` the self-owning bootstrap of `req-tap-cares-run-node-5`; the mop-up names a reception's run (sweeping it by a `deadline_at` is Backlog with the request deadline, `req-tap-cares-receiver-backlog`) |
| `spec-tap-cares-run-configuration.md` | The `CONFIGURES` diagram and `req-tap-cares-runconfig-edge-1` name `Receiver` as a fourth target. The activation and limit fields (`desired_state`, `activated_*`, `receiver_limits`) are specified here, in `req-tap-cares-receiver-activation` and `-limits`; the run-configuration field table is not edited, because its requirement is already claimed by code and its text is fingerprinted |

**The scheduler is not amended to admit receivers.** Receivers are not schedulable. `spec-tap-cares-scheduler.md` and `req-tap-cares-v0-scheduler-1` keep their lists of schedulable targets without receivers, and a schedule whose target configuration `CONFIGURES` a `Receiver` stays refused (`req-tap-cares-receiver-shape-3`).

In code, the build adds a receiver branch at each site that names the component kinds today: the self-owning owner types (`tap_cares/runs.py`, `SELF_OWNING`); the owner, owning-component and program-actor lookups in the mop-up (`tap_cares/run_lifecycle.py`); the `CONFIGURES` target check (`tap_cares/run_configuration_consistency.py`); admission (`tap_cares/run_record.py`); and the seed guard (`tap_cares/seed_guard.py`). There is no shared table of component kinds (owner ruling 2026-12-04, Q29a).

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-amendments-1 | Amended Together | Proposed | The pull request that lands this spec carries each amendment in the table, and each amended spec states that a receiver has a run configuration and, for a request that writes, a run under its rules. | Owner ruling 2026-12-04, Q29a. |
| req-tap-cares-receiver-amendments-2 | Schedulers Untouched | Proposed | No amendment adds a receiver to a list of schedule targets; the scheduler spec's target lists are unchanged by this spec. | |

## Locking Down Receivers
----
RID: `req-tap-cares-receiver-lockdown`

Status: `Backlog`

**Lock down after receivers work** (owner direction, George, 2026-12-05: *"We want to get the receiver working first then we can sort out locking down the security."*). In this version a receiver request runs as the TAP user its authenticator yields, or else as the shared `tap_cares.receiver` actor (owner ruling 2026-12-05, Q72a), its permissions checked at the top of each batch (`req-tap-cares-receiver-actor`). The design below, made in the owner rulings of 2026-12-04 and rounds 6 to 9 of PR #1619, is kept unbuilt for that later step. A build of it in policy (PR #1695, a request-restriction scope intersected in `tap_auth.policy` on every check, a bookkeeping marker, a write-guard predicate hook and new `CallerContext` fields) was rejected and reverted on 2026-12-05. **Before it is taken up, it is re-cut against that direction:** checking permissions on each operation has been ruled against, and batches test permissions at the top and then proceed, so the ceiling below is to be applied where a batch is authorized at its top, not on every policy check. Criteria `-5`, `-7`, `-8` and `-9` below still require per-check restrictions: they are the pre-2026-12-05 design, kept for reference, and must be re-cut to the check-at-the-top model before lockdown is built.

**Per-receiver actors** (Q28a; name and bookkeeping capability, Q31). `reconcile_receiver_nodes()` would mint a protected program actor per receiver, `tap_cares.receiver.<scope>.<key>`, bound to the receiver's `ROLE` plus `cares.record_receptions`, replacing the shared actor: the first case of the per-component actor split the auth spec plans for collectors (`req-tap-auth-program-users`). It would be refused on every surface but its own receiver and core's bookkeeping path: the shell, a task, the API and another receiver would all be denied.

**The bookkeeping path.** Core's own code (`reconcile_receiver_nodes`, `activate_receiver` / `deactivate_receiver`, the health writer, the mop-up closing a `ReceptionJob`) would bind the receiver's actor with a marker naming that receiver, under which only `cares.record_receptions` is allowed and only writes to that receiver's own `Receiver` health fields, its own `ReceptionJob` rows and their `HAS_RECEPTION_JOB` edges are accepted; `STARTED_ACTION` stays with the backlogged hand-off (`req-tap-cares-receiver-actions`). The marker would be set only by a core context manager in `tap_cares` that no plugin, command or task entry point calls with a caller-chosen receiver.

**The role as a ceiling** (Q24b, Q41). A call through a receiver would pass only what all of these allow: the named actor's capabilities, the original authenticated caller's present capabilities, the delegator's present capabilities (when there is one, looked up live so a human's loss applies at once, `req-tap-auth-oauth-scopes-1`, `req-tap-auth-oauth-delegated-actor-2`), the token's scopes (when the authenticator supplied them), and the bound capability set of the `ROLE` intersected with its present one. When the caller is a TAP user (the token's human through `/mcp`) the work would run as the caller under the ceiling; otherwise as the receiver's actor under it, recording the claimed external principal. Running as the TAP user, and the per-call scope check for `/mcp`, are no longer part of lockdown and do not wait for it (owner ruling 2026-12-05, Q72a; `req-tap-cares-receiver-actor`, `req-tap-cares-receiver-mcp`); what remains here is the role's ceiling over them.

**Restrictions survive rebuilt contexts.** Helpers rebuild `CallerContext` from an actor (GRIFT's importer does, in `tap_grid/grift/importer.py`), so the restrictions would be held where a rebuilt context cannot drop or widen them, stay bound while a response iterator runs, and be cleared at the response's `close()`. `CallerContext` would carry `delegator`, `client`, `receiver` and `scopes` as attribution copies.

**Activation binds the ceiling** (Q32a, Q32b). Activation would bind the capability set `ROLE` resolves to, with its digest `activated_role_digest`; a grant added to the `ROLE` would be staged until reload (`pending_reload`), and a grant removed would apply at once.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-lockdown-1 | One Actor Per Receiver | Backlog | After reconcile, each receiver has exactly one protected program actor bound to its `ROLE` and `cares.record_receptions`; two receivers never share one. | Was `-actor-1` of `req-tap-cares-receiver-actor`, now a retired ID. |
| req-tap-cares-receiver-lockdown-2 | Refused Elsewhere | Backlog | A service call made as a receiver's actor outside both a request to its own receiver and the bookkeeping path for its own receiver, including from the shell, a task, the API, another receiver, or a bookkeeping marker naming another receiver, is denied. | Zulip, authentik. Was `-actor-2`. |
| req-tap-cares-receiver-lockdown-3 | Bookkeeping Path, Own Rows Only | Backlog | Under the bookkeeping marker for receiver A, A's actor can write A's `Receiver` health fields and open and close A's `ReceptionJob` rows; it is refused a write to receiver B's rows, any `STARTED_ACTION` edge, any other node or edge, and any capability other than `cares.record_receptions`. | Codex review, PR #1619. Was `-actor-5`. |
| req-tap-cares-receiver-lockdown-4 | Ceiling Holds | Backlog | A caller holding `grid.write`, with a token scoped to `grid.write`, calling through a receiver whose role lacks `grid.write`, is refused every write, inside tool code as well as in `ctx.authorize`. Excepted, and named so no build softens this test: a write a `module` Search's own code makes outside policy and the write pipeline (Q30d; tap#1454), and one a plugin tool's own code makes the same way (Q39b). | Q24b. Was `-actor-3`. |
| req-tap-cares-receiver-lockdown-5 | Scopes Carried End To End | Backlog | A human holding `grid.discover`, calling through a receiver whose role grants it, with a token whose scopes omit it, is denied every check needing `grid.discover`; the denial names the missing scope. | Codex review round 3, PR #1619. Was `-actor-6`. |
| req-tap-cares-receiver-lockdown-6 | GRIFT Path Still Capped | Backlog | Inside a receiver request whose ceiling or scopes lack `grid.write`, a GRIFT import (which rebuilds `CallerContext` from the actor) is refused and writes nothing. | Round 6, PR #1619. Was `-actor-7`. |
| req-tap-cares-receiver-lockdown-7 | Streaming Iterator Capped | Backlog | A check made from a response iterator after the middleware has returned is capped by the same restrictions; after `close()` they are unbound, and the next request on that worker thread starts with none. | Round 6, PR #1619. Was `-actor-8`. |
| req-tap-cares-receiver-lockdown-8 | No Widening By Reconstruction | Backlog | Inside a receiver request, an explicit `CallerContext`, a rebuilt one, or an actor bound with `acting_as` never passes a check the restrictions refuse, including with no delegator and no token scopes. | Round 6, PR #1619; Q41. Was `-actor-9`. |
| req-tap-cares-receiver-lockdown-9 | The Human's Loss Applies At Once | Backlog | A human loses `grid.discover` while their token's scopes and the receiver's role still carry it; their next call through the receiver is denied every check needing it, including through a rebuilt context naming another actor who holds it. | Round 7, PR #1619. Was `-actor-10`. |
| req-tap-cares-receiver-lockdown-10 | Role Grants Stage, Removals Apply | Backlog | After a grant is added to a serving receiver's `ROLE` without reload, a check needing it is still denied; after a grant is removed, a check needing it is denied on the next request, with no reload. | Owner ruling 2026-12-04, Q32b. Moved from `-activation-7`. |

## Deferred Receiver Work
----
RID: `req-tap-cares-receiver-backlog`

Status: `Backlog`

- **Other protocols**: building a `syslog`, `smtp`, raw TCP or UDP handler, in a plugin or in core, registered through `register_protocol_handler` under the contract in `req-tap-cares-receiver-protocol`, with its own schemas, listener process and supervision; no change to the receiver registry, the class contract or the gate sequence.
- **The signed-webhook authenticator** (`req-tap-cares-receiver-authenticators`), when a first consumer needs it.
- **Several configurations per receiver**, routed by credential (Splunk HEC).
- **Operator pages**: a receivers table with desired state, health and activation controls on the CARES pages; until then the command and the grid nodes are the surface.
- **Declared inbound surface in the housekeeping sweep**: receivers' declared paths and protocols join the later sweep in which collectors and emitters declare their outbound endpoints.
- **Network-level enforcement**: a listener separated from the web processes, per-receiver TLS client certificates.
- **Hand-off to actions** (`req-tap-cares-receiver-actions`, owner ruling 2026-12-04, owner review of #1619): `ctx.start_action`, the `STARTED_ACTION` edge and its bookkeeping grant, taken up with the chains between components in the action spec's backlog. Until then a receiver is self-contained.
- **Chains**: dedupe and loop control between a reception and the runs it starts.
- **Lock down after receivers work** (`req-tap-cares-receiver-lockdown`, owner direction 2026-12-05): per-receiver actors, the role ceiling and the bookkeeping path, replacing the shared `tap_cares.receiver` actor's interim, global grant.
- **Pinned search runners** (`req-tap-cares-receiver-gate-11`, owner ruling 2026-12-04, Q51): the per-request snapshot holding each approved `module` Search's resolved runner callable, and refusing a dispatch whose mapping changed mid-request; for a future security pass.
- **Serving lockdown** (owner ruling 2026-12-05, Q70: "working first, lock down later"; Q69: reuse existing patterns, nothing bespoke): the admission tables, in-flight leases and their renewal, the per-worker fail-closed renewal, rate windows and their history across reloads, the request deadline as a limit, the serving layer's read deadline and disconnect signal, the kill latency and the lease bound it sets, the `serving_guarantees()` declaration of the handler contract, `ReceptionJob.deadline_at` and the mop-up's abandonment of a job left `running` past it, and the finished record's `delivery` field and `client_disconnected` outcome (with them, the blocked-response and client-disconnect cases taken out of `-record-8`). Criteria: `req-tap-cares-receiver-protocol-4`, `-gate-6`, `-gate-7`, `-gate-8`, `-limits-3` to `-limits-10`, `-limits-12`. The first receiver runs with the body-size limit and the serving layer's existing worker timeout. The design below is kept, unbuilt, for when the lockdown is taken up.

**Serving guarantees.** WSGI promises the application neither access to the socket nor a reason when it calls a response's `close()`. A locked-down gate needs both, so a handler would declare `serving_guarantees()`, reporting what the layer it runs on provides, checked at activation, reload, boot and every request: a per-request body-read timeout the gate can set before each read from the time left before the request deadline, absolute across all reads of the body (a blocked read raises at the deadline, and a body arriving slowly but steadily does not extend it); a disconnect signal that tells the gate, when the response closes, whether the client went away or the response completed; the effective worker timeout; and the **kill latency**, how long after the timeout a timed-out worker is certainly gone, a required value with no default, measured, never assumed. For a non-web protocol, its own declared equivalents of each. Activation would bind the worker timeout and kill latency (`activated_worker_timeout`, `activated_kill_latency`), and a receiver would not be serving, record `inactive` with reason `serving_layer` and report health `failed`, if the present profile lacks a guarantee or reports a longer worker timeout or kill latency than was bound. On output, a response write blocked by a client that has stopped reading is bounded only by the serving layer's own send timeout or its worker timeout; the gate cannot interrupt a write the server is making. On gunicorn 27 with sync workers, a WSGI-level integration (no worker subclass, `req-tap-serving-server-2`) can give both: a socket timeout set to the time left before every read plus a one-shot watchdog that shuts the read side at the deadline (gunicorn's body readers loop over several `recv()` calls inside one read), and a response wrapper that reads exhaustion at `close()`, which the sync worker calls after the last item or after a failed write.

**Admission.** In-flight and rate counts would not use the cache: Django's cache `incr` and `decr` are not atomic in general, and the database cache culls entries under pressure. They would use plain `tap_cares` tables (not grid rows): an *admission key* row per counted key, a *lease* row per held slot carrying an owner token and a lease expiry, and an *admission event* row per admitted request, for the rate window. Acquisition is one transaction that locks the key's row with `SELECT … FOR UPDATE`, counts the unexpired leases and the events inside the window, and refuses (`503` at `max_in_flight`, `429` over `requests_per_window` in `window_seconds`) or inserts the lease and event (owner ruling 2026-12-04, Q36a). Admission events are kept for the longest window any binding of the key has ever had and pruned only beyond that, only by an acquisition under the current binding; a reload that raises the window past the history kept keeps enforcing the old window and rate until the new window's history is whole (owner ruling 2026-12-04, Q48c). `tap_ai`'s per-human-and-client concurrency would use the same mechanism, keyed on delegator plus client (owner ruling 2026-12-04, Q36c; `req-tap-ai-bounds`).

**Leases.** An in-flight slot would be a lease that expires `slot_lease_seconds` after its last renewal, renewed by owner token from a thread beside the request, three times per lease (owner ruling 2026-12-04, Q52a), past the request deadline while the handler still runs, and deleted at `close()`. The rule is strict: `slot_lease_seconds` **>** worker timeout + kill latency, refused otherwise at activation, reload and every request, so a lease that lapses means its worker is already gone and another worker never counts live capacity twice. A failed renewal fails that receiver's admission closed in the worker that saw it, until a renewal or reconciliation succeeds; other workers go on admitting under the cap (#1662). A dead worker's lease simply lapses.

**The request deadline.** `request_deadline_seconds` would start when a request enters the gate and cover reading its body (`408`, `deadline_exceeded`). A handler still running past it keeps its slot while renewals succeed, but its `ReceptionJob` is closed `abandoned` / `deadline_exceeded` by the mop-up, which sweeps a reception's run by its `deadline_at`, and its later writes are refused.

#### Acceptance Criteria

| ACID | Title | Status | Description | Notes |
| --- | --- | :---: | --- | --- |
| req-tap-cares-receiver-backlog-1 | Deferred Work Named | Backlog | Each item above is tracked here and is not partly specified elsewhere in this spec. | |

## Relationship To Other Specs

- **`spec-tap-cares-v0.md`** — `req-tap-cares-v0-receiver` points here; `req-tap-cares-v0-receiver-3` (content is data) stands.
- **`spec-tap-cares-run.md`**, **`spec-tap-cares-run-configuration.md`** — the run convention `ReceptionJob` follows, and the configuration activation lives on.
- **`spec-tap-cares-action.md`** (merged in PR #1608) — `run_action`, the one way a receiver would start an action once the backlogged hand-off (`req-tap-cares-receiver-actions`) is built; in this version receivers start none.
- **`tap_auth/specs/spec-tap-auth-agent-oauth-v0.md`** — the OAuth bearer authenticator's rules; its "agent endpoints" are receivers.
- **`tap_auth/specs/spec-tap-auth-v0.md`** — the program-actor pattern the shared receiver actor copies from collectors (`req-tap-auth-builtins`), its role and capability, and logging; policy is unchanged.
- **`tap_ai/specs/spec-tap-ai-v0.md`** — the registry and bounds `/mcp` carries, and the listed-tools rule.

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
