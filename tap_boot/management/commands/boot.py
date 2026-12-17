"""`manage.py boot` — the canonical TAP standup (req-boot-app).

TAP-IMPLEMENTS: req-boot-app@45a8b458c10d/25efec48207b (surface) — the one canonical standup
    command; dev and customer deployments both enter here.

One explicit command stands a fresh, migrated database up to a populated, usable
instance by applying a boot profile in fixed phases (auth → population). It is the
same path in dev (`spawn-session.sh`, req-boot-spawn-bridge) and in a customer
deployment — dog-fooded continuously before any customer relies on it.

Settings resolve by one ladder (req-boot-variable-resolution): a flag over the environment over
the record. ``--profile`` and ``--collections`` are the named flags of two settings; every other
setting this command reads takes ``--set <section>.<key>=<value>``. ``--check`` and
``--allow-empty`` are modes of one run, not settings, and have no other layer.

Profile resolution: ``--profile`` > ``$TAP_BOOT_PROFILE``. A profile is **required
by default** — a missing one fails loud, so a deployment never silently starts
empty (req-boot-profile-5). The single escape hatch is ``--allow-empty``, an
explicit opt-in to an auth-only, no-outbound standup (req-boot-profile-4).

Boot is zero-touch: no prompts, ever (req-boot-trust). Migrations are a precondition
(run by the container entrypoint), not a boot phase. Per-collector await timeouts
are declared on each fire-collector step (default 90s).

Spec: specs/spec-tap-boot-v0.md.
"""

from __future__ import annotations

import logging
import os
from contextlib import ExitStack
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from tap import boot_settings
from tap.logging import abort
from tap.preboot import ResolvedVar, env_var_name, resolve_var
from tap_auth.sync import AuthSyncError
from tap_boot.orchestrator import (
    COLLECTIONS_DEFER,
    COLLECTIONS_MODES,
    COLLECTIONS_ONLY,
    COLLECTIONS_RUN,
    BootError,
    check_profile,
    run_boot,
)
from tap_boot.profile import BootProfileError, load_profile
from tap_boot.record import (
    BootRecordUnwritable,
    SplitBootBusy,
    clear_first_half,
    first_half_record,
    maybe_boot_record,
    record_failed_first_half,
    split_boot_lock,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Stand a TAP instance up from a boot profile (auth → population). See specs/spec-tap-boot-v0.md."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--profile",
            default=None,
            help="Profile id (basename of boot/<id>.json). Overrides $TAP_BOOT_PROFILE.",
        )
        parser.add_argument(
            "--allow-empty",
            action="store_true",
            default=False,
            help="Permit an auth-only standup with no profile (req-boot-profile-4). "
            "Without it, a missing profile fails loud (req-boot-profile-5).",
        )
        parser.add_argument(
            "--collections",
            choices=COLLECTIONS_MODES,
            default=None,
            help="What to do with the profile's fire-collector steps: run them (the default, every host "
            "but the single box), defer them (run everything else, record them as deferred), or run "
            "only them (the box's host, once stage 3 of the queue start is confirmed). "
            "Overrides $TAP_BOOT_POPULATION__COLLECTIONS.",
        )
        parser.add_argument(
            "--set",
            dest="set_flags",
            action="append",
            default=[],
            metavar="SECTION.KEY=VALUE",
            help="Set one boot setting this command reads, over the environment and the record; repeatable "
            "(population.collector_preflight, population.on_failure). A setting the running server reads "
            "is refused: a flag reaches only this command.",
        )
        parser.add_argument(
            "--check",
            action="store_true",
            default=False,
            help="Resolve-only preflight: validate every enabled step against the "
            "registries (seed-plugin slugs/bundles, fire-collector keys) and exit — "
            "no auth sync, no DB writes, no collector firing. The per-profile "
            "cold-boot smoke uses this to catch a rotted profile offline.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Put this run's flags in force, resolve the two named settings, then run.

        TAP-IMPLEMENTS: req-boot-variable-resolution@0fe962fd2c4c/f94dca6cf658 (surface) — the boot command's flag layer: the
            generic ``--set`` and the two named flags enter the one ladder here, and a refused flag
            stops the command before any write or record.
        """
        try:
            flags = boot_settings.parse_set_flags(options["set_flags"], command=boot_settings.READ_BY_BOOT)
        except boot_settings.BootFlagError as exc:
            raise CommandError(str(exc)) from exc
        if options["check"] and flags:
            # A --check applies nothing, so a flag it accepted would be dropped. Refused, not accepted.
            raise CommandError("--check resolves the record and applies nothing; it takes no --set.")
        if options["profile"] is not None:
            if not options["profile"].strip():
                # A blank --profile names no record. Falling through to the environment would boot a
                # record the operator did not name on this command line, so it is refused.
                raise CommandError(
                    "--profile is blank: name a boot record, or leave the flag out to use "
                    f"{env_var_name('boot', 'profile')}."
                )
            flags[("boot", "profile")] = options["profile"].strip()
        if options["collections"]:
            flags[("population", "collections")] = options["collections"]
        with boot_settings.flags_in_force(flags):
            profile = resolve_var("boot", "profile", profile_section=None, default=None)
            if not str(profile.value or "").strip() and options["set_flags"]:
                # With no record there is no population, so nothing would read the flag. Refused, not dropped.
                raise CommandError("--set: no boot record is named, so there is no population for a setting to apply to.")
            collections = resolve_var("population", "collections", profile_section=None, default=COLLECTIONS_RUN)
            if collections.value not in COLLECTIONS_MODES:
                # Only the environment can get here: argparse already holds the flag to the three modes.
                raise CommandError(
                    f"{env_var_name('population', 'collections')}={collections.value!r} is not one of "
                    f"{', '.join(COLLECTIONS_MODES)}."
                )
            options["collections"] = collections.value
            self._run(options, profile, collections)

    def _run(self, options: dict[str, Any], profile: ResolvedVar, collections: ResolvedVar) -> None:
        with ExitStack() as held:
            # The two halves of a split boot never overlap: each holds this launch's lock for its
            # whole run, and a second one refuses (Issue# 1596 - tap). A --check is not a run.
            if options["collections"] in (COLLECTIONS_DEFER, COLLECTIONS_ONLY) and not options["check"]:
                try:
                    held.enter_context(split_boot_lock())
                except (SplitBootBusy, BootRecordUnwritable) as exc:
                    abort(logger, "boot", str(exc))
                    raise CommandError(str(exc)) from exc
            self._handle(options, profile, collections)

    def _handle(self, options: dict[str, Any], resolved_profile: ResolvedVar, collections: ResolvedVar) -> None:
        profile_id = str(resolved_profile.value or "").strip()
        env_profile = os.environ.get(env_var_name("boot", "profile"), "").strip()
        if resolved_profile.source == boot_settings.SOURCE_FLAG and env_profile and env_profile != profile_id:
            # The server's settings read the record the environment names (tap/settings.py), so the
            # two disagree for the web, ai and branding sections. Said aloud; the boot goes on.
            logger.warning(
                "[b7e1] boot: --profile names a different record than %s; this boot applies the flag's, "
                "and the running server's settings read the environment's",
                env_var_name("boot", "profile"),
            )

        # A real first-half attempt forgets the previous first half before anything else can fail,
        # so no failure below leaves an earlier success eligible for --collections only (Q78a).
        # A resolve-only --check is not an attempt and touches nothing.
        if options["collections"] == COLLECTIONS_DEFER and not options["check"]:
            try:
                clear_first_half()
            except BootRecordUnwritable as exc:
                # The marker still names the earlier success: a record of this attempt, newer than
                # it, is what makes --collections only refuse it (Issue# 1596 - tap).
                record_failed_first_half(profile_id or None, str(exc))
                abort(logger, "boot", str(exc))
                raise CommandError(str(exc)) from exc

        profile = None
        if profile_id:
            try:
                profile = load_profile(profile_id)
            except BootProfileError as exc:
                # Even a run that dies at profile load leaves its record
                # (req-boot-obs-record-1) — the evidence must exist when things broke.
                try:
                    # A --check is resolve-only: its record never names a first half.
                    mode = None if options["check"] else options["collections"]
                    aborted = maybe_boot_record(profile_id, collections=mode)
                    # The record that could not be loaded was still named by a flag or the environment,
                    # and this record says which (req-boot-variable-resolution-7).
                    aborted.record_variable("boot", "profile", profile_id, resolved_profile.source)
                    aborted.record_variable("population", "collections", collections.value, collections.source)
                    # So are the agent sign-in settings, when the record can be read at all: a load
                    # refused for one of them still says which layer set each (req-boot-variable-resolution-9).
                    from tap_auth.boot import read_auth_section, record_agent_oauth

                    record_agent_oauth(read_auth_section(profile_id), aborted.record_variable)
                    aborted.finish_aborted("boot", f"profile load failed: {exc}")
                except BootRecordUnwritable as record_exc:
                    # The profile error is the one to report; the record failure rides along.
                    logger.error("[1a24] boot: the profile-load abort could not be recorded: %s", record_exc)
                abort(logger, "boot", f"profile load failed: {exc}")
                raise CommandError(str(exc)) from exc
        elif not options["allow_empty"]:
            raise CommandError(
                "A boot profile is required: pass --profile <id> or set $TAP_BOOT_PROFILE. "
                "To stand up auth-only with no profile on purpose, pass --allow-empty "
                "(refusing to start empty-but-apparently-healthy by default — req-boot-profile-5)."
            )

        if options["check"]:
            try:
                check_profile(profile, echo=self.stdout.write)
            except BootError as exc:
                logger.error("[0db7] boot --check failed: %s", exc)
                raise CommandError(str(exc)) from exc
            self.stdout.write(self.style.SUCCESS("boot --check ok (profile resolves)"))
            return

        # The durable per-run boot record (req-boot-obs-record): run_boot finalizes
        # it on both the success and abort paths.
        # `--collections only` checks the record of the run this launch named as its first half (Q78a).
        prior = first_half_record() if options["collections"] == COLLECTIONS_ONLY else None
        try:
            record = maybe_boot_record(profile.profile_id if profile else None, collections=options["collections"])
        except BootRecordUnwritable as exc:
            abort(logger, "boot", str(exc))
            raise CommandError(str(exc)) from exc
        # Which record, and how this launch is split, with where each came from (req-boot-variable-resolution-3).
        if profile is not None:
            record.record_variable("boot", "profile", profile.profile_id, resolved_profile.source)
        record.record_variable("population", "collections", collections.value, collections.source)
        try:
            run_boot(
                profile,
                echo=self.stdout.write,
                record=record,
                collections=options["collections"],
                prior_record=prior,
            )
        except (BootError, AuthSyncError, BootRecordUnwritable) as exc:
            # The ABORT signal's structured data carries the failing step + its
            # failing self-test checks (req-boot-obs-abort-detail-2); the rendered
            # TAP-ABORT console line stays the one-line sentinel.
            abort(logger, "boot", str(exc), detail=getattr(exc, "detail", None) or None)
            raise CommandError(str(exc)) from exc

        self.stdout.write(self.style.SUCCESS("boot complete"))
