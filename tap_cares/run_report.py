"""The run report: one sealed JSON document per run node (spec-tap-cares-run.md).

req-tap-cares-run-report, req-tap-cares-run-conclusion, req-tap-cares-run-diagnostics,
req-tap-cares-run-extensions, req-tap-cares-run-report-pointers.

A component never returns a report and core never reads one off the component's instance. Core
builds a `RunReport` for each run and hands it in on the run's context (`ctx.report`); the
component records scopes, diagnostics, a summary, its own counts, extension blocks and, if it
wants, a stated conclusion. At the close core seals it (`seal`): it stamps the version and the
counts, bounds the size, sanitizes every string at every depth, applies the conclusion rule,
validates the sanitized document, and returns what the close writes. A report that fails is not
stored as given: core stores a fallback holding only what core itself produced.

The two numbers this module would enforce, the diagnostics sample cap and the whole-report size
bound, are not set (req-tap-cares-run-diagnostics-3, -5): their values come from measured runs and
the owner's approval. Until then both are ``None`` and neither is applied; the mechanism that
applies them is here and tested with a value passed in.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, cast

from tap.jsonfiles import jsonschema_validate, load_schema

SCHEMA_VERSION: Final[str] = "1"
SCHEMA_PATH: Final[Path] = Path(__file__).resolve().parent / "schemas" / "run_report.schema.json"

LEVELS: Final[tuple[str, ...]] = ("info", "warn", "error")
SCOPE_STATUSES: Final[tuple[str, ...]] = ("complete", "partial", "failed", "not_attempted")
CONCLUSIONS: Final[tuple[str, ...]] = ("complete", "partial", "failed")

# How the scope list came to be (req-tap-cares-run-report, "scopes_declared").
DECLARED_SCOPES: Final[str] = "declared"
DECLARED_NONE: Final[str] = "none"
UNDECLARED: Final[str] = "undeclared"
LOST: Final[str] = "lost"
CORE: Final[str] = "core"

# Core's reason codes (req-tap-cares-run-conclusion).
REASON_SCOPE_PARTIAL: Final[str] = "scope_partial"
REASON_SCOPE_FAILED: Final[str] = "scope_failed"
REASON_SCOPE_UNREPORTED: Final[str] = "scope_unreported"
REASON_SCOPES_UNDECLARED: Final[str] = "scopes_undeclared"
REASON_INVALID_REPORT: Final[str] = "invalid_report"
REASON_NOT_READY: Final[str] = "not_ready"
REASON_MISCONFIGURED: Final[str] = "misconfigured"
REASON_ERROR: Final[str] = "error"
REASON_RUN_ABANDONED: Final[str] = "run_abandoned"

FAILURE_INVALID_OUTPUT: Final[str] = "invalid_output"

# The two measured numbers, unset until the owner approves their values (req-tap-cares-run-diagnostics-3,
# -5). None means not applied.
DIAGNOSTICS_CAP: int | None = None
REPORT_SIZE_BOUND: int | None = None

# The CollectionJob.summary bound carried over (req-tap-cares-run-report top-level shape); not a new limit.
SUMMARY_MAX: Final[int] = 2048

_SCHEMA: dict[str, Any] = load_schema(SCHEMA_PATH)
_ENTRY_SCHEMA: dict[str, Any] = _SCHEMA["$defs"]["diagnostic"]


class ScopeUndeclared(ValueError):
    """A terminal status was reported for a scope the run never declared (req-tap-cares-run-conclusion-4)."""


class ReportUsageError(ValueError):
    """The component used the report builder against its rules (a second declaration, a bad status)."""


@dataclass(frozen=True, slots=True)
class Scope:
    """One unit of work a run declares it will do; ``kind`` is an open list with TAP conventions."""

    kind: str
    key: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or not self.kind:
            raise ReportUsageError("a scope needs a non-empty kind")
        if not isinstance(self.key, str) or not self.key:
            raise ReportUsageError("a scope needs a non-empty key")

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.key}"


# ---------------------------------------------------------------------------
# Extension registry (req-tap-cares-run-extensions)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Extension:
    key: str
    schema: dict[str, Any]
    versions: tuple[str, ...]


_EXTENSIONS: dict[str, _Extension] = {}


def register_report_extension(key: str, schema_path: Path | str, *, versions: Iterable[str]) -> None:
    """Register an extension block's pinned schema; a plugin calls it at `ready()`.

    ``key`` is ``<plugin_slug>.<name>``. Core keeps nothing about extensions in its own code: the
    registry holds only what plugins registered in this process.
    """
    slug, dot, name = key.partition(".")
    if not slug or not dot or not name:
        raise ValueError(f"an extension key is '<plugin_slug>.<name>'; got {key!r}")
    versions = tuple(str(v) for v in versions)
    if not versions:
        raise ValueError(f"extension {key!r} registers no schema version")
    schema = load_schema(schema_path)
    _EXTENSIONS[key] = _Extension(key, schema, versions)


def registered_extensions() -> dict[str, tuple[str, ...]]:
    return {key: ext.versions for key, ext in _EXTENSIONS.items()}


def _forget_extension_for_testing(key: str) -> None:
    _EXTENSIONS.pop(key, None)


# ---------------------------------------------------------------------------
# The builder (req-tap-cares-run-report, "Built on a context")
# ---------------------------------------------------------------------------


def _diagnostic(site: str, message_code: str, message: str, message_data: Mapping[str, Any] | None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "site": site,
        "message_code": message_code,
        "message": message,
        "message_data": dict(message_data) if message_data is not None else {},
    }
    jsonschema_validate(entry, _ENTRY_SCHEMA)  # a malformed entry raises into the caller (-diagnostics-1)
    return entry


class RunReport:
    """The report a run builds on its context. Core owns it; the component records into it."""

    def __init__(
        self,
        *,
        owner_slug: str = "",
        on_declare: Callable[[list[dict[str, str]]], None] | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        redact_values: Iterable[Any] = (),
    ) -> None:
        self._owner_slug = owner_slug
        # Core persists the declaration on the run row when it is made (owner ruling 2026-12-01,
        # Q112a), so the mop-up's report for an abandoned run carries the scopes it can see and
        # late delivery evidence amends the real destination scope (req-tap-cares-run-report-12).
        self._on_declare = on_declare
        # Progress leaves the worker as it changes (req-tap-cares-run-progress, owner rulings
        # cares-config Q54): advisory, never the report's source, and never able to fail the run.
        self._on_progress = on_progress
        # The values the seal masks besides the loaded-secret registry (an emitter's envelope
        # data): progress is masked with the same ones, since it leaves the worker first.
        self._redact_values: list[Any] = list(redact_values)
        # Terminal scopes by status, kept as they are reported so a snapshot never rescans them.
        self._done: dict[str, int] = dict.fromkeys(SCOPE_STATUSES, 0)
        self._declared: str = UNDECLARED
        self._scopes: dict[Scope, dict[str, Any]] = {}
        self._order: list[Scope] = []
        # (level, entry, from_core) in recording order; counted exactly, stored up to the cap.
        self._diagnostics: list[tuple[str, dict[str, Any], bool]] = []
        self._summary: str = ""
        self._component_counts: dict[str, int] = {}
        self._extensions: dict[str, dict[str, Any]] = {}
        self._stated: tuple[str, str] | None = None

    # -- scopes ------------------------------------------------------------

    def declare_scopes(self, scopes: Iterable[Scope]) -> None:
        """Declare the units of work this run will do; once, before reporting any of them."""
        if self._declared != UNDECLARED:
            raise ReportUsageError("scopes are declared once per run")
        listed = list(scopes)
        for scope in listed:
            if not isinstance(scope, Scope):
                raise ReportUsageError(f"declare_scopes takes Scope objects; got {type(scope).__name__}")
        if not listed:
            raise ReportUsageError("declare_scopes needs at least one scope; a run with none calls declare_no_scopes()")
        if len(set(listed)) != len(listed):
            raise ReportUsageError("a scope is declared once")
        self._declared = DECLARED_SCOPES
        self._order = listed
        self._scopes = {}
        if self._on_declare is not None:
            # The declaration is stored when it is made, on the run row and in its history, before
            # any seal: it is sanitized here as the report is at the seal (req-tap-cares-run-report-6).
            # The report keeps the scopes as declared, so reporting on them still matches.
            self._on_declare(sanitize([{"kind": s.kind, "key": s.key} for s in listed]))
        self._publish_progress()

    def declare_no_scopes(self) -> None:
        """Say, on the record, that this run has no scopes (a different fact from saying nothing)."""
        if self._declared != UNDECLARED:
            raise ReportUsageError("scopes are declared once per run")
        self._declared = DECLARED_NONE
        if self._on_declare is not None:
            self._on_declare([])
        self._publish_progress()

    def scope_done(self, scope: Scope, status: str, *, reason: str = "", message: str = "") -> None:
        """Give one declared scope its terminal status; a scope not declared is refused."""
        if status not in SCOPE_STATUSES:
            raise ReportUsageError(f"a scope status is one of {SCOPE_STATUSES}; got {status!r}")
        if self._declared != DECLARED_SCOPES or scope not in self._order:
            raise ScopeUndeclared(f"scope {getattr(scope, 'label', scope)!r} was not declared by this run")
        if status == "complete" and reason:
            raise ReportUsageError("a complete scope carries no reason")
        if status != "complete" and not reason:
            raise ReportUsageError(f"a {status} scope needs a reason code")
        if scope in self._scopes:
            raise ReportUsageError(f"scope {scope.label!r} already has a terminal status")
        entry: dict[str, Any] = {"kind": scope.kind, "key": scope.key, "status": status}
        if reason:
            entry["reason"] = reason
        if message:
            entry["message"] = message
        self._scopes[scope] = entry
        self._done[status] += 1
        self._publish_progress()

    # -- diagnostics -------------------------------------------------------

    def info(
        self, site: str, message_code: str, message: str, *, message_data: Mapping[str, Any] | None = None
    ) -> None:
        self._diagnostics.append(("info", _diagnostic(site, message_code, message, message_data), False))

    def warn(
        self, site: str, message_code: str, message: str, *, message_data: Mapping[str, Any] | None = None
    ) -> None:
        self._diagnostics.append(("warn", _diagnostic(site, message_code, message, message_data), False))

    def error(
        self, site: str, message_code: str, message: str, *, message_data: Mapping[str, Any] | None = None
    ) -> None:
        self._diagnostics.append(("error", _diagnostic(site, message_code, message, message_data), False))

    def core(
        self, level: str, site: str, message_code: str, message: str, *, message_data: Mapping[str, Any] | None = None
    ) -> None:
        """A diagnostic core produced itself; it survives a fallback report."""
        if level not in LEVELS:
            raise ReportUsageError(f"a level is one of {LEVELS}; got {level!r}")
        self._diagnostics.append((level, _diagnostic(site, message_code, message, message_data), True))

    # -- the rest ----------------------------------------------------------

    def set_summary(self, text: str) -> None:
        if not isinstance(text, str):
            raise ReportUsageError("a summary is a string")
        self._summary = text

    @property
    def summary(self) -> str:
        return self._summary

    def count(self, label: str, value: int) -> None:
        """Set one of the component's own counts (req-tap-cares-run-diagnostics-4); core reads none."""
        if not isinstance(label, str) or not label:
            raise ReportUsageError("a count label is a non-empty string")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ReportUsageError(f"count {label!r} must be a non-negative integer; got {value!r}")
        self._component_counts[label] = value
        self._publish_progress()

    def extension(self, key: str, *, schema_version: str, data: Mapping[str, Any]) -> None:
        """Add a namespaced extension block; checked against its registered schema at the seal."""
        if not isinstance(key, str) or not key:
            raise ReportUsageError("an extension key is a non-empty string")
        self._extensions[key] = {"schema_version": str(schema_version), "data": copy.deepcopy(dict(data))}

    def conclude(self, conclusion: str, *, reason: str = "") -> None:
        """State the run's conclusion; it may be worse than the scopes say, never better."""
        if conclusion not in CONCLUSIONS:
            raise ReportUsageError(f"a conclusion is one of {CONCLUSIONS}; got {conclusion!r}")
        self._stated = (conclusion, reason)

    def entries(self, level: str) -> list[dict[str, Any]]:
        """Every diagnostic recorded at `level` so far, in order (a copy)."""
        return [copy.deepcopy(entry) for lvl, entry, _ in self._diagnostics if lvl == level]

    def error_count(self) -> int:
        """How many error diagnostics have been recorded so far, the core's included."""
        return sum(1 for level, _, _ in self._diagnostics if level == "error")

    @property
    def declared(self) -> str:
        return self._declared

    @property
    def redact_values(self) -> list[Any]:
        """The values the seal masks besides the loaded-secret registry (an emitter's envelope data)."""
        return list(self._redact_values)

    # -- progress (req-tap-cares-run-progress) ------------------------------

    def progress(self) -> dict[str, Any]:
        """How far the run has got, as the report stands now: never the record, only a view of it.

        `declared` is the number of declared scopes, 0 for a run that declared none, and None
        before any declaration. `done` counts terminal scopes by status. `counts` are the
        component's own counts so far. Sanitized as the report is at the seal.
        """
        from datetime import UTC, datetime

        declared: int | None
        if self._declared == DECLARED_SCOPES:
            declared = len(self._order)
        elif self._declared == DECLARED_NONE:
            declared = 0
        else:
            declared = None
        return cast(
            "dict[str, Any]",
            sanitize(
                {
                    "declared": declared,
                    "done": dict(self._done),
                    "counts": dict(self._component_counts),
                    "updated_at": datetime.now(UTC).isoformat(),
                },
                extra_values=self._redact_values,
            ),
        )

    def _publish_progress(self) -> None:
        """Hand the current progress to the hook; nothing it raises reaches the component."""
        if self._on_progress is None:
            return
        try:
            self._on_progress(self.progress())
        except Exception as exc:  # noqa: BLE001 — progress is advisory and never fails a run
            import logging

            logging.getLogger(__name__).warning(
                "[d61f] run progress hook failed (%s); the run continues", type(exc).__name__
            )

    def declared_scopes(self) -> list[Scope]:
        return list(self._order)


# ---------------------------------------------------------------------------
# Sealing (req-tap-cares-run-report, "Sealing")
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Sealed:
    """What the close writes: the terminal fields beside `report`."""

    status: str
    conclusion: str
    conclusion_reason: str
    report: dict[str, Any]
    failure_kind: str = ""
    failure: str = ""
    valid: bool = True
    notes: list[str] = field(default_factory=list)


def _counts(entries: list[tuple[str, dict[str, Any], bool]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for level in LEVELS:
        by_code: dict[str, int] = {}
        for lvl, entry, _ in entries:
            if lvl == level:
                by_code[entry["message_code"]] = by_code.get(entry["message_code"], 0) + 1
        out[level] = {"total": sum(by_code.values()), "by_code": dict(sorted(by_code.items()))}
    return out


def _sample(entries: list[tuple[str, dict[str, Any], bool]], cap: int | None) -> dict[str, Any]:
    """The stored diagnostics: the first entries per level, with a marker when some were dropped."""
    out: dict[str, Any] = {}
    for level in LEVELS:
        kept = [entry for lvl, entry, _ in entries if lvl == level]
        dropped = 0
        if cap is not None and len(kept) > cap:
            dropped = len(kept) - cap
            kept = kept[:cap]
        out[level] = {"entries": kept, "truncated": dropped > 0, "dropped": dropped}
    return out


def _scope_list(report: RunReport) -> list[dict[str, Any]]:
    """Every declared scope with its terminal status; one never reported is failed / scope_unreported."""
    listed: list[dict[str, Any]] = []
    for scope in report._order:
        entry = report._scopes.get(scope)
        if entry is None:
            entry = {"kind": scope.kind, "key": scope.key, "status": "failed", "reason": REASON_SCOPE_UNREPORTED}
        listed.append(dict(entry))
    return listed


def derive_conclusion(scopes: list[dict[str, Any]]) -> tuple[str, str]:
    """The conclusion the scopes support (req-tap-cares-run-conclusion, "The conclusion rule")."""
    if all(s["status"] == "complete" for s in scopes):
        return "complete", ""
    if any(s["status"] in ("complete", "partial") for s in scopes):
        return "partial", REASON_SCOPE_PARTIAL
    return "failed", REASON_SCOPE_FAILED


_RANK = {"complete": 0, "partial": 1, "failed": 2}


def sanitize(document: Any, *, extra_values: Iterable[Any] = ()) -> Any:
    """Every string at every depth, mapping keys included: key-name redaction, then known-value masking.

    req-tap-cares-run-report-6.
    """
    from tap.secret_masker import mask
    from tap_cares.secrets.redaction import DEFAULT_MASK, is_sensitive_key, redact_known_values

    extras = list(extra_values)

    def _masked(text: str) -> str:
        text = mask(text)
        return redact_known_values(text, extras) if extras else text

    def _key(key: Any, taken: dict[Any, Any]) -> Any:
        # A mapping key is a string the report stores too, so a credential used as a key is masked
        # like any other. Two keys that come out as the same text both stay, the later ones numbered
        # in the order they came, so masking a key never silently drops the entry under it.
        if not isinstance(key, str):
            return key
        masked = _masked(key)
        if masked not in taken:
            return masked
        number = 2
        while f"{masked} #{number}" in taken:
            number += 1
        return f"{masked} #{number}"

    # Key-name redaction masks every string under a sensitive key, at any depth below it. It
    # touches strings only: a count under a key such as "tokens_used" stays a count, and the
    # report's own structural keys (message codes in `by_code`, say) are never strings' parents.
    # Whether a key is sensitive is judged on the key as the component wrote it, before masking.
    def _walk(node: Any, hidden: bool) -> Any:
        if isinstance(node, str):
            return DEFAULT_MASK if hidden else _masked(node)
        if isinstance(node, dict):
            out: dict[Any, Any] = {}
            for key, value in node.items():
                out[_key(key, out)] = _walk(value, hidden or is_sensitive_key(key))
            return out
        if isinstance(node, (list, tuple)):
            return [_walk(item, hidden) for item in node]
        return node

    return _walk(document, False)


def sanitize_document(document: Mapping[str, Any], *, extra_values: Iterable[Any] = ()) -> dict[str, Any]:
    """`sanitize` for a whole report document: the same walk, typed as the document it returns."""
    return cast("dict[str, Any]", sanitize(dict(document), extra_values=extra_values))


def _schema_problem(document: dict[str, Any]) -> str:
    """The JSON path of the first schema failure, or "" (never the offending value)."""
    import jsonschema

    try:
        jsonschema_validate(document, _SCHEMA)
    except jsonschema.ValidationError as exc:
        return "/" + "/".join(str(part) for part in exc.absolute_path)
    return ""


def _extension_problem(document: dict[str, Any], owner_slug: str) -> str:
    import jsonschema

    for key, block in sorted((document.get("extensions") or {}).items()):
        if not owner_slug or not key.startswith(f"{owner_slug}."):
            return f"/extensions/{key}"
        registered = _EXTENSIONS.get(key)
        if registered is None or block.get("schema_version") not in registered.versions:
            return f"/extensions/{key}/schema_version"
        try:
            jsonschema_validate(block.get("data"), registered.schema)
        except jsonschema.ValidationError as exc:
            return f"/extensions/{key}/data/" + "/".join(str(part) for part in exc.absolute_path)
    return ""


def _document(
    report: RunReport,
    *,
    scopes: list[dict[str, Any]],
    declared: str,
    entries: list[tuple[str, dict[str, Any], bool]],
    pointers: Mapping[str, Any],
    component: bool,
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "scopes_declared": declared,
        "summary": (report._summary if component else "")[:SUMMARY_MAX],
        "scopes": scopes,
        "counts": {
            "diagnostics": _counts(entries),
            "component": dict(report._component_counts) if component else {},
        },
        "diagnostics": _sample(entries, DIAGNOSTICS_CAP),
        "pointers": dict(pointers),
        "extensions": copy.deepcopy(report._extensions) if component else {},
    }


def _size(document: Any) -> int:
    return len(json.dumps(document, default=str, separators=(",", ":")).encode("utf-8"))


def _over_bound(document: Any) -> bool:
    return REPORT_SIZE_BOUND is not None and _size(document) > REPORT_SIZE_BOUND


_SITE_INVALID = "8c1e"
_SITE_UNDECLARED = "d4a2"
_SITE_ABANDONED = "3f7b"


def seal(
    report: RunReport,
    *,
    raised: bool = False,
    raised_kind: str = "",
    failure: str = "",
    pointers: Mapping[str, Any] | None = None,
    outcome: str | None = None,
    dry_run: bool = False,
    extra_values: Iterable[Any] = (),
) -> Sealed:
    """Seal a component's report at its own close (req-tap-cares-run-report, "Sealing").

    ``raised`` / ``raised_kind``: the component's code raised (precedence 3). ``outcome`` is an
    emitter's delivery outcome, which its destination scope must agree with. Returns the terminal
    fields; the caller writes them in its conditional close.
    """
    pointers = dict(pointers or {})
    declared = report._declared
    scopes = _scope_list(report)
    entries = list(report._diagnostics)

    # Which ending names the reason (req-tap-cares-run-report, "Which ending names the reason").
    invalid_path = ""
    stated = report._stated
    derived: tuple[str, str] = ("complete", "")
    if declared == DECLARED_SCOPES:
        derived = derive_conclusion(scopes)
    if stated is not None and not raised and declared != UNDECLARED:
        conclusion, reason = stated
        if _RANK[conclusion] < _RANK[derived[0]]:
            invalid_path = "/conclusion"  # better than the scopes support (-conclusion-5)
        elif conclusion != "complete" and not reason:
            invalid_path = "/conclusion_reason"
        elif conclusion == "complete" and reason:
            invalid_path = "/conclusion_reason"
    if outcome is not None and not invalid_path and not raised and declared != UNDECLARED:
        invalid_path = _outcome_disagreement(scopes, outcome, dry_run)

    document = _document(report, scopes=scopes, declared=declared, entries=entries, pointers=pointers, component=True)
    if not invalid_path and _over_bound(document):
        invalid_path = "/"  # the whole report exceeds the core bound (-diagnostics-5), before sanitizing
    sanitized = sanitize(document, extra_values=extra_values) if not invalid_path else document
    if not invalid_path:
        invalid_path = _schema_problem(sanitized) or _extension_problem(sanitized, report._owner_slug)
    if not invalid_path and _over_bound(sanitized):
        invalid_path = "/"

    notes: list[str] = []
    if invalid_path:
        core_entries = [e for e in entries if e[2]]
        core_entries.append(
            (
                "error",
                _diagnostic(
                    _SITE_INVALID,
                    "RUN_REPORT_INVALID",
                    "The run's report failed validation and was not stored; core kept only what it produced.",
                    {"path": invalid_path},
                ),
                True,
            )
        )
        if declared == UNDECLARED and not raised:
            core_entries.append(_undeclared_note())
        stored = sanitize(
            _document(report, scopes=[], declared=declared, entries=core_entries, pointers=pointers, component=False),
            extra_values=extra_values,
        )
        if raised:
            return Sealed(
                "failed", "failed", raised_kind or REASON_ERROR, stored, raised_kind or REASON_ERROR, failure, False
            )
        return Sealed(
            "failed",
            "failed",
            REASON_INVALID_REPORT,
            stored,
            FAILURE_INVALID_OUTPUT,
            failure or f"the run's report is invalid at {invalid_path}",
            False,
        )

    if raised:
        # Precedence 3: the code raised. Its scopes are kept as recorded.
        if declared == UNDECLARED:
            notes.append(REASON_SCOPES_UNDECLARED)
            sanitized = _with_core_entry(report, declared, scopes, entries, pointers, _undeclared_note(), extra_values)
        return Sealed("failed", "failed", raised_kind or REASON_ERROR, sanitized, raised_kind or REASON_ERROR, failure)
    if declared == UNDECLARED:
        sanitized = _with_core_entry(report, declared, scopes, entries, pointers, _undeclared_note(), extra_values)
        return Sealed(
            "failed",
            "failed",
            REASON_SCOPES_UNDECLARED,
            sanitized,
            FAILURE_INVALID_OUTPUT,
            failure or "the run declared neither its scopes nor that it has none",
        )
    conclusion, reason = stated if stated is not None else derived
    return Sealed("complete", conclusion, reason, sanitized)


def _undeclared_note() -> tuple[str, dict[str, Any], bool]:
    return (
        "error",
        _diagnostic(
            _SITE_UNDECLARED,
            "SCOPES_UNDECLARED",
            "The run declared neither its scopes nor that it has none.",
            None,
        ),
        True,
    )


def _with_core_entry(
    report: RunReport,
    declared: str,
    scopes: list[dict[str, Any]],
    entries: list[tuple[str, dict[str, Any], bool]],
    pointers: Mapping[str, Any],
    entry: tuple[str, dict[str, Any], bool],
    extra_values: Iterable[Any],
) -> dict[str, Any]:
    return sanitize_document(
        _document(
            report, scopes=scopes, declared=declared, entries=[*entries, entry], pointers=pointers, component=True
        ),
        extra_values=extra_values,
    )


# Delivery outcome -> the destination scope status it allows, and the reason a failed one carries
# (req-tap-cares-run-conclusion, "Emitters").
def outcome_scope(outcome: str, dry_run: bool) -> tuple[str, str]:
    if outcome == "delivered" or (outcome == "not_sent" and dry_run):
        return "complete", ""
    if outcome == "partial":
        return "partial", "partial"
    return "failed", outcome


def _outcome_disagreement(scopes: list[dict[str, Any]], outcome: str, dry_run: bool) -> str:
    destinations = [i for i, s in enumerate(scopes) if s["kind"] == "destination"]
    if not destinations:
        return ""
    want, _ = outcome_scope(outcome, dry_run)
    for index in destinations:
        if scopes[index]["status"] != want:
            return f"/scopes/{index}/status"
    return ""


# ---------------------------------------------------------------------------
# Reports core writes alone (req-tap-cares-run-report, "Endings core writes alone", "Runs closed
# from outside")
# ---------------------------------------------------------------------------


def core_report(
    *,
    summary: str = "",
    scopes: list[dict[str, Any]] | None = None,
    diagnostics: list[tuple[str, str, str, str, Mapping[str, Any] | None]] = (),  # type: ignore[assignment]
    pointers: Mapping[str, Any] | None = None,
    declared: str = CORE,
) -> dict[str, Any]:
    """A whole report written by core: a core-only ending or an abandoned run."""
    entries = [
        (level, _diagnostic(site, code, message, data), True) for level, site, code, message, data in diagnostics
    ]
    document = {
        "schema_version": SCHEMA_VERSION,
        "scopes_declared": declared,
        "summary": summary[:SUMMARY_MAX],
        "scopes": list(scopes or []),
        "counts": {"diagnostics": _counts(entries), "component": {}},
        "diagnostics": _sample(entries, DIAGNOSTICS_CAP),
        "pointers": dict(pointers or {}),
        "extensions": {},
    }
    return sanitize_document(document)


def self_test_report(*, passed: bool, summary: str) -> dict[str, Any]:
    scope: dict[str, Any] = {"kind": "self_test", "key": "readiness", "status": "complete" if passed else "failed"}
    if not passed:
        scope["reason"] = REASON_NOT_READY
    return core_report(summary=summary, scopes=[scope])


def misconfigured_report(*, summary: str, code: str, message: str, site: str) -> dict[str, Any]:
    return core_report(summary=summary, diagnostics=[("error", site, code, message, None)])


def abandoned_report(*, failure_kind: str, visible_scopes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The report the mop-up writes for a run it abandons (req-tap-cares-run-report-5)."""
    scopes = [
        {"kind": s["kind"], "key": s["key"], "status": "failed", "reason": REASON_RUN_ABANDONED}
        for s in (visible_scopes or [])
    ]
    return core_report(
        summary=f"The run was closed from outside ({failure_kind}); its own report was lost with its process.",
        scopes=scopes,
        declared=LOST,
        diagnostics=[
            (
                "error",
                _SITE_ABANDONED,
                "RUN_ABANDONED_NO_REPORT",
                "The run was closed from outside, and the report it was building was lost with its process.",
                {"failure_kind": failure_kind},
            )
        ],
    )


def validate_stored(document: Mapping[str, Any]) -> str:
    """The first schema problem of a stored report, or "" (used by the late-evidence amendment)."""
    return _schema_problem(dict(document))


def amend_destination(document: Mapping[str, Any], outcome: str, *, dry_run: bool, at: str) -> dict[str, Any] | None:
    """The persisted report with its destination scope re-derived from a late outcome (-report-12).

    Only that scope's status, reason and message change, and its ``amended_at`` is stamped; every
    other byte stays as sealed. None when the report has no destination scope.
    """
    amended = copy.deepcopy(dict(document))
    scopes = amended.get("scopes") or []
    touched = False
    for scope in scopes:
        if scope.get("kind") != "destination":
            continue
        status, reason = outcome_scope(outcome, dry_run)
        scope["status"] = status
        scope.pop("reason", None)
        scope.pop("message", None)
        if reason:
            scope["reason"] = reason
        scope["amended_at"] = at
        touched = True
    if not touched:
        return None
    return sanitize_document(amended)


def summary_of(run: Any) -> str:
    """A run node's one-line summary, read from its sealed report ("" while it is running)."""
    report = getattr(run, "report", None) or {}
    return str(report.get("summary") or "")
