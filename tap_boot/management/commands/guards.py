"""`manage.py guards` — the generated Validation Map (guards are the system of record).

Enumerates every registered `Guard` and prints what each declares about itself, so
the Validation Map is *read off the code* rather than hand-maintained. `--check` runs
each guard and reports live pass/fail; `--json` emits machine-readable output;
`--map` prints the generated Map table (guards ∪ declared surfaces); `--sync-map`
writes that table into the generated block in `spec-dev-validation.md`; `--sarif`
emits a SARIF 2.1.0 log of the callsite ratchets' per-offense findings. `--only <slug>`
runs one guard and exits non-zero when it fails, which `--check` never does.

Lives in tap_boot (the dev-validation gate's home, alongside `cold_boot_gate`).
Read-only except the sync flags — `--sync-map`/`--sync-mypy` (committed baselines/
tables) and `--sync-accounting`/`--sync-evidence` (the per-spec traceability fragments
under specs/traceability/) — all regenerating committed artifacts from the code
(reviewed changes only). `--accounting`/`--evidence` print derive-on-demand views and
write nothing.
"""

from __future__ import annotations

import json
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from tap.guards.base import REPO_ROOT
from tap.guards.report import MAP_BEGIN, MAP_END, build_report, render_map_markdown, render_sarif

_SPEC_PATH = REPO_ROOT / "specs" / "spec-dev-validation.md"
#: Every other flag that selects what the command does; `--only` refuses to run beside any of them.
_ACTION_FLAGS = (
    "check",
    "json",
    "map",
    "sarif",
    "sync_map",
    "sync_mypy",
    "sync_evidence",
    "sync_accounting",
    "accounting",
    "evidence",
)


class Command(BaseCommand):
    help = "List the registered development-time guards (the generated Validation Map)."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument(
            "--check",
            action="store_true",
            help="Run each guard's check() and report live pass/fail (slower: some fork pytest).",
        )
        parser.add_argument(
            "--only",
            action="append",
            default=[],
            metavar="SLUG",
            help=(
                "Run only the named guard's check() (repeatable), print its full message, and exit non-zero "
                "if it fails or no guard has that slug. Runs alone: refused beside any other flag."
            ),
        )
        parser.add_argument("--json", action="store_true", help="Emit JSON instead of a table.")
        parser.add_argument(
            "--map",
            action="store_true",
            help="Print the generated Validation Map table (guards ∪ declared surfaces).",
        )
        parser.add_argument(
            "--sarif",
            action="store_true",
            help="Emit a SARIF 2.1.0 log of the callsite ratchets' per-offense findings (baselined debt as suppressed).",
        )
        parser.add_argument(
            "--sync-map",
            action="store_true",
            help="Write the generated Map into the marked block in spec-dev-validation.md (reviewed changes only).",
        )
        parser.add_argument(
            "--sync-mypy",
            action="store_true",
            help="Regenerate the mypy ratchet baseline from the current `mypy .` state (reviewed changes only).",
        )
        parser.add_argument(
            "--sync-evidence",
            action="store_true",
            help=(
                "Sync the per-spec traceability fragments (specs/traceability/) from the tree "
                "(reviewed changes only). Same artifact as --sync-accounting."
            ),
        )
        parser.add_argument(
            "--sync-accounting",
            action="store_true",
            help=(
                "Sync the per-spec traceability fragments (specs/traceability/) from the tree "
                "(reviewed changes only). Same artifact as --sync-evidence."
            ),
        )
        parser.add_argument(
            "--accounting",
            action="store_true",
            help="Print the full-corpus accounting (derive-on-demand; aggregates are never committed).",
        )
        parser.add_argument(
            "--evidence",
            action="store_true",
            help="Print the requirement-evidence report (derive-on-demand; aggregates are never committed).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        # Sync flags COMPOSE: every requested sync runs, in one invocation. The
        # original first-match-returns dispatch silently dropped every flag after
        # the first (`--sync-accounting --sync-evidence` never synced evidence) —
        # found by ai-guards after two red gate runs on PR #117.
        if options["only"]:
            others = [flag for flag in _ACTION_FLAGS if options[flag]]
            if others:
                raise CommandError(f"--only runs alone; drop --{', --'.join(f.replace('_', '-') for f in others)}.")
            self._run_only(options["only"])
            return
        synced = False
        if options["sync_accounting"]:
            self._sync_accounting()
            synced = True
        if options["sync_evidence"]:
            self._sync_evidence()
            synced = True
        if options["sync_mypy"]:
            self._sync_mypy()
            synced = True
        if options["sync_map"]:
            self._sync_map()
            synced = True
        if synced:
            return
        if options["map"]:
            self.stdout.write(render_map_markdown())
            return
        printed = False
        if options["accounting"]:
            from tap.spec_trace import render_accounting_markdown

            self.stdout.write(render_accounting_markdown(REPO_ROOT))
            printed = True
        if options["evidence"]:
            from tap.spec_trace import render_evidence_markdown

            self.stdout.write(render_evidence_markdown(REPO_ROOT))
            printed = True
        if printed:
            return
        if options["sarif"]:
            self.stdout.write(json.dumps(render_sarif(), indent=2))
            return

        rows = build_report(run_checks=options["check"])

        if options["json"]:
            self.stdout.write(json.dumps([r.as_dict() for r in rows], indent=2))
            return

        self.stdout.write(f"{len(rows)} registered guard(s):\n")
        for row in rows:
            if row.passed is None:
                status = ""
            elif row.passed:
                status = self.style.SUCCESS("  PASS")
            else:
                status = self.style.ERROR("  FAIL")
            rid_flag = "" if row.rid_resolves else self.style.WARNING("  [rid unresolved]")
            self.stdout.write(f"• {row.slug}{status}{rid_flag}")
            self.stdout.write(f"    map row: {row.map_row}")
            self.stdout.write(f"    rid:     {row.rid}")
            self.stdout.write(f"    module:  {row.module}")
            self.stdout.write(f"    why:     {row.description}")
            if row.error:
                self.stdout.write(self.style.ERROR(f"    error:   {row.error}"))
            self.stdout.write("")

    def _run_only(self, slugs: list[str]) -> None:
        """Run the named guards' checks and fail the command if any fails or is not registered.

        `--check` reports and always exits 0, so a CI step cannot rest on it; this is the form a lane
        runs to hold one guard (product-health runs `core-names-no-plugin` against a real composition).
        """
        from tap.guards.discovery import discover_guards

        registered = {guard.slug: guard for guard in discover_guards()}
        unknown = sorted(set(slugs) - registered.keys())
        if unknown:
            raise CommandError(f"No registered guard named: {', '.join(unknown)}.")
        failed: list[str] = []
        for slug in dict.fromkeys(slugs):
            try:
                registered[slug].check()
            except AssertionError as exc:
                failed.append(slug)
                self.stdout.write(self.style.ERROR(f"• {slug}  FAIL"))
                self.stdout.write(str(exc))
            else:
                self.stdout.write(self.style.SUCCESS(f"• {slug}  PASS"))
        if failed:
            raise CommandError(f"{len(failed)} guard(s) failed: {', '.join(failed)}.")

    def _sync_evidence(self) -> None:
        """Sync the per-spec traceability fragments (evidence and accounting share them).

        Since the fragmentation (2026-08-24) both sync flags write the SAME artifact —
        specs/traceability/<spec>.md, one file per spec — so concurrent sessions
        triaging disjoint specs write disjoint files and merge cleanly. No aggregate
        totals are committed anywhere: those derive on demand (`--accounting`,
        `--evidence`). Both flag names survive for muscle
        memory; either (or both) performs the one idempotent fragment sync.
        """
        self._sync_fragments()

    def _sync_accounting(self) -> None:
        """Alias of `_sync_evidence` — one artifact, two historical flag names."""
        self._sync_fragments()

    def _sync_fragments(self) -> None:
        from tap.spec_trace import sync_traceability_fragments

        if getattr(self, "_fragments_synced", False):
            return
        self._fragments_synced = True
        written, deleted = sync_traceability_fragments(REPO_ROOT)
        for name in written:
            self.stdout.write(f"fragment written: {name}")
        for name in deleted:
            self.stdout.write(f"fragment orphan removed: {name}")
        if not written and not deleted:
            self.stdout.write("fragments already in sync.")

    def _sync_map(self) -> None:
        """Replace the marked block in spec-dev-validation.md with the generated Map."""
        text = _SPEC_PATH.read_text(encoding="utf-8")
        try:
            before, rest = text.split(MAP_BEGIN, 1)
            _, after = rest.split(MAP_END, 1)
        except ValueError as exc:
            raise CommandError(
                f"Could not find the Map markers ({MAP_BEGIN!r} … {MAP_END!r}) in {_SPEC_PATH}."
            ) from exc
        updated = before + render_map_markdown() + after
        _SPEC_PATH.write_text(updated, encoding="utf-8")
        self.stdout.write(self.style.SUCCESS(f"Synced the generated Map into {_SPEC_PATH.name}."))

    def _sync_mypy(self) -> None:
        """Regenerate the mypy ratchet baseline from the current `mypy .` state.

        Single source of the header + sort order the guard reads back, so a reviewed
        typing change re-baselines in one command instead of by hand.
        """
        from tap.guards.mypy import BASELINE_PATH, mypy_error_counts

        counts = mypy_error_counts()
        lines = sorted(f"{key}:{count}" for key, count in counts.items())
        header = [
            "# mypy strict-mode baseline (req-dev-validation-mypy-ratchet). One line per file+error-code:",
            "#   <path>:<error-code>:<count>",
            "# Frozen debt, mostly django-stubs friction + test no-untyped-call cascade (audited: not bugs).",
            "# A NEW error bumps a count -> ratchet fails. Regenerate ONLY for a reviewed change:",
            "#   manage.py guards --sync-mypy",
        ]
        # A sync keeps the `# Baseline-owner:` line it found and never invents one
        # (req-dev-validation-baseline-owner); a missing one fails the baseline-owners guard.
        previous = BASELINE_PATH.read_text(encoding="utf-8").splitlines() if BASELINE_PATH.exists() else []
        header += [line for line in previous if line.startswith("# Baseline-owner:")]
        BASELINE_PATH.write_text("\n".join(header + lines) + "\n", encoding="utf-8")
        self.stdout.write(
            self.style.SUCCESS(f"Wrote {len(lines)} baseline line(s), {sum(counts.values())} total mypy error(s).")
        )
