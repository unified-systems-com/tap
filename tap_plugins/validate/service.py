"""Plugin validation service.

TAP-IMPLEMENTS: req-tap-plugin-validate-home@8a48597288e2/c9b5c4acb257 (derivation) — the
    validation capability's own package subtree, as the requirement locates it.

Implements req-tap-plugin-validate-* from spec-tap-plugin-validation.md.

The service validates one plugin root at a time using TAP's real manifest
parsing and validation codepaths.  Three cumulative levels:

- ``structure``: manifest parsing, path checks, edge files. No Django required.
- ``loads``: structure + class-path validation via Django imports. Requires Django.
- ``runs``: loads + service-layer smoke tests. Requires Django + database.
  Runs inside a rollback transaction so no data is persisted.

Public API:
    validate_plugin(plugin_root, *, level, strict) -> ValidationResult
"""

from __future__ import annotations

import json
import logging
import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from tap.git_pin import is_commit_sha
from tap.jsonfiles import validate_json

logger = logging.getLogger(__name__)

SUPPORTED_LEVELS = {"structure", "loads", "runs"}
DJANGO_REQUIRED_LEVELS = {"loads", "runs"}
KNOWN_LEVELS = {"structure", "loads", "runs"}

_SCHEMA_PATH = Path(__file__).parent / "plugin-validation-result.schema.json"


@dataclass
class Message:
    severity: str  # "info", "warning", "error"
    text: str
    path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"severity": self.severity, "text": self.text}
        if self.path is not None:
            d["path"] = self.path
        return d


@dataclass
class CheckResult:
    id: str
    name: str
    status: str = "pass"  # "pass", "warn", "fail"
    messages: list[Message] = field(default_factory=list)
    details: dict[str, Any] | None = None

    def fail(self, text: str, *, path: str | None = None) -> None:
        self.status = "fail"
        self.messages.append(Message(severity="error", text=text, path=path))

    def warn(self, text: str, *, path: str | None = None) -> None:
        if self.status != "fail":
            self.status = "warn"
        self.messages.append(Message(severity="warning", text=text, path=path))

    def info(self, text: str, *, path: str | None = None) -> None:
        self.messages.append(Message(severity="info", text=text, path=path))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "status": self.status,
            "messages": [m.to_dict() for m in self.messages],
        }
        if self.details is not None:
            d["details"] = self.details
        return d


@dataclass
class ValidationResult:
    """
    TAP-IMPLEMENTS: req-tap-plugin-validate-output@24b72f4c499a/8518ed970e8d (derivation) — the
        human and machine output shapes both render from this result.
    """

    ok: bool
    level: str
    plugin_path: str
    strict: bool
    checks: list[CheckResult] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, int]:
        passed = sum(1 for c in self.checks if c.status == "pass")
        warned = sum(1 for c in self.checks if c.status == "warn")
        failed = sum(1 for c in self.checks if c.status == "fail")
        warnings_total = sum(1 for c in self.checks for m in c.messages if m.severity == "warning")
        errors_total = sum(1 for c in self.checks for m in c.messages if m.severity == "error")
        return {
            "checks_total": len(self.checks),
            "checks_passed": passed,
            "checks_warned": warned,
            "checks_failed": failed,
            "warnings_total": warnings_total,
            "errors_total": errors_total,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "level": self.level,
            "plugin_path": self.plugin_path,
            "strict": self.strict,
            "summary": self.summary,
            "checks": [c.to_dict() for c in self.checks],
        }

    def to_json(self) -> str:
        """Serialize the result, self-validated against the published schema.

        TAP-IMPLEMENTS: req-tap-plugin-validate-schema@4a3b377e01fe/f0f940879986 (enforcement) —
            every JSON emission validates against plugin-validation-result.schema.json
            before it is returned; a drifted envelope raises instead of shipping.
        """
        doc = self.to_dict()
        validate_json(doc, _SCHEMA_PATH, source="plugin-validation-result")
        return json.dumps(doc, indent=2)

    def to_human(self) -> str:
        lines: list[str] = []
        status_icon = "PASS" if self.ok else "FAIL"
        lines.append(f"Plugin validation: {status_icon}")
        lines.append(f"  Path:   {self.plugin_path}")
        lines.append(f"  Level:  {self.level}")
        lines.append(f"  Strict: {self.strict}")
        lines.append("")

        s = self.summary
        lines.append(
            f"  Checks: {s['checks_total']} total, "
            f"{s['checks_passed']} passed, "
            f"{s['checks_warned']} warned, "
            f"{s['checks_failed']} failed"
        )
        lines.append("")

        for check in self.checks:
            icon = {"pass": "OK", "warn": "WARN", "fail": "FAIL"}[check.status]
            lines.append(f"  [{icon}] {check.name}")
            for msg in check.messages:
                prefix = {"info": "     ", "warning": "     WARN:", "error": "     ERR:"}[msg.severity]
                path_suffix = f" ({msg.path})" if msg.path else ""
                lines.append(f"{prefix} {msg.text}{path_suffix}")

        lines.append("")
        return "\n".join(lines)


class UnsupportedLevelError(Exception):
    """Raised when a validation level is not yet implemented."""


def validate_plugin(
    plugin_root: Path,
    *,
    level: str = "structure",
    strict: bool = False,
    ci_record: Path | None = None,
    core_version: str | None = None,
    repo_scope: bool = False,
) -> ValidationResult:
    """Validate a single plugin root directory.

    TAP-IMPLEMENTS: req-tap-plugin-validate-scope@9cf4a82eba6d/98de6b170ee9 (derivation) — one
        plugin root per invocation, dispatched here.
    TAP-IMPLEMENTS: req-tap-plugin-validate-levels@5f50dd5ed668/98de6b170ee9 (derivation) — the
        named progressive levels are dispatched here.
    TAP-IMPLEMENTS: req-tap-plugin-validate-strict@66a1b0d0186b/98de6b170ee9 (derivation) — the
        warn→fail promotion: warnings are non-fatal by default; strict=True flips every warn
        check and warning message to failure before the ok verdict is computed.

    Args:
        plugin_root: Absolute path to the plugin root.
        level: Validation level — ``"structure"``, ``"loads"``, or ``"runs"``.
        strict: If True, warnings are promoted to failures.
        ci_record: A legacy, repo-root CI boot record (the retired ``ci/nightly.boot.json``
            form) to hold to the ``ci`` record rules in place of the in-package record.
            Deprecated road; ``None`` means the in-package record is the only one that counts.
        core_version: The core version to check ``requires_tap`` against. ``None`` means the core
            this validator is running from. The reusable per-repo CI runs the validator from the
            WORKFLOW's own core checkout (so the checks it advertises are the ones that run) while
            testing against a HARNESS core at the plugin's floor — it passes the harness's version
            here so the floor is checked against the core that will boot, not the tooling.
        repo_scope: If True, *plugin_root* is also treated as a plugin REPOSITORY root and the
            repository-shell checks run (CODEOWNERS, the CI lanes, the reusable-caller pin —
            ``tap_plugins.validate.repo``). Opt-in because the reusable per-repo CI already runs
            this validator ``--strict`` on the repository root: on by default it would red every
            plugin repository's lane before the fleet had been measured or repaired
            (req-tap-plugin-validate-repo). An in-tree or vendored plugin root is not a
            repository and must not be validated with it.

    Returns:
        A ValidationResult with per-check detail.

    Raises:
        UnsupportedLevelError: If *level* is a known but unimplemented level.
        ValueError: If *level* is not a recognized level name.
    """
    if level not in KNOWN_LEVELS:
        raise ValueError(f"Unknown validation level: {level!r}")
    if level not in SUPPORTED_LEVELS:
        raise UnsupportedLevelError(f"Validation level {level!r} is not yet implemented")

    result = ValidationResult(
        ok=True,
        level=level,
        plugin_path=str(plugin_root),
        strict=strict,
    )

    # Structure checks (always run)
    manifest = _run_structure_checks(plugin_root, result, ci_record=ci_record, core_version=core_version)

    # Repository-scope checks (opt-in; the shell around the package, not the package)
    if repo_scope:
        from tap_plugins.validate.repo import run_repo_checks

        run_repo_checks(plugin_root, result)

    # Loads checks (cumulative — requires Django)
    if level in ("loads", "runs") and manifest is not None:
        _run_loads_checks(manifest, result, package_root=_resolve_package_root(plugin_root))

    # Runs checks (cumulative — requires Django + database)
    if level == "runs" and manifest is not None:
        # Only run if all prior checks passed — no point smoke-testing
        # a plugin whose classes don't even import.
        if all(c.status != "fail" for c in result.checks):
            _run_runs_checks(manifest, result)

    if strict:
        for check in result.checks:
            if check.status == "warn":
                check.status = "fail"
                for msg in check.messages:
                    if msg.severity == "warning":
                        msg.severity = "error"

    result.ok = all(c.status != "fail" for c in result.checks)
    return result


# ---------------------------------------------------------------------------
# Structure-level checks
# ---------------------------------------------------------------------------


def _resolve_package_root(plugin_root: Path) -> Path:
    """Return the directory that holds ``tap-plugin.toml`` (+ ``apps.py``/``__init__.py``).

    Handles both plugin layouts during the package-mode transition:

    - **Legacy (build-baked):** manifest + code live at ``plugin_root`` itself.
    - **Package-mode (namespaced):** manifest + code live at
      ``plugin_root/tap_plugin/<slug>/`` (PEP 420 namespace); ``tests/`` stays at
      ``plugin_root``. See req-tap-plugin-arch-identity-3.

    Falls back to ``plugin_root`` when no manifest is found so the core-files /
    manifest-parse checks report the missing manifest rather than raising here.
    """
    if (plugin_root / "tap-plugin.toml").is_file():
        return plugin_root
    namespace_dir = plugin_root / "tap_plugin"
    if namespace_dir.is_dir():
        candidates = sorted(p.parent for p in namespace_dir.glob("*/tap-plugin.toml"))
        if candidates:
            return candidates[0]
    return plugin_root


def _run_structure_checks(
    plugin_root: Path, result: ValidationResult, *, ci_record: Path | None = None, core_version: str | None = None
) -> Any:
    """Run all structure-level validation checks. Returns manifest or None."""
    # In package-mode the manifest + code sit inside tap_plugin/<slug>/, while tests/
    # stays at the plugin root. Resolve the package dir for the manifest-anchored
    # checks; keep the tests check anchored at the (top) plugin root.
    package_root = _resolve_package_root(plugin_root)
    _check_plugin_root(plugin_root, result)
    _check_core_files(package_root, result)
    manifest = _check_manifest_parse(package_root, result)
    if manifest is not None:
        _check_convention_dirs(manifest, result)
        _check_edge_files(manifest, result)
        _check_edge_naming(manifest, result)
        _check_edge_declarations(package_root, manifest, result)
        _check_grift_paths(manifest, result)
        _check_undeclared_files(manifest, result)
        _check_tests_dir(package_root, result)
        _check_identity_coherence(plugin_root, package_root, manifest, result)
        _check_declared_dependencies(package_root, manifest, result)
        _check_scan_manifest(package_root, result)
        _check_ci_record(package_root, manifest, result, legacy_record=ci_record)
        _check_requires_tap(manifest, result, core_version=core_version)
        _check_plugin_version_form(manifest, result)
        _check_crypto_providers(plugin_root, manifest, result)
        _check_data_directory(package_root, manifest, result)
        _check_scratch(package_root, manifest, result)
    return manifest


def _declared_dependency_names(plugin_root: Path) -> list[str]:
    """Best-effort read of the plugin's declared third-party distributions from its pyproject.toml
    `[project].dependencies` — the crypto-risk surface (a plugin is usually pure Python; its RISK is
    what it pulls in). Version specifiers are stripped to the bare distribution name."""
    import re
    import tomllib

    pyproject = plugin_root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    try:
        with pyproject.open("rb") as fh:
            data = tomllib.load(fh)
    except OSError, tomllib.TOMLDecodeError:
        return []
    deps = data.get("project", {}).get("dependencies", []) or []
    names: list[str] = []
    for spec in deps:
        if isinstance(spec, str):
            name = re.split(r"[<>=!~ \[;]", spec.strip(), maxsplit=1)[0]
            if name:
                names.append(name)
    return names


def _check_crypto_providers(plugin_root: Path, manifest: Any, result: ValidationResult) -> None:
    """Per-plugin crypto Bill-of-Materials + declaration check (req-fips-crypto-bom): does this plugin
    ship or pull a NON-FIPS-validated crypto provider, and does its declared `[fips]` posture match?

    A plugin runs in the same image/process as core, so a plugin leaking non-validated crypto defeats
    a FIPS-capable core. This is the "declare" half of declare-vs-decide: the author DECLARES posture
    in `[fips]`, and this VERIFIES it against the scan (the author cannot excuse the plugin — only the
    operator waives, via the boot profile's `fips_waivers`, enforced by the boot-time system gate):

    - declared `compatible` but the scan finds non-validated crypto → FAIL (the declaration is false);
    - declared `uses-nonvalidated` (+ a reason) → PASS (honest); a FIPS deployment still needs a waiver;
    - UNDECLARED but the scan finds non-validated crypto → WARN (declare it); `--strict` → fail.
    """
    from tap import crypto_bom

    check = CheckResult(id="crypto-providers", name="Crypto providers are FIPS-validated")
    dist_names = _declared_dependency_names(plugin_root)
    # A dependency's binaries are the plugin's crypto too: fingerprint the ones installed HERE with
    # the boot gate's own classifier; the ones not installed are named as unobservable, never clean.
    extra_roots, unobservable = crypto_bom.installed_distribution_roots(dist_names)
    report = crypto_bom.scan_plugin(plugin_root, dist_names=dist_names, extra_native_roots=extra_roots)
    declaration = getattr(manifest, "fips", None)
    status = declaration.status if declaration is not None else None
    declared_reason = declaration.reason if declaration is not None else None
    declared_providers = list(getattr(declaration, "providers", None) or []) if status == "uses-nonvalidated" else []
    nonvalidated = [f for f in report.findings if f.is_failure]

    # Informational: every non-failing finding (validated / out-of-boundary / unreached).
    for finding in report.findings:
        if not finding.is_failure:
            label = finding.boundary.value if finding.boundary else "noted"
            check.info(f"{label}: {finding.provider} ({finding.artifact})")

    if nonvalidated:
        providers = sorted({f.provider for f in nonvalidated})
        if status == "compatible":
            check.fail(
                f"[fips] status='compatible' is FALSE — this plugin ships/pulls non-validated crypto provider(s) "
                f"{providers}. Build them against the system OpenSSL / swap to an ecosystem-validated module, or "
                f"change the declaration to status='uses-nonvalidated' with a reason."
            )
        elif status == "uses-nonvalidated":
            check.info(
                f"[fips] status='uses-nonvalidated' (reason: {declared_reason}) — acknowledged non-validated "
                f"provider(s) {providers}. Honest; a FIPS-mode deployment still needs a justified 'fips_waivers' entry."
            )
        else:
            for finding in nonvalidated:
                check.warn(
                    f"undeclared non-validated crypto provider '{finding.provider}' ({finding.artifact}): "
                    f"{finding.detail}. Declare it in a [fips] table (status='uses-nonvalidated' + reason) or make "
                    f"it FIPS-validated; a FIPS-mode deployment refuses it without an operator waiver.",
                    path=finding.artifact,
                )
    elif status == "compatible":
        check.info("[fips] status='compatible' — verified: no non-validated crypto provider detected.")
    elif status == "uses-nonvalidated":
        check.info("[fips] status='uses-nonvalidated' declared, but no non-validated provider detected (conservative).")
    elif not report.findings:
        check.info("No crypto providers detected (pure-Python; no bundled native crypto or crypto-bearing deps).")

    _check_ci_record_fips_verdict(plugin_root, manifest, check, report, declared_providers, unobservable)
    result.checks.append(check)


def _check_ci_record_fips_verdict(
    plugin_root: Path,
    manifest: Any,
    check: CheckResult,
    report: Any,
    declared_providers: list[str],
    unobservable: list[str],
) -> None:
    """One verdict, not two (req-fips-crypto-bom-conformance-4/-5/-6): derive what the boot gate will say
    for the plugin's OWN `ci` stack (the published image is FIPS default-ON) from the same scan, the
    same classifier and the same waiver matching, and say so here — a green conformance that the
    boot gate then contradicts is worse than no conformance (zizmor, 2026-09-10).

    Every non-validated provider — found by the scan, or DECLARED in `[fips] providers` when its
    artifact is not on disk at authoring time — must be waived on `tap_plugin/<slug>/boot/ci.boot.json`
    (`fips_waivers`, reason mandatory) or the stack TAP-ABORTs: a WARNING here, a failure under
    `--strict`. The posture (found / waived / declared-unwaived / unobservable / verdict) is emitted as
    the check's `details` and as one `fips-posture:` line the CI summary reads.
    """
    import json

    from tap import crypto_bom

    package_root = _resolve_package_root(plugin_root)
    record_path = package_root / "boot" / f"{CI_RECORD_NAME}.boot.json"
    slug = getattr(manifest, "slug", package_root.name)
    waivers: list[Any] = []
    has_record = record_path.is_file()
    if has_record:
        try:
            raw = json.loads(record_path.read_text(encoding="utf-8"))
            waivers = crypto_bom.load_waivers((raw.get("fips_waivers") or []) if isinstance(raw, dict) else [])
        except crypto_bom.WaiverError as exc:
            check.fail(f"{record_path.name}: malformed fips_waivers — {exc} (a FIPS waiver must name its reason)")
        except (OSError, ValueError) as exc:
            check.fail(f"{record_path.name}: cannot read fips_waivers — {exc}")

    verdict = crypto_bom.ci_record_verdict(report, declared_providers, waivers, unobservable)
    posture = verdict.posture()
    if not has_record:
        # No `ci` stack exists to boot: the ci-record check owns that absence (fail-closed under
        # --strict). Say what the stack WOULD need once it exists, without a second red.
        posture["ci_verdict"] = "no-record"
    check.details = {"fips_posture": posture}
    check.info("fips-posture: " + json.dumps(posture, sort_keys=True))

    if unobservable:
        check.info(
            f"unobservable at authoring time: {', '.join(sorted(unobservable))} — not installed where this scan "
            f"runs, so their binaries are unread here (not clean); the `ci` stack's boot gate reads them installed."
        )
    leaks = [f"{f.provider}@{f.artifact}" for f in verdict.unwaived] + [
        f"{p} (declared, artifact not observable here)" for p in verdict.declared_unwaived
    ]
    if verdict.aborts and not has_record:
        check.info(
            f"no {record_path.name} yet — once the plugin ships its `ci` record, its stack will TAP-ABORT under FIPS "
            f"unless the record waives (with a reason): {', '.join(leaks)}"
        )
    elif verdict.aborts:
        check.warn(
            f"the plugin's own `ci` stack will TAP-ABORT at the crypto-BOM gate (FIPS default-ON): non-validated and "
            f"un-waived — {', '.join(leaks)}. Add a justified fips_waivers entry (artifact or plugin, provider, reason) to "
            f"tap_plugin/{slug}/boot/{CI_RECORD_NAME}.boot.json, or make the provider validated "
            f"(req-fips-crypto-bom-conformance-4).",
            path=str(record_path),
        )
    elif posture["waived"]:
        check.info(
            f"`ci` stack boots under FIPS: waived on {record_path.name} — {', '.join(posture['waived'])} "
            f"(the waiver reasons are the record's; the boot gate re-applies them to the installed artifacts)"
        )


def _check_data_directory(package_root: Path, manifest: Any, result: ValidationResult) -> None:
    """Report the declared data directory, and a plugin that asks for one without declaring it.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-manifest@c929911382fe/512f320a9bef (surface) — the declaration
        an operator and a reviewer see, and the best-effort static check for an undeclared caller.

    The second half is a static scan of the plugin's own Python for a call to the accessor
    (``tap_plugins.data_dir`` / ``data_dir_is_ephemeral``, or either imported from ``tap_plugins``).
    It is best-effort: a call reached through indirection is not seen, and the message says so.
    """
    check = CheckResult(id="data-directory", name="Data directory declaration")
    declaration = getattr(manifest, "data_directory", None)
    callers = _accessor_callers(package_root)
    if declaration is None:
        check.details = {"declared": False}
        if callers:
            for rel in callers:
                check.fail(
                    "calls the plugin data directory accessor but declares no [data_directory] table; "
                    "the accessor will refuse it at run time",
                    path=rel,
                )
        else:
            check.info("no [data_directory] declared, and no call to the accessor found (static scan, best-effort)")
    else:
        check.details = {
            "declared": True,
            "durability": declaration.durability,
            "purpose": declaration.purpose,
            "max_bytes": declaration.max_bytes,
            "executes": declaration.executes,
        }
        check.info(
            f"[data_directory] durability={declaration.durability} max_bytes={declaration.max_bytes} "
            f"executes={str(declaration.executes).lower()}: {declaration.purpose}"
        )
        if declaration.durability == "state":
            check.info('a "state" directory needs the plugin data volume: boot refuses without one')
    result.checks.append(check)


def _check_scratch(package_root: Path, manifest: Any, result: ValidationResult) -> None:
    """Report the ``[scratch]`` sizing hint, and note code that makes its own temporary files.

    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch-hint@e2d8097788d5/5ce5e403f0eb (surface) — the stated peak a
        reviewer sees; never compared with anything.
    TAP-IMPLEMENTS: req-tap-plugin-datadir-scratch-adoption@c13fe6c65776/5ce5e403f0eb (surface) — a note, never a
        refusal, for a plugin that still writes its own temporary files.

    Run scratch needs no declaration. A plugin's own call to ``tempfile.mkdtemp``, ``mkstemp``,
    ``TemporaryDirectory``, ``NamedTemporaryFile`` or ``gettempdir`` is left in the system temporary
    directory when its process is killed; the note names ``ctx.scratch_dir()`` and ``ctx.scratch_env()``,
    which core removes when the run ends. A static, best-effort scan of non-test code.
    """
    check = CheckResult(id="scratch", name="Run scratch")
    declaration = getattr(manifest, "scratch", None)
    peak = declaration.peak_bytes if declaration is not None else None
    check.details = {"peak_bytes": peak}
    if peak is None:
        check.info("no [scratch] peak_bytes stated (optional sizing hint; run scratch needs no declaration)")
    else:
        check.info(f"[scratch] peak_bytes={peak}: a sizing hint for the plugin data volume, reported and never enforced")
    for rel, name in _tempfile_callers(package_root):
        check.info(
            f"calls tempfile.{name}: files there are orphaned when the process is killed; per-run scratch is "
            "ctx.scratch_dir() / ctx.scratch_env(), which core removes when the run ends",
            path=rel,
        )
    result.checks.append(check)


_TEMPFILE_NAMES = frozenset({"mkdtemp", "mkstemp", "TemporaryDirectory", "NamedTemporaryFile", "gettempdir"})


def _tempfile_callers(package_root: Path) -> list[tuple[str, str]]:
    """``(relative path, name)`` for each non-test file that calls one of the tempfile functions."""
    import ast

    found: list[tuple[str, str]] = []
    for path in sorted(package_root.rglob("*.py")):
        if "tests" in path.relative_to(package_root).parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except OSError, SyntaxError, UnicodeDecodeError:
            continue
        imported = {
            alias.asname or alias.name: alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "tempfile"
            for alias in node.names
            if alias.name in _TEMPFILE_NAMES
        }
        names: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id in imported:
                names.add(imported[func.id])
            elif (
                isinstance(func, ast.Attribute)
                and func.attr in _TEMPFILE_NAMES
                and isinstance(func.value, ast.Name)
                and func.value.id == "tempfile"
            ):
                names.add(func.attr)
        found.extend((path.relative_to(package_root).as_posix(), name) for name in sorted(names))
    return found


# `data_dir_stage` is an accessor too: it calls `data_dir(slug)` and refuses an undeclared plugin at
# run time (PR #1857 review, Codex).
_ACCESSOR_NAMES = frozenset({"data_dir", "data_dir_is_ephemeral", "data_dir_stage"})


def _accessor_callers(package_root: Path) -> list[str]:
    """Relative paths of the plugin's Python files that call the data directory accessor."""
    import ast

    found: list[str] = []
    for path in sorted(package_root.rglob("*.py")):
        if "tests" in path.relative_to(package_root).parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except OSError, SyntaxError, UnicodeDecodeError:
            continue
        imported = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module in ("tap_plugins", "tap_plugins.datadir")
            for alias in node.names
            if alias.name in _ACCESSOR_NAMES
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            direct = isinstance(func, ast.Name) and func.id in imported
            dotted = (
                isinstance(func, ast.Attribute)
                and func.attr in _ACCESSOR_NAMES
                and isinstance(func.value, ast.Name)
                and func.value.id == "tap_plugins"
            )
            if direct or dotted:
                found.append(path.relative_to(package_root).as_posix())
                break
    return found


def _check_plugin_root(plugin_root: Path, result: ValidationResult) -> None:
    check = CheckResult(id="plugin-root", name="Plugin root directory exists")
    if not plugin_root.is_dir():
        check.fail(f"Plugin root is not a directory: {plugin_root}")
    else:
        check.info(f"Plugin root: {plugin_root}")
    result.checks.append(check)


def _check_core_files(plugin_root: Path, result: ValidationResult) -> None:
    """TAP-IMPLEMENTS: req-tap-plugin-arch-layout@6029c2e723ce/b6b739e82873 (enforcement) — the
    required core shape (__init__, apps, manifest, tests) fails validation when absent;
    convention directories are checked by the sibling _check_convention_dirs."""
    check = CheckResult(id="core-files", name="Core required files exist")

    for filename in ("__init__.py", "apps.py", "tap-plugin.toml"):
        path = plugin_root / filename
        if path.exists():
            check.info(f"Found {filename}")
        else:
            check.fail(f"Missing required file: {filename}", path=filename)

    result.checks.append(check)


def _check_manifest_parse(plugin_root: Path, result: ValidationResult) -> Any:
    """Parse and structurally validate the manifest. Returns PluginManifest or None.

    TAP-IMPLEMENTS: req-tap-plugin-validate-codepaths@3155497a896f/c6bb1155c694 (derivation) —
        the reuse-not-reimplement principle in the flesh: manifest parsing delegates to the
        same ``tap_plugins.manifest.load_manifest`` that plugin loading uses, so the
        validator and the boot path cannot drift apart on what a valid manifest is.
    """
    from tap_plugins.manifest import PluginManifestError, load_manifest

    check = CheckResult(id="manifest-parse", name="Manifest parses and validates")

    manifest_path = plugin_root / "tap-plugin.toml"
    if not manifest_path.exists():
        check.fail("tap-plugin.toml not found")
        result.checks.append(check)
        return None

    try:
        manifest = load_manifest(plugin_root)
    except PluginManifestError as exc:
        check.fail(str(exc))
        result.checks.append(check)
        return None

    check.info(f"Plugin: {manifest.name} (slug={manifest.slug})")
    check.info(f"Version: {manifest.plugin_version}")
    surface_parts = []
    if manifest.models:
        surface_parts.append(f"{len(manifest.models)} model(s)")
    if manifest.edges:
        surface_parts.append(f"{len(manifest.edges)} edge(s)")
    if manifest.editors:
        surface_parts.append(f"{len(manifest.editors)} editor(s)")
    if manifest.searches:
        surface_parts.append(f"{len(manifest.searches)} search(es)")
    if manifest.grift:
        surface_parts.append(f"{len(manifest.grift)} grift bundle(s)")
    if surface_parts:
        check.info(f"Surfaces: {', '.join(surface_parts)}")
    else:
        check.info("No TAP surfaces declared")

    result.checks.append(check)
    return manifest


def _check_convention_dirs(manifest: Any, result: ValidationResult) -> None:
    check = CheckResult(id="convention-dirs", name="Convention directories present")

    required_when_declared = [
        (manifest.models, "models"),
        (manifest.edges, "edges"),
        (manifest.searches, "searches"),
        (manifest.grift, "grift"),
    ]

    for entries, dirname in required_when_declared:
        dir_path = manifest.plugin_root / dirname
        if entries:
            if dir_path.is_dir():
                check.info(f"{dirname}/ exists")
            else:
                check.fail(
                    f"[{dirname}] declared but {dirname}/ directory missing",
                    path=dirname,
                )
        elif dir_path.is_dir():
            check.info(f"{dirname}/ exists (no [{dirname}] declared)")

    result.checks.append(check)


def _check_edge_files(manifest: Any, result: ValidationResult) -> None:
    if not manifest.edges:
        return

    # Django-free on purpose: structure-level validation runs in plugin CI with no Django.
    from tap_grid.edge_identity_shape import EdgeIdentityError, check_edge_identity

    check = CheckResult(id="edge-files", name="Edge definition files valid")
    for edge in manifest.edges:
        check.info(f"Edge {edge.slug}: {edge.name} (sources={edge.sources or 'any'}, targets={edge.targets or 'any'})")
        # Author time sees what boot would refuse: the same parse the registry runs
        # (req-tap-plugin-manifest-v0-edge-identity-1, -2).
        if edge.identity is not None:
            try:
                check_edge_identity(edge.slug, edge.identity, property_schema=edge.property_schema)
            except EdgeIdentityError as exc:
                check.fail(str(exc), path=edge.file_path)
    result.checks.append(check)


#: Auxiliaries and modals. Not actions — `CAN` is a modal, `HAS`/`IS` are aspectual or
#: copular — so a slug beginning with one describes a STATE rather than something that
#: happens, which is the philosophical-not-mechanical naming the convention rejects.
_EDGE_MODAL_PREFIXES = (
    "CAN_",
    "HAS_",
    "HAD_",
    "IS_",
    "ARE_",
    "WAS_",
    "WERE_",
    "WILL_",
    "SHOULD_",
    "MAY_",
    "MIGHT_",
    "MUST_",
    "DOES_",
    "DO_",
)

#: Prepositions that may appear INSIDE a slug but must not END it: `EXECUTED_ON` names an
#: action and a direction and never says what it acted on. `EXECUTED_ON_RUNNER` does.
_EDGE_PREPOSITIONS = frozenset({"ON", "TO", "IN", "VIA", "WITH", "INTO", "OF", "FOR", "AT", "BY"})

#: `_FROM` is RESERVED as the data-reversal marker, not an ordinary preposition — a slug
#: ending in it has already named its object beforehand (`RETRIEVES_CERT_FROM`). Treating
#: it like the others would fail the two edges that best demonstrate the convention.
_EDGE_DATA_REVERSAL_SUFFIX = "_FROM"


def _edge_naming_violations(slug: str) -> list[str]:
    """Rule ids this slug breaks. Structural only — no judgement, no false positives.

    The convention is `<ACTION>_<OBJECT>`: a plain mechanical verb plus the destination
    noun it acts on (`ASSUMES_ROLE`, `TRUSTS_ISSUER`, `WRITES_LOGS`). Three things are
    mechanically checkable, and a fourth deliberately is NOT: "the object noun should
    match the destination type" was measured against 34 real edges at a ~53% false-positive
    rate — abbreviation (`OWNS_REPO` -> `github_repository`) and semantic-rather-than-lexical
    objects (`EXEMPTS_ACTOR` -> `github_account`) are both legitimate and both trip it. A
    check nobody can clear is a check everybody scrolls past.
    """
    bare = slug.split("__")[0]
    tokens = bare.split("_")
    out: list[str] = []
    if len(tokens) < 2:
        out.append("bare-verb")
    if bare.startswith(_EDGE_MODAL_PREFIXES):
        out.append("modal-prefix")
    if bare.endswith(_EDGE_DATA_REVERSAL_SUFFIX):
        # `_FROM` exempts the slug only when an object noun sits BEFORE it
        # (`RETRIEVES_CERT_FROM`). A bare `VERB_FROM` has the marker and no object, so the
        # exemption does not apply — otherwise the escape hatch becomes a way to skip the
        # rule by appending a suffix.
        if len(tokens) < 3 or tokens[-2] in _EDGE_PREPOSITIONS:
            out.append("trailing-preposition")
    elif tokens[-1] in _EDGE_PREPOSITIONS:
        out.append("trailing-preposition")
    return out


def _check_edge_naming(manifest: Any, result: ValidationResult) -> None:
    """Edge slugs name a mechanical action on a destination noun.

    TAP-IMPLEMENTS: req-tap-plugin-edge-naming@421a4dc2d4ad/b35967050808 (enforcement) — the
        one place the `<ACTION>_<OBJECT>` convention is enforced. Core's guard harness cannot
        do it: it walks REPO_ROOT and evicted plugins are not in that tree.

    Known debt lives in `<plugin>/guards/baselines/edge_naming.txt`, one `SLUG::rule` per
    line, and is reported as INFO so a plugin carrying pre-convention edges is not blocked.
    Anything NOT baselined fails. A baseline entry that no longer violates fails too — an
    exemption that exempts nothing is a lie about how strict the check above it is, and
    this file only shrinks — including when the last violating edge is deleted, which is
    why an edge-less plugin carrying a baseline is still checked.
    """
    baseline_path = manifest.plugin_root / "guards" / "baselines" / "edge_naming.txt"
    baseline: set[str] = set()
    if baseline_path.is_file():
        baseline = {
            line.strip()
            for line in baseline_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }

    # A plugin with no edges still gets checked when it carries a baseline: dropping the last
    # violating edge is exactly when an entry goes stale, and returning early there would let
    # the file grow permanently stale while reporting nothing (PR #222 review).
    if not manifest.edges and not baseline:
        return

    check = CheckResult(id="edge-naming", name="Edge slugs name an action and its object")
    seen: set[str] = set()
    for edge in manifest.edges:
        action = edge.slug.split("__")[0]
        for rule in _edge_naming_violations(edge.slug):
            key = f"{action}::{rule}"
            seen.add(key)
            if key in baseline:
                check.info(f"{key} (known debt — baselined)")
            elif rule == "bare-verb":
                check.fail(
                    f"{edge.slug}: a bare verb does not say what it acts on. Add the "
                    f"destination noun (INVOKES -> INVOKES_LAMBDA).",
                    path=edge.file_path,
                )
            elif rule == "modal-prefix":
                check.fail(
                    f"{edge.slug}: starts with a modal or auxiliary. Those describe a state, "
                    f"not an action — name the mechanical verb underneath "
                    f"(HAS_REF -> DECLARES_REF).",
                    path=edge.file_path,
                )
            else:
                check.fail(
                    f"{edge.slug}: ends in a preposition, so it names a direction but no "
                    f"object. Add the destination noun (EXECUTED_ON -> EXECUTED_ON_RUNNER). "
                    f"`_FROM` is exempt — it is the reserved data-reversal marker.",
                    path=edge.file_path,
                )

    for stale in sorted(baseline - seen):
        check.fail(
            f"{stale}: baselined but no longer violating. Remove the entry — a stale "
            f"exemption misstates how strict this check is.",
            path="guards/baselines/edge_naming.txt",
        )

    if check.status == "pass" and not check.messages:
        check.info(f"{len(manifest.edges)} edge slug(s) conform")
    result.checks.append(check)


def _dependency_edge_types(dep_slugs: Iterable[str]) -> tuple[set[str], set[str]]:
    """Edge types defined by installed dependency plugins, and the dependencies not found."""
    import importlib.util

    from tap_plugins.manifest import PluginManifestError, load_manifest

    defined: set[str] = set()
    missing: set[str] = set()
    for slug in dep_slugs:
        try:
            spec = importlib.util.find_spec(f"tap_plugin.{slug}")
        except ModuleNotFoundError as exc:
            # find_spec imports the PARENT of a dotted name first; with no plugin installed at all
            # there is no `tap_plugin` namespace to import, which is the structure-level lane's
            # normal state — the dependency is simply not here (Issue# 666 - tap). Only THAT
            # absence is "not installed": a namespace that exists but is broken inside still
            # raises (Codex on PR# 667 - tap).
            if exc.name != "tap_plugin":
                raise
            missing.add(slug)
            continue
        locations = list(getattr(spec, "submodule_search_locations", None) or []) if spec else []
        if not locations:
            missing.add(slug)
            continue
        try:
            defined |= {edge.slug for edge in load_manifest(Path(locations[0])).edges}
        except PluginManifestError, OSError:
            missing.add(slug)
    return defined, missing


def _check_edge_declarations(package_root: Path, manifest: Any, result: ValidationResult) -> None:
    """Every edge type a model declares resolves to a defined edge (Issue# 583 - tap).

    The author-time mirror of `tap_grid.checks.check_edge_declarations_resolve`: the same
    predicate (`tap.edge_declarations.unresolved`) over declarations read statically from
    the plugin's models, against the plugin's own manifest edges, core's edges, and the
    edges of its declared dependencies. A slug whose `__<plugin>` suffix names a plugin that
    is not a declared dependency fails as an undeclared dependency; one whose dependency is
    declared but not installed here is INFO (unverifiable, the boot check owns it); a value
    the static reader cannot evaluate is WARN, never silently passed.
    """
    from tap import plugin_deps
    from tap.edge_declarations import owner_plugin_of, read_declarations, unresolved
    from tap_grid.core_edges import CORE_EDGE_TYPES

    declared, unreadable = read_declarations(package_root)
    if not declared and not unreadable:
        return
    check = CheckResult(id="edge-declarations", name="Model edge declarations name defined edge types")
    dep_slugs = {dep.slug for dep in plugin_deps.read_declared_depends_on(package_root)}
    dep_defined, dep_missing = _dependency_edge_types(sorted(dep_slugs))
    defined = {edge.slug for edge in manifest.edges} | set(CORE_EDGE_TYPES) | dep_defined
    for d in unresolved(declared, defined):
        owner = owner_plugin_of(d.edge_type)
        if owner is not None and owner != manifest.slug and owner not in dep_slugs:
            check.fail(
                f"{d.owner}.{d.attribute} names {d.edge_type!r}, an edge of plugin '{owner}' that is not in "
                f"depends_on (req-tap-plugin-arch-dependencies)",
                path=d.where,
            )
        elif owner is not None and owner in dep_missing:
            check.info(
                f"{d.owner}.{d.attribute} names {d.edge_type!r}; dependency '{owner}' is not installed here, unverifiable",
                path=d.where,
            )
        else:
            check.fail(
                f"{d.owner}.{d.attribute} names {d.edge_type!r}, which neither this plugin's manifest, core, nor a "
                "declared dependency defines — renamed or removed edge definition?",
                path=d.where,
            )
    for u in unreadable:
        check.warn(f"{u.owner}.{u.attribute} is not a literal; the static reader cannot verify it", path=u.where)
    if check.status == "pass":
        check.info(f"{len(declared)} declaration(s) resolve")
    result.checks.append(check)


def _check_grift_paths(manifest: Any, result: ValidationResult) -> None:
    if not manifest.grift:
        return

    check = CheckResult(id="grift-paths", name="GRIFT bundle paths exist")
    for entry in manifest.grift:
        full_path = manifest.plugin_root / entry.path
        if full_path.exists():
            check.info(f"Bundle '{entry.name}': {entry.path}")
        else:
            check.fail(f"Bundle '{entry.name}' path not found: {entry.path}", path=entry.path)
    result.checks.append(check)


def _check_undeclared_files(manifest: Any, result: ValidationResult) -> None:
    from tap_plugins.manifest import PluginManifest

    assert isinstance(manifest, PluginManifest)

    check = CheckResult(id="undeclared-files", name="No undeclared convention files")

    declared_grift_paths = {entry.path for entry in manifest.grift}
    declared_edge_paths = {entry.file_path for entry in manifest.edges}

    grift_dir = manifest.plugin_root / "grift"
    if grift_dir.is_dir():
        for grift_file in grift_dir.rglob("*.grift.json"):
            rel = str(grift_file.relative_to(manifest.plugin_root))
            if rel not in declared_grift_paths:
                check.warn(f"Undeclared GRIFT file: {rel}", path=rel)

    edges_dir = manifest.plugin_root / "edges"
    if edges_dir.is_dir():
        for edge_file in edges_dir.glob("*.edge.json"):
            rel = str(edge_file.relative_to(manifest.plugin_root))
            if rel not in declared_edge_paths:
                check.warn(f"Undeclared edge file: {rel}", path=rel)

    if check.status == "pass":
        check.info("All convention files are declared in the manifest")

    result.checks.append(check)


def _check_tests_dir(package_root: Path, result: ValidationResult) -> None:
    """TAP-IMPLEMENTS: req-tap-plugin-arch-tests@b8b89933245c/16bfafeaf9a7 (enforcement) — a
    plugin without a populated tests/ directory WARNS by default and hard-fails under
    --strict (the CI conformance mode, req-tap-plugin-validate-strict); shipped tests
    are the architecture's floor, surfaced on every run and enforced where CI runs it."""
    check = CheckResult(id="tests-dir", name="Tests directory exists and holds tests")
    # tests/ lives INSIDE the namespace package (tap_plugin/<slug>/tests/) so it
    # ships in the built wheel and travels with the plugin — the all-plugins CI
    # lane's coverage and an AI-legible corpus (see tap.plugin_testing).
    tests_dir = package_root / "tests"
    if not tests_dir.is_dir():
        check.warn("Missing tests/ directory", path="tests")
        result.checks.append(check)
        return

    # Existence is not coverage. A tests/ holding only __init__.py satisfies "the
    # directory is there" while `pytest --pyargs tap_plugin.<slug>` collects nothing,
    # so the plugin looks gated and is not — the exact shape of the two evicted
    # plugins whose suites were dead for two weeks (doc-plugin-eviction-plan.md).
    # Match pytest's own discovery patterns so this agrees with what actually runs.
    test_files = sorted(p.name for p in tests_dir.rglob("test_*.py")) + sorted(
        p.name for p in tests_dir.rglob("*_test.py")
    )
    if test_files:
        check.info(f"tests/ exists with {len(test_files)} test file(s)")
    else:
        check.warn(
            "tests/ exists but contains no test files (test_*.py / *_test.py) — "
            "`pytest --pyargs tap_plugin.<slug>` would collect nothing, so the plugin "
            "would appear gated while gating nothing",
            path="tests",
        )
    result.checks.append(check)


def _check_identity_coherence(
    plugin_root: Path,
    package_root: Path,
    manifest: Any,
    result: ValidationResult,
) -> None:
    """Verify the package-mode identity chain agrees end to end.

    TAP-IMPLEMENTS: req-tap-plugin-validate-identity@2876003f279d/43c45df47dbf (derivation) — the
        end-to-end identity-chain check.

    req-tap-plugin-arch-identity requires a single identity to run unbroken across four
    surfaces: the manifest slug, the namespace package segment (``tap_plugin/<slug>/``),
    the distribution name (``tap-plugin-<slug>``), and the ``tap.plugins`` entry-point key.
    The pre-boot conformance gate enforces this from *installed* metadata; this check
    enforces the same chain from the *on-disk source tree* so a drift is caught at author
    time — before the plugin is ever built or installed. See req-tap-plugin-validate-identity.

    Legacy flat plugins (manifest at the plugin root, no ``tap_plugin/`` namespace and no
    ``pyproject.toml``) predate the identity chain; the check is reported as inapplicable
    rather than failing them.
    """
    import tomllib

    # tap.plugin_identity, NOT tap.preboot — same three symbols, but preboot imports
    # tap.plugin_source_auth -> tap.runtime_secrets -> tap.registry -> Django, and this
    # runs in the per-repo CI conformance job on a bare runner with no Django installed.
    # Enforced by tap/tests/test_plugin_identity.py, not just by this comment.
    from tap.plugin_identity import NAMESPACE_PACKAGE, TAP_PLUGINS_ENTRY_POINT_GROUP, dist_names_for_slug

    check = CheckResult(id="identity-coherence", name="Package identity chain agrees (slug/namespace/dist/entry-point)")
    slug = manifest.slug

    # Legacy flat layout: the package dir IS the plugin root, so there is no namespace
    # segment or pyproject to cross-check. Nothing to verify — report and return.
    if package_root == plugin_root:
        check.info(f"Legacy flat layout — package identity chain not applicable (slug={slug})")
        result.checks.append(check)
        return

    # 1) Namespace segment: tap_plugin/<segment>/ dir name must equal the slug.
    segment = package_root.name
    expected_parent = plugin_root / NAMESPACE_PACKAGE
    if package_root.parent != expected_parent:
        check.fail(
            f"Package dir {package_root} is not under {expected_parent} — "
            f"package-mode plugins live at {NAMESPACE_PACKAGE}/<slug>/ (req-tap-plugin-arch-identity-3)"
        )
    elif segment != slug:
        check.fail(
            f"Namespace segment {NAMESPACE_PACKAGE}.{segment} does not match manifest slug {slug!r} "
            f"— rename the package dir to {slug}"
        )
    else:
        check.info(f"Namespace: {NAMESPACE_PACKAGE}.{slug}")

    # 2) Distribution name + entry-point key from pyproject.toml.
    pyproject_path = plugin_root / "pyproject.toml"
    if not pyproject_path.is_file():
        check.fail("Package-mode plugin missing pyproject.toml", path="pyproject.toml")
        result.checks.append(check)
        return

    try:
        with pyproject_path.open("rb") as fh:
            pyproject = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        check.fail(f"pyproject.toml could not be parsed: {exc}", path="pyproject.toml")
        result.checks.append(check)
        return

    project = pyproject.get("project", {})
    preferred_dist, legacy_dist = dist_names_for_slug(slug)
    dist_name = project.get("name")
    if dist_name == preferred_dist:
        check.info(f"Distribution: {preferred_dist}")
    elif dist_name == legacy_dist:
        # Accepted, deprecated: the pre-2026-08-26 prefix convention. The rename wave
        # (tap#147) retires it; until then it must keep validating so existing plugin
        # repos stay green while the new convention leads. INFO, not warn: --strict
        # promotes warnings to failures (req-tap-plugin-validate-strict), and every
        # plugin repo's CI runs --strict — a warning here would turn the whole fleet red
        # on the day the convention lands. The boot log carries the WARNING instead.
        check.info(
            f"DEPRECATED: [project].name is {legacy_dist!r}; the convention is now "
            f"{preferred_dist!r} (req-tap-plugin-arch-identity-2) — rename at the next release",
            path="pyproject.toml",
        )
    else:
        check.fail(
            f"[project].name is {dist_name!r} but slug {slug!r} requires distribution "
            f"{preferred_dist!r} (req-tap-plugin-arch-identity)",
            path="pyproject.toml",
        )

    entry_points = project.get("entry-points", {}).get(TAP_PLUGINS_ENTRY_POINT_GROUP)
    if not isinstance(entry_points, dict) or not entry_points:
        check.fail(
            f'No [project.entry-points."{TAP_PLUGINS_ENTRY_POINT_GROUP}"] entry declared',
            path="pyproject.toml",
        )
    else:
        keys = sorted(entry_points)
        if keys != [slug]:
            check.fail(
                f"Entry-point group '{TAP_PLUGINS_ENTRY_POINT_GROUP}' declares {keys} — "
                f"expected exactly one key equal to the slug {slug!r}",
                path="pyproject.toml",
            )
        else:
            target = entry_points[slug]
            expected_prefix = f"{NAMESPACE_PACKAGE}.{slug}"
            if not isinstance(target, str) or not target.startswith(expected_prefix):
                check.fail(
                    f"Entry point '{slug}' points at {target!r} — expected a target under "
                    f"{expected_prefix} (its AppConfig)",
                    path="pyproject.toml",
                )
            else:
                check.info(f"Entry point: {slug} = {target}")

    result.checks.append(check)


def _check_declared_dependencies(package_root: Path, manifest: Any, result: ValidationResult) -> None:
    """Verify every cross-plugin ``tap_plugin.<other>`` import is declared in ``depends_on``.

    req-tap-plugin-arch-dependencies requires each plugin's manifest ``depends_on`` to cover
    every OTHER plugin it imports, so the boot install order can satisfy them. The pre-boot
    dependency-consistency guard enforces ``declared ⊇ observed`` across the whole profile;
    this check applies the same rule to a single plugin at author time. Declared-but-unimported
    edges (pure data/vocabulary dependencies, e.g. one plugin seeding another's node types) are
    legitimate and not flagged. See req-tap-plugin-validate-deps.

    TAP-IMPLEMENTS: req-tap-plugin-validate-deps@3feb008f7372/b5dfd1066543 (enforcement) — the
        author-time structure check that fails a plugin whose observed cross-plugin imports
        are not covered by its manifest ``depends_on``.
    """
    from tap import plugin_deps

    check = CheckResult(id="declared-dependencies", name="Cross-plugin imports are declared in depends_on")

    observed = plugin_deps.scan_observed_imports(package_root, manifest.slug)
    declared = {dep.slug for dep in plugin_deps.read_declared_depends_on(package_root)}

    undeclared = sorted(observed - declared)
    for missing in undeclared:
        check.fail(
            f"imports 'tap_plugin.{missing}' but does not declare it in depends_on — "
            f'add {{ slug = "{missing}" }} to depends_on (req-tap-plugin-arch-dependencies)'
        )

    for dep in sorted(observed & declared):
        check.info(f"declared + imported: {dep}")
    for dep in sorted(declared - observed):
        check.info(f"declared (data/vocabulary dependency, not imported): {dep}")
    if not observed and not declared:
        check.info("No cross-plugin dependencies")

    result.checks.append(check)


def _check_scan_manifest(package_root: Path, result: ValidationResult) -> None:
    """Hold the committed scan manifest equal to a fresh scan of the package (plugin CI's match check).

    A missing manifest is REPORTED (info) while the fleet adopts it: plugin CI runs ``--strict``,
    which turns any warning into a failure, and every plugin's nightly row runs against core
    ``main``, so a warning here would turn the whole fleet red the day this lands. The report
    labels such a plugin ``manifest_missing`` on every instance, so the gap stays visible.
    Raising it to a warning is ``req-tap-plugin-validate-scan-manifest-4``. An unreadable or
    out-of-date manifest FAILS everywhere, because the report would otherwise distrust it on every
    instance without anyone being told at release time.

    TAP-IMPLEMENTS: req-tap-plugin-validate-scan-manifest@04ba9a77f464/d6e7843d8802 (enforcement) — the
        plugin-CI call site: validate_plugin refuses a plugin whose committed manifest differs from
        a fresh scan, and reports one that has none.
    """
    from tap_plugins import scan_manifest

    check = CheckResult(id="scan-manifest", name="Committed scan manifest equals a fresh scan")
    try:
        outcome = scan_manifest.check(package_root)
    except scan_manifest.ScanManifestError as exc:
        check.fail(f"cannot build the scan manifest: {exc}")
        result.checks.append(check)
        return
    rel = outcome.path.name
    if outcome.missing:
        check.info(
            f"no {rel} — write it with `manage.py plugin_scan_manifest <plugin repo>` and commit it, or the "
            "plugin report scans this plugin's source on every call (req-tap-plugin-arch-scan-manifest)",
            path=rel,
        )
    for problem in outcome.problems:
        check.fail(f"{rel}: {problem} — rewrite it with `manage.py plugin_scan_manifest <plugin repo>`", path=rel)
    if outcome.ok:
        check.info(f"{rel} matches a fresh scan")
    result.checks.append(check)


CI_RECORD_NAME = "ci"


def _check_ci_record(
    package_root: Path, manifest: Any, result: ValidationResult, *, legacy_record: Path | None
) -> None:
    """Hold the plugin's ``ci`` boot record to the reserved-name rules, and fail closed without one.

    ``req-boot-bootstrap-ci-record``: ``ci`` is a reserved record name — the stack a plugin's OWN
    tests run in, shipped in-package at ``tap_plugin/<slug>/boot/ci.boot.json`` and declared in
    ``[[boot.records]]`` with its sha256 like every other record. The reusable per-repo CI
    (``req-tap-plugin-extdev-repo-ci``) boots it; a plugin without one has its suite run by
    nobody. So its ABSENCE is a warning here and, under ``--strict`` (the conformance gate), a
    failure — the fail-closed inversion ``req-boot-bootstrap-ci-record-6`` asks for. Presence is
    then held to correctness, not presence: the record must be declared with a digest that
    matches its content (a stale declaration is worse than none), close over the declared
    ``depends_on`` plus self (``-3``: every declared dependency and the plugin itself are in the
    install set; entries beyond that are reported as assumed-transitive, which only the pre-boot
    gate can verify), be offline and credential-free (``-5``: no ``required_secrets``, no source
    ``credential``), abort on a half-boot (``population.on_failure = "abort"``), and say what it
    excludes (a description).

    ``legacy_record`` is the retired repo-root form (``ci/nightly.boot.json``,
    ``req-boot-bootstrap-ci-record-2``): when the caller names one, it is held to the same content
    rules (it cannot be declared or hashed — it lives outside the package) and the missing
    in-package record is reported as a deprecation notice rather than a failure, so a plugin
    mid-migration keeps a green conformance while its lane still boots.
    """
    import tomllib

    from tap import plugin_deps
    from tap.boot_records import BootRecordManifestError, canonical_digest, declared_record_digests

    check = CheckResult(id="ci-record", name="CI boot record (reserved name `ci`) is shipped, declared and coherent")
    record_rel = Path("boot") / f"{CI_RECORD_NAME}.boot.json"
    record_path = package_root / record_rel
    slug = getattr(manifest, "slug", package_root.name)

    if not record_path.is_file():
        if legacy_record is not None:
            check.info(
                f"no in-package {record_rel} — holding the legacy record {legacy_record} to the `ci` rules instead. "
                f"That form is retired (req-boot-bootstrap-ci-record-2): move it to tap_plugin/{slug}/{record_rel} and "
                f"declare it in [[boot.records]] (scripts/boot-record-hash --refresh)"
            )
            legacy_record = legacy_record.resolve()
            if not legacy_record.name.endswith(".boot.json") or not legacy_record.is_file():
                check.fail(f"legacy CI record is not a *.boot.json file: {legacy_record}")
                result.checks.append(check)
                return
            _check_ci_record_content(legacy_record, slug, package_root, check, plugin_deps)
            result.checks.append(check)
            return
        check.warn(
            f"no CI boot record at tap_plugin/{slug}/{record_rel} — the reusable per-repo CI boots nothing for this "
            f"plugin, so its in-package tests run in no lane (req-boot-bootstrap-ci-record-6). Ship the record: the "
            f"stack the tests run in, depends_on closure + self, offline, credential-free, on_failure abort "
            f"(tap-plugin-gryphon-playground's is the exemplar), declared in [[boot.records]] with its sha256"
        )
        result.checks.append(check)
        return

    # Declared, with a digest that matches the content (req-boot-bootstrap-ci-record-1).
    toml_path = package_root / "tap-plugin.toml"
    try:
        with toml_path.open("rb") as fh:
            declared = declared_record_digests(tomllib.load(fh))
    except (OSError, tomllib.TOMLDecodeError, BootRecordManifestError) as exc:
        check.fail(f"cannot read [[boot.records]] from {toml_path}: {exc}")
        result.checks.append(check)
        return
    computed = canonical_digest(record_path)
    if CI_RECORD_NAME not in declared:
        check.fail(
            f'{record_rel} exists but is not declared in [[boot.records]] (name = "{CI_RECORD_NAME}") — '
            f"an undeclared record is unhashed and invisible to record discovery; run scripts/boot-record-hash --refresh"
        )
    elif declared[CI_RECORD_NAME] != computed:
        check.fail(
            f'[[boot.records]] sha256 for "{CI_RECORD_NAME}" does not match the record\'s content '
            f"(declared {declared[CI_RECORD_NAME][:12]}…, computed {computed[:12]}…) — a stale declaration reads as "
            f"verified; run scripts/boot-record-hash --refresh"
        )
    else:
        check.info(f"{record_rel} declared in [[boot.records]] with a matching sha256")

    _check_ci_record_content(record_path, slug, package_root, check, plugin_deps)
    result.checks.append(check)


def _is_release_tag(rev: object) -> bool:
    """True when *rev* is already a canonical release tag (``v1.2.3``, optional pre-release/build)."""
    from tap.plugin_release import PluginReleaseError, normalize_tag

    if not isinstance(rev, str):
        return False
    try:
        return normalize_tag(rev) == rev
    except PluginReleaseError:
        return False


#: A plugin slug as a package name (`tap_plugin.<slug>`): one path component, no `..`, never absolute.
_PACKAGE_SLUG = re.compile(r"[a-z][a-z0-9_]*")


def _check_ci_record_content(
    record_path: Path, slug: str, package_root: Path, check: CheckResult, plugin_deps: Any
) -> None:
    """The content rules a `ci` record is held to (req-boot-bootstrap-ci-record-3, -5, shape rules 4-5)."""
    import json

    try:
        data = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        check.fail(f"{record_path.name} is not readable JSON: {exc}")
        return
    if not isinstance(data, dict):
        check.fail(f"{record_path.name} must be a JSON object")
        return

    if not str(data.get("description") or "").strip():
        check.warn(f"{record_path.name} has no description — say what the stack is and what it deliberately excludes")

    if data.get("required_secrets"):
        check.fail(
            f"{record_path.name} declares required_secrets — a CI record is credential-free so a fork can run it "
            f"(req-boot-bootstrap-ci-record-5)"
        )

    plugins = ((data.get("install") or {}).get("plugins") or []) if isinstance(data.get("install"), dict) else []
    installed: set[str] = set()
    for entry in plugins:
        if not isinstance(entry, dict):
            continue
        entry_slug = str(entry.get("slug") or "")
        if entry.get("enabled", True):
            installed.add(entry_slug)
        raw_source = entry.get("source")
        source: dict[str, Any] = raw_source if isinstance(raw_source, dict) else {}
        if source.get("credential"):
            check.fail(
                f"{record_path.name}: install entry '{entry_slug}' names a source credential — a CI record is "
                f"credential-free (req-boot-bootstrap-ci-record-5)"
            )
        # A git source pins the readable tag AND the commit it names, as one pair
        # (req-boot-bootstrap-install-commit-pin; 493-D, tap#514).
        # The tag is mutable: retagged upstream, a rev-only pin installs different code with this
        # record unchanged and nothing to notice. Pre-boot already treats a missing commit as a
        # security Flaw, but it handles it `observe_continue` — it reports after the fact, which is
        # the weakest of derive/verify/detect. This refuses it at AUTHORING time, where the author
        # is present and the fix is one command.
        #
        # The self entry is exempt from PRESENCE, never from shape (Q62, tap#199): a record
        # shipped in the tag v<X> names v<X> for itself, and cannot also carry the commit that tag
        # will point at, because that commit is the one containing the record. Every consumer
        # of a `ci` record flips self to the checkout under test (-4), so the pin is not what
        # CI installs. A self `commit` that IS present must still be 40-hex. The exemption covers a
        # release tag only: a branch or any other ref as `rev` has no chicken-and-egg to excuse it.
        is_self = entry_slug == slug
        self_unpinned = source.get("type") == "git" and is_self and "commit" not in source
        if self_unpinned and not _is_release_tag(source.get("rev")):
            check.fail(
                f"{record_path.name}: self entry {entry_slug!r} pins `rev` {source.get('rev')!r} without `commit` — "
                f"self is exempt from `commit` only when `rev` is its release tag (vMAJOR.MINOR.PATCH); pin the tag "
                f"(req-boot-bootstrap-install-commit-pin)"
            )
        elif self_unpinned:
            check.info(
                f"{record_path.name}: self entry {entry_slug!r} pins `rev` {str(source.get('rev'))!r} without "
                f"`commit` — exempt: a record cannot carry the commit of the tag it ships in "
                f"(req-boot-bootstrap-install-commit-pin); consumers flip self to the checkout under test"
            )
        elif source.get("type") == "git" and not is_commit_sha(source.get("commit")):
            has = source.get("commit")
            detail = "no `commit`" if "commit" not in source else f"`commit` is not a 40-hex sha: {has!r}"
            if is_self:
                check.fail(
                    f"{record_path.name}: self entry {entry_slug!r} has {detail} — self is exempt from carrying a "
                    f"commit, not from carrying a well-formed one: delete the key, then scripts/boot-record-hash "
                    f"--refresh (req-boot-bootstrap-install-commit-pin)"
                )
                continue
            # entry_slug and rev are record-controlled. Every display of them is repr() (control
            # characters escaped, so a newline cannot start a counterfeit line), and the command
            # sits alone on its own `Run:` line, shlex.quote()d and complete, pasteable as-is.
            # A value carrying control characters gets no command at all, and neither does a
            # manifest slug that is not a plain package identifier: the slug builds --boot-dir,
            # and quoting stops shell injection but not an absolute path or `..` from pointing
            # the tool somewhere else.
            rev = str(source.get("rev"))
            boot_dir = str(PurePosixPath("tap_plugin", slug, record_path.parent.name))
            message = (
                f"{record_path.name}: install entry {entry_slug!r} pins `rev` {rev!r} with {detail} — a tag is "
                f"mutable, so the pair must be written together by the release tool, never hand-typed: run the "
                f"command below, then again without --dry-run, then scripts/boot-record-hash --refresh"
            )
            if (entry_slug + rev).isprintable() and _PACKAGE_SLUG.fullmatch(slug):
                message += (
                    f"\nRun: python3 -m tap.plugin_release --slug {shlex.quote(entry_slug)} "
                    f"--version {shlex.quote(rev)} --boot-dir {shlex.quote(boot_dir)} --dry-run"
                )
            else:
                message += (
                    " (no command printed: the slug or rev is not safe to put in a command; fix the record by hand)"
                )
            check.fail(message)

    declared = {dep.slug for dep in plugin_deps.read_declared_depends_on(package_root)}
    if slug not in installed:
        check.fail(
            f"{record_path.name} does not install '{slug}' itself — the record pins self and the consumer flips it "
            f"editable (req-boot-bootstrap-ci-record-4)"
        )
    for missing in sorted(declared - installed):
        check.fail(
            f"{record_path.name} does not install declared dependency '{missing}' — the install set is the "
            f"depends_on closure + self (req-boot-bootstrap-ci-record-3)"
        )
    extra = sorted(installed - declared - {slug})
    if extra:
        check.info(
            f"{record_path.name} installs {', '.join(extra)} beyond depends_on + self — assumed transitive "
            f"dependencies; the pre-boot gate verifies the closure at boot (req-boot-bootstrap-ci-record-3)"
        )

    population = data.get("population")
    on_failure = population.get("on_failure") if isinstance(population, dict) else None
    if on_failure != "abort":
        check.fail(
            f'{record_path.name}: population.on_failure must be "abort" (found {on_failure!r}) — a test stack that '
            f"half-boots is a false green"
        )


def _check_plugin_version_form(manifest: Any, result: ValidationResult) -> None:
    """Verify ``plugin_version`` is the bare release number, never a ``v``-prefixed tag.

    Only the git tag carries the ``v`` (``v0.1.0``); every version FIELD in a manifest or boot
    record is the bare number (``0.1.0``). The shape is ``tap.plugin_release.BARE_VERSION_RE``, the
    same pattern the release tool derives its tag from, so what a release writes and what this
    accepts cannot drift. Author time only: a published tag whose manifest still carries a ``v``
    keeps loading, because the manifest parser does not reject it (a boot record pinned to that tag
    must not stop booting); this check stops the next one being cut that way.

    TAP-IMPLEMENTS: req-tap-plugin-validate-version@fdb497b92b51/03cc9bf596d6 (enforcement) — the one
        author-time gate on the manifest's version form: it reads ``BARE_VERSION_RE`` from the release
        tool rather than copying it, so what a release writes and what is accepted cannot drift.
    """
    from tap.plugin_release import BARE_VERSION_RE

    check = CheckResult(id="plugin-version-form", name="plugin_version is a bare release number (no `v` prefix)")
    version = manifest.plugin_version
    if isinstance(version, str) and BARE_VERSION_RE.match(version):
        check.info(f"plugin_version = {version!r}")
    elif isinstance(version, str) and version.startswith("v") and BARE_VERSION_RE.match(version[1:]):
        check.fail(
            f"plugin_version = {version!r} carries the tag's `v` prefix — write {version[1:]!r}: only git tags "
            "are `v`-prefixed, every version field in a manifest is the bare number"
        )
    else:
        check.fail(
            f"plugin_version = {version!r} is not a MAJOR.MINOR.PATCH release number "
            "(optional -pre/+build suffix, no `v` prefix)"
        )
    result.checks.append(check)


def _check_requires_tap(manifest: Any, result: ValidationResult, *, core_version: str | None = None) -> None:
    """Verify the plugin's ``requires_tap`` compatibility floor against this harness core.

    TAP-IMPLEMENTS: req-tap-plugin-validate-compat@53b27ba98006/3423f7ea4e91 (derivation) — the
        requires_tap compatibility-floor check.

    ``req-tap-plugin-extdev-compat-floor`` (the VS Code ``engines.vscode`` model): a plugin
    declares the range of core (``tap``) versions it supports; the pre-boot gate refuses
    a mismatch at standup. This author-time check surfaces the same thing in the
    developer's own cloned-core harness, so the developer sees it before release rather than
    at their users' boot. It fails, under ``--strict`` or not, on the rule boot, plugin CI and
    plugin release apply (``tap.compat_floor.requires_tap_problem``,
    ``req-tap-plugin-extdev-compat-floor-4``): a plugin that declares no ``requires_tap``, a
    range with no single lower bound, or a lower bound below ``COMPAT_FLOOR``. A declared floor
    the harness core does not satisfy fails too. The specifier itself is already validated at
    manifest parse (a malformed value fails the manifest-parse check upstream), so here it is
    either None or well-formed.
    """
    from tap.compat_floor import requires_tap_problem
    from tap.core_version import CoreVersionError, core_satisfies_requires_tap, core_tap_version

    check = CheckResult(id="requires-tap", name="Compatibility floor (requires_tap) is declared and satisfied")

    requires_tap = getattr(manifest, "requires_tap", None)
    problem = requires_tap_problem(requires_tap)
    if requires_tap is None or problem is not None:  # an absent floor always has a problem
        check.fail(f"plugin {problem}")
        result.checks.append(check)
        return

    if core_version is None:
        try:
            core_version = core_tap_version()
        except CoreVersionError as exc:
            check.info(
                f"requires_tap = {requires_tap!r}; harness core version could not be resolved ({exc}) — not verified here"
            )
            result.checks.append(check)
            return

    if core_satisfies_requires_tap(requires_tap, core_version=core_version):
        check.info(f"requires_tap = {requires_tap!r}; satisfied by harness core {core_version}")
    else:
        check.fail(
            f"requires_tap = {requires_tap!r} is NOT satisfied by this harness core {core_version} — "
            f"the plugin would be refused at boot against this core"
        )

    result.checks.append(check)


# ---------------------------------------------------------------------------
# Loads-level checks (requires Django app registry)
# ---------------------------------------------------------------------------


def _run_loads_checks(manifest: Any, result: ValidationResult, *, package_root: Path | None = None) -> None:
    """Run loads-level checks: class-path validation via Django imports.

    TAP-IMPLEMENTS: req-tap-plugin-validate-loads@536872f47b7b/c57070321b39 (derivation) — the
        loads level's import-and-contract checks.
    """
    _check_model_classes(manifest, result)
    _check_model_icons(manifest, result)
    _check_editor_classes(manifest, result)
    _check_search_callables(manifest, result)
    _check_falsifier_classes(manifest, result)
    _check_falsifier_coverage(manifest, result)
    _check_history_opt_outs(manifest, result)
    _check_history_fields(manifest, result)
    _check_reserved_prefix(manifest, result)
    _check_run_minted(manifest, result)
    _check_event_time_declarations(manifest, result)
    _check_collector_versions(manifest, result, package_root=package_root)
    _check_edge_event_time(manifest, result)
    _check_model_version_records(manifest, result)


def _check_model_version_records(manifest: Any, result: ValidationResult) -> None:
    """Each type's definition is in step with the version record the plugin commits
    (req-grid-entity-model-version rules 5 and 7).

    The record is ``<slug>.model_versions.json`` at the plugin's root, in the plugin's own repository:
    the plugin's author is the one who raises a version, and this check is where a forgotten
    raise is caught before the plugin ships. Where a type has entries, a definition that changed
    at an unchanged version fails, an edited earlier entry fails, and a declared version with no
    entry fails.

    Staged for a type with no entry at all. Every plugin starts without a record, so until the
    fleet has recorded its types that is reported and the check passes; with
    ``TAP_REQUIRE_MODEL_VERSION_RECORD=1`` it fails. The report is carried at INFO severity,
    worded as a warning, for the reason ``event-time-declarations`` gives: ``--strict`` promotes
    a warning to a failure and every plugin repository's CI runs ``--strict``.
    """
    import os

    from tap_grid.model_definition import (
        REQUIRE_RECORD_ENV,
        entries_for,
        link_problems,
        load_record,
        plugin_states,
        record_file_name,
        type_problems,
        unrecorded,
    )

    if not (manifest.models or manifest.edges):
        return
    record_file = record_file_name(manifest.slug)
    check = CheckResult(
        id="model-version-records", name="Type definitions are in step with the committed version record"
    )
    path = manifest.plugin_root / record_file
    try:
        record = load_record(path)
        states = plugin_states(manifest)
    except Exception as exc:  # noqa: BLE001 — a record or a definition that cannot be read is reported, not raised
        check.fail(f"the version record could not be checked: {exc}", path=record_file)
        result.checks.append(check)
        return
    for state in states:
        for problem in type_problems(state, entries_for(record, state)):
            check.fail(problem, path=record_file)
        # Rules 15 and 16: a version after the type's floor with no link fails, recorded or not, and a
        # step between two recorded versions declares what it costs.
        for problem in link_problems(state, entries_for(record, state)):
            check.fail(problem, path=record_file)
    missing = unrecorded(states, record)
    required = os.environ.get(REQUIRE_RECORD_ENV, "") == "1"
    if missing:
        names = ", ".join(sorted(state.slug for state in missing))
        text = (
            f"{len(missing)} of {len(states)} type(s) have no entry in {record_file}: {names}. Record them "
            f"with `manage.py model_versions --record --app {manifest.slug}` and commit the file, so a "
            "definition that changes without its version is caught"
        )
        if required:
            check.fail(text, path=record_file)
        else:
            check.info(f"WARNING (not yet a failure; {REQUIRE_RECORD_ENV}=1 makes it one): {text}", path=record_file)
    elif check.status == "pass":
        check.info(f"{len(states)} type(s) match the entry recorded for their declared version")
    check.details = {"unrecorded": sorted(state.slug for state in missing), "required": required}
    result.checks.append(check)


def _check_edge_event_time(manifest: Any, result: ValidationResult) -> None:
    """An edge type's ``event_time`` names keys its own ``property_schema`` defines (req-grid-entity-event-time rule 20).

    Declaring is optional and absence is not reported. A declaration that is present and names a
    key the schema does not define fails: it would register and leave every edge of the type
    with no event time, with nothing to say so.
    """
    declared = [edge for edge in (manifest.edges or []) if getattr(edge, "event_time", None) is not None]
    if not declared:
        return

    from tap_grid.event_time import edge_declaration_problems

    check = CheckResult(id="edge-event-time", name="Edge event-time declarations name defined properties")
    for edge in declared:
        for problem in edge_declaration_problems(edge.event_time, edge.property_schema):
            check.fail(f"{edge.slug}: {problem}", path=edge.file_path)
    if check.status == "pass":
        check.info(f"{len(declared)} edge type(s) declare an event time on properties their schema defines")
    result.checks.append(check)


REQUIRE_COLLECTOR_VERSION_ENV = "TAP_REQUIRE_COLLECTOR_VERSION"


def _package_declares_collectors(package_root: Path | None) -> bool:
    """True when the plugin's own code (not its tests) names a collector: ``CollectorBase`` or ``register_collector``.

    This tells "the plugin has no collectors" (pass) from "it has collectors, but none reached the registry
    at validation time" (fail under the switch). It reads the source the plugin ships, never the registry.
    """
    if package_root is None or not package_root.is_dir():
        return False
    for path in package_root.rglob("*.py"):
        parts = set(path.relative_to(package_root).parts)
        if "tests" in parts or path.name.startswith("test_"):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "CollectorBase" in text or "register_collector" in text:
            return True
    return False


def _check_collector_versions(manifest: Any, result: ValidationResult, *, package_root: Path | None = None) -> None:
    """Every registered collector of this plugin declares COLLECTOR_VERSION in its own body (req-tap-cares-collector-version rule 1).

    The spec's rule 1 (req-tap-cares-collector-version-1): a missing or inherited constant is an info note,
    and it fails under ``TAP_REQUIRE_COLLECTOR_VERSION=1``. A present but malformed constant fails in both modes.

    TEMPORARY SOFTENING of the spec, decided by George (Q91 a). The spec says a registered class with no
    COLLECTOR_VERSION in its own body fails validation. Until the collector sweep (Issue# 1289 - tap) has
    reached every plugin, a missing or inherited constant is reported at INFO severity, worded as a
    warning, and the check passes; ``--strict`` would otherwise fail every plugin repository on the day
    this lands. Making it a failure is a separate decision by George, after the sweep.

    A constant that is present but is not an integer of 1 or more fails now: it is a mistake in
    something the author wrote, not something not yet written.
    """
    import os

    from tap_cares.registry import collector_registry

    required = os.environ.get(REQUIRE_COLLECTOR_VERSION_ENV, "") == "1"
    check = CheckResult(id="collector-versions", name="Collectors declare COLLECTOR_VERSION in their own body")
    collectors = collector_registry.all().get(manifest.slug, {})
    undeclared: list[str] = []
    for key, cls in sorted(collectors.items()):
        if "COLLECTOR_VERSION" not in cls.__dict__:
            undeclared.append(key)
            text = (
                f"{key} declares no COLLECTOR_VERSION in its own class body: state the authored version as a "
                "positive integer"
            )
            path = f"{cls.__module__}.{cls.__qualname__}"
            if required:
                check.fail(text, path=path)
            else:
                check.info(
                    f"WARNING (not yet a failure; TAP_REQUIRE_COLLECTOR_VERSION=1 makes it one; Issue# 1289 - tap): {text}",
                    path=path,
                )
            continue
        value = cls.__dict__["COLLECTOR_VERSION"]
        if not (isinstance(value, int) and not isinstance(value, bool) and value >= 1):
            check.fail(f"{key}: COLLECTOR_VERSION is {value!r}; it must be an integer of 1 or more")
    if not collectors:
        if _package_declares_collectors(package_root):
            # The plugin has collectors, but none reached the registry: nothing was inspected, and under the switch
            # that is a failure, not a pass.
            text = (
                "This plugin's code declares collectors, but none are registered when validation runs, so none "
                f"were inspected for COLLECTOR_VERSION ({REQUIRE_COLLECTOR_VERSION_ENV}=1 makes this a failure)"
            )
            if required:
                check.fail(text)
            else:
                check.info(text)
        else:
            check.info("This plugin declares no collectors, so there is no COLLECTOR_VERSION to check")
    elif not undeclared and check.status == "pass":
        check.info("Every collector declares COLLECTOR_VERSION in its own class body")
    check.details = {"undeclared": undeclared, "required": required}
    result.checks.append(check)


def _check_event_time_declarations(manifest: Any, result: ValidationResult) -> None:
    """Every node model declares its event time or says it has none (req-grid-entity-event-time rule 1).

    Staged. Until the collector sweep has reached every plugin (Issue# 1289 - tap), a model that
    does neither is reported and the check passes; with ``TAP_REQUIRE_EVENT_TIME_DECLARATION=1``
    it fails. The report is carried at INFO severity, worded as a warning: ``--strict`` promotes
    a warning-severity message to a failure (req-tap-plugin-validate-strict) and every plugin
    repository's CI runs ``--strict``, so a true warning would fail the fleet on the day this
    lands, which is the outcome the staging exists to avoid.

    A declaration that is present and wrong (an unknown field, a field that holds neither a date
    nor text) fails now: it is a mistake in something the author wrote, not something not yet written.
    """
    if not manifest.models:
        return

    from django.utils.module_loading import import_string

    from tap_grid.event_time import REQUIRE_DECLARATION_ENV, declaration_problems, declaration_required

    check = CheckResult(id="event-time-declarations", name="Node models declare an event time or say they have none")
    required = declaration_required()
    undeclared: list[str] = []
    for entry in manifest.models:
        cls = _import_or_none(import_string, entry.class_path)
        if cls is None:
            continue
        try:
            problems = declaration_problems(cls)
        except Exception as exc:  # noqa: BLE001 — a model that cannot be inspected is reported, not raised
            check.fail(f"{entry.slug}: EVENT_TIME could not be read: {exc}", path=entry.class_path)
            continue
        for problem in problems:
            check.fail(f"{entry.slug}: {problem}", path=entry.class_path)
        if getattr(cls, "EVENT_TIME", None) is None:
            undeclared.append(entry.slug)
            text = (
                f"{entry.slug} declares no EVENT_TIME: state a Moment or an Interval naming the "
                "field that says when the thing happened in the world, or NO_EVENT_TIME"
            )
            if required:
                check.fail(text, path=entry.class_path)
            else:
                check.info(
                    f"WARNING (not yet a failure; {REQUIRE_DECLARATION_ENV}=1 makes it one): {text}",
                    path=entry.class_path,
                )
    if not undeclared and check.status == "pass":
        check.info("Every node model declares its event time or states that it has none")
    check.details = {"undeclared": undeclared, "required": required}
    result.checks.append(check)


def _check_history_fields(manifest: Any, result: ValidationResult) -> None:
    """Every field of the plugin's node types reaches its history model (req-grid-history-fields-3).

    A failure, not a warning: a field whose name the history model uses itself is never
    recorded in history, with no other error anywhere (Issue# 1743 - tap). It compares the built
    classes (``tap_grid.history.history_field_problems``); a class that does not import is
    ``model-classes``' failure, not this check's.
    """
    if not manifest.models:
        return

    from django.utils.module_loading import import_string

    from tap_grid.history import history_field_problems

    check = CheckResult(id="history-fields", name="Every model field is recorded in history")
    classes = [cls for entry in manifest.models if (cls := _import_or_none(import_string, entry.class_path)) is not None]
    problems = history_field_problems(classes)
    for problem in problems:
        check.fail(str(problem) + ": rename the field; the history model defines that name itself")
    if not problems:
        check.info("Every field of every node type that keeps history reaches its history model")
    check.details = {"problems": [str(p) for p in problems]}
    result.checks.append(check)


def _check_reserved_prefix(manifest: Any, result: ValidationResult) -> None:
    """No type of the plugin carries a ``tap_`` field core does not supply (req-grid-node-reserved-prefix-5).

    A failure: boot refuses the same model (``tap_grid.E008``). It calls the one checker boot calls
    (``tap_grid.reserved_prefix.problems``) on the plugin's own classes; a class that does not
    import is ``model-classes``' failure, not this check's.
    """
    if not manifest.models:
        return

    from django.utils.module_loading import import_string

    from tap_grid.reserved_prefix import problems

    check = CheckResult(id="reserved-prefix", name="No field uses the reserved tap_ prefix")
    classes = [cls for entry in manifest.models if (cls := _import_or_none(import_string, entry.class_path)) is not None]
    found = problems(classes)
    for problem in found:
        check.fail(str(problem))
    if not found:
        check.info("No type carries a tap_ field that core does not supply")
    check.details = {"problems": [str(p) for p in found]}
    result.checks.append(check)


def _check_run_minted(manifest: Any, result: ValidationResult) -> None:
    """Every `RunMinted` type of the plugin keys on the stamp and keeps the mixin's field (req-tap-cares-run-id-5).

    A failure: boot refuses the same model (``tap_cares.E003``). It calls the one checker boot
    calls (``tap_cares.runs.run_minted_problems``) on the plugin's own classes; a class that does
    not import is ``model-classes``' failure, not this check's. A plugin with no such type gets
    no check row.
    """
    if not manifest.models:
        return

    from django.utils.module_loading import import_string

    from tap_cares.runs import is_run_minted, run_minted_problems

    classes = [cls for entry in manifest.models if (cls := _import_or_none(import_string, entry.class_path)) is not None]
    minted = [cls for cls in classes if is_run_minted(cls)]
    if not minted:
        return
    check = CheckResult(id="run-minted", name="Every run-minted type keys on tap_run_id")
    found = [problem for cls in minted for problem in run_minted_problems(cls)]
    for problem in found:
        check.fail(problem)
    if not found:
        check.info(f"{len(minted)} run-minted type(s) list tap_run_id in NATURAL_KEY and keep the mixin's field")
    check.details = {"problems": found, "run_minted": sorted(f"{c.__module__}.{c.__qualname__}" for c in minted)}
    result.checks.append(check)


def _check_history_opt_outs(manifest: Any, result: ValidationResult) -> None:
    """List the plugin's node types that declare ``TRACK_HISTORY = False`` (req-grid-history-optout-10).

    INFO only, never a warning: opting out is the plugin owner's decision, and conformance runs
    ``--strict``, which would turn a warning into a failure. The listing makes the decision
    visible where the plugin is reviewed. It reads the class attribute, the declaration's only
    home; a class that does not import is ``model-classes``' failure, not this check's.
    """
    if not manifest.models:
        return

    check = CheckResult(id="history-opt-outs", name="Node types that keep no change history")

    from django.utils.module_loading import import_string

    opted_out: list[str] = []
    for entry in manifest.models:
        cls = _import_or_none(import_string, entry.class_path)
        if cls is not None and getattr(cls, "TRACK_HISTORY", True) is False:
            opted_out.append(entry.slug)
            check.info(
                f"{entry.slug} declares TRACK_HISTORY = False: no Historical model or table; "
                "the spine and batch record still say who changed it and when, not what it was before",
                path=entry.class_path,
            )
    if not opted_out:
        check.info("Every node type keeps change history (none declares TRACK_HISTORY = False)")
    check.details = {"opted_out": opted_out}
    result.checks.append(check)


def _check_model_classes(manifest: Any, result: ValidationResult) -> None:
    if not manifest.models:
        return

    check = CheckResult(id="model-classes", name="Model classes import and validate")

    from django.utils.module_loading import import_string

    for entry in manifest.models:
        try:
            cls = import_string(entry.class_path)
        except ImportError as exc:
            check.fail(
                f"Cannot import '{entry.class_path}': {exc}",
                path=entry.class_path,
            )
            continue
        except Exception as exc:
            check.fail(
                f"'{entry.class_path}' raised {type(exc).__name__}: {exc}",
                path=entry.class_path,
            )
            continue

        entity_type = getattr(cls, "ENTITY_TYPE", None)
        if entity_type != entry.slug:
            check.fail(
                f"'{entry.class_path}' ENTITY_TYPE='{entity_type}' does not match manifest slug='{entry.slug}'",
                path=entry.class_path,
            )
            continue

        check.info(f"Model {entry.slug}: {entry.class_path}")

    result.checks.append(check)


def _check_model_icons(manifest: Any, result: ValidationResult) -> None:
    """Validate that models with ENTITY_ICON have valid keys and existing SVG files."""
    if not manifest.models:
        return

    check = CheckResult(id="model-icons", name="Model icons exist")

    from django.contrib.staticfiles import finders
    from django.utils.module_loading import import_string

    from tap_grid.icon import validate_icon_key

    seen_keys: set[str] = set()

    for entry in manifest.models:
        try:
            cls = import_string(entry.class_path)
        except Exception:
            continue  # already reported by model-classes check

        icon_key = getattr(cls, "ENTITY_ICON", "")
        if not icon_key:
            continue

        # Deduplicate — multiple models may share an icon key
        if icon_key in seen_keys:
            continue
        seen_keys.add(icon_key)

        if not validate_icon_key(icon_key):
            check.fail(
                f"'{entry.slug}' ENTITY_ICON='{icon_key}' is not valid kebab-case",
                path=entry.class_path,
            )
            continue

        static_path = f"{manifest.slug}/icons/{icon_key}.svg"
        if finders.find(static_path):
            check.info(f"Icon '{icon_key}': {static_path}")
        else:
            check.fail(
                f"Icon '{icon_key}' SVG not found at {static_path}",
                path=static_path,
            )

    if not seen_keys:
        check.info("No models declare ENTITY_ICON")

    result.checks.append(check)


def _check_editor_classes(manifest: Any, result: ValidationResult) -> None:
    if not manifest.editors:
        return

    check = CheckResult(id="editor-classes", name="Editor classes import and validate")

    from django.utils.module_loading import import_string

    from tap_web.editor import EditorDescriptor

    for entry in manifest.editors:
        try:
            cls = import_string(entry.class_path)
            instance = cls()
        except ImportError as exc:
            check.fail(f"Cannot import '{entry.class_path}': {exc}", path=entry.class_path)
            continue
        except Exception as exc:
            check.fail(f"Cannot instantiate '{entry.class_path}': {exc}", path=entry.class_path)
            continue

        if not isinstance(instance, EditorDescriptor):
            check.fail(
                f"'{entry.class_path}' is not an EditorDescriptor subclass",
                path=entry.class_path,
            )
            continue

        if instance.entity_type != entry.entity_type:
            check.fail(
                f"'{entry.class_path}' entity_type='{instance.entity_type}' "
                f"does not match manifest key='{entry.entity_type}'",
                path=entry.class_path,
            )
            continue

        check.info(f"Editor {entry.entity_type}: {entry.class_path}")

    result.checks.append(check)


def _check_falsifier_classes(manifest: Any, result: ValidationResult) -> None:
    """Every ``[falsifiers]`` row imports and is a ``tap_grid.falsifiers.Falsifier`` subclass."""
    if not manifest.falsifiers:
        return

    check = CheckResult(id="falsifier-classes", name="Falsifier classes import and subclass Falsifier")

    from django.utils.module_loading import import_string

    from tap_grid.falsifiers import Falsifier

    for entry in manifest.falsifiers:
        try:
            cls = import_string(entry.class_path)
        except ImportError as exc:
            check.fail(f"Cannot import '{entry.class_path}': {exc}", path=entry.class_path)
            continue
        except Exception as exc:
            check.fail(f"'{entry.class_path}' raised {type(exc).__name__}: {exc}", path=entry.class_path)
            continue
        if not (isinstance(cls, type) and issubclass(cls, Falsifier)):
            check.fail(f"'{entry.class_path}' is not a tap_grid.falsifiers.Falsifier subclass", path=entry.class_path)
            continue
        check.info(f"Falsifier {entry.entity_type}: {entry.class_path}")

    result.checks.append(check)


def _import_or_none(import_string: Any, class_path: str) -> Any:
    try:
        return import_string(class_path)
    except Exception:  # noqa: BLE001 — the importing check owns the report; here absence is the answer
        return None


def _check_falsifier_coverage(manifest: Any, result: ValidationResult) -> None:
    """Coverage is visible (req-grid-reconcile-falsifier-2): a WARNING per model of a reconcilable
    kind — a declared target of a containment edge one of this plugin's models declares in
    ``CONTAINMENT_EDGES`` — that has no ``[falsifiers]`` row. A ratchet, not a gate; ``--strict``
    promotes it. A containment edge with wildcard targets makes every declared model reconcilable.

    A model that declares ``ENDED_BY`` is ended by its producer or by cascade and never by
    reconcile (req-grid-reconcile-ended-by): the declaration stands in for the row and is
    reported as info. Declaring both is a failure. ``"cascade"`` on a model that no edge
    declared here targets is a WARNING, promoted by ``--strict``: nothing visible here could
    end it, but another plugin may own the container and its edge, which one manifest cannot see.
    """
    if not manifest.models:
        return

    check = CheckResult(id="falsifier-coverage", name="Every reconcilable model declares a falsifier")

    from django.utils.module_loading import import_string

    from tap_grid.models import ended_by_of

    containment: set[str] = set()
    ended_by: dict[str, str] = {}
    for entry in manifest.models:
        cls = _import_or_none(import_string, entry.class_path)  # model-classes already reported a failure
        containment.update(getattr(cls, "CONTAINMENT_EDGES", ()) or ())
        path = ended_by_of(cls)
        if path is not None:
            ended_by[entry.slug] = path

    covered = {f.entity_type for f in manifest.falsifiers}
    for entity_type in sorted(set(ended_by) & covered):
        check.fail(
            f"{entity_type} declares ENDED_BY = {ended_by[entity_type]!r} and a [falsifiers] row: a type is ended "
            "by its producer or by cascade, or it is reconcilable, never both (req-grid-reconcile-ended-by-5)",
            path=entity_type,
        )

    declared = {e.slug: e for e in manifest.edges}
    owned = {m.slug for m in manifest.models}
    _check_cascade_ended_has_a_container(ended_by, containment, declared, check)

    if not containment:
        check.info("No model declares CONTAINMENT_EDGES; falsifier coverage is not applicable")
        result.checks.append(check)
        return

    reconcilable: set[str] = set()
    for edge_type in sorted(containment):
        edge = declared.get(edge_type)
        if edge is None:
            # A core or dependency edge: its targets are not readable here, so every model of
            # this plugin is treated as a possible target — the fail-closed reading, as for a
            # wildcard. A false warning relaxes cheaply; a missed one hides a type that can
            # never be retired.
            check.info(
                f"Containment edge {edge_type} is not declared by this plugin; its targets cannot be read here, "
                "so every declared model is treated as a possible target"
            )
            reconcilable.update(owned)
            continue
        reconcilable.update(owned if edge.targets is None else (set(edge.targets) & owned))

    for entity_type in sorted(reconcilable):
        if entity_type in ended_by:
            check.info(
                f"{entity_type} is ended by {_ENDED_BY_PATHS.get(ended_by[entity_type], ended_by[entity_type])}, "
                "not by reconcile (ENDED_BY); it needs no [falsifiers] row"
            )
        elif entity_type in covered:
            check.info(f"Falsifier declared for {entity_type}")
        else:
            check.warn(
                f"{entity_type} is a containment target and declares no [falsifiers] row: "
                "its candidates are not reconcilable and will never be retired",
                path=entity_type,
            )

    result.checks.append(check)


#: How the coverage check words each ``ENDED_BY`` value.
_ENDED_BY_PATHS = {"producer": "its producer's own write", "cascade": "cascade from its container"}


def _check_cascade_ended_has_a_container(
    ended_by: dict[str, str], containment: set[str], declared: dict[str, Any], check: CheckResult
) -> None:
    """A type declared ``ENDED_BY = "cascade"`` must be reachable by some containment edge.

    Read from what this plugin declares: an edge of this plugin that some model of it names in
    ``CONTAINMENT_EDGES`` and that targets the type (or any type), or any edge this plugin
    declares with the type among its targets, since another plugin's model may be the one that
    names it containment. A type no declared edge targets cannot be shown to have a container
    FROM THIS MANIFEST, so it is warned about, never failed: another plugin may own both the
    containing model and the edge that targets this type, and one manifest cannot prove it does not.
    """
    for entity_type, value in sorted(ended_by.items()):
        if value != "cascade":
            continue
        targeting = [e for e in declared.values() if e.targets is None or entity_type in e.targets]
        own = [e.slug for e in targeting if e.slug in containment]
        if own:
            continue
        if any(edge_type not in declared for edge_type in containment):
            # A core or dependency containment edge: its targets are not readable here, so it
            # may reach this type. Same fail-closed reading as the coverage loop below.
            continue
        if targeting:
            check.info(
                f"{entity_type} declares ENDED_BY = 'cascade' and no model of this plugin contains it; "
                "the container is expected to be another plugin's model"
            )
            continue
        check.warn(
            f"{entity_type} declares ENDED_BY = 'cascade' and no edge this plugin declares targets it: "
            "nothing here contains it, so nothing here could end it. If another plugin's model contains it "
            "there is nothing to do (req-grid-reconcile-ended-by-6)",
            path=entity_type,
        )


def _check_search_callables(manifest: Any, result: ValidationResult) -> None:
    if not manifest.searches:
        return

    check = CheckResult(id="search-callables", name="Search callables import and validate")

    from django.utils.module_loading import import_string

    for entry in manifest.searches:
        try:
            obj = import_string(entry.callable_path)
        except ImportError as exc:
            check.fail(f"Cannot import '{entry.callable_path}': {exc}", path=entry.callable_path)
            continue
        except Exception as exc:
            check.fail(
                f"'{entry.callable_path}' raised {type(exc).__name__}: {exc}",
                path=entry.callable_path,
            )
            continue

        if not callable(obj):
            check.fail(
                f"'{entry.callable_path}' is not callable",
                path=entry.callable_path,
            )
            continue

        check.info(f"Search {entry.runner_key}: {entry.callable_path}")

    result.checks.append(check)


# ---------------------------------------------------------------------------
# Runs-level checks (requires Django + database, uses rollback transaction)
# ---------------------------------------------------------------------------


def _run_runs_checks(manifest: Any, result: ValidationResult) -> None:
    """Run runs-level checks inside a transaction that is always rolled back.

    TAP-IMPLEMENTS: req-tap-plugin-validate-runs@9e8ab4f43fb9/cdbd7c7b0337 (derivation) — the
        runs level's service-layer exercise.
    """
    from django.db import transaction

    from tap_grid.batch import create_batch
    from tap_grid.caller_context import CallerContext

    class _RollbackValidation(Exception):
        """Sentinel to force transaction rollback after validation completes."""

    try:
        with transaction.atomic():
            batch = create_batch(
                source=f"validate_plugin:{manifest.slug}",
                name=f"Plugin validation: {manifest.slug}",
                description=f"Smoke-test batch created by validate_plugin --level runs "
                f"for '{manifest.slug}'. Rolled back on completion.",
            )
            ctx = CallerContext(batch_id=str(batch.entity_id))

            _check_create_nodes(manifest, result, caller_context=ctx)
            _check_create_edges(manifest, result, caller_context=ctx)
            _check_grift_import(manifest, result)

            raise _RollbackValidation()
    except _RollbackValidation:
        pass


def _generate_payload(model_cls: type) -> dict[str, Any]:
    """Auto-generate a minimal valid payload for create_node from FIELD_CRUD_SCHEMA + CREATE_REQUIRED."""
    field_schema: dict[str, dict] = getattr(model_cls, "FIELD_CRUD_SCHEMA", {})
    create_required: list[str] = getattr(model_cls, "CREATE_REQUIRED", [])

    payload: dict[str, Any] = {}
    for field_name in create_required:
        schema = field_schema.get(field_name, {})
        payload[field_name] = _synthetic_value(schema)

    return payload


def _synthetic_value(schema: dict[str, Any]) -> Any:
    """Generate a synthetic value from a JSON Schema type declaration."""
    type_decl = schema.get("type", "string")

    # Handle nullable types like ["string", "null"]
    if isinstance(type_decl, list):
        type_decl = next((t for t in type_decl if t != "null"), "string")

    if type_decl == "string":
        min_length = schema.get("minLength", 1)
        enum = schema.get("enum")
        if enum:
            return enum[0]
        if schema.get("format") == "uuid":
            # A field declared a UUID takes only one: a run-minted type's required `tap_run_id`, for one.
            import uuid

            return str(uuid.uuid4())
        return "t" * max(min_length, 1)
    elif type_decl == "integer":
        return 1
    elif type_decl == "boolean":
        return False
    elif type_decl == "object":
        return {}
    elif type_decl == "array":
        return []
    elif type_decl == "number":
        return 1.0
    else:
        return "test"


def _generate_edge_properties(property_schema: dict[str, Any]) -> dict[str, Any]:
    """Auto-generate edge properties from a property_schema with required fields."""
    properties: dict[str, Any] = {}
    required = property_schema.get("required", [])
    schema_props = property_schema.get("properties", {})

    for field_name in required:
        field_schema = schema_props.get(field_name, {})
        properties[field_name] = _synthetic_value(field_schema)

    return properties


def _check_create_nodes(manifest: Any, result: ValidationResult, *, caller_context: Any = None) -> None:
    if not manifest.models:
        return

    check = CheckResult(id="create-nodes", name="create_node succeeds for declared models")

    from django.utils.module_loading import import_string

    from tap_grid.services import create_node

    for entry in manifest.models:
        try:
            cls = import_string(entry.class_path)
        except ImportError:
            check.fail(f"Cannot import '{entry.class_path}'", path=entry.class_path)
            continue

        payload = _generate_payload(cls)

        try:
            write_result = create_node(entry.slug, payload, caller_context=caller_context)
        except Exception as exc:
            check.fail(
                f"create_node('{entry.slug}') raised: {exc}",
                path=entry.slug,
            )
            continue

        if write_result.success:
            check.info(f"create_node('{entry.slug}') OK")
        else:
            error_msgs = "; ".join(f"{e.field}: {e.message}" if e.field else e.message for e in write_result.errors)
            check.fail(
                f"create_node('{entry.slug}') failed: {error_msgs}",
                path=entry.slug,
            )

    result.checks.append(check)


def _check_create_edges(manifest: Any, result: ValidationResult, *, caller_context: Any = None) -> None:
    if not manifest.edges:
        return

    # Only test edges that have both explicit sources and targets
    testable_edges = [e for e in manifest.edges if e.sources and e.targets]
    if not testable_edges:
        return

    check = CheckResult(id="create-edges", name="create_edge succeeds for constrained edge types")

    from tap_grid.models import Entity
    from tap_grid.registry import get_model_class
    from tap_grid.services import create_edge, create_node, resolve_entity

    # Build a cache of entities we've already created for source/target types
    entity_cache: dict[str, Entity] = {}

    def _ensure_entity(type_slug: str) -> Entity | None:
        if type_slug in entity_cache:
            return entity_cache[type_slug]
        try:
            model_cls = get_model_class(type_slug)
        except KeyError:
            return None
        payload = _generate_payload(model_cls)
        try:
            wr = create_node(type_slug, payload, caller_context=caller_context)
        except Exception:
            return None
        if not wr.success or wr.entity_id is None:
            return None
        entity = resolve_entity(wr.entity_id)
        entity_cache[type_slug] = entity
        return entity

    for edge in testable_edges:
        source_type = edge.sources[0]
        target_type = edge.targets[0]

        source_entity = _ensure_entity(source_type)
        if source_entity is None:
            check.fail(
                f"Cannot create source entity '{source_type}' for edge '{edge.slug}'",
                path=edge.slug,
            )
            continue

        target_entity = _ensure_entity(target_type)
        if target_entity is None:
            check.fail(
                f"Cannot create target entity '{target_type}' for edge '{edge.slug}'",
                path=edge.slug,
            )
            continue

        # Auto-generate edge properties if the edge has a property_schema with required fields
        properties = _generate_edge_properties(edge.property_schema) if edge.property_schema else None

        try:
            create_edge(source_entity, target_entity, edge.slug, properties=properties, caller_context=caller_context)
            check.info(f"create_edge('{source_type}' -> '{target_type}', '{edge.slug}') OK")
        except Exception as exc:
            check.fail(
                f"create_edge('{source_type}' -> '{target_type}', '{edge.slug}') raised: {exc}",
                path=edge.slug,
            )

    result.checks.append(check)


def _check_grift_import(manifest: Any, result: ValidationResult) -> None:
    if not manifest.grift:
        return

    check = CheckResult(id="grift-import", name="GRIFT bundles import successfully")

    import json as json_mod

    try:
        from tap_grid.grift import grift_import
        from tap_grid.seed_scope import plugin_seed_scope
    except ImportError:
        check.fail("tap_grid.grift not available")
        result.checks.append(check)
        return

    # Boot materializes every registered collector's and receiver's node before the first seed step,
    # so a seed may name one by natural key (a run configuration's CONFIGURES edge,
    # req-tap-cares-runconfig-not-configurable-1; the sample receiver's, req-tap-cares-receiver-sample).
    # Do the same here; the runs level rolls it back. The receiver reconcile runs as the shared
    # receiver actor, which it binds itself.
    try:
        from tap_auth.actors import BOOTLOADER, acting_as, get_builtin_actor
        from tap_cares.receivers.nodes import reconcile_receiver_nodes
        from tap_cares.registry import reconcile_collector_nodes
    except ImportError:
        pass
    else:
        with acting_as(get_builtin_actor(BOOTLOADER)):
            reconcile_collector_nodes()
        reconcile_receiver_nodes()

    for entry in manifest.grift:
        grift_path = manifest.plugin_root / entry.path
        try:
            with open(grift_path) as fh:
                document = json_mod.load(fh)
            # The plugin's own bundle, read from its package: its seed (tap_grid.seed_scope).
            with plugin_seed_scope(manifest.slug):
                import_result = grift_import(  # TAP-AUTHZ-COV: validate_plugin CLI conformance dry-run (actor=None); not request-reachable
                    document, dangling_edge_mode="warn", actor=None
                )
        except Exception as exc:
            check.fail(
                f"GRIFT bundle '{entry.name}' import raised: {exc}",
                path=entry.path,
            )
            continue

        if import_result.success:
            counts = import_result.counts
            check.info(f"Bundle '{entry.name}': {counts.nodes_imported} node(s), {counts.edges_imported} edge(s)")
            for w in import_result.warnings:
                check.warn(
                    f"Bundle '{entry.name}' [{w.phase}]: {w.message}",
                    path=entry.path,
                )
        else:
            error_msgs = "; ".join(f"[{e.phase}] {e.path}: {e.message}" for e in import_result.errors)
            check.fail(
                f"Bundle '{entry.name}' import failed: {error_msgs}",
                path=entry.path,
            )

    result.checks.append(check)
