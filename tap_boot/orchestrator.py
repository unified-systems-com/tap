"""The bootloader orchestrator — fixed-phase standup (req-boot-phases).

TAP-IMPLEMENTS: req-boot-app@45a8b458c10d/32d056624e26 (derivation) — run_boot is the single
    canonical standup path the command and the spawn bridge both invoke.

TAP-IMPLEMENTS: req-boot-phases@72f25e4a2f38/32d056624e26 (derivation) — the fixed,
    code-defined phase order lives here; profiles cannot reorder it.

`run_boot` is the single canonical standup path for both dev (`spawn-session.sh`,
req-boot-spawn-bridge) and customer deployments. It runs the v0 phase order
**auth → population**:

- **auth** — `tap_auth.sync_auth()` (capabilities → protected groups → built-in
  program actors, incl. `tap_bootloader`) then `ensure_initial_admin()`. The boot
  actor is resolved here, *after* `sync_auth` mints it (the v0 collapse of the
  fuller `bootstrap` pre-phase: nothing writes through the service layer before
  auth, so no earlier actor is needed — spec v0 Scope).
- **core vocabulary** — bound `acting_as(tap_bootloader)`, on every boot including an
  auth-only one: import core's Dimension nodes (`tap_grid/data/dimensions.grift.json`), then
  every installed plugin's `[grift] dimension` bundle in INSTALLED_APPS order, through the GRIFT
  importer, seed-once by batch id, before any population step (aws-build Q63,
  req-boot-phases-5, unified-systems-com/tap#1188).
- **population** — bound `acting_as(tap_bootloader)`: pre-resolve every enabled
  step against in-memory registries (unknown plugin/collector/bundle aborts before
  ANY grid mutation, req-boot-population-4), *then* reconcile collector grid nodes,
  then apply the ordered `seed-plugin` / `fire-collector` steps.

Phases are plain functions so each becomes a registered section-handler body when
that framework lands (req-boot-sections) — an additive refactor, not a rewrite.
The deferred section/registry/two-layer-validate machinery is intentionally not
built here (spec v0 Scope).
"""

from __future__ import annotations

import dataclasses
import logging
import sys
import time
from collections.abc import Callable, Collection, Mapping
from types import FrameType
from typing import Any, cast

from django.conf import settings
from django.core.management.base import BaseCommand

from tap import boot_settings
from tap.flaws import HANDLING_OBSERVE_CONTINUE, flaw_class_for_path
from tap.preboot import PrebootError, resolve_var
from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
from tap_auth.sync import ensure_initial_admin, sync_auth
from tap_boot.profile import DEFAULT_ON_FAILURE, BootProfile, FireCollectorStep, PopulationStep, SeedPluginStep
from tap_boot.record import NullBootRecord

logger = logging.getLogger(__name__)

# Narrow, declared public surface. tap_boot is an un-gateable Family-B layer
# (spec-service-layer-boundary): it runs before the capability system exists, so
# its defense is surface-minimization, not gating. Only the three symbols the boot
# commands and profile-resolution guard import are exported; everything else —
# phase helpers, the collector-timeout default, the invocation self-check — is a
# module internal that no external caller should reach for.
__all__ = ["BootError", "check_profile", "run_boot"]

# A no-op writer keeps run_boot usable from tests/handlers that don't want stdout.
Echo = Callable[[str], None]
_SILENT: Echo = lambda _msg: None  # noqa: E731

# Default per-collector await timeout when a fire-collector step does not set its
# own `timeout_seconds`. Deliberately short — snappy collectors should finish well
# inside it; a slow collector (a full cloud pull) declares a higher value on its
# step. The better long-term home is a per-collector default the step overrides
# (see backlog req-boot-collector-timeout); v0 uses this single fallback.
DEFAULT_COLLECTOR_TIMEOUT_SECONDS = 90.0

# Await bound for one preflight self-test job (req-boot-obs-preflight). This bounds
# queue pickup + task overhead around the check, NOT the check itself — the check's
# own budget is the collector contract's self-test deadline (tap_cares readiness,
# req-tap-cares-collector-self-test-12), which is well inside this.
PREFLIGHT_AWAIT_TIMEOUT_SECONDS = 60.0


class BootError(Exception):
    """Raised when a phase cannot complete; the command maps it to a non-zero exit.

    `detail` is optional structured cause context — JSON-safe, secret-free — that
    rides the ABORT signal's `message_data["detail"]` and the boot record's abort
    block (req-boot-obs-abort-detail): the failing step label and, for collector
    failures, the failing self-test checks.
    """

    def __init__(self, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.detail = detail or {}


# The only management commands expected to drive `run_boot`. Boot mints the
# capability system, so it runs *before* any gate exists and cannot itself be
# capability-gated (the un-gateable-layer variant of spec-service-layer-boundary:
# "can't gate before the gate exists"). Its runtime defense is a confirmed-positive
# context check — see `_check_boot_invocation_context`.
_ALLOWED_BOOT_COMMANDS = frozenset(
    {
        "tap_boot.management.commands.boot",
        "tap_boot.management.commands.cold_boot_gate",
    }
)


def _check_boot_invocation_context() -> None:
    """Detect — but do not block — an out-of-band `run_boot` invocation.

    A *confirmed-positive* check, deliberately not evidence-of-absence: it walks the
    call stack for a live `BaseCommand` instance from `_ALLOWED_BOOT_COMMANDS` —
    Django's `BaseCommand.execute() -> handle()` leaves the command object bound as
    `self` in a frame for the whole call, a stable public API rather than a fragile
    internal. A genuine boot-command frame cannot be forged from outside the boot
    path (the same instinct as spec-tap-callsite-identity: prove identity from
    structure, not from a self-asserted marker an illegitimate caller could also set).

    **Detection, not prevention (a tripwire, not a wall).** When the frame is absent
    this does NOT raise — it emits a `security`-tagged Flaw (handling
    `observe_continue`) and lets boot proceed. A hard fail here would be the worst kind
    of footgun: any drift in this heuristic (a Django internals change, a legitimate
    new invocation path) would brick every boot, while a real attacker who can already
    execute in-process gains almost nothing from the block — they can call the phase
    primitives directly. So the asymmetry runs the other way from most guards: the
    block's cost is catastrophic and its value marginal. What is genuinely valuable is
    the *signal* — an out-of-band boot invocation is a high-signal anomaly worth
    routing to incident response — so we record it loudly and continue (WARN_ON_ONCE,
    not BUG_ON). Residual risk named deliberately (spec-security-posture honest-risk):
    a malicious in-process caller CAN still complete an out-of-band boot; this surface
    alerts, it does not prevent.

    The test runner is the trusted exception: it drives `run_boot` directly and
    repeatedly, keyed on the deploy-controlled `TAP_TEST_MODE` settings flag (set only
    by the test settings, never reachable by request-time caller code) — so it neither
    trips the tripwire nor spams Flaws.
    """
    if getattr(settings, "TAP_TEST_MODE", False):
        return  # trusted: the test runner drives boot directly, outside any command
    frame: FrameType | None = sys._getframe(1)
    caller_filename = frame.f_code.co_filename if frame is not None else None
    while frame is not None:
        candidate = frame.f_locals.get("self")
        if isinstance(candidate, BaseCommand) and type(candidate).__module__ in _ALLOWED_BOOT_COMMANDS:
            return  # confirmed positive: an allowed boot command is driving this call
        frame = frame.f_back
    # No allowed boot-command frame: run_boot was reached out of band. Blame by where
    # the immediate caller lives (a plugin under plugins/ is an AppFlaw; first-party
    # code is a CodeFlaw), matching the service-layer-bypass security Flaws.
    flaw_cls = flaw_class_for_path(caller_filename)
    flaw_cls.report(
        invariant_id="boot_invoked_out_of_band",
        tags=["security"],
        handling=HANDLING_OBSERVE_CONTINUE,
        message=(
            "run_boot() was invoked outside an allowed boot management command "
            "(manage.py boot / cold_boot_gate). Boot runs before the capability system "
            "exists, so this path cannot be capability-gated; the invocation is recorded "
            "for incident-response review and allowed to proceed, not blocked. Confirm the "
            "caller is a legitimate standup path."
        ),
        logger=logger,
        detected_caller=caller_filename or "<unknown>",
    )


#: What a boot does with its enabled fire-collector steps (req-tap-aws-runtime-8, Q76a):
#: `run` fires them in order (every host but the single box); `defer` runs everything else,
#: the collector preflight included, and records each fire step as deferred, because on the box
#: the default worker is not up until stage 3; `only` fires just the fire steps, which the box's
#: host runs once stage 3 is confirmed.
COLLECTIONS_RUN = "run"
COLLECTIONS_DEFER = "defer"
COLLECTIONS_ONLY = "only"
COLLECTIONS_MODES = (COLLECTIONS_RUN, COLLECTIONS_DEFER, COLLECTIONS_ONLY)


def _with_effective_on_failure(profile: BootProfile, rec: NullBootRecord) -> BootProfile:
    """The profile with ``population.on_failure`` resolved through the ladder, and the result recorded.

    A flag over ``TAP_BOOT_POPULATION__ON_FAILURE`` over the record's value; a record that does not
    say keeps the loader's ``abort``. Every later read of ``profile.on_failure`` sees the one
    effective value, so no step can act on a different one than the boot record names.
    """
    declared = boot_settings.SETTING_ON_FAILURE
    section = {"on_failure": profile.on_failure} if profile.on_failure_declared else {}
    resolved = resolve_var("population", "on_failure", profile_section=section, default=DEFAULT_ON_FAILURE)
    value = str(resolved.value).strip().lower() if isinstance(resolved.value, str) else resolved.value
    problem = boot_settings.value_problem(declared, str(value))
    if problem:
        raise BootError(f"population.on_failure (source: {resolved.source}): {problem}. Aborting before any write.")
    rec.record_variable("population", "on_failure", value, resolved.source)
    return dataclasses.replace(profile, on_failure=value)


def _record_preboot_resolved(profile_id: str | None, rec: NullBootRecord) -> None:
    """Record in the run record the settings pre-boot resolved and handed on (`req-boot-offline-recorded`).

    TAP-IMPLEMENTS: req-boot-offline-recorded@68cf7d2b77a4/5580733f5fd7 (enforcement) —
        the boot writes the run record, so the value pre-boot resolved is recorded here.

    Pre-boot runs before Django and cannot write the run record, so it leaves what it resolved in
    a file (`tap.boot_settings.write_preboot_resolved`) and the boot records each entry with the
    source pre-boot saw. The file is read once and deleted, so a later boot with no fresh pre-boot
    finds none. A boot with no hand-off (one not started by the entrypoint) records nothing for them
    and says so; a damaged hand-off aborts the boot rather than record a guess.
    """
    try:
        handed = boot_settings.read_preboot_resolved()
    except (OSError, ValueError) as exc:
        raise BootError(f"the pre-boot hand-off could not be read: {exc}. Aborting before any write.") from exc
    if handed is None:
        logger.warning(
            "[0f20] no pre-boot hand-off at %s: this boot did not follow a fresh pre-boot, so the run record "
            "does not carry install.offline",
            boot_settings.preboot_resolved_path(),
        )
        return
    preboot_profile, entries = handed
    if preboot_profile != profile_id:
        logger.warning(
            "[0f21] the pre-boot hand-off is for profile %r and this boot applies %r, so the run record does not "
            "carry install.offline",
            preboot_profile,
            profile_id,
        )
        return
    for entry in entries:
        rec.record_variable(entry["section"], entry["key"], entry["value"], entry["source"])


def run_boot(
    profile: BootProfile | None,
    *,
    echo: Echo | None = None,
    record: NullBootRecord | None = None,
    collections: str = COLLECTIONS_RUN,
    prior_record: Mapping[str, Any] | None = None,
) -> None:
    """Stand the instance up: auth phase, then (if the profile has steps) population.

    ``collections`` is one of `COLLECTIONS_MODES`; `only` requires ``prior_record`` (the record
    of the run this launch named as its first half) to be an `ok` defer run of the same profile in this container
    launch, re-runs the pre-write gates, requires stage 3, re-runs the collector preflight and
    fires just the profile's enabled fire-collector steps (see `_run_deferred_collections`).

    `profile` is None for an auth-only standup (an intentional `--allow-empty`
    run, req-boot-profile-4). Raises `BootError` on any phase failure, after
    logging the offending section/step (req-boot-report).

    `record` is the run's durable boot record (req-boot-obs-record) — pass a
    `BootRecord` to persist phases/steps/outcome; None runs record-free (the
    boot command passes one; tests and library callers may omit it). The record
    is finalized here on both the success and abort paths, so an aborting boot
    still leaves its evidence.
    """
    _check_boot_invocation_context()
    if collections not in COLLECTIONS_MODES:
        raise BootError(f"collections must be one of {', '.join(COLLECTIONS_MODES)}; got {collections!r}")
    say = echo or _SILENT
    rec = record if record is not None else NullBootRecord()
    if profile is not None:
        try:
            profile = _with_effective_on_failure(profile, rec)
        except BootError as exc:
            rec.finish_aborted("boot", str(exc))
            raise
    try:
        _record_preboot_resolved(profile.profile_id if profile is not None else None, rec)
    except BootError as exc:
        rec.finish_aborted("boot", str(exc))
        raise
    if collections == COLLECTIONS_ONLY:
        _run_deferred_collections(profile, say=say, rec=rec, prior_record=prior_record)
        return
    profile_label = profile.profile_id if profile else "(none — auth only)"
    logger.info("[c13a] boot starting: profile=%s", profile_label)
    say(f"Boot starting (profile: {profile_label}).")

    try:
        # The record's route list is resolved and checked against the installed mounts before any
        # write, as an unknown plugin or collector key is (req-boot-api-routes-4).
        api_routes = _resolve_api_routes(profile)
        if api_routes is not None and (profile is None or not profile.digest or not getattr(rec, "run_id", None)):
            # The record's act is stored with the record's digest and the boot run
            # (req-boot-api-routes-3). A caller that supplies neither cannot have a route list applied.
            raise BootError(
                "api.routes: a route list is applied only by a boot of a loaded record with a boot record: "
                "the switch is stored with the record's digest and the boot run, and this boot has "
                f"{'no digest' if profile is None or not profile.digest else 'no boot run id'}. "
                "Aborting before any write."
            )

        # Posture first: a deployment whose security posture is unsafe must not reach
        # any write, and the answer does not depend on the profile (tap#272). Hoisted
        # out of the auth section, where it ran for one of five shipped profiles.
        with rec.phase("posture"):
            _phase_posture(say)

        # Plugin data next: it needs no database, and a plugin whose data would land on storage
        # that is thrown away must stop the standup before anything is written
        # (req-tap-plugin-datadir-mount-gate).
        with rec.phase("plugin_data"):
            _phase_plugin_data(say)

        # The file store next, for the same reasons: no database needed, and a configured volume
        # that is not really mounted must stop the standup before anything is stored
        # (req-tap-files-mount-gate).
        with rec.phase("files"):
            _phase_files(say)

        # The typed tables next, before the first database write: a registered typed table without
        # the spine-copy columns belongs to a plugin whose migration predates them, and every read
        # and write of its types would fail on the missing column (req-grid-entity-spine-copies
        # rule 20, Q57b on Issue# 1284 - tap). Refused here rather than warned about at migrate.
        with rec.phase("spine_columns"):
            _phase_spine_columns(say)

        # Before the phase that checks them, so a boot the check stops still records where each came from.
        _record_agent_oauth((profile.auth if profile is not None else None) or {}, rec)
        _check_django_admin(profile, say, rec)
        with rec.phase("auth"):
            _phase_auth(profile, say)
        _record_ai_bounds(profile, rec)

        # Run scratch and orphaned staging that runs and refreshes before this boot left behind
        # (req-tap-plugin-datadir-scratch, -staging). After auth, because reading which runs are still
        # running needs the program actors; never fails the boot.
        _sweep_run_storage(say)

        with rec.phase("grid_infra"):
            _phase_grid_infra(say)

        # Read-only: after the grid is migrated, log the undeclared edge types and the sources that
        # already hold more than one live edge of a true type. It never refuses the boot
        # (req-grid-edge-one-live-per-source-1, -7).
        _report_one_live_per_source()

        # The dimension vocabulary, first, on every boot and for every profile: core's bundle, then
        # every installed plugin's, so every name the seeds and collectors after it stamp resolves to
        # a live Dimension row; dimensions are declared, never minted (aws-build Q63, Q67c;
        # req-boot-phases-5, unified-systems-com/tap#1188).
        with acting_as(get_builtin_actor(BOOTLOADER)), rec.phase("core_vocabulary"):
            _phase_core_vocabulary(say)

        if profile is None or not profile.has_population:
            if profile is None:
                logger.info("[f89d] boot: no population steps; auth-only standup complete")
                say("No population steps — auth-only standup complete.")
            else:
                # A step-less profile still installs plugins, and their collectors need grid
                # nodes to be run from the grid; population is the only other place they get
                # them (tap#1010). It is a local grid write, so the standup stays no-network.
                # `--allow-empty` (no profile) stays auth-only (req-boot-profile-4).
                with acting_as(get_builtin_actor(BOOTLOADER)), rec.phase("collectors"):
                    _reconcile_collectors(say)
                logger.info("[2c71] boot: no population steps; standup complete")
                say("No population steps — standup complete.")
                _phase_api(profile, api_routes, say, rec)
            with rec.phase("web"):
                _phase_web(profile, say, rec)
            rec.finish_ok()
            return

        # The boot actor is resolved after sync_auth mints it and bound for every
        # population write (req-boot-phases-3: no boot write is User=None).
        bootloader = get_builtin_actor(BOOTLOADER)
        # A failed population still reaches the API step: the record's run configurations are applied
        # early in the phase, and a route the record can no longer vouch for must end this boot off
        # whether or not the start continues (req-boot-api-routes-6). Any failure counts, not only a
        # BootError. The population failure is raised afterwards, unchanged.
        population_error: Exception | None = None
        try:
            with acting_as(bootloader), rec.phase("population"):
                _phase_population(profile, bootloader, say, rec, defer_collections=collections == COLLECTIONS_DEFER)
        except Exception as exc:
            population_error = exc
        try:
            # After a failed population the step only takes away: the record's settings may not have
            # been applied, so a passing preflight may be reading an earlier boot's.
            _phase_api(profile, api_routes, say, rec, may_switch_on=population_error is None)
        except Exception as exc:
            if population_error is None:
                raise
            logger.error("[b7e2] boot: the API step also failed after a failed population: %s", exc)
        if population_error is not None:
            raise population_error

        # The pages exist now: verify the operator's landing decision against them
        # (req-boot-web-section-4). A wrong declaration aborts; undeclared logs.
        with rec.phase("web"):
            _phase_web(profile, say, rec)
    except BootError as exc:
        rec.finish_aborted("boot", str(exc), data=exc.detail)
        raise
    except Exception as exc:
        # Unexpected failure classes (AuthSyncError, infrastructure errors) still
        # finalize the record — the evidence must exist precisely when things broke.
        rec.finish_aborted("boot", str(exc))
        raise

    logger.info("[9e9b] boot complete: profile=%s", profile_label)
    say("Boot complete.")
    rec.finish_ok()


def check_profile(profile: BootProfile | None, *, echo: Echo | None = None) -> int:
    """Resolve-only preflight: validate every enabled step, mutate nothing.

    Runs the zero-grid-mutation pre-resolution `run_boot` does before the
    population phase (`_resolve_steps`) — every `seed-plugin` slug/bundle and
    every `fire-collector` key is checked against the in-memory registries — but
    stops there: no auth sync, no DB writes, no collector firing. This is the
    per-profile cold-boot smoke's engine: a shipped profile whose collector key
    has rotted (the module-path→slug drift class) or whose plugin/bundle is
    missing fails here, offline, without standing anything up.

    Returns the number of enabled population steps that resolved. Raises
    `BootError` on the first unresolvable step (same failure the real boot
    would hit at `_resolve_steps`, only sooner and side-effect-free).
    """
    say = echo or _SILENT
    profile_label = profile.profile_id if profile else "(none — auth only)"
    if profile is not None:
        # The same resolution the boot makes first, so a value the boot would refuse fails the check too.
        _with_effective_on_failure(profile, NullBootRecord())
    api_routes = _resolve_api_routes(profile)
    if api_routes is not None:
        say(
            f"Profile '{profile_label}': route list ({api_routes.source}) resolved: {', '.join(api_routes.labels) or '(none)'}."
        )
    if profile is None or not profile.has_population:
        say(f"Profile '{profile_label}': no population steps to resolve (auth-only).")
        return 0
    plan = _resolve_steps(profile, say)
    say(f"Profile '{profile_label}': {len(plan)} population step(s) resolved cleanly.")
    return len(plan)


def _report_one_live_per_source() -> None:
    """Read-only boot report for the one-live-per-source rule: logs, never refuses (req-grid-edge-one-live-per-source-7)."""
    from tap_grid.one_live import report_one_live_at_boot

    report_one_live_at_boot()


def _phase_posture(say: Echo) -> None:
    """posture phase: refuse to serve a deployment whose security posture is unsafe.

    Runs for every profile and for no profile, gated only on `DEBUG` — `SECRET_KEY`
    signs every `signing.dumps` and `ALLOWED_HOSTS` is Host-header defence, so neither
    is auth configuration. Findings come from Django's own deployment checks; which of
    them are fatal is TAP's list (`tap_boot.posture.FATAL_DEPLOY_CHECKS`).
    """
    from tap_boot.posture import DeployPostureError, check_deploy_posture

    logger.info("[cae6] boot posture phase: deploy security posture gate")
    try:
        check_deploy_posture(say)
    except DeployPostureError as exc:
        raise BootError(f"deploy posture: {exc}") from exc


def _phase_plugin_data(say: Echo) -> None:
    """plugin_data phase: the mount gate, then provisioning of every declared plugin data directory.

    Runs for every profile and for no profile. A configured volume that is unusable aborts whoever
    is installed; a ``"state"`` declaration with no volume aborts naming the plugin
    (`tap_plugins/specs/spec-tap-plugin-data-directory.md`).
    """
    from tap_plugins.datadir import PluginDataGateError, run_gate

    logger.info("[e3ae] boot plugin_data phase: mount gate and provisioning")
    try:
        run_gate(say)
    except PluginDataGateError as exc:
        raise BootError(f"plugin data: {exc}", detail={"failed_step": "plugin_data"}) from exc


def _sweep_run_storage(say: Echo) -> None:
    """Remove run scratch whose run is over and staging whose holder is gone; report, never raise."""
    from tap_cares.run_lifecycle import sweep_run_storage

    swept = sweep_run_storage()
    for warning in swept["warnings"]:
        say(f"WARNING: {warning}")
    if swept["scratch"] or swept["staging"]:
        say(
            f"Plugin data: removed {len(swept['scratch'])} run scratch director(ies) and "
            f"{len(swept['staging'])} orphaned staging director(ies)."
        )


def _phase_files(say: Echo) -> None:
    """files phase: the file store's mount gate, initialisation of an empty root, then recovery.

    Runs for every profile and for no profile; does nothing when the store is not enabled
    (`specs/spec-tap-file-store.md`, `req-tap-files-mount-gate`).
    """
    from tap_files.boot import FileStoreGateError, run_gate

    logger.info("[745e] boot files phase: file store gate, initialisation and recovery")
    try:
        run_gate(say)
    except FileStoreGateError as exc:
        raise BootError(f"file store: {exc}", detail={"failed_step": "files"}) from exc


def _phase_spine_columns(say: Echo) -> None:
    """spine-columns phase: refuse a typed table that lacks the spine-copy columns (req-boot-phases-8).

    Reads the schema only. A database built from the models always has the columns; a database
    migrated with a plugin migration generated before the base-model release does not, and the
    message names each table and the remedy (``tap_grid.spine_copies.assert_columns``).
    """
    from tap_grid.spine_copies import SpineColumnsMissing, assert_columns

    try:
        assert_columns()
    except SpineColumnsMissing as exc:
        logger.error("[5c1d] boot spine columns: %s", exc)
        raise BootError(
            f"spine columns: {exc}",
            detail={"failed_step": "spine_columns", "tables": [m.table for m in exc.missing]},
        ) from exc
    say("Spine-columns phase: every typed table has the spine-copy columns.")


def _phase_auth(profile: BootProfile | None, say: Echo) -> None:
    """auth phase: hard-sync capabilities/groups/actors, ensure the admin, then
    (if the profile declares one) validate + apply the auth section."""
    logger.info("[0b5f] boot auth phase: sync_auth")
    say("Auth phase: syncing capabilities, protected groups, built-in actors ...")
    sync_auth()

    admin = ensure_initial_admin()
    if admin is not None:
        say(f"Auth phase: initial admin '{admin.get_username()}' ensured (joined tap_admin).")
    else:
        say("Auth phase: no DJANGO_SUPERUSER_USERNAME set; skipped initial-admin bootstrap.")

    if profile is not None and profile.has_auth:
        from django.conf import settings

        from tap_auth.boot import AuthBootError, apply_auth_boot_section

        logger.info("[b2d4] boot auth phase: applying auth section (providers, last-admin)")
        say("Auth phase: validating + applying auth section ...")
        try:
            # Same question, same answer: `deploy` selects LIVE provider self-tests, so it
            # must track the deployment decision, not a live `DEBUG` read. Leaving it as
            # `not settings.DEBUG` would have kept the coupling this change removes one
            # line away from the code that removes it — and Django's test runner flips
            # DEBUG at runtime, so the two could disagree.
            apply_auth_boot_section(profile.auth or {}, deploy=settings.DEPLOY_POSTURE_ENFORCED, echo=say)
        except AuthBootError as exc:
            raise BootError(f"auth section: {exc}") from exc
    else:
        # A record with no auth section can still have the agent authorization server set by the
        # environment (req-boot-variable-resolution), so its settings are checked here too.
        from tap_auth.boot import AuthBootError, check_agent_oauth

        try:
            check_agent_oauth({}, echo=say)
        except AuthBootError as exc:
            raise BootError(f"auth section: {exc}") from exc


def _phase_grid_infra(say: Echo) -> None:
    """grid-infrastructure phase: provision the least-privilege read-only search role.

    Runs post-migrate (the entrypoint runs `migrate` before `manage.py boot`), so every
    plugin table exists and the type registry is populated when the grant set is computed.
    Idempotent — reconciles `tap_search_ro`'s grants to the current registry set each boot
    and pins its resource GUCs (req-boot-search-role, req-grid-search-readonly-role.sec).
    Always runs, even for an auth-only standup, because search is a core surface.
    """
    from django.conf import settings
    from django.db import connections

    from tap_grid.search_role import provision_search_role, search_role_name

    conn = connections["default"]
    tables = provision_search_role(
        conn,
        password=settings.SEARCH_READONLY_PASSWORD,
        database=conn.settings_dict["NAME"],
        gucs=settings.SEARCH_ROLE_GUCS,
    )
    logger.info("[0075] boot grid-infra: search role %s granted SELECT on %d tables", search_role_name(), len(tables))
    say(f"Grid-infra phase: provisioned {search_role_name()} (SELECT on {len(tables)} tables).")


def _phase_core_vocabulary(say: Echo) -> None:
    """core-vocabulary phase: import every dimension vocabulary bundle (req-boot-phases-5).

    Core's (``tap_grid/data/dimensions.grift.json``) first, then each installed plugin's ``[grift]
    dimension`` bundle in INSTALLED_APPS order, whether or not the profile seeds that plugin: names
    and knobs resolve from live Dimension rows (req-grid-dimension-reference-9), so every installed
    plugin's rows must exist before anything stamps its dimensions. Through the same GRIFT importer
    and seed-once semantics a plugin seed uses: each bundle's fixed batch id makes a re-boot skip it,
    and the plugin's own seed-plugin step later skips it the same way. A failure aborts the boot,
    naming the bundle and each issue.
    """
    from tap_plugins.seeding import DimensionVocabularyError, import_dimension_vocabulary

    try:
        summary = import_dimension_vocabulary(actor=get_builtin_actor(BOOTLOADER))
    except DimensionVocabularyError as exc:
        logger.error("[c0a1] boot dimension vocabulary failed at %s: %s", exc.bundle_name, exc.detail)
        raise BootError(str(exc)) from exc
    imported, skipped = summary.imported, summary.skipped
    logger.info(
        "[c0a2] boot dimension vocabulary: %d bundle(s), %d batch(es) imported, %d already present",
        summary.bundles,
        imported,
        skipped,
    )
    head = f"Core vocabulary: {summary.bundles} dimension bundle(s); "
    if imported:
        say(head + f"imported {imported} batch(es), {skipped} already present.")
    else:
        say(head + "already present (seed batches seen), nothing written.")


def _record_ai_bounds(profile: BootProfile | None, rec: NullBootRecord) -> None:
    """Record each agent tool bound the profile and environment set, with its provenance (req-boot-ai-section).

    Recorded, not verified: ``tap_ai.bounds.configured()`` is the one validator, at the call and at
    ``api_route on mcp``. An unset bound is absent from the record, as it is from ``TAP_AI_BOUNDS``.
    """
    from tap_ai.boot import bounds_from_section

    resolved = bounds_from_section(profile.ai if profile is not None else None)
    for name, value in resolved["bounds"].items():
        rec.record_variable("ai", f"bounds__{name}", value, resolved["source"][name])


def _record_agent_oauth(auth_section: dict[str, Any], rec: NullBootRecord) -> None:
    """Record each agent authorization server setting some layer set, with the layer it came from.

    Recorded, not verified: the auth phase's ``check_agent_oauth`` is the one validator. The reading
    and the never-record-a-refused-value rule are ``tap_auth.boot.record_agent_oauth``'s.
    """
    from tap_auth.boot import record_agent_oauth

    record_agent_oauth(auth_section, rec.record_variable)


def _check_django_admin(profile: BootProfile | None, say: Echo, rec: NullBootRecord) -> None:
    """Record whether Django admin is mounted, with its layer, then refuse a value that is not a boolean.

    req-tap-auth-django-admin. Recorded first, so a boot the check stops still says which layer set it.
    """
    from tap_web.boot import django_admin_problem, record_django_admin

    section = profile.web if profile is not None else None
    record_django_admin(section, rec.record_variable)
    problem = django_admin_problem(section, echo=say)
    if problem:
        raise BootError(problem)


def _phase_web(profile: BootProfile | None, say: Echo, rec: NullBootRecord) -> None:
    """web phase: verify the profile's landing pair resolves to a live page at the asserted slug.

    Fail-closed on a WRONG declaration (malformed / missing / slug mismatch) — a wrong
    root shipping silently is the failure this exists to prevent; an UNDECLARED pair
    (core, core_dev, core_ci, soak ship no landing page) is logged and the root stays
    on the setup placeholder. Uses the pair resolved from the profile being booted —
    never the process's own settings — so `manage.py boot --profile X` verifies X.
    Both values land in the boot record with provenance (req-boot-web-section-4).
    """
    from tap_web.boot import branding_from_section, landing_from_section
    from tap_web.branding import verify_glyph
    from tap_web.page import resolve_landing

    # Branding is cosmetic, so unlike the landing pair below it can only WARN (req-boot-web-branding-6):
    # an unusable glyph is logged and the header renders the text name; the boot carries on.
    section = profile.web if profile is not None else None
    branding = branding_from_section(section)
    for field in ("name", "glyph_plugin", "glyph_path"):
        if branding[field] is not None:
            rec.record_variable("web", f"branding__{field}", branding[field], branding["source"][field])
    _glyph_ok, glyph_message = verify_glyph(section)
    if glyph_message:
        say(glyph_message)

    config = landing_from_section(profile.web if profile is not None else None)
    if config is not None:
        rec.record_variable("web", "landing_entity_id", config["entity_id"], config["source"]["entity_id"])
        rec.record_variable("web", "landing_slug", config["slug"], config["source"]["slug"])
    landing = resolve_landing(config)
    if landing.state == "undeclared":
        logger.info("[91e2] boot web phase: no landing page declared; the root renders the setup placeholder")
        say("Landing page: not declared (root renders the setup placeholder).")
        return
    if not landing.ok:
        logger.error("[23c3] boot web phase aborting: %s", landing.describe())
        raise BootError(f"web.landing does not resolve: {landing.describe()}", detail=landing.context())
    logger.info("[b018] boot web phase: %s", landing.describe())
    say(f"Landing page: {landing.describe()}")


def _resolve_api_routes(profile: BootProfile | None) -> Any | None:
    """The effective route list (req-boot-api-routes), checked against the installed mounts; None when no layer gives one.

    Reads no database and writes nothing, so it runs before the first write and under ``--check``.
    A boot with no profile switches nothing: there is no record to name as the actor.
    """
    if profile is None:
        return None
    from tap_api.boot import RouteListError, routes_from_section, unknown_labels

    try:
        effective = routes_from_section(profile.api)
    except RouteListError as exc:
        raise BootError(f"api.routes: {exc}") from exc
    if effective is None:
        return None
    unknown = unknown_labels(effective)
    if unknown:
        raise BootError(
            f"api.routes (source: {effective.source}) names {', '.join(unknown)}, which is not an installed "
            "mount that accepts a non-session credential (req-boot-api-routes-4). Aborting before any write."
        )
    return effective


def _phase_api(
    profile: BootProfile | None, effective: Any | None, say: Echo, rec: NullBootRecord, *, may_switch_on: bool = True
) -> None:
    """api phase: make the route switches match the record's list, as the record's act (req-boot-api-routes).

    The act is stored as the record's (req-boot-record-operator-2): the profile id, the record's digest,
    the boot run and the list's source, beside the bootloader actor.

    Every switched mount is made safe first (a named route whose preflight fails is switched off, a
    mount the list omits is switched off), and only then does a refused route fail the phase. A switch
    write that raises is that mount's own recorded step; the other mounts are still applied, and the
    phase fails.
    """
    if profile is None or effective is None:
        logger.info("[b7e0] boot: no route list from the record or the environment; route switches left as they are")
        return
    from tap_api.boot import KEY_ROUTES, SECTION, apply_routes

    with rec.phase("api"):
        rec.record_variable(SECTION, KEY_ROUTES, list(effective.labels), effective.source)
        act = {
            "profile": profile.profile_id,
            "digest": profile.digest,
            "run_id": getattr(rec, "run_id", None),
            "source": effective.source,
        }
        outcomes = apply_routes(effective, actor=get_builtin_actor(BOOTLOADER), act=act, may_switch_on=may_switch_on)
        refused: dict[str, list[str]] = {}
        unwritten: dict[str, list[str]] = {}
        revocation_unresolved = any(o.write_failed and not o.named and (o.serving or o.state_unknown) for o in outcomes)
        for outcome in outcomes:
            if outcome.write_failed:
                now = "state unknown" if outcome.state_unknown else f"still {'on' if outcome.serving else 'off'}"
                status = f"write failed, {now}"
                unwritten[outcome.label] = list(outcome.problems)
            elif outcome.refused:
                status = "refused"
                refused[outcome.label] = list(outcome.problems)
            else:
                status = "on" if outcome.serving else "off"
            note = "" if outcome.changed or outcome.write_failed else " (already)"
            if outcome.held:
                why = "the population phase failed" if not may_switch_on else "a route the list takes away is still on"
                note = f" (not switched on: {why})"
            say(f"  [api-route] /api/{outcome.label}/: {status}{note} (source: {effective.source})")
            for problem in outcome.problems:
                say(f"      - {problem}")
            logger.info("[b7e1] boot api route %s: %s%s (source: %s)", outcome.label, status, note, effective.source)
            step: dict[str, Any] = {
                "type": "api-route",
                "label": outcome.label,
                "status": "failed" if outcome.refused or outcome.write_failed else "ok",
                "serving": outcome.serving,
                "changed": outcome.changed,
                "source": effective.source,
                "problems": list(outcome.problems),
            }
            if outcome.state_unknown:
                # Not known is not off: the step carries no serving value, and its problems say why.
                del step["serving"]
            rec.record_step(step)
        if refused or unwritten:
            lines = []
            if refused:
                lines.append(f"API routes refused by their preflight and switched off: {', '.join(refused)}.")
            if unwritten:
                held = " No route was newly switched on." if revocation_unresolved else ""
                lines.append(f"API route switches that could not be written: {', '.join(unwritten)}.{held}")
            both = {**refused, **unwritten}
            lines += [f"  /api/{label}/: {problem}" for label, problems in both.items() for problem in problems]
            detail: dict[str, Any] = {"refused_routes": refused}
            if unwritten:
                detail["unwritten_routes"] = unwritten
            raise BootError("\n".join(lines), detail=detail)


def _reconcile_collectors(say: Echo) -> None:
    """Materialize a grid node for every registered collector (a local grid write, no fire)."""
    from tap_cares.registry import reconcile_action_nodes, reconcile_collector_nodes, reconcile_emitter_nodes

    logger.info("[f193] boot: reconciling collector nodes")
    say("Reconciling collector grid nodes ...")
    reconcile_collector_nodes()
    # Emitter nodes too (req-tap-cares-v0-emitter-4): same dual existence, same moment.
    say("Reconciling emitter grid nodes ...")
    reconcile_emitter_nodes()
    # Action nodes too (req-tap-cares-action-node): the third component kind, same moment.
    say("Reconciling action grid nodes ...")
    reconcile_action_nodes()
    # Workflow nodes too (req-tap-cares-workflow-node): what a workflow's run configuration CONFIGURES.
    from tap_cares.workflows.registry import reconcile_workflow_nodes

    say("Reconciling workflow grid nodes ...")
    reconcile_workflow_nodes()
    # Receiver nodes too (req-tap-cares-receiver-node): one per switched API route, written as the
    # shared receiver actor, which binds itself. A route installs off (req-tap-api-route-switch).
    from tap_cares.receivers.nodes import reconcile_receiver_nodes

    say("Reconciling receiver grid nodes ...")
    reconcile_receiver_nodes()


def _first_half_problem(profile: BootProfile, prior: Mapping[str, Any] | None) -> str | None:
    """Why ``prior`` (the record of the run this launch named as its first half,
    `tap_boot.record.first_half_record`) is not a successful defer half of ``profile``, or None
    when it is (Q78a, Issue# 1593 - tap)."""
    from tap_cares.queue_stages import current_launch_id

    if prior is None:
        return "this launch named no first half, or its record is missing or unreadable"
    if prior.get("superseded_by"):
        return f"a later first-half attempt in this launch ({prior['superseded_by']}) displaced it"
    if prior.get("collections") != COLLECTIONS_DEFER:
        return f"the last boot was not a --collections defer run (it was {prior.get('collections')!r})"
    if prior.get("profile") != profile.profile_id:
        return f"the last boot was of profile {prior.get('profile')!r}, not {profile.profile_id!r}"
    if prior.get("outcome") != "ok":
        return f"the last defer boot did not succeed (outcome {prior.get('outcome')!r})"
    launch = current_launch_id()
    if launch is None or prior.get("launch_id") != launch:
        return "the last defer boot was not run in this container launch"
    return None


def _run_deferred_collections(
    profile: BootProfile | None,
    *,
    say: Echo,
    rec: NullBootRecord,
    prior_record: Mapping[str, Any] | None = None,
) -> None:
    """Fire the profile's enabled fire-collector steps, and nothing else (Q76a).

    The second half of a `defer` boot: the box's host runs it once stage 3 is confirmed, so the
    default worker exists and a collection can finish. Honours the profile's `on_failure`.

    It refuses unless the first half succeeded: the run this launch named as its first half must
    have an `ok` `defer` record of the same profile (Q78a). The first half's seed and
    configuration steps are what it does not repeat, so a failed first half must stop it.

    It grants nothing a full `run` boot would not, and it re-checks rather than trusts the first
    half: the same pre-write gates every boot runs (posture, plugin data, the file store, the
    typed tables' spine columns) run again, stage 3 must be confirmed for this launch (`tap_cares.queue_stages`), and the
    collector preflight runs again, so a collector that is not ready now is skipped (or, under
    `on_failure=abort`, stops the boot) exactly as a `run` boot would skip it.
    """
    from tap_cares.queue_stages import stage3_missing

    try:
        if profile is None:
            raise BootError("boot --collections only needs a profile")
        problem = _first_half_problem(profile, prior_record)
        if problem is not None:
            raise BootError(
                f"boot --collections only needs this launch's successful --collections defer boot first: {problem}",
                detail={"first_half": problem},
            )
        with rec.phase("posture"):
            _phase_posture(say)
        with rec.phase("plugin_data"):
            _phase_plugin_data(say)
        with rec.phase("files"):
            _phase_files(say)
        with rec.phase("spine_columns"):
            _phase_spine_columns(say)
        missing = stage3_missing()
        if missing:
            raise BootError(
                f"boot --collections only needs stage 3 confirmed; missing: {', '.join(missing)}",
                detail={"stage3_missing": missing},
            )
        plan = _resolve_steps(profile, say)
        bootloader = get_builtin_actor(BOOTLOADER)
        failures: list[str] = []
        with acting_as(bootloader), rec.phase("collections"):
            _reconcile_collectors(say)  # idempotent; the collectors' grid nodes exist before any fire
            unready_keys = _preflight_collectors(profile, plan, say, rec)
            for step in plan:
                if not isinstance(step, FireCollectorStep):
                    continue
                label = _step_label(step)
                if step.key in unready_keys:
                    logger.warning(
                        "[cfae] boot --collections only skipping fire-collector %s: preflight failed", step.key
                    )
                    say(f"  [fire-collector] {step.key} SKIPPED — preflight failed.")
                    rec.record_step(
                        {"type": "fire-collector", "key": step.key, "status": "skipped", "note": "preflight failed"}
                    )
                    failures.append(label)
                    continue
                t0 = time.monotonic()
                ok, detail = _apply_step(step, bootloader, say, exclude=set())
                detail["status"] = "ok" if ok else "failed"
                detail["duration_seconds"] = round(time.monotonic() - t0, 3)
                rec.record_step(detail)
                if ok:
                    continue
                failures.append(label)
                if profile.on_failure == "abort":
                    raise BootError(
                        f"Deferred collection failed: {label}; on_failure=abort — stopping.",
                        detail={"failed_step": label, "failing_checks": detail.get("failing_checks", [])},
                    )
        if failures:
            raise BootError(
                f"Deferred collections completed with {len(failures)} failed step(s): {', '.join(failures)}.",
                detail={"failed_steps": failures},
            )
    except BootError as exc:
        rec.finish_aborted("collections", str(exc), data=exc.detail)
        raise
    except Exception as exc:
        # As in run_boot: the evidence must exist precisely when things broke.
        rec.finish_aborted("collections", str(exc))
        raise
    say("Deferred collections complete.")
    rec.finish_ok()


def _phase_population(
    profile: BootProfile, bootloader: object, say: Echo, rec: NullBootRecord, *, defer_collections: bool = False
) -> None:
    """population phase: pre-resolve (no mutation), reconcile, preflight, apply ordered steps."""
    # Pre-resolution happens FIRST, against in-memory registries only — so an
    # unknown plugin slug / collector key / bundle name aborts before ANY grid
    # mutation, including the collector-node reconcile below (req-boot-population-4).
    plan = _resolve_steps(profile, say)

    # The one check of the profile's entries that reads the grid (req-tap-cares-action-node-4): a key
    # a retained row of another kind holds. It runs here, in the real boot, still before any
    # population step writes, and not in `_resolve_steps`, which `check_profile` and the
    # profile-resolution guard run with no database at all.
    retained = _retained_key_problems(profile)
    if retained:
        raise BootError(
            "configurations: the profile's run configuration entries are refused "
            "(req-tap-cares-runconfig-boot-1):\n"
            + "\n".join(f"  {p}" for p in retained)
            + "\nAborting before any population step runs."
        )

    _reconcile_collectors(say)

    # The profile's run configurations are seeded after the offline secret check and before the
    # live self-tests (req-tap-cares-runconfig-seed-guard-6, owner ruling 2026-11-28 cares-config
    # Q16): a collector cannot run, even to self-test, without its configuration. The bundles they
    # live in are seeded once, here, and skipped by their steps below.
    failures: list[str] = []
    seeded_early: set[tuple[str, str]] = set()

    def seed_configurations() -> None:
        done, failed = _seed_configurations(profile, plan, bootloader, say, rec)
        seeded_early.update(done)
        failures.extend(failed)
        failures.extend(_apply_profile_configurations(profile, say, rec))

    # Readiness preflight (req-boot-obs-preflight): self-test every collector the
    # profile will fire, before any seed-plugin step but the configurations mutates the grid.
    # Under abort semantics this raises with a batch verdict; under continue semantics it
    # returns the keys whose fire steps must be skipped (firing a collector that
    # just proved unready is wasted minutes, req-boot-obs-preflight-5).
    unready_keys = _preflight_collectors(profile, plan, say, rec, before_live=seed_configurations)

    for step in plan:
        label = _step_label(step)
        if isinstance(step, FireCollectorStep) and step.key in unready_keys:
            logger.warning("[9982] boot skipping fire-collector %s: preflight failed", step.key)
            say(f"  [fire-collector] {step.key} SKIPPED — preflight failed.")
            rec.record_step(
                {"type": "fire-collector", "key": step.key, "status": "skipped", "note": "preflight failed"}
            )
            failures.append(label)
            continue
        if isinstance(step, FireCollectorStep) and defer_collections:
            say(f"  [fire-collector] {step.key} DEFERRED — fires after stage 3 (boot --collections only).")
            rec.record_step({"type": "fire-collector", "key": step.key, "status": "deferred"})
            continue
        if isinstance(step, SeedPluginStep):
            slug = _seed_slug(step)
            if step.bundle is not None and (slug, step.bundle) in seeded_early:
                say(
                    f"  [seed-plugin] {step.plugin}/{step.bundle}: seeded with the run configurations, before preflight."
                )
                rec.record_step(
                    {
                        "type": "seed-plugin",
                        "plugin": step.plugin,
                        "bundle": step.bundle,
                        "status": "ok",
                        "note": "seeded with the run configurations, before preflight",
                    }
                )
                continue
        t0 = time.monotonic()
        ok, detail = _apply_step(step, bootloader, say, exclude=seeded_early)
        detail["status"] = "ok" if ok else "failed"
        detail["duration_seconds"] = round(time.monotonic() - t0, 3)
        rec.record_step(detail)
        if ok:
            continue
        failures.append(label)
        if profile.on_failure == "abort":
            logger.error("[ac13] boot population aborting on failed step: %s", label)
            raise BootError(
                f"Population step failed: {label}; on_failure=abort — stopping.",
                detail={"failed_step": label, "failing_checks": detail.get("failing_checks", [])},
            )

    if failures:
        raise BootError(
            f"Population completed with {len(failures)} failed step(s): {', '.join(failures)}.",
            detail={"failed_steps": failures},
        )

    logger.info("[cc13] boot population phase complete: %d step(s)", len(plan))


def _preflight_collectors(
    profile: BootProfile,
    plan: list[PopulationStep],
    say: Echo,
    rec: NullBootRecord,
    before_live: Callable[[], None] = lambda: None,
) -> set[str]:
    """Preflight every enabled fire-collector before any seed but the configurations: two lanes.

    `before_live` runs between the offline and the live lane, and runs exactly once whether or
    not either lane runs: boot seeds the run configurations there (req-tap-cares-runconfig-seed-guard-6).

    **Offline lane first** (req-boot-obs-preflight-6): presence + kind of every
    declared required secret (req-boot-required-secrets-5) — no network, read from
    the loaded envelope registry. **Live lane second**: each unique collector key
    self-tested once via the cares contract's sanctioned path —
    `run_collection(run_mode="self_test_only")` awaited to terminal — so readiness
    persists on `CollectionJob.self_test` (req-boot-obs-preflight-3). A collector
    whose declared secret failed offline skips its live self-test and fails with
    the offline reason (provisioning gap vs liveness gap, named apart).

    Runs after the collector-node reconcile (the job path needs the Collector grid
    nodes) and before the first `seed-plugin` step (req-boot-obs-preflight-1).
    Both lanes run to completion before any verdict (the batch answer,
    req-boot-obs-preflight-2). With `on_failure=abort` a failure raises, naming
    every failing collector and missing secret; otherwise the failing keys are
    returned so their fire steps are skipped. The toggle resolves env > profile >
    default-true (req-boot-obs-preflight-4); a skip is loud and covers both lanes.
    """
    fire_keys: list[str] = []
    fire_steps: dict[str, list[FireCollectorStep]] = {}
    for step in plan:
        if isinstance(step, FireCollectorStep):
            if step.key not in fire_keys:
                fire_keys.append(step.key)
            fire_steps.setdefault(step.key, []).append(step)
    if not fire_keys:
        before_live()
        return set()

    profile_section = (
        {} if profile.collector_preflight is None else {"collector_preflight": profile.collector_preflight}
    )
    try:
        resolved = resolve_var(
            "population", "collector_preflight", profile_section=profile_section, default=True, is_bool=True
        )
    except PrebootError as exc:
        # A boolean that is not a true or false word never reads as "off" (req-boot-offline-bool-values-1):
        # the boot stops, naming it. Pre-boot's error is sealed; its public base is what is caught here.
        raise BootError(f"{exc}. Aborting before any collector fires.") from exc
    rec.record_variable("population", "collector_preflight", resolved.value, resolved.source)
    if not resolved.value:
        # A disabled safety net must announce itself (same posture as the disabled
        # pre-migrate snapshot, req-boot-snapshot-2).
        logger.warning(
            "[dcf8] collector preflight DISABLED (source: %s) — firing without readiness checks", resolved.source
        )
        say(f"Population preflight: DISABLED (source: {resolved.source}) — collectors fire without readiness checks.")
        rec.record_step({"type": "preflight", "status": "skipped", "note": f"disabled (source: {resolved.source})"})
        before_live()
        return set()

    # ---- Offline lane: declared secret presence + kind (req-boot-obs-preflight-6,
    # req-boot-required-secrets-5). Reads only the profile + the loaded envelope
    # registry — no network — and runs BEFORE any live self-test, so an absent
    # secret (a provisioning gap: mint it) is distinguished from a dead credential
    # (a liveness gap: rotate it). Coherence at load guarantees every ref resolves
    # to a declared entry.
    missing_secrets, blocked = _preflight_required_secrets(profile, fire_keys, fire_steps, say, rec)
    if missing_secrets and profile.on_failure == "abort":
        # A provisioning gap under abort stops here, before the run configurations seed: a boot that
        # cannot succeed leaves no write behind (owner ruling 2026-11-28, cares-config Q21b). The
        # live self-tests are not run; the next boot, with the secret provided, reports them.
        refs = ", ".join(m["ref"] for m in missing_secrets)
        raise BootError(
            f"{len(missing_secrets)} required secret(s) missing/mismatched: {refs}; on_failure=abort — "
            "stopping before any seed step ran.",
            detail={"failed_step": "preflight", "failing_checks": [], "missing_secrets": missing_secrets},
        )
    before_live()

    from tap_cares.models import Collector
    from tap_cares.run_report import summary_of
    from tap_cares.services import fire_collector_and_await

    say(f"Population preflight: self-testing {len(fire_keys)} collector(s) ...")
    logger.info("[15f1] boot preflight: self-testing %d collector(s)", len(fire_keys))

    failures: list[tuple[str, list[dict[str, Any]], str]] = []
    for key in fire_keys:
        if key in blocked:
            # A collector whose declared secret is unavailable cannot pass its live
            # self-test — skip the network call and fail it with the offline reason.
            refs = ", ".join(blocked[key])
            rec.record_step(
                {
                    "type": "preflight",
                    "key": key,
                    "status": "failed",
                    "note": f"required secret(s) unavailable: {refs} — live self-test skipped",
                }
            )
            failures.append((key, [], f"required secret(s) unavailable: {refs}"))
            say(f"    FAILED — preflight {key}: required secret(s) unavailable ({refs}); live self-test skipped.")
            continue
        collector = Collector.objects.get(collector_registry=key)
        # Each configuration the profile fires this collector with is self-tested once; None is the
        # collector's only configuration (req-tap-cares-runconfig-selection-2).
        configurations = list(dict.fromkeys(s.configuration for s in fire_steps[key]))
        for configuration in configurations:
            t0 = time.monotonic()
            ok, job = fire_collector_and_await(
                collector,
                run_configuration=configuration,
                run_mode="self_test_only",
                manual_run_source="boot-preflight",
                timeout_seconds=PREFLIGHT_AWAIT_TIMEOUT_SECONDS,
            )
            entry: dict[str, Any] = {
                "type": "preflight",
                "key": key,
                "status": "ok" if ok else "failed",
                "duration_seconds": round(time.monotonic() - t0, 3),
                "job_id": _job_entity_id(job),
                "summary": summary_of(job) or None,
            }
            if configuration is not None:
                entry["configuration"] = configuration
            shown = key if configuration is None else f"{key} ({configuration})"
            if ok:
                say(f"  [preflight] {shown} OK ")
            else:
                checks = _failing_checks(job, key)
                entry["failing_checks"] = checks
                failures.append((key, checks, summary_of(job) or ""))
                logger.error("[244a] boot preflight failed for %s: %s", shown, summary_of(job) or "see CollectionJob")
                say(f"    FAILED — preflight {shown}: {summary_of(job) or 'see CollectionJob'}")
                _say_checks(checks, say)
            rec.record_step(entry)

    if not failures:
        return set()

    failing_keys = list(dict.fromkeys(key for key, _checks, _summary in failures))
    if profile.on_failure == "abort":
        all_checks = [c for _key, checks, _summary in failures for c in checks]
        parts = [f"Collector preflight failed for {len(failures)} collector(s): {', '.join(failing_keys)}"]
        if missing_secrets:
            refs = ", ".join(m["ref"] for m in missing_secrets)
            parts.append(f"{len(missing_secrets)} required secret(s) missing/mismatched: {refs}")
        detail: dict[str, Any] = {"failed_step": "preflight", "failing_checks": all_checks}
        if missing_secrets:
            detail["missing_secrets"] = missing_secrets
        raise BootError(
            "; ".join(parts) + "; on_failure=abort — stopping before any seed step but the run configurations ran.",
            detail=detail,
        )
    return set(failing_keys)


def _preflight_required_secrets(
    profile: BootProfile,
    fire_keys: list[str],
    fire_steps: dict[str, list[FireCollectorStep]],
    say: Echo,
    rec: NullBootRecord,
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """Offline presence + kind check of the profile's declared secrets.

    Returns ``(missing_secrets, blocked)``: the failing declarations (ref/kind/
    note/problem — never values, req-boot-required-secrets-5) and the collector
    keys whose declared secrets failed, mapped to the failing refs, so the live
    lane skips them. Resolution goes through the loaded envelope registry
    (``tap_cares.secrets.resolve_secret``) — the exact store boot's collectors
    will resolve from, so the check cannot drift from runtime behavior.
    """
    entries_by_ref = {entry.ref: entry for entry in profile.required_secrets}
    ref_order: list[str] = []
    consumers: dict[str, list[str]] = {}
    for key in fire_keys:
        for step in fire_steps[key]:
            for ref in step.secrets:
                if ref not in ref_order:
                    ref_order.append(ref)
                if key not in consumers.setdefault(ref, []):
                    consumers[ref].append(key)
    if not ref_order:
        return [], {}

    from tap_cares.exceptions import SecretError, SecretNotFoundError
    from tap_cares.secrets import SecretRef, resolve_secret

    say(f"Population preflight: checking {len(ref_order)} required secret(s) (offline) ...")
    logger.info("[8e7b] boot preflight: offline check of %d required secret(s)", len(ref_order))

    missing_secrets: list[dict[str, Any]] = []
    blocked: dict[str, list[str]] = {}
    for ref in ref_order:
        declared = entries_by_ref[ref]
        scope, _, secret_key = ref.partition(":")
        problem: str | None = None
        try:
            secret = resolve_secret(SecretRef(scope=scope, key=secret_key))
        except SecretNotFoundError:
            problem = "missing"
        except SecretError as exc:
            from tap.secret_masker import mask

            problem = f"unresolvable ({mask(str(exc))})"
        else:
            if secret.kind != declared.kind:
                problem = f"kind mismatch (envelope kind '{secret.kind}', declared '{declared.kind}')"
        if problem is None:
            say(f"  [preflight] secret {ref} OK ({declared.kind})")
            rec.record_step(
                {
                    "type": "preflight",
                    "key": ref,
                    "status": "ok",
                    "note": f"required secret present, kind {declared.kind}",
                }
            )
            continue
        missing_secrets.append({"ref": ref, "kind": declared.kind, "note": declared.note, "problem": problem})
        for consumer_key in consumers[ref]:
            blocked.setdefault(consumer_key, []).append(ref)
        logger.error("[dcb9] boot preflight: required secret %s %s (kind %s)", ref, problem, declared.kind)
        say(f"    FAILED — required secret {ref} {problem}; kind {declared.kind}: {declared.note}")
        rec.record_step(
            {
                "type": "preflight",
                "key": ref,
                "status": "failed",
                "note": f"required secret {problem}; kind {declared.kind}: {declared.note}",
            }
        )
    return missing_secrets, blocked


def _resolve_steps(profile: BootProfile, say: Echo) -> list[PopulationStep]:
    """Validate every enabled step against in-memory registries; fail loud on any miss.

    Resolves with ZERO grid mutation (collector keys are checked against the
    in-memory collector registry, not by reading/creating grid nodes), so a
    malformed profile aborts before the population phase touches the grid.
    """
    from tap_cares.exceptions import CollectorNotFoundError
    from tap_cares.registry import get_collector
    from tap_plugins.seeding import PluginNotFound, resolve_tap_plugin

    for step in profile.enabled_steps:
        if isinstance(step, SeedPluginStep):
            try:
                config = resolve_tap_plugin(step.plugin)
            except PluginNotFound as exc:
                raise BootError(f"seed-plugin: {exc} Aborting before any population step runs.") from exc
            if step.bundle is not None:
                declared = {b.name for b in (config.manifest.grift if config.manifest else [])}
                if step.bundle not in declared:
                    raise BootError(
                        f"seed-plugin '{step.plugin}': unknown bundle '{step.bundle}'. "
                        f"Declared bundles: {sorted(declared) or '(none)'}. "
                        "Aborting before any population step runs."
                    )
        elif isinstance(step, FireCollectorStep):
            try:
                get_collector(step.key)
            except CollectorNotFoundError as exc:
                raise BootError(
                    f"fire-collector: unknown collector key '{step.key}' — not registered. "
                    "Aborting before any population step runs."
                ) from exc
        else:  # pragma: no cover - schema guards the type set
            raise BootError(f"Unknown population step type: {step!r}")

    # Configuration seeds checked before any grid write (req-tap-cares-runconfig-seed-guard-3): the
    # plugins this profile seeds must give each not-configurable collector exactly one configuration,
    # name collectors by natural key, and target only seeded configurations with their schedules.
    from tap_cares.seed_guard import seed_problems

    # Judged on what the profile seeds: each plugin once, and only the bundles its steps name (a
    # step naming no bundle seeds them all). A profile that seeds a schedule must seed the
    # configuration it targets, explicitly; boot does not pull one in.
    seeded: dict[str, Any] = {}
    selected: dict[str, set[str] | None] = {}
    for s in profile.enabled_steps:
        if not isinstance(s, SeedPluginStep):
            continue
        config = resolve_tap_plugin(s.plugin)
        slug = config.manifest.slug if config.manifest is not None else s.plugin
        seeded.setdefault(slug, config)
        if s.bundle is None:
            selected[slug] = None
        elif slug not in selected:
            selected[slug] = {s.bundle}
        elif (names := selected[slug]) is not None:
            names.add(s.bundle)
    entries = profile.enabled_configurations
    problems = seed_problems(
        list(seeded.values()), bundles=selected, profile_configurations=[e.entity_id for e in entries]
    )
    # The profile's own configurations, offline, before any grid write (req-tap-cares-runconfig-boot-1).
    entry_problems = _configuration_problems(profile)
    sections = []
    if problems:
        sections.append(
            "seed-plugin: the profile's configuration seeds break the seed rules "
            "(req-tap-cares-runconfig-seed-guard-3):\n" + "\n".join(f"  {p}" for p in problems)
        )
    if entry_problems:
        sections.append(
            "configurations: the profile's run configuration entries are refused "
            "(req-tap-cares-runconfig-boot-1):\n" + "\n".join(f"  {p}" for p in entry_problems)
        )
    if sections:
        raise BootError("\n".join(sections) + "\nAborting before any population step runs.")

    skipped = len(profile.steps) - len(profile.enabled_steps)
    plan = list(profile.enabled_steps)
    logger.info("[8e0f] boot population plan: %d step(s) (%d disabled, skipped)", len(plan), skipped)
    say(f"Population plan: {len(plan)} step(s) to apply ({skipped} disabled).")
    return plan


def _retained_key_problems(profile: BootProfile) -> list[str]:
    """Profile entries whose key a grid row of another kind holds (req-tap-cares-action-node-4).

    The offline check reads the registries. A component node outlives its plugin, so a key can be
    registered as one kind and still held on the grid by a retained row of another. One such row
    is enough: the entry's own kind may have no row yet on the first boot after the key changed
    kind, and its node, once written, would make the configuration service see two and refuse.
    This reads the same rows that service reads and says so before any population step writes.

    Where it runs: once, at the start of `_phase_population`, the only place a profile's
    configuration entries are applied (`_apply_profile_configurations` has no other caller). The
    two other callers of `_resolve_steps` apply no entry: `check_profile` resolves and stops, and
    the collections-only boot fires collectors from a profile a full boot already applied. It is
    not in `_resolve_steps` because that runs with no database (`check_profile`, the
    profile-resolution guard).
    """
    from tap_cares.models import Action, Collector, Emitter, Receiver

    problems: list[str] = []
    for entry in profile.enabled_configurations:
        held_by = [
            kind
            for kind, exists in (
                ("collector", Collector.objects.filter(collector_registry=entry.component).exists()),
                ("emitter", Emitter.objects.filter(emitter_registry=entry.component).exists()),
                ("action", Action.objects.filter(action_registry=entry.component).exists()),
                # A receiver is a fourth kind the configuration service reads, named by its route's app
                # label (req-tap-cares-receiver-amendments, req-tap-api-route-switch-5).
                ("receiver", Receiver.objects.filter(api_label=entry.component).exists()),
            )
            if exists
        ]
        others = [kind for kind in held_by if kind != entry.component_type]
        if others:
            problems.append(
                f"{entry.label}: {entry.component!r} is named as a {entry.component_type} and is held on the "
                f"grid as {' and '.join(others)}; a registry key names one component. That node is likely "
                "left from a plugin that registered the key as another kind (req-tap-cares-action-node-4)"
            )
    return problems


def _configuration_problems(profile: BootProfile) -> list[str]:
    """Every problem with the profile's enabled configurations, checked offline (req-tap-cares-runconfig-boot-1).

    The component must be a registered, configurable collector, emitter, action or receiver of the
    type the entry names (req-tap-cares-runconfig-action, req-tap-cares-receiver-amendments); the
    settings must pass its CONFIG_SCHEMA; and a named secret must be loaded, of a kind both the
    profile declares and the component accepts. Each problem names the entry and field. A receiver is a
    switched API route named by its app label, and its app's ``api_route_settings()`` is its declaration
    (req-tap-api-route-switch-5).
    """
    from tap_cares.exceptions import SecretError
    from tap_cares.receivers.nodes import declaration_of, switched_mounts
    from tap_cares.registry import action_registry, collector_registry, emitter_registry
    from tap_cares.run_configuration import check_declaration, validation_errors
    from tap_cares.secrets import SecretRef, resolve_secret

    declared_kinds = {entry.ref: entry.kind for entry in profile.required_secrets}
    problems: list[str] = []
    routes = {m.label: m.app_config for m in switched_mounts()} if profile.enabled_configurations else {}
    for entry in profile.enabled_configurations:
        registry: Any
        if entry.component_type == "collector":
            registry = collector_registry
        elif entry.component_type == "emitter":
            registry = emitter_registry
        elif entry.component_type == "action":
            registry = action_registry
        elif entry.component_type == "receiver":
            registry = routes
        else:
            raise BootError(
                f"{entry.label}: component type {entry.component_type!r} is not collector, emitter, action or "
                "receiver (req-tap-cares-runconfig-boot-1)"
            )
        held_by = [
            kind
            for kind, candidate in (
                ("collector", collector_registry),
                ("emitter", emitter_registry),
                ("action", action_registry),
                ("receiver", routes),
            )
            if entry.component in candidate.keys()
        ]
        if len(held_by) > 1:
            # The configuration service finds a component by its key alone and refuses one that
            # more than one kind holds; say so here, offline, rather than fail at apply.
            problems.append(
                f"{entry.label}: {entry.component!r} is registered as more than one kind "
                f"({', '.join(held_by)}); a registry key names one component (req-tap-cares-action-node-4)"
            )
            continue
        if entry.component not in registry.keys():
            problems.append(
                f"{entry.label}: no {entry.component_type} is registered as {entry.component!r} "
                "(req-tap-cares-runconfig-boot-1)"
            )
            continue
        try:
            registered = registry.get(entry.component)
            # A receiver is a switched route: its app's api_route_settings() is the declaration.
            declaration = (
                declaration_of(registered) if entry.component_type == "receiver" else check_declaration(registered)
            )
        except Exception as exc:  # noqa: BLE001 - a refused declaration is reported, not raised
            from tap.secret_masker import safe_exception_text

            problems.append(f"{entry.label}: its component's declaration is refused: {safe_exception_text(exc)}")
            continue
        if declaration is None:
            problems.append(
                f"{entry.label}: the route /api/{entry.component}/ declares no settings (its app's "
                "api_route_settings() returns None), so no configuration configures it (req-tap-api-route-switch-5)"
            )
            continue
        if not declaration.configurable:
            problems.append(
                f"{entry.label}: {entry.component} is NOT_CONFIGURABLE; its one configuration comes from its "
                "plugin's seed, never a profile entry (req-tap-cares-runconfig-boot-1)"
            )
            continue
        for field, message in validation_errors(declaration, entry.settings):
            problems.append(
                f"{entry.label}: settings{('.' + field) if field else ''}: {message} (req-tap-cares-runconfig-boot-1)"
            )
        if entry.secret:
            from tap_cares.run_configuration import secret_scope_problem

            out_of_scope = secret_scope_problem(entry.component, entry.secret, declaration)
            if out_of_scope:
                problems.append(f"{entry.label}: secret: {out_of_scope}")
                continue
            kind = declared_kinds.get(entry.secret, "")
            if declaration.secret_kinds and kind not in declaration.secret_kinds:
                problems.append(
                    f"{entry.label}: secret {entry.secret} is declared kind {kind!r}; {entry.component} accepts "
                    f"{', '.join(sorted(declaration.secret_kinds))} (req-tap-cares-runconfig-credential)"
                )
            scope, _, key = entry.secret.partition(":")
            try:
                secret = resolve_secret(SecretRef(scope=scope, key=key))
            except SecretError as exc:
                problems.append(f"{entry.label}: secret {entry.secret} is not loaded ({type(exc).__name__})")
            else:
                if secret.kind != kind:
                    problems.append(
                        f"{entry.label}: secret {entry.secret} has envelope kind {secret.kind!r}, declared {kind!r}"
                    )
    return problems


def _apply_profile_configurations(profile: BootProfile, say: Echo, rec: NullBootRecord) -> list[str]:
    """Create or update each enabled profile configuration by entity_id; return the failed labels.

    req-tap-cares-runconfig-boot-2: an unchanged entry writes nothing; a changed one writes one new
    revision. It runs after the plugins' configuration bundles, so an entry wins over a plugin seed
    with the same entity_id. Writes go through the configuration service, under the bootloader.
    """
    import uuid

    from tap_cares.models import RunConfiguration
    from tap_cares.run_configuration_consistency import component_of
    from tap_cares.services.run_configuration import (
        RunConfigurationRefused,
        create_run_configuration,
        update_run_configuration,
    )

    entries = profile.enabled_configurations
    if not entries:
        return []
    say(f"Applying {len(entries)} profile run configuration(s) ...")
    logger.info("[9d2a] boot: applying %d profile run configuration(s)", len(entries))
    seeded_by = f"boot_profile:{profile.profile_id}"
    failed: list[str] = []
    for entry in entries:
        entity_id = uuid.UUID(entry.entity_id)
        wanted: dict[str, Any] = {
            "name": entry.name,
            "description": entry.description,
            "settings": entry.settings,
            "secret_ref": entry.secret,
            "seeded_by": seeded_by,
        }
        # A collector entry states both, and the profile loader refused one that did not; any other
        # entry states neither, and nothing is passed for it (req-tap-cares-runconfig-reconcile).
        if entry.reconcile_authority is not None:
            wanted["reconcile_authority"] = entry.reconcile_authority
        if entry.reconcile_budget is not None:
            wanted["reconcile_budget"] = entry.reconcile_budget
        # The entry is the whole statement of the stamp: one that leaves it out stamps nothing, so a
        # stamp removed from the profile comes off the configuration at the next boot. A stored null
        # and a stored {} both already say that, and neither is rewritten
        # (req-tap-cares-runconfig-stamp-dimensions-1).
        stamp_wanted = entry.stamp_dimensions or None
        record: dict[str, Any] = {"type": "configuration", "entity_id": entry.entity_id, "component": entry.component}
        try:
            existing = cast("RunConfiguration | None", RunConfiguration.objects.filter(entity_id=entity_id).first())
            if existing is None:
                create_run_configuration(
                    component=entry.component, entity_id=entity_id, stamp_dimensions=stamp_wanted, **wanted
                )
                status = "created"
            else:
                component = component_of(existing)
                configures = component.registry_key if component is not None else ""
                if configures != entry.component:
                    raise RunConfigurationRefused(
                        [("component", f"{entity_id} already configures {configures or 'nothing'}")]
                    )
                changes = {k: v for k, v in wanted.items() if getattr(existing, k) != v}
                if (existing.stamp_dimensions or None) != stamp_wanted:
                    changes["stamp_dimensions"] = stamp_wanted
                if changes:
                    update_run_configuration(entity_id, **changes)
                    status = "updated"
                else:
                    status = "unchanged"
        except RunConfigurationRefused as exc:
            from tap.secret_masker import mask

            detail = mask(str(exc))
            logger.error("[2f7e] boot: profile %s refused: %s", entry.label, detail)
            say(f"    FAILED — {entry.label}: {detail}")
            rec.record_step(record | {"status": "failed", "note": detail})
            failed.append(entry.label)
            if profile.on_failure == "abort":
                raise BootError(
                    f"Population step failed: {entry.label}; on_failure=abort — stopping before the collector "
                    "preflight.",
                    detail={"failed_step": entry.label},
                ) from None
            continue
        say(f"  [configuration] {entry.component} {entry.entity_id} {status}")
        rec.record_step(record | {"status": "ok", "note": status})
    return failed


def _seed_slug(step: SeedPluginStep) -> str:
    from tap_plugins.seeding import resolve_tap_plugin

    config = resolve_tap_plugin(step.plugin)
    return config.manifest.slug if config.manifest is not None else step.plugin


def _seed_configurations(
    profile: BootProfile, plan: list[PopulationStep], bootloader: object, say: Echo, rec: NullBootRecord
) -> tuple[set[tuple[str, str]], list[str]]:
    """Seed the run-configuration bundles the profile's steps name, in step order, each once.

    req-tap-cares-runconfig-seed-guard-6: after the offline secret check, before the live
    preflight. Returns the ``(slug, bundle)`` pairs seeded and the labels of any that failed; with
    ``on_failure=abort`` a failure raises.
    """
    from tap_cares.seed_guard import configuration_bundles
    from tap_plugins.seeding import import_failure_detail, resolve_tap_plugin, seed_plugin

    wanted: list[tuple[str, str, Any]] = []
    for step in plan:
        if not isinstance(step, SeedPluginStep):
            continue
        config = resolve_tap_plugin(step.plugin)
        slug = config.manifest.slug if config.manifest is not None else step.plugin
        for name in configuration_bundles(config):
            if (step.bundle is None or step.bundle == name) and (slug, name) not in {(s, n) for s, n, _ in wanted}:
                wanted.append((slug, name, config))
    if not wanted:
        return set(), []

    say(f"Seeding {len(wanted)} run-configuration bundle(s) before the collector preflight ...")
    logger.info("[3c6e] boot: seeding %d run-configuration bundle(s) before preflight", len(wanted))
    done: set[tuple[str, str]] = set()
    failed: list[str] = []
    for slug, name, config in wanted:
        label = f"seed-plugin:{slug}/{name}"
        outcomes = seed_plugin(config, actor=bootloader, bundle_name=name)
        bad = [o for o in outcomes if not o.ok]
        entry: dict[str, Any] = {
            "type": "seed-plugin",
            "plugin": slug,
            "bundle": name,
            "phase": "run-configurations",
            "status": "failed" if bad else "ok",
        }
        rec.record_step(entry)
        done.add((slug, name))
        if not bad:
            logger.info("[7a41] seeded %s/%s (run configurations)", slug, name)
            say(f"  [seed-plugin] {slug}/{name} OK (run configurations)")
            continue
        for o in bad:
            detail = o.read_error if o.read_error is not None else import_failure_detail(o.result)
            logger.error("[c52d] run-configuration seed failed %s/%s: %s", o.slug, o.bundle_name, detail)
            say(f"    seed failed {o.slug}/{o.bundle_name}: {detail}")
        failed.append(label)
        if profile.on_failure == "abort":
            raise BootError(
                f"Population step failed: {label}; on_failure=abort — stopping before the collector preflight.",
                detail={"failed_step": label},
            )
    return done, failed


def _apply_step(
    step: object, bootloader: object, say: Echo, *, exclude: Collection[tuple[str, str]] = ()
) -> tuple[bool, dict[str, Any]]:
    """Apply one population step; returns (ok, boot-record entry detail).

    `exclude` holds the ``(slug, bundle)`` pairs already seeded, which a seed step skips.
    """
    if isinstance(step, SeedPluginStep):
        return _apply_seed_plugin(step, bootloader, say, exclude=exclude)
    if isinstance(step, FireCollectorStep):
        return _apply_fire_collector(step, say)
    return False, {}  # pragma: no cover


def _apply_seed_plugin(
    step: SeedPluginStep, bootloader: object, say: Echo, *, exclude: Collection[tuple[str, str]] = ()
) -> tuple[bool, dict[str, Any]]:
    from tap_plugins.seeding import import_failure_detail, resolve_tap_plugin, seed_plugin

    say(f"  [seed-plugin] {step.plugin} ...")
    config = resolve_tap_plugin(step.plugin)  # validated in _resolve_steps; cheap in-memory lookup
    slug = config.manifest.slug if config.manifest is not None else step.plugin
    skip = {bundle for s, bundle in exclude if s == slug}
    outcomes = seed_plugin(config, actor=bootloader, bundle_name=step.bundle, exclude=skip)
    entry: dict[str, Any] = {"type": "seed-plugin", "plugin": step.plugin}

    if not outcomes and skip:
        say(f"    OK — {step.plugin}: its bundles were seeded with the run configurations, before preflight.")
        return True, entry | {"bundles_seeded": 0, "note": "seeded with the run configurations, before preflight"}
    if not outcomes:
        # No bundles imported. A bad bundle name was already rejected in
        # pre-resolution, so this only happens for a plugin that declares no GRIFT
        # — report it honestly (it is a no-op, not "seeded data").
        logger.info("[5f47] seed-plugin %s: no GRIFT bundles to import", step.plugin)
        say(f"    OK — {step.plugin}: no GRIFT bundles to import (no-op).")
        return True, entry | {"bundles_seeded": 0}

    failed = [o for o in outcomes if not o.ok]
    for o in outcomes:
        if o.ok:
            logger.info("[e79e] seeded %s/%s", o.slug, o.bundle_name)
        else:
            detail = o.read_error if o.read_error is not None else import_failure_detail(o.result)
            logger.error("[916b] seed failed %s/%s: %s", o.slug, o.bundle_name, detail)
            say(f"    seed failed {o.slug}/{o.bundle_name}: {detail}")
    entry |= {"bundles_seeded": len(outcomes) - len(failed), "failed_bundles": len(failed)}
    if failed:
        say(f"    FAILED — {step.plugin}: {len(failed)} bundle(s) did not import.")
        return False, entry
    say(f"    OK — {step.plugin}: {len(outcomes)} bundle(s) seeded.")
    return True, entry


def _apply_fire_collector(step: FireCollectorStep, say: Echo) -> tuple[bool, dict[str, Any]]:
    from tap_cares.models import Collector
    from tap_cares.run_report import summary_of
    from tap_cares.services import fire_collector_and_await

    # The Collector grid node exists now (reconcile ran after pre-resolution); the
    # key was validated against the registry in _resolve_steps.
    collector = Collector.objects.get(collector_registry=step.key)
    timeout = step.timeout_seconds if step.timeout_seconds is not None else DEFAULT_COLLECTOR_TIMEOUT_SECONDS

    say(f"  [fire-collector] {step.key} (run_mode={step.run_mode}, timeout={timeout:g}s) ...")
    ok, job = fire_collector_and_await(
        collector,
        run_configuration=step.configuration,
        run_mode=step.run_mode,
        manual_run_source="boot",
        timeout_seconds=timeout,
    )
    entry: dict[str, Any] = {
        "type": "fire-collector",
        "key": step.key,
        "job_id": _job_entity_id(job),
        "summary": summary_of(job) or None,
    }
    if ok:
        logger.info("[75b3] fired collector %s: %s", step.key, summary_of(job) or "successful")
        say(f"    OK — {step.key}: {summary_of(job) or 'successful'}")
        return True, entry
    logger.error("[1324] collector failed %s: status=%s %s", step.key, job.status, summary_of(job) or "")
    say(f"    FAILED — {step.key}: status={job.status} {summary_of(job) or 'see CollectionJob'}")
    # Surface the persisted self-test checks — the evidence that names the actual
    # cause (a 401 vs a timeout vs a missing scope), req-boot-obs-abort-detail-1.
    checks = _failing_checks(job, step.key)
    entry["failing_checks"] = checks
    _say_checks(checks, say)
    return False, entry


def _failing_checks(job: object, key: str) -> list[dict[str, Any]]:
    """The failing self-test checks persisted on the job, tagged with their collector.

    Reads the structured `CollectionJob.self_test` payload the run task wrote
    (req-tap-cares-collector-self-test-2) — redaction-safe by the collector
    contract, so it may ride the abort path and the boot record verbatim.
    """
    self_test = getattr(job, "self_test", None) or {}
    checks = self_test.get("checks") or []
    return [{"collector": key} | dict(c) for c in checks if c.get("status") == "fail"]


def _say_checks(checks: list[dict[str, Any]], say: Echo) -> None:
    for check in checks:
        say(f"      check {check.get('code', '?')}: {check.get('message', '')}")


def _job_entity_id(job: object) -> str | None:
    entity_id = getattr(job, "entity_id", None)
    return str(entity_id) if entity_id is not None else None


def _step_label(step: object) -> str:
    if isinstance(step, SeedPluginStep):
        return f"seed-plugin:{step.plugin}"
    if isinstance(step, FireCollectorStep):
        return f"fire-collector:{step.key}"
    return repr(step)  # pragma: no cover
