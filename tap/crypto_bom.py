"""Crypto Bill-of-Materials scanner (req-fips-crypto-bom) — the build-time FIPS-provider gate.

Enumerates every cryptographic *provider* actually present in an environment (core's venv + image
binaries, or a single plugin's closure) and classifies each against the curated registry in
`tap.crypto_providers`. A provider with no disposition, or a `MUST_FIX` disposition, fails the gate.

Why a scanner and not just the boot self-check: `tap.fips` proves the *OpenSSL-backed Python* layer
is enforced, but it is blind to a Go binary, a Rust crate on `ring`/`aws-lc-rs`, or a `libsodium`
wheel — those carry their own crypto, ignore `OPENSSL_CONF`, and would silently run non-FIPS crypto
with no error (doc-fips-assessment-record.md L17). This detects them by fingerprinting the real ELF
artifacts, so a dependency or binary that leaks a non-validated provider is caught at build time.

Positioned for plugins: `scan()` takes explicit roots, so per-plugin conformance can scan a single
plugin's isolated closure — plugins run in the same image/process, so a plugin leak defeats a
FIPS-capable core. The core gate (`core_report()`) scans whatever the stack installed (in CI, core + the
fixture plugins); each plugin's own closure is scanned by its conformance check in its own repository.

Anti-fail-open (doc L2/L12): the scan is only trustworthy if it actually read binaries. `core_report()`
records what it detected, and the gate test asserts the known-present validated providers were seen —
so an empty scan (wrong root, unreadable files) fails loudly instead of reporting a false all-clear.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import importlib.metadata as importlib_metadata
import json
import os
import re
import sys
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from tap.boot_naming import profile_path
from tap.crypto_providers import (
    DISPOSITIONS,
    FIPS_OPT_OUT,
    FIPS_OPT_OUTS,
    JVM_ARTIFACT_SUFFIXES,
    JVM_EXECUTABLES,
    JVM_RUNTIME_FILES,
    KNOWN_JVM_DISTRIBUTIONS,
    KNOWN_NONFIPS_DISTRIBUTIONS,
    KNOWN_WASM_DISTRIBUTIONS,
    NONVALIDATED_CRYPTO_IMPORTS,
    OPTOUT_RID,
    REACHED_OPT_OUT_TRIPWIRES,
    SIGNATURES,
    WASM_RUNTIME_IMPORTS,
    WEAK_DIGEST_CALLS,
    Boundary,
    Disposition,
    Waiver,
    is_optout_propquery,
    system_openssl_boundary,
)
from tap.spec_trace import full_code_hash_of

ELF_MAGIC = b"\x7fELF"
#: Skip reading any single file larger than this (crypto libs are a few MB; a huge blob is not one).
_MAX_READ_BYTES = 96 * 1024 * 1024

# Core-environment defaults (inside the web container). `/bin`→`/usr/bin` (L4), so `/usr/bin` covers both.
_VENV_ROOT = Path("/app/.venv")
_BINARY_ROOTS = (Path("/usr/bin"),)
#: Where a bundled libcrypto/libssl FILE (the psycopg[binary] class) would hide.
_LIBCRYPTO_ROOTS = (Path("/usr/lib"), Path("/app/.venv"))
#: Real (symlink-resolved) directories where the one legitimate system OpenSSL lives (`/lib`→`/usr/lib`).
_SYSTEM_LIB_DIRS = frozenset({"/usr/lib"})


@dataclass(frozen=True)
class Finding:
    """One (artifact, provider) pair and its resolved disposition. `boundary is None` = unclassified.

    `waived` records an OPERATOR waiver (with `waiver_reason`) that excuses an otherwise-failing
    finding in a FIPS deployment. A waived finding is not a failure, but it is still *recorded* — the
    exception is visible with its justification, never silently dropped."""

    artifact: str
    provider: str
    boundary: Boundary | None
    detail: str
    rid: str | None
    waived: bool = False
    waiver_reason: str | None = None

    @property
    def is_failure(self) -> bool:
        # Unclassified (no disposition) or an in-boundary non-validated provider fails the gate —
        # unless an operator has waived it (with a reason).
        if self.waived:
            return False
        return self.boundary is None or self.boundary is Boundary.MUST_FIX


@dataclass
class Report:
    findings: list[Finding] = field(default_factory=list)
    scanned_files: int = 0
    unreadable: list[str] = field(default_factory=list)

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.is_failure]

    @property
    def detected_providers(self) -> set[str]:
        return {f.provider for f in self.findings}


def fingerprint(data: bytes) -> set[str]:
    """Return the set of provider names whose signature (ALL needles) is present in `data`."""
    providers: set[str] = set()
    for sig in SIGNATURES:
        if all(needle in data for needle in sig.needles):
            providers.add(sig.provider)
    return providers


def _read(path: Path) -> bytes | None:
    """Read a file's bytes, or None if it cannot be read (recorded by the caller, never silently
    dropped — an error-suppressing discovery step is the L2 fail-open trap)."""
    try:
        if path.stat().st_size > _MAX_READ_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _iter_native_files(roots: Iterable[Path]) -> Iterator[Path]:
    """Yield each distinct ELF file under the given roots as its resolved (real) path.

    Dedups by real path, so the Wolfi `/bin`→`/usr/bin` and `/lib`→`/usr/lib` symlinks (L4) do not
    double-count a file, and the canonical path is what dispositions match against."""
    seen: set[Path] = set()
    for root in roots:
        if root.is_file():
            candidates: Iterable[Path] = (root,)
        elif root.is_dir():
            candidates = (p for p in root.rglob("*") if p.is_file())
        else:
            continue
        for path in candidates:
            try:
                real = path.resolve()
                if real in seen:
                    continue
                with real.open("rb") as fh:
                    if fh.read(4) == ELF_MAGIC:
                        seen.add(real)
                        yield real
            except OSError:
                continue


def _disposition_for(artifact: str, provider: str) -> Disposition | None:
    """Resolve the disposition for a finding: an fnmatch on the artifact path/name, provider exact
    or '*'. First match wins (registry order)."""
    for d in DISPOSITIONS:
        if (d.provider in (provider, "*")) and fnmatch.fnmatch(artifact, d.artifact):
            return d
    return None


def _classify_artifact(path: Path, providers: set[str]) -> list[Finding]:
    """Turn one artifact's detected providers into findings.

    - `openssl-system` → the DERIVED system-OpenSSL boundary (VALIDATED, or the distinct
      FIPS_MODE_UNVALIDATED_BUILD state, per the pin — unclassified if the pin is unreadable);
    - a non-OpenSSL provider (go/ring/aws-lc/libsodium/…) → a finding that must be dispositioned;
      an undispositioned one is unclassified (boundary None) and fails the gate.
    """
    artifact = str(path)
    findings: list[Finding] = []
    for provider in sorted(providers):
        if provider == "openssl-system":
            boundary, rationale = system_openssl_boundary()
            findings.append(
                Finding(artifact, provider, boundary, f"links system OpenSSL — {rationale}", "req-fips-crypto-bom")
            )
            continue
        disp = _disposition_for(artifact, provider)
        if disp is None:
            findings.append(Finding(artifact, provider, None, "no disposition — an unclassified crypto provider", None))
        elif disp.derived:
            boundary, rationale = system_openssl_boundary()
            findings.append(Finding(artifact, provider, boundary, f"{disp.rationale} → {rationale}", disp.rid))
        else:
            findings.append(Finding(artifact, provider, disp.boundary, disp.rationale, disp.rid))
    return findings


def _libcrypto_findings(roots: Iterable[Path]) -> list[Finding]:
    """A libcrypto/libssl FILE whose real path is outside the system lib dir is a bundled OpenSSL
    (e.g. a wheel shipping its own `libcrypto-<hash>.so.3`) — the psycopg[binary] class, separate-file
    form. Dedups by real path so the `/lib`→`/usr/lib` symlink (L4) is not mistaken for a second copy."""
    findings: list[Finding] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if not (path.name.startswith(("libcrypto", "libssl")) and (".so" in path.name)):
                continue
            try:
                real = path.resolve()
            except OSError:
                continue
            if real in seen or not real.is_file():
                continue
            seen.add(real)
            if str(real.parent) not in _SYSTEM_LIB_DIRS:
                findings.append(
                    Finding(
                        str(real),
                        "openssl-bundled-file",
                        Boundary.MUST_FIX,
                        "a bundled libcrypto/libssl outside the system dir — build the dependency against "
                        "the system OpenSSL instead (L17)",
                        "req-fips-crypto-bom",
                    )
                )
    return findings


def _distribution_findings(dist_names: Iterable[str]) -> list[Finding]:
    """Name-based findings for Python distributions whose crypto byte-fingerprinting cannot reach
    (pure-Python, or an indirect link) — the belt to the fingerprinter's braces."""
    findings: list[Finding] = []
    for raw in dist_names:
        name = raw.lower().replace("_", "-")
        if name in KNOWN_NONFIPS_DISTRIBUTIONS:
            disp = _disposition_for(name, "*")
            if disp is None:
                findings.append(
                    Finding(
                        f"dist:{name}",
                        "python-nonfips-crypto",
                        None,
                        "known non-FIPS crypto distribution, no disposition",
                        None,
                    )
                )
            else:
                findings.append(
                    Finding(f"dist:{name}", "python-nonfips-crypto", disp.boundary, disp.rationale, disp.rid)
                )
    return findings


def _jvm_findings(roots: Iterable[Path], dist_names: Iterable[str]) -> list[Finding]:
    """Fail-closed tripwire: a JVM/Java runtime, executable, artifact, or bridge distribution has
    arrived. Java crypto uses JCA providers (BouncyCastle → BC-FIPS), not OpenSSL, and is invisible to
    the ELF fingerprinter (jars/classes are not ELF), so its arrival must fail the gate loudly rather
    than ship a silent non-FIPS JVM (req-fips-crypto-bom residual (a))."""

    def _tripwire(artifact: str, what: str) -> Finding:
        return Finding(
            artifact,
            "jvm-detected",
            Boundary.MUST_FIX,
            f"a JVM/Java {what} arrived — the crypto-BOM does not yet reason about JVM crypto (JCA "
            "providers / BouncyCastle vs BC-FIPS). Now is the time to build the Java crypto layer, or "
            "remove it.",
            "req-fips-crypto-bom",
        )

    findings: list[Finding] = []
    seen: set[str] = set()
    for root in roots:
        candidates: Iterable[Path] = (root,) if root.is_file() else (root.rglob("*") if root.is_dir() else ())
        for path in candidates:
            name = path.name
            what = None
            if name in JVM_RUNTIME_FILES:
                what = "runtime (libjvm.so)"
            elif name in JVM_EXECUTABLES:
                what = f"executable ({name})"
            elif name.endswith(JVM_ARTIFACT_SUFFIXES):
                what = f"artifact ({name})"
            if what is not None and str(path) not in seen:
                seen.add(str(path))
                findings.append(_tripwire(str(path), what))
    for raw in dist_names:
        dist = raw.lower().replace("_", "-")
        if dist in KNOWN_JVM_DISTRIBUTIONS:
            findings.append(_tripwire(f"dist:{dist}", f"bridge distribution ({dist})"))
    return findings


# Source files whose crypto references are intentional and must NOT be flagged: test code (which
# exercises crypto, including MD5 negative controls) and the FIPS self-check itself (`tap/fips.py`
# deliberately executes MD5 to prove it is refused).


def _skip_source_file(path: Path) -> bool:
    """A test file (basename `test_*.py` or inside a `tests/` package) or the FIPS self-check itself —
    all of which legitimately reference/execute non-approved crypto. Basename-matched so an arbitrary
    scratch/tmp directory that merely happens to be named `test_*` is not mistaken for test code."""
    spath = str(path)
    return path.name.startswith("test_") or "/tests/" in spath or spath.endswith("/tap/fips.py")


def _classify_source_import(artifact: str, module_full: str) -> Finding | None:
    """Classify one import: a WASM runtime, or a non-validated crypto module → a finding; else None.
    `hashlib`/`hmac`/`secrets`/`ssl`/`cryptography`/`psycopg` are absent from the registry, so they
    (correctly) yield no finding — they route through the system OpenSSL."""
    top = module_full.split(".", 1)[0]
    if top in WASM_RUNTIME_IMPORTS or module_full in WASM_RUNTIME_IMPORTS:
        return Finding(
            artifact,
            "wasm-runtime",
            Boundary.MUST_FIX,
            f"imports a WASM runtime ({module_full}) — WASM crypto can execute here and the crypto-BOM "
            "does not yet reason about it (jars/.wasm are opaque). Review + classify, or remove.",
            "req-fips-crypto-bom-source",
        )
    note = NONVALIDATED_CRYPTO_IMPORTS.get(module_full) or NONVALIDATED_CRYPTO_IMPORTS.get(top)
    if note is None:
        return None
    disp = _disposition_for(artifact, f"src:{top}")
    if disp is None:
        return Finding(
            artifact,
            f"src:{top}",
            None,
            f"imports non-validated crypto '{module_full}' — {note}. Route it through the system OpenSSL, "
            "remove it, or (in a plugin) declare [fips] uses-nonvalidated with an operator waiver.",
            None,
        )
    return Finding(artifact, f"src:{top}", disp.boundary, disp.rationale, disp.rid)


def _weak_digest_finding(artifact: str, node: ast.Call) -> Finding | None:
    """Flag a bare non-approved digest for a SECURITY use — `hashlib.md5(...)`, `hashlib.new("md5", ...)`,
    or a bare `md5(...)` — without `usedforsecurity=False`. MD5-for-security hard-fails under FIPS at
    runtime, so this is a latent bomb; the scan catches it at build time (automating F13). SHA-1 is
    FIPS-approved as a hash and is NOT flagged."""
    func = node.func
    digest: str | None = None
    if isinstance(func, ast.Attribute):
        if func.attr in WEAK_DIGEST_CALLS:
            digest = func.attr
        elif (
            func.attr == "new"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in WEAK_DIGEST_CALLS
        ):
            digest = str(node.args[0].value)
    elif isinstance(func, ast.Name) and func.id in WEAK_DIGEST_CALLS:
        digest = func.id
    if digest is None:
        return None
    for kw in node.keywords:
        if kw.arg == "usedforsecurity" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
            return None  # the auditor-recognized non-security signal — permitted
    return Finding(
        f"{artifact}:{node.lineno}",
        f"weak-digest-{digest}",
        Boundary.MUST_FIX,
        f"bare {digest.upper()} for a security use — refused under FIPS at runtime (a latent bomb). Use an "
        "approved digest, or pass usedforsecurity=False if the use is genuinely non-security.",
        "req-fips-crypto-bom-source",
    )


def _tripwire_name(node: ast.AST) -> str | None:
    """The REACHED_OPT_OUT_TRIPWIRES name this node uses, if any: a bare name, an attribute, an
    import alias, or the name spelled as a string (`getattr(requests.auth, "HTTPDigestAuth")`)."""
    if isinstance(node, ast.Name):
        name = node.id
    elif isinstance(node, ast.Attribute):
        name = node.attr
    elif isinstance(node, ast.alias):
        name = node.name.rsplit(".", 1)[-1]
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        name = node.value
    else:
        return None
    return name if name in REACHED_OPT_OUT_TRIPWIRES else None


def _source_findings(roots: Iterable[Path]) -> list[Finding]:
    """AST-scan `.py` source under roots for non-validated crypto imports, WASM-runtime imports, and
    bare weak-digest usage — the Python analog of the ELF fingerprinter (req-fips-crypto-bom-source).
    AST (not grep) so a string literal like `"md5"` in a data table is not mistaken for a call."""
    findings: list[Finding] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        files = (root,) if root.is_file() else root.rglob("*.py")
        for path in files:
            if path.suffix != ".py" or path in seen:
                continue
            seen.add(path)
            if _skip_source_file(path):
                continue
            spath = str(path)
            # The scanner and its registry name the tripwires they look for; neither reaches them.
            is_registry = spath.endswith(("/tap/crypto_bom.py", "/tap/crypto_providers.py"))
            try:
                tree = ast.parse(path.read_bytes())
            except OSError, SyntaxError, ValueError:
                continue  # unparseable (e.g. a py2 file); the ELF/dist layers still cover its package
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        f = _classify_source_import(f"{spath}:{node.lineno}", alias.name)
                        if f is not None:
                            findings.append(f)
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    f = _classify_source_import(f"{spath}:{node.lineno}", node.module)
                    if f is not None:
                        findings.append(f)
                elif isinstance(node, ast.Call):
                    f = _weak_digest_finding(spath, node)
                    if f is not None:
                        findings.append(f)
                tripwire = _tripwire_name(node)
                if tripwire is not None and not is_registry:
                    findings.append(
                        Finding(
                            f"{spath}:{getattr(node, 'lineno', 0)}",
                            f"{FIPS_OPT_OUT}-reached",
                            Boundary.MUST_FIX,
                            f"uses {tripwire}: {REACHED_OPT_OUT_TRIPWIRES[tripwire]}. Remove it, or run this "
                            "plugin outside FIPS mode.",
                            OPTOUT_RID,
                        )
                    )
    return findings


#: Bytes that must appear in a file before it is worth parsing for an opt-out — keeps the dependency
#: scan to the handful of files that can contain one (a full AST parse of site-packages is not cheap).
_OPTOUT_PREFILTER = (b"usedforsecurity", b"fips", b"provider")


def _optout_finding(artifact: str, scope: str, how: str, digest: str) -> tuple[Finding, Disposition | None]:
    """An explicit FIPS opt-out, classified against the reviewed FIPS_OPT_OUTS table (first match).

    A disposition names a file AND the enclosing function (`<path>::<qualname>`), never a whole
    file: a dependency upgrade that adds an opt-out to a different function of an already-reviewed
    file is a new, unclassified finding, not an inherited approval. It also carries the digest of
    the reviewed unit's code (`_OptOutVisitor._unit`): an upgrade that edits a reviewed function,
    even without touching its opt-out, is a new review too."""
    disp = next(
        (d for d in FIPS_OPT_OUTS if fnmatch.fnmatch(scope, d.artifact) or fnmatch.fnmatch(scope, f"*/{d.artifact}")),
        None,
    )
    if disp is None:
        unreviewed = Finding(
            artifact,
            FIPS_OPT_OUT,
            None,
            f"{how} in {scope.rsplit('::', 1)[-1] or '<module>'} — an explicit FIPS opt-out with no reviewed "
            "disposition. With the default provider loaded it can reach ANY algorithm; record why it is not "
            "a security function (tap.crypto_providers.FIPS_OPT_OUTS), or remove it.",
            None,
        )
        return unreviewed, None
    if disp.digest != digest:
        changed = Finding(
            artifact,
            FIPS_OPT_OUT,
            None,
            f"{how} in {disp.artifact}: "
            + (
                f"the reviewed code changed (digest {digest}, reviewed {disp.digest}). "
                if disp.digest
                else f"the entry records no digest of the reviewed code (now {digest}). "
            )
            + "Re-read it and update the entry's digest "
            "(tap.crypto_providers.FIPS_OPT_OUTS), or remove the opt-out.",
            None,
        )
        return changed, None
    return Finding(artifact, FIPS_OPT_OUT, disp.boundary, disp.rationale, disp.rid), disp


def _is_literal_true(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


class _OptOutVisitor(ast.NodeVisitor):
    """Collect opt-outs with the qualified name of the function or class that encloses each one."""

    def __init__(self, spath: str, module: ast.Module) -> None:
        self.spath = spath
        self.module = module
        self.stack: list[str] = []
        self.nodes: list[ast.AST] = []
        self.findings: list[tuple[Finding, Disposition | None]] = []

    def _scoped(self, node: ast.AST) -> None:
        self.stack.append(getattr(node, "name", ""))
        self.nodes.append(node)
        self.generic_visit(node)
        self.nodes.pop()
        self.stack.pop()

    def _unit(self) -> ast.AST:
        """The code a review covers: the outermost function enclosing the opt-out (so a nested
        helper's edit re-arms its parent's review), else the innermost class, else the module."""
        functions = [n for n in self.nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        if functions:
            return functions[0]
        return self.nodes[-1] if self.nodes else self.module

    visit_FunctionDef = _scoped
    visit_AsyncFunctionDef = _scoped
    visit_ClassDef = _scoped

    def _add(self, node: ast.AST, how: str) -> None:
        scope = f"{self.spath}::{'.'.join(self.stack)}"
        artifact = f"{self.spath}:{getattr(node, 'lineno', 0)}"
        self.findings.append(_optout_finding(artifact, scope, how, full_code_hash_of(self._unit())))

    def visit_Call(self, node: ast.Call) -> None:
        for kw in node.keywords:
            # Anything but a literal True: `False`, `0`, `bool(0)`, a variable. A `**mapping` that may
            # carry the key is caught by the string-constant rule below.
            if kw.arg == "usedforsecurity" and not _is_literal_true(kw.value):
                self._add(node, f"usedforsecurity={ast.unparse(kw.value)}")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            if node.value == "usedforsecurity":
                self._add(node, "the 'usedforsecurity' key built dynamically")
            elif is_optout_propquery(node.value):
                self._add(node, f"property query {node.value!r}")


def _optout_findings(roots: Iterable[Path], own_test_roots: Iterable[Path] = ()) -> list[Finding]:
    """Inventory every explicit FIPS opt-out in Python source under `roots` (req-fips-optout-inventory):
    a `usedforsecurity=` argument that is anything but a literal `True`, the `"usedforsecurity"` key
    spelled as a string (a `**{...}` call or `getattr` route), and a string constant that is an
    OpenSSL property query stepping outside `fips=yes` (`-fips`, `fips=no`, `provider=default`).
    Unlike the import/weak-digest scan this one also covers installed THIRD-PARTY source, because a
    dependency's opt-out reaches the same `default` provider TAP's would. Native code is out of reach
    here; the ELF layer covers bundled crypto, and the system libraries TAP loads pass no property
    query of their own.

    Test code is inventoried too, except under `own_test_roots`: TAP's own test suite, which
    exercises opt-outs on purpose and never ships to a serving path. A dependency's or plugin's
    test module is installed beside its code and importable, so it is not exempt."""
    exempt = tuple(Path(r) for r in own_test_roots)
    findings: list[Finding] = []
    classified: list[tuple[Finding, Disposition | None]] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        files = (root,) if root.is_file() else root.rglob("*.py")
        for path in files:
            if path.suffix != ".py" or path in seen:
                continue
            seen.add(path)
            # The scanner and its registry name the keyword and clauses they look for; neither is an opt-out.
            if str(path).endswith(("/tap/fips.py", "/tap/crypto_bom.py", "/tap/crypto_providers.py")):
                continue
            if _skip_source_file(path) and any(path.is_relative_to(r) for r in exempt):
                continue
            spath = str(path)
            try:
                data = path.read_bytes()
            except OSError as exc:
                # Contents unknown, so it cannot be cleared: fail closed (never a silent skip).
                findings.append(
                    Finding(f"{spath}:0", FIPS_OPT_OUT, None, f"unreadable, so not inventoried: {exc}", None)
                )
                continue
            if not any(marker in data.lower() for marker in _OPTOUT_PREFILTER):
                continue
            try:
                tree = ast.parse(data)
            except SyntaxError, ValueError:
                # A candidate this interpreter cannot parse cannot be imported by it either, so its
                # opt-outs never run here. Recorded (visible in the report), not silently skipped.
                findings.append(
                    Finding(
                        f"{spath}:0",
                        FIPS_OPT_OUT,
                        Boundary.UNREACHED,
                        "names an opt-out marker but does not parse under this interpreter, so it cannot be "
                        "imported and its opt-outs cannot run",
                        OPTOUT_RID,
                    )
                )
                continue
            visitor = _OptOutVisitor(spath, tree)
            visitor.visit(tree)
            classified.extend(visitor.findings)
    findings.extend(_over_count_fails(classified))
    return findings


def _over_count_fails(classified: list[tuple[Finding, Disposition | None]]) -> list[Finding]:
    """A reviewed scope holding MORE opt-outs than its disposition's `count` fails every one of them:
    the extra one is unreviewed, and which of them it is cannot be told from the scope alone."""
    seen: dict[int, int] = {}
    for _, disp in classified:
        if disp is not None:
            seen[id(disp)] = seen.get(id(disp), 0) + 1
    out: list[Finding] = []
    for finding, disp in classified:
        reviewed = disp.count if disp is not None else None
        if disp is not None and reviewed is not None and seen[id(disp)] > reviewed:
            finding = replace(
                finding,
                boundary=None,
                detail=f"{seen[id(disp)]} opt-outs in {disp.artifact} where {reviewed} were reviewed — an opt-out "
                "was added inside a reviewed function. Review it and update the entry's count "
                "(tap.crypto_providers.FIPS_OPT_OUTS), or remove it.",
                rid=None,
            )
        out.append(finding)
    return out


def _dependency_source_roots() -> tuple[Path, ...]:
    """Every installed distribution's Python source: the venv's site-packages (which includes the
    plugin namespace; `_optout_findings` de-duplicates files reached twice)."""
    return tuple((_VENV_ROOT / "lib").glob("python*/site-packages"))


def _norm_dist(name: str) -> str:
    """PEP 503 canonical form: lower case, every run of `-`, `_` and `.` collapsed to one `-`."""
    return re.sub(r"[-_.]+", "-", name).lower()


def core_locked_closure(lock: dict[str, Any]) -> set[str]:
    """The distributions TAP itself locks: the `tap` package's dependencies, every one of its
    dependency groups, and the extras those entries ask for, closed transitively over `uv.lock`.
    A plugin, and anything only a plugin pulls in, is not in it (req-fips-optout-inventory-6).

    Every reading errs wide: a name locked more than once (a resolver fork) contributes the union
    of all its records, and both spellings of the group table are read. A reference to a package
    the lock does not hold raises, so the caller widens the scan to every installed distribution
    rather than treating the unknown package as a leaf, and so does a `tap` that locks nothing."""
    packages: dict[str, list[dict[str, Any]]] = {}
    for record in lock.get("package", []):
        packages.setdefault(_norm_dist(record["name"]), []).append(record)
    if "tap" not in packages:
        raise ValueError("uv.lock has no `tap` package")
    pending: list[dict[str, Any]] = []
    for tap in packages["tap"]:
        pending.extend(tap.get("dependencies", []))
        for key in ("dev-dependencies", "dependency-groups"):
            for group in tap.get(key, {}).values():
                pending.extend(group)
    closure: set[str] = set()
    expanded: set[tuple[str, str]] = set()
    while pending:
        entry = pending.pop()
        name = _norm_dist(entry["name"])
        if name not in packages:
            raise ValueError(f"uv.lock references {name!r} but locks no such package")
        if name not in closure:
            closure.add(name)
            for record in packages[name]:
                pending.extend(record.get("dependencies", []))
        for extra in entry.get("extra", []):
            if (name, extra) not in expanded:
                expanded.add((name, extra))
                for record in packages[name]:
                    pending.extend(record.get("optional-dependencies", {}).get(extra, []))
    if not closure:
        raise ValueError("uv.lock's `tap` package locks no dependencies")
    return closure


def _core_dependency_source_roots(lock_path: Path = Path("/app/uv.lock")) -> tuple[Path, ...]:
    """The installed Python source of TAP's own locked dependency closure (`core_locked_closure`).

    Opt-outs in a plugin or a plugin-only dependency are not inventoried until a plugin can carry
    its own reviewed exemptions in its own repository; core records nothing about a plugin
    (req-fips-optout-inventory-6). Without a readable lock the scan falls back to every installed
    distribution, so a missing lock widens the inventory and never narrows it."""
    try:
        closure = core_locked_closure(tomllib.loads(lock_path.read_text(encoding="utf-8")))
    except OSError, ValueError, KeyError, tomllib.TOMLDecodeError:
        return _dependency_source_roots()
    roots: list[Path] = []
    for dist in importlib_metadata.distributions():
        name = dist.metadata["Name"]
        if not name or _norm_dist(name) not in closure:
            continue
        if dist.files is None:
            # A locked dependency whose files cannot be listed cannot be scoped: scan everything.
            return _dependency_source_roots()
        for file in dist.files:
            if file.suffix == ".py":
                roots.append(Path(str(dist.locate_file(file))))
    return tuple(roots)


def _wasm_dist_findings(dist_names: Iterable[str]) -> list[Finding]:
    """A WASM-runtime distribution is installed → the same tripwire as an imported runtime."""
    findings: list[Finding] = []
    for raw in dist_names:
        dist = raw.lower().replace("_", "-")
        if dist in KNOWN_WASM_DISTRIBUTIONS:
            findings.append(
                Finding(
                    f"dist:{dist}",
                    "wasm-runtime",
                    Boundary.MUST_FIX,
                    f"a WASM runtime distribution ({dist}) is installed — WASM crypto can execute here and "
                    "the crypto-BOM does not yet reason about it. Review + classify.",
                    "req-fips-crypto-bom-source",
                )
            )
    return findings


def _plugin_source_roots() -> tuple[Path, ...]:
    """The installed plugin namespace packages (`.venv/**/site-packages/tap_plugin/…`) — where a
    git-sourced plugin's Python source lives, for the source scan."""
    return tuple((_VENV_ROOT / "lib").glob("python*/site-packages/tap_plugin"))


def scan(
    native_roots: Iterable[Path],
    dist_names: Iterable[str] = (),
    libcrypto_roots: Iterable[Path] = (),
    jvm_roots: Iterable[Path] = (),
    source_roots: Iterable[Path] = (),
    optout_roots: Iterable[Path] = (),
    optout_own_test_roots: Iterable[Path] = (),
) -> Report:
    """Scan the given roots and distributions, returning a Report. This is the reusable core — the
    same call scans core's environment or a single plugin's closure, only the roots differ."""
    dist_names = list(dist_names)
    report = Report()
    for path in _iter_native_files(native_roots):
        report.scanned_files += 1
        data = _read(path)
        if data is None:
            report.unreadable.append(str(path))
            continue
        providers = fingerprint(data)
        if providers:
            report.findings.extend(_classify_artifact(path, providers))
    report.findings.extend(_libcrypto_findings(libcrypto_roots))
    report.findings.extend(_distribution_findings(dist_names))
    report.findings.extend(_jvm_findings(jvm_roots, dist_names))
    report.findings.extend(_source_findings(source_roots))
    report.findings.extend(_optout_findings(optout_roots, optout_own_test_roots))
    report.findings.extend(_wasm_dist_findings(dist_names))
    return report


def core_report() -> Report:
    """Scan the core web-container environment: the venv's native extensions, the image binaries TAP
    ships/execs, the libcrypto search paths, and TAP + plugin Python SOURCE (imports / weak digests /
    WASM runtimes), over whatever plugins this stack installed."""
    dist_names = [d.metadata["Name"] for d in importlib_metadata.distributions() if d.metadata["Name"]]
    core_src = tuple(p for p in Path("/app").glob("tap*") if p.is_dir())
    return scan(
        native_roots=(_VENV_ROOT, *_BINARY_ROOTS),
        dist_names=dist_names,
        libcrypto_roots=_LIBCRYPTO_ROOTS,
        jvm_roots=(_VENV_ROOT, *_BINARY_ROOTS, *_LIBCRYPTO_ROOTS),
        source_roots=(*core_src, *_plugin_source_roots()),
        optout_roots=(*core_src, *_core_dependency_source_roots()),
        optout_own_test_roots=core_src,
    )


class WaiverError(ValueError):
    """A malformed operator waiver (e.g. a missing/blank reason)."""


def load_waivers(raw: Iterable[object]) -> list[Waiver]:
    """Parse operator `fips_waivers` (from the boot profile) into Waivers, fail-closed.

    Each entry must be `{plugin|artifact, provider?, reason}` with a NON-EMPTY reason — you cannot
    waive a FIPS requirement silently. A blank reason or a non-dict entry is a hard error, not a
    tolerated skip (an ignored waiver would fail-open into an unexplained exception)."""
    waivers: list[Waiver] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise WaiverError(f"fips_waivers[{i}] must be an object, got {type(entry).__name__}")
        artifact = entry.get("artifact") or entry.get("plugin")
        reason = entry.get("reason")
        if not isinstance(artifact, str) or not artifact:
            raise WaiverError(f"fips_waivers[{i}] needs a non-empty 'plugin' or 'artifact' glob")
        if not isinstance(reason, str) or not reason.strip():
            raise WaiverError(
                f"fips_waivers[{i}] ('{artifact}') needs a non-empty 'reason' — a FIPS waiver must be justified"
            )
        provider = entry.get("provider", "*")
        if not isinstance(provider, str):
            raise WaiverError(f"fips_waivers[{i}] 'provider' must be a string")
        waivers.append(Waiver(artifact=artifact, provider=provider, reason=reason.strip()))
    return waivers


def _waiver_matches(waiver: Waiver, finding: Finding) -> bool:
    if waiver.provider not in (finding.provider, "*"):
        return False
    # Match the artifact path OR a plugin-slug fragment of it (a plugin owns files under .../<slug>/…).
    return fnmatch.fnmatch(finding.artifact, waiver.artifact) or f"/{waiver.artifact}/" in f"/{finding.artifact}/"


def apply_waivers(report: Report, waivers: Iterable[Waiver]) -> Report:
    """Return a new Report with every failing finding an operator waiver matches marked waived (with
    its reason). Waived findings stop being failures but remain recorded — the exception stays visible."""
    waivers = list(waivers)
    new_findings: list[Finding] = []
    for f in report.findings:
        if f.is_failure:
            match = next((w for w in waivers if _waiver_matches(w, f)), None)
            if match is not None:
                new_findings.append(replace(f, waived=True, waiver_reason=match.reason))
                continue
        new_findings.append(f)
    return Report(findings=new_findings, scanned_files=report.scanned_files, unreadable=list(report.unreadable))


def scan_plugin(plugin_root: Path, dist_names: Iterable[str] = (), extra_native_roots: Iterable[Path] = ()) -> Report:
    """Scan a SINGLE plugin's shipped artifacts (native files + jars under its root) and declared
    distributions — the per-plugin conformance surface. A plugin is usually pure Python, so this
    catches the cases that matter: a plugin bundling a native `.so`/binary with non-validated crypto,
    a JVM artifact, a declared dependency known to carry non-FIPS crypto, or its own Python source
    importing pure-Python crypto / using a bare weak digest / pulling a WASM runtime (`req-fips-crypto-bom`).

    `extra_native_roots` are the on-disk files of the plugin's declared distributions that ARE
    installed where the scan runs (`installed_distribution_roots`): a dependency's console script or
    native extension is the plugin's crypto too (zizmor's Rust binary, 2026-09-10), and fingerprinting
    it here is the same classifier the boot gate applies — one verdict, not two."""
    root = Path(plugin_root)
    extra = tuple(extra_native_roots)
    return scan(
        native_roots=(root, *extra),
        dist_names=dist_names,
        libcrypto_roots=(root,),
        jvm_roots=(root, *extra),
        source_roots=(root,),
        # No opt-out inventory for a plugin until it can carry its own exemptions
        # (req-fips-optout-inventory-6).
        optout_roots=(),
    )


def installed_distribution_roots(dist_names: Iterable[str]) -> tuple[list[Path], list[str]]:
    """The files of the plugin's declared distributions that are installed HERE — console scripts
    under `bin/`, native extensions under `site-packages` — so per-plugin conformance fingerprints
    the binaries a dependency ships, not only the plugin's own tree.

    Returns `(paths, unobservable)`: a distribution that is not installed where the scan runs cannot
    be read, and is returned BY NAME so the caller reports it as unobservable at authoring time —
    never as clean (three states, never two; `req-fips-crypto-bom-conformance-5`). The boot gate in
    the plugin's own `ci` stack reads the installed artifact."""
    paths: list[Path] = []
    unobservable: list[str] = []
    for raw in dist_names:
        try:
            dist = importlib_metadata.distribution(raw)
        except importlib_metadata.PackageNotFoundError:
            unobservable.append(raw)
            continue
        for rel in dist.files or []:
            try:
                located = Path(str(dist.locate_file(rel)))
            except TypeError, ValueError:
                continue
            if located.is_file():
                paths.append(located)
    return paths, unobservable


@dataclass
class CiVerdict:
    """What the boot gate WOULD say for the plugin's own `ci` stack, derived at authoring time.

    `report` carries the scan findings after the `ci` record's `fips_waivers` (the same
    `apply_waivers` the system gate uses). `declared_unwaived` / `declared_waived` are the providers
    the author DECLARED in `[fips] providers` that the scan could not observe (a dependency's binary
    is not on disk until install): a declared provider is covered only by a waiver naming it (or
    `*`), because its artifact path is unknowable here; the real path is matched by the real gate at
    boot. `unobservable_distributions` names the declared distributions the scan could not read."""

    report: Report
    declared_unwaived: list[str] = field(default_factory=list)
    declared_waived: list[str] = field(default_factory=list)
    unobservable_distributions: list[str] = field(default_factory=list)

    @property
    def unwaived(self) -> list[Finding]:
        return self.report.failures

    @property
    def aborts(self) -> bool:
        """True when the `ci` stack would TAP-ABORT at the crypto-BOM gate (FIPS default-ON)."""
        return bool(self.unwaived or self.declared_unwaived)

    def posture(self) -> dict[str, Any]:
        """The machine-legible posture line: found / waived / declared / unobservable / verdict."""
        found = sorted({f.provider for f in self.report.findings if f.is_failure or f.waived})
        waived = sorted({f.provider for f in self.report.findings if f.waived} | set(self.declared_waived))
        return {
            "found": found,
            "waived": waived,
            "declared_unwaived": sorted(self.declared_unwaived),
            "unobservable": sorted(self.unobservable_distributions),
            "ci_verdict": "abort" if self.aborts else "boots",
        }


def ci_record_verdict(
    report: Report,
    declared_providers: Iterable[str],
    waivers: Iterable[Waiver],
    unobservable_distributions: Iterable[str] = (),
) -> CiVerdict:
    """Derive the boot gate's verdict for the plugin's own `ci` stack from the conformance scan —
    the same classifier and the same waiver matching as `system_fips_gate`, so authoring-time
    conformance and boot-time enforcement cannot disagree (`req-fips-crypto-bom-conformance-4`).

    2026-09-10: zizmor declared `uses-nonvalidated` honestly, conformance passed, and its `ci` stack
    TAP-ABORTed at boot because nothing had checked that the record WAIVED what the manifest declared.
    """
    waivers = list(waivers)
    waived_report = apply_waivers(report, waivers)
    seen = waived_report.detected_providers
    declared_unwaived: list[str] = []
    declared_waived: list[str] = []
    for provider in sorted(set(declared_providers)):
        if provider in seen:
            continue  # observed → judged by the real finding above, artifact path and all
        if any(w.provider in (provider, "*") for w in waivers):
            declared_waived.append(provider)
        else:
            declared_unwaived.append(provider)
    return CiVerdict(waived_report, declared_unwaived, declared_waived, list(unobservable_distributions))


def _fips_mode_on() -> bool:
    """Whether the running image declares FIPS mode (`TAP_FIPS_MODE=1`; see tap.fips)."""
    return os.environ.get("TAP_FIPS_MODE", "0").strip() == "1"


def _profile_waivers(profile_id: str) -> list[Waiver]:
    """Read `fips_waivers` from `boot/<profile_id>.boot.json` (settings-free, like tap.preboot).

    Missing profile / missing section → no waivers (an absent profile is not an error here; the boot
    pipeline validates the profile elsewhere). A malformed `fips_waivers` IS an error (fail-closed)."""
    path = profile_path(Path(__file__).resolve().parent.parent / "boot", profile_id)
    if not path.is_file():
        return []
    with path.open("rb") as fh:
        profile = json.load(fh)
    return load_waivers(profile.get("fips_waivers", []) or [])


class GateSettingError(ValueError):
    """A malformed `fips_system_gate` in the boot profile (fail-closed: the boot refuses)."""


def _profile_gate_setting(profile_id: str) -> dict[str, Any]:
    """The boot profile's `fips_system_gate` object, or `{}` when it declares none (scan on)."""
    path = profile_path(Path(__file__).resolve().parent.parent / "boot", profile_id) if profile_id else None
    if path is None or not path.is_file():
        return {}
    with path.open("rb") as fh:
        setting = json.load(fh).get("fips_system_gate") or {}
    if not isinstance(setting, dict):
        raise GateSettingError("fips_system_gate must be an object")
    return setting


def scan_declined(profile_id: str, *, setting: dict[str, Any] | None = None) -> str | None:
    """The reason the boot record turns the crypto-BOM scan off, or None when the scan runs
    (req-fips-system-gate-opt-out).

    Only the boot record can turn it off, and only with a non-blank reason, the same authority and
    the same rule as `fips_waivers`. The environment can only turn it back on:
    `TAP_FIPS_SYSTEM_GATE=required` runs the scan whatever the record says, and any other value is
    refused, so a typo can never be read as "off". FIPS mode, the provider and the `tap.fips`
    self-check are not this setting's business; they run either way.
    """
    env = os.environ.get("TAP_FIPS_SYSTEM_GATE", "").strip()
    if env not in ("", "required"):
        raise GateSettingError(f"TAP_FIPS_SYSTEM_GATE must be empty or 'required', not {env!r}")
    setting = _profile_gate_setting(profile_id) if setting is None else setting
    mode = setting.get("mode", "on")
    if mode not in ("on", "off"):
        raise GateSettingError(f"fips_system_gate.mode must be 'on' or 'off', not {mode!r}")
    if mode == "on":
        return None
    reason = setting.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise GateSettingError("fips_system_gate.mode 'off' needs a non-blank reason")
    if env == "required":
        return None
    return reason.strip()


def system_fips_gate(profile_id: str) -> tuple[int, Report]:
    """The boot-time GLOBAL FIPS validation (req-fips-crypto-bom): when the system is in FIPS mode,
    every crypto provider in the assembled environment — core AND every installed plugin — must be
    validated, unless an OPERATOR waiver (with a reason) excuses it. Returns (exit_code, report).

    When FIPS mode is off this is a no-op (exit 0, empty report): a non-FIPS deployment may use
    non-FIPS crypto, and we skip the scan cost on every non-FIPS boot."""
    if not _fips_mode_on():
        return 0, Report()
    report = apply_waivers(core_report(), _profile_waivers(profile_id))
    report.findings.append(shipped_provider_finding())
    return (1 if report.failures else 0), report


def shipped_provider_finding() -> Finding:
    """The pin says what we MEANT to ship; the active provider says what is RUNNING (tap#225 is
    why both are asked). The boundary follows the running version (looked up in the CMVP table);
    a pin/active mismatch is RECORDED in the report — code newer than its image, or the reverse
    — not a refusal, because the running provider is the FIPS fact and the lean-boot gate runs
    every branch against the published image by design. Not observable → unclassified (fails)."""
    from tap.fips_pins import PROVIDER_PATH, PinsUnreadable, observed_provider_version, read_pins

    try:
        pins = read_pins()
    except PinsUnreadable as exc:
        return Finding(PROVIDER_PATH, "openssl-fips-provider", None, f"pins NOT OBSERVABLE: {exc}", None)
    observed = observed_provider_version()
    if observed is None:
        return Finding(
            PROVIDER_PATH,
            "openssl-fips-provider",
            None,
            f"active provider version NOT OBSERVABLE (pinned {pins.version}) — cannot confirm what is running",
            None,
        )
    validation = pins.validated.get(observed)
    boundary = Boundary.VALIDATED if validation else Boundary.FIPS_MODE_UNVALIDATED_BUILD
    status = validation.describe() if validation else "not CMVP-validated as shipped (D17)"
    if observed != pins.version:
        return Finding(
            PROVIDER_PATH,
            "openssl-fips-provider",
            boundary,
            f"active provider {observed} ({status}) but the code pins {pins.version} — image and code differ; "
            "the SBOM/README describe the pin, this instance runs the active provider",
            "req-fips-pin-currency",
        )
    return Finding(
        PROVIDER_PATH,
        "openssl-fips-provider",
        boundary,
        f"active provider {observed} matches the pin — {pins.status_clause()}",
        "req-fips-pin-currency",
    )


def format_report(report: Report) -> str:
    """Human/AI-legible one-line-per-finding rendering, worst-first. Waived findings show their reason."""
    order = {
        None: 0,
        Boundary.MUST_FIX: 1,
        Boundary.NON_SECURITY_USE: 2,
        Boundary.UNREACHED: 2,
        Boundary.OUT_OF_BOUNDARY: 3,
        Boundary.FIPS_MODE_UNVALIDATED_BUILD: 4,
        Boundary.VALIDATED: 5,
    }
    lines = [f"crypto-BOM: {report.scanned_files} ELF artifacts scanned, {len(report.findings)} finding(s)"]
    for f in sorted(report.findings, key=lambda f: order.get(f.boundary, 0)):
        if f.waived:
            lines.append(f"  [WAIVED] {f.provider} @ {f.artifact} — operator waiver: {f.waiver_reason}")
            continue
        label = f.boundary.value if f.boundary else "UNCLASSIFIED"
        lines.append(f"  [{label}] {f.provider} @ {f.artifact} — {f.detail}")
    if report.unreadable:
        lines.append(f"  ({len(report.unreadable)} unreadable file(s) skipped)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """CLI. `--gate --profile <id>` runs the boot-time global FIPS validation (fail-closed with a
    TAP-ABORT on an unwaived leak); with no args it prints the core report (report-only).

    `--profile` defaults to `TAP_BOOT_PROFILE`, and to NOTHING (no waivers) when that is
    unset — never to an invented profile id, whose waivers the operator did not choose.
    """
    parser = argparse.ArgumentParser(description="TAP crypto Bill-of-Materials scanner / FIPS-provider gate.")
    parser.add_argument("--gate", action="store_true", help="enforce the system FIPS-provider gate (fail-closed)")
    parser.add_argument(
        "--profile",
        default=os.environ.get("TAP_BOOT_PROFILE") or "",
        help="boot profile id whose fips_waivers apply; omit to gate with NO waivers",
    )
    args = parser.parse_args(argv)

    if not args.gate:
        print(format_report(core_report()))
        return 0

    # No invented default. The old `or "core_dev"` silently applied a DEV profile's
    # waivers to whatever instance was being gated whenever this ran outside the
    # entrypoint (which passes the resolved profile explicitly) — a waiver borrowed
    # from a profile the operator never chose. Absent profile now means NO waivers:
    # the strictest outcome, and loud about why.
    if not args.profile:
        print(
            "crypto-bom: no boot profile given (--profile / TAP_BOOT_PROFILE unset); "
            "gating with NO operator waivers. A legitimately waived provider will fail "
            "here until you name the profile.",
            file=sys.stderr,
        )

    try:
        declined = scan_declined(args.profile) if _fips_mode_on() else None
    except GateSettingError as exc:
        print(f"TAP-ABORT: crypto-bom: {exc} (profile '{args.profile}')", file=sys.stderr)
        return 1
    if declined is not None:
        # Off by the deployer's record, on the record: the reason is printed on every start.
        print(f"==> crypto-BOM scan OFF by boot profile '{args.profile}' (fips_system_gate): {declined}")
        print(
            "==>   FIPS mode and the tap.fips self-check still apply; TAP_FIPS_SYSTEM_GATE=required turns the scan back on."
        )
        return 0

    try:
        code, report = system_fips_gate(args.profile)
    except WaiverError as exc:
        print(f"TAP-ABORT: crypto-bom: malformed fips_waivers in profile '{args.profile}': {exc}", file=sys.stderr)
        return 1
    if code != 0:
        print(format_report(report), file=sys.stderr)
        leaks = ", ".join(f"{f.provider}@{f.artifact}" for f in report.failures)
        print(
            f"TAP-ABORT: crypto-bom: FIPS mode is on but {len(report.failures)} crypto provider(s) are "
            f"non-validated and un-waived: {leaks}. Fix the plugin, or add a justified operator waiver "
            + (
                f"to boot/{args.profile}.boot.json 'fips_waivers'."
                if args.profile
                else "to the boot profile's 'fips_waivers' — and name that profile here via "
                "--profile / TAP_BOOT_PROFILE, since no profile was given, so NO waivers applied."
            ),
            file=sys.stderr,
        )
        return 1
    waived = [f for f in report.findings if f.waived]
    suffix = f" ({len(waived)} operator-waived)" if waived else ""
    print(f"==> crypto-BOM FIPS gate OK: all crypto providers validated or waived{suffix}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
