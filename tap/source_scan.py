"""Shared source-scanning primitives for TAP's static, tree-walking checks.

TAP-IMPLEMENTS: req-tap-tree-scanner-substrate@8b611e0366de/cc649fe87658 (derivation) — the one home of
the parse-driver / decorator / call-name / scope-stack mechanics every tree scanner shares;
a scanner hand-rolling any of the four is the duplication this module exists to end.

Several checks walk the first-party source tree and report findings by file+line:
the log-site token scanner (`tap.logging`), the authz-coverage scanner
(`tap.authz_coverage`), the direct-write scanner, the plugin-dependency scanner
(`tap.plugin_deps`), and — soon — guard discovery. They all need the same two
things: *which roots count as first-party TAP source*, and *a way to name a source
location*. Those primitives lived in `tap.logging` because the log-site scanner was
the first caller; they are not logging-specific and now live here.

Deliberately Django-free: `first_party_source_roots` inspects the filesystem, not
Django's app registry, so a caller can run **before** `django.setup()` — at pytest
collection time, inside a pre-boot gate, or from a bare script.
"""

from __future__ import annotations

import ast
import hashlib
from collections.abc import Callable, Collection, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class CallSite:
    """A source-code location: a file path and a 1-indexed line number.

    The shared currency of the tree-scanners — a finding is "this thing, here".
    Scanners layer their own richer result types on top (e.g. the log-site
    scanner's `WellFormedSite` adds the hex token).

    In the callsite-identity model (`spec-tap-callsite-identity`) this is the
    **location** role — the navigable, freely-drifting part of a finding. It is
    never part of the drift-proof anchor or either derived key.
    """

    path: Path
    lineno: int


@dataclass(frozen=True)
class CallsiteIdentity:
    """A tree-scanner finding's three-role identity (`spec-tap-callsite-identity`).

    Separates the drift-proof structural **anchor** (`path::qualname::construct`,
    never a line number) from the physical **location** (navigation only, drifts)
    and an optional occurrence **discriminator** (present only when an anchor can
    cover more than one physical offense). Two keys compose from these:

    - ``occurrence_key`` — ``anchor`` (+ ``#<discriminator>``): exactly one physical
      offense; the SARIF fingerprint. Computed here.
    - the *baseline key* — the ratchet's entry identity, at remediation-unit
      granularity (anchor for per-function scanners, occurrence_key for per-call
      ones). NOT computed here: it is the ratchet's choice, so it lives on
      ``CallsiteRatchet`` (`req-tap-callsite-identity-remediation-unit`), not on the
      identity.

    The anchor is the single drift-proof *root* both keys derive from; it is not
    itself either key.
    """

    location: CallSite
    anchor: str
    discriminator: str | None = None

    @property
    def occurrence_key(self) -> str:
        """The anchor, plus ``#<discriminator>`` when one is present — one per offense."""
        if self.discriminator is None:
            return self.anchor
        return f"{self.anchor}#{self.discriminator}"


def semantic_hash(*parts: str) -> str:
    """A short, stable digest over **location-free** canonical material.

    The shared discriminator recipe (`req-tap-callsite-identity-discriminator`), so
    the tree-scanners do not each invent their own hash. Callers pass their
    scanner-owned canonical parts — the repo-relative POSIX path, the enclosing
    qualname, the construct kind, `Model.op`, and a positions-stripped
    ``ast.dump(node, include_attributes=False)`` — and **never** a raw line or
    column, which is what keeps the digest drift-proof. Byte-identical constructs
    collide by design; the caller applies an ordinal fallback (see
    `tap.guards.callsite.disambiguate`).
    """
    joined = "\x1f".join(parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def first_party_source_roots(project_root: Path) -> list[Path]:
    """The first-party TAP source roots every tree-scanner walks.

    Returns the `tap_*` app roots (a directory with `apps.py`) plus the in-repo
    plugin roots (a `tap-plugin.toml`-bearing directory under `plugins/<slug>`),
    discovered by **filesystem inspection**.

    Two in-repo plugin layouts are recognized so package-mode migration does not
    silently drop a plugin from a scanner:
      - build-baked / legacy:  `plugins/<slug>/tap-plugin.toml`               → root `plugins/<slug>`
      - package-mode namespace: `plugins/<slug>/tap_plugin/<slug>/tap-plugin.toml` → root that package dir
    (A fully extracted package-mode plugin installed from site-packages is out of the
    in-repo scanners' scope by construction; its scanning moves with its own repo.)

    Independent of Django's runtime app registry — a hard guarantee, not an
    incidental one: callers run this at pytest collection time and inside the
    pre-boot gate, before settings/apps are loaded.
    """
    roots: list[Path] = []
    for child in sorted(project_root.iterdir()):
        if child.is_dir() and child.name.startswith("tap_") and (child / "apps.py").exists():
            roots.append(child)
    plugins_dir = project_root / "plugins"
    if plugins_dir.is_dir():
        for child in sorted(plugins_dir.iterdir()):
            if not child.is_dir():
                continue
            if (child / "tap-plugin.toml").exists():
                roots.append(child)  # legacy flat layout
                continue
            # Package-mode: manifest sits inside the PEP 420 namespace at
            # plugins/<slug>/tap_plugin/<pkg>/tap-plugin.toml (req-tap-plugin-arch-identity-3).
            namespace_dir = child / "tap_plugin"
            if namespace_dir.is_dir():
                roots.extend(sorted(m.parent for m in namespace_dir.glob("*/tap-plugin.toml")))
    return roots


#: Directory names no repo-walking check ever descends into — the one spelling of
#: "not TAP-owned scannable territory", shared by every rglob walker (the secret
#: leak/pattern guards, known-dupes, secrets-root, record-site, the JSON naming
#: scanner) and by `iter_parsed_sources`. Three categories: tool caches / VCS /
#: venv state; vendored third-party trees (`vendor`); and `tap_secrets`, the live
#: off-grid secrets mount (a gitignored symlink to the host store, or a real dir
#: spawn creates when the host store is absent) — never scanned, so no walker can
#: ever surface a secret-store path into output or a committed baseline. This set
#: previously existed as six hand-copied variants that drifted; a name added here
#: is honored by every walker at once.
DEFAULT_EXCLUDE_DIRS: frozenset[str] = frozenset(
    {
        ".claude",
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
        "htmlcov",
        "node_modules",
        "tap_secrets",
        "vendor",
    }
)


def _require_relative(path: Path, predicate: str) -> None:
    """Refuse an absolute path: every component of it is tested, including the checkout's own location.

    An absolute path carries the directories ABOVE the tree being scanned — the checkout
    location, a site-packages prefix — and those are not scannable territory. Testing
    them made a checkout under `.claude/worktrees/`, an installed plugin under `.venv/`,
    or any repo beneath a directory named `tests` exclude every file it contained, and
    each scanner then reported a clean result having read nothing (tap#501). Raising
    turns that silent vacuum into a loud error for the next caller that forgets.
    """
    if path.is_absolute():
        raise ValueError(
            f"{predicate}() needs a path relative to the tree being scanned, got absolute {path}. "
            "Pass path.relative_to(<root>) — directories above the root must never decide scope (tap#501)."
        )


def is_excluded_dir(path: Path, *, extra: frozenset[str] = frozenset()) -> bool:
    """True if any component of `path` is an excluded directory name.

    ``path`` must be relative to the tree being walked (the repo root, or a scan root);
    an absolute path raises — see :func:`_require_relative`.

    ``extra`` is a walker's declared delta beyond :data:`DEFAULT_EXCLUDE_DIRS`
    (e.g. record-site adds build-output dirs) — declared at the call site so a
    divergence is a visible decision, never copy-paste drift.
    """
    _require_relative(path, "is_excluded_dir")
    names = DEFAULT_EXCLUDE_DIRS | extra if extra else DEFAULT_EXCLUDE_DIRS
    return any(part in names for part in path.parts)


def default_out_of_scope(path: Path, *, tests: bool = True, migrations: bool = True) -> bool:
    """The standard "not a production code path" predicate for source scanners.

    - ``tests``: test scaffolding (a ``tests`` dir, ``test_*.py``, ``conftest.py``)
      legitimately exercises what production code may not (factories bind
      credentials, conftest binds an authorized actor).
    - ``migrations``: Django migrations run offline under operator identity — no
      acting user exists to authorize, and direct ORM access there is sanctioned
      by the core rules — so they are out of scope for authz/write/bind scanning.

    A scanner that must diverge passes the keyword explicitly (visible decision)
    or wraps this with its own additions (e.g. direct-write's sanctioned service
    modules); it never restates the predicate.

    ``path`` must be relative to the tree being walked; an absolute path raises, because
    a checkout beneath a directory named ``tests`` or ``migrations`` would otherwise
    classify every file it holds as out of scope (tap#501).
    """
    _require_relative(path, "default_out_of_scope")
    if tests and ("tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"):
        return True
    return migrations and "migrations" in path.parts


# =============================================================================
# Tree-scanner parse substrate — spec-tap-tree-scanner.md
# =============================================================================
# The low-level `ast` mechanics every tree-scanner used to hand-roll: one parse
# driver (was five copy-pasted "for each .py, parse it" loops), one decorator
# resolver (was written twice), one call-name resolver, and one enclosing-scope
# walk (was copy-pasted between scanners). Written once here so a fix to any of
# them is inherited by every scanner (`req-tap-tree-scanner-substrate`). Stdlib
# `ast` only, Django-free, so it runs pre-boot alongside the rest of this module
# (`req-tap-tree-scanner-preboot`).


@dataclass(frozen=True)
class ParsedSource:
    """One first-party source file, read and parsed once by the shared driver.

    ``lines`` is the source split on line boundaries — the 1-indexed material a
    scanner needs to look for an exemption comment on a finding's physical span.
    """

    path: Path
    tree: ast.Module
    source: str

    @property
    def lines(self) -> list[str]:
        return self.source.splitlines()


class EmptyScanRootError(ValueError):
    """A scan root that yields no scannable source — a vacuous walk, refused rather than reported clean."""


def parse_file(path: Path) -> ParsedSource | None:
    """Read + parse one `.py` file, tolerantly. ``None`` when unreadable/unparseable.

    Skips the file (rather than raising) on an OS/decoding error or a syntax
    error — the shared, permissive stance every scanner already took by hand
    (real syntax errors surface at pytest collection / import time elsewhere).
    ``ValueError`` (e.g. source containing a NUL byte) is treated the same as a
    ``SyntaxError`` — the union of what the individual scanners tolerated.
    """
    try:
        source = read_source_text(path)
    except (OSError, UnicodeDecodeError):
        return None
    try:
        tree = ast.parse(source, filename=str(path))
    except (SyntaxError, ValueError):
        return None
    return ParsedSource(path, tree, source)


def _python_paths(root: Path) -> list[tuple[Path, Path]]:
    if not root.is_dir():
        raise EmptyScanRootError(f"scan root {root} does not exist or is not a directory")
    root_name = Path(root.resolve().name)
    found = []
    for path in sorted(root.rglob("*.py")):
        scoped = root_name / path.relative_to(root)
        if not is_excluded_dir(scoped):
            found.append((path, scoped))
    return found


def _walk_python_root(root: Path) -> Iterator[tuple[Path, Path]]:
    """Every in-scope `.py` under one root, sorted, as ``(real path, path scoped from the root)``.

    The one walk behind :func:`iter_parsed_sources`. The listing it returns is itself an
    observation: an active :func:`recording` notes it, so a derivation is keyed on the files
    its own walk found, never on a separate walk that could disagree.
    """
    found = _python_paths(root)
    note_listing("python", root, [path for path, _ in found])
    yield from found


_UNREADABLE = "unreadable"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class ReadRecord:
    """What one derivation observed of the tree: each file's bytes, each path's existence.

    The key a memoised derivation is held under (`req-tap-tree-scanner-memo`). It is recorded by
    the reads the derivation itself makes, through :func:`read_source_bytes` and
    :func:`observe_exists`, so the key is exactly what the parse consumed: never a separate read
    that could disagree with it. A path observed twice with different results marks the record
    ``conflicted``, and a conflicted derivation is not held.
    """

    seen: dict[tuple[str, str], str] = field(default_factory=dict)
    conflicted: bool = False

    def note(self, kind: str, path: Path, value: str) -> None:
        key = (kind, str(path))
        held = self.seen.setdefault(key, value)
        if held != value:
            self.conflicted = True

    def merge(self, other: ReadRecord) -> None:
        for (kind, path), value in other.seen.items():
            self.note(kind, Path(path), value)
        self.conflicted = self.conflicted or other.conflicted

    def still_holds(self) -> bool:
        """True while every recorded observation would be made the same way now (checked unrecorded)."""
        token = _RECORDING.set(())
        try:
            return all(_observe(kind, Path(path)) == value for (kind, path), value in self.seen.items())
        finally:
            _RECORDING.reset(token)


_RECORDING: ContextVar[tuple[ReadRecord, ...]] = ContextVar("tap_source_scan_recording", default=())


@contextmanager
def recording() -> Iterator[ReadRecord]:
    """Record every read made through this module while the block runs (nesting-safe)."""
    record = ReadRecord()
    token = _RECORDING.set((*_RECORDING.get(), record))
    try:
        yield record
    finally:
        _RECORDING.reset(token)


def replay(record: ReadRecord) -> None:
    """Credit a held derivation's observations to any recording that is reusing it."""
    for active in _RECORDING.get():
        active.merge(record)


def _note(kind: str, path: Path, value: str) -> None:
    for active in _RECORDING.get():
        active.note(kind, path, value)


#: How to list each kind of input again, so a held listing can be re-observed on a hit.
_LISTERS: dict[str, Callable[[Path], list[Path]]] = {
    "python": lambda root: [path for path, _ in _python_paths(root)],
}


def register_listing(kind: str, lister: Callable[[Path], list[Path]]) -> None:
    """Name how a listing of ``kind`` is taken again, for :meth:`ReadRecord.still_holds`."""
    _LISTERS[kind] = lister


def note_listing(kind: str, root: Path, paths: Iterable[Path]) -> None:
    """Record the list of inputs a walk of ``root`` found, for any active :func:`recording`."""
    _note(f"listing:{kind}", root, names_fingerprint(paths))


def _observe(kind: str, path: Path) -> str:
    if kind == "exists":
        return "yes" if path.exists() else "no"
    if kind.startswith("listing:"):
        try:
            return names_fingerprint(_LISTERS[kind.removeprefix("listing:")](path))
        except (OSError, ValueError) as error:  # a refusal now differs from the clean listing held
            return f"refused:{type(error).__name__}"
    try:
        return _digest(path.read_bytes())
    except OSError:
        return _UNREADABLE


def read_source_bytes(path: Path) -> bytes:
    """``path.read_bytes()``, recorded for any active :func:`recording`; an ``OSError`` is recorded, then raised."""
    try:
        data = path.read_bytes()
    except OSError:
        _note("bytes", path, _UNREADABLE)
        raise
    _note("bytes", path, _digest(data))
    return data


def read_source_text(path: Path) -> str:
    """The file as ``path.read_text(encoding="utf-8")`` returns it (universal newlines), read once and recorded."""
    text = read_source_bytes(path).decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def observe_exists(path: Path) -> bool:
    """``path.exists()``, recorded for any active :func:`recording`."""
    exists = path.exists()
    _note("exists", path, "yes" if exists else "no")
    return exists


def names_fingerprint(paths: Iterable[Path]) -> str:
    """A digest of the input list itself, so a file added to or removed from a walk changes the key."""
    digest = hashlib.sha256()
    for path in paths:
        name = str(path).encode("utf-8", "surrogateescape")
        digest.update(len(name).to_bytes(8, "big") + name)
    return digest.hexdigest()


def iter_parsed_sources(
    roots: Iterable[Path],
    *,
    skip: Callable[[Path], bool] | None = None,
) -> Iterator[ParsedSource]:
    """Walk `roots`, parse each `.py` once, yield the ones that read+parse.

    TAP-IMPLEMENTS: req-tap-tree-scanner-scope@be18a1757df0/e2f81ef441d6 (derivation) — the one place a scanner's scope is decided:
        from the root down, never from where the tree sits on disk.

    The single parse driver that replaces the five per-scanner loops. Recurses
    each root (`rglob`), always skips :data:`DEFAULT_EXCLUDE_DIRS` (caches,
    vendored trees, the secrets mount), and applies the optional
    `skip(path) -> bool` a scanner uses to drop its own out-of-scope files (test
    files for authz, sanctioned modules for direct-write). Files that fail to read
    or parse are silently dropped via :func:`parse_file`.

    **Scope is decided below the root, never above it** (tap#501). The exclusion test
    and ``skip`` both receive the path *as named from the root down* — the root's own
    directory name, then everything beneath it (``tap_grid/services/x.py``,
    ``github_core/collectors/y.py``). Directories above the root — where the checkout
    lives, or the site-packages prefix of an installed plugin — take no part. The
    yielded :class:`ParsedSource` keeps the real path, so reporting is unchanged.

    **A root that exists but yields no scannable file raises** :class:`EmptyScanRootError`, as does one where
    every examined file failed to read or parse.
    Every scanner built on this driver turns "read nothing" into "found nothing", and a
    clean result from an empty walk is indistinguishable from a real one. A root whose
    files a scanner's own ``skip`` drops is fine — that is the scanner's declared decision.
    """
    for root in roots:
        scannable = examined = parsed_count = 0
        for path, scoped in _walk_python_root(root):
            scannable += 1
            if skip is not None and skip(scoped):
                continue
            examined += 1
            parsed = parse_file(path)
            if parsed is not None:
                parsed_count += 1
                yield parsed
        if scannable == 0:
            raise EmptyScanRootError(
                f"scan root {root} contains no scannable .py file — every scanner reading this walk would report a "
                "clean result having read nothing (tap#501)"
            )
        if examined and not parsed_count:
            # One unparseable file among many is tolerated (it surfaces at import elsewhere); a root where
            # EVERY examined file failed to read or parse is a walk that read nothing, and is refused the same way.
            raise EmptyScanRootError(
                f"scan root {root}: all {examined} examined .py file(s) failed to read or parse — a clean result "
                "from this walk would be vacuous (tap#501)"
            )


def decorator_name(node: ast.expr) -> str | None:
    """Resolve a decorator node to its callable name; ``None`` if not a name.

    Handles ``@x`` (``Name``), ``@x(...)`` (``Call``), and ``@a.b.c`` /
    ``@a.b.c(...)`` (``Attribute``) — returning the final attribute/name in each.
    The single resolver that replaces the two former ``_decorator_name`` copies
    (which returned ``str | None`` and ``str``); ``None`` collapses to "no gate"
    for both call sites just as the empty string did (`req-tap-tree-scanner-substrate`).
    """
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        return target.attr
    if isinstance(target, ast.Name):
        return target.id
    return None


def has_decorator(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
    names: Collection[str],
) -> bool:
    """True if any of `node`'s decorators resolves to a name in `names`."""
    return any(decorator_name(d) in names for d in node.decorator_list)


def call_name(node: ast.Call) -> str | None:
    """The called function's name — ``foo`` from ``foo(...)`` or ``x.foo(...)``."""
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


@dataclass(frozen=True)
class ImportBindings:
    """A file's local-name → dotted-origin map, built from its own ``import`` statements.

    Models pyflakes' per-file ``ImportationFrom`` binding — the recognized cheap
    disambiguation layer for a syntactic scanner. Ruff and Semgrep build exactly this
    file-local binder and *deliberately stop short* of cross-module type inference;
    astroid/CodeQL's global inference is unnecessary when a name's origin is stated in
    the file's own ``import`` line (`req-tap-auth-policy-9-name-resolution`).

    Two deliberate limits, both in the safe direction for a fail-closed caller:

    - **Parse, never import.** It reads the AST, so it runs pre-boot like the rest of
      this module and never executes the target code.
    - **One hop.** It resolves the origin *as this file names it* — ``from a.b import
      C`` → ``a.b.C`` — not the ultimate definition site, so a re-export is followed no
      further. A caller that must survive re-exports matches on an app/package
      *prefix*, not an exact dotted path.

    Names it cannot resolve — star imports, relative imports, names bound by a
    same-module ``class``/``def``, dynamically constructed names — are simply
    **absent**; :meth:`resolve` returns ``None`` and the caller owns the fallback.
    """

    #: local name → dotted origin of the *symbol* (``from a.b import C as D`` → ``{"D": "a.b.C"}``).
    symbols: dict[str, str]
    #: local alias → dotted *module* (``import a.b.c as x`` → ``{"x": "a.b.c"}``; plain ``import a.b`` → ``{"a": "a"}``).
    modules: dict[str, str]

    def resolve(self, node: ast.expr) -> str | None:
        """The dotted origin a ``Name``/``Attribute`` refers to via this file's imports, or ``None``."""
        if isinstance(node, ast.Name):
            return self.symbols.get(node.id)
        if isinstance(node, ast.Attribute):
            base = self._resolve_module(node.value)
            if base is not None:
                return f"{base}.{node.attr}"
        return None

    def _resolve_module(self, node: ast.expr) -> str | None:
        """Walk a dotted ``a.b.c`` module reference back to its imported root, or ``None``."""
        if isinstance(node, ast.Name):
            return self.modules.get(node.id)
        if isinstance(node, ast.Attribute):
            base = self._resolve_module(node.value)
            if base is not None:
                return f"{base}.{node.attr}"
        return None


def build_import_bindings(tree: ast.Module) -> ImportBindings:
    """Build a file's :class:`ImportBindings` from every ``import`` in its tree.

    Walks the whole module (not just the top level) so a function-local or
    ``TYPE_CHECKING``-guarded import is seen too. Absolute imports only: a relative
    import (``level > 0``) is skipped, because resolving it needs the file's package
    path, which this Django-free, parse-only binder deliberately does not take — the
    unresolved name falls through to the caller's fallback.
    """
    symbols: dict[str, str] = {}
    modules: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level != 0 or node.module is None:
                continue  # relative import — left absent (caller falls back)
            for alias in node.names:
                if alias.name == "*":
                    continue  # star import — origin unknown, left absent
                symbols[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    modules[alias.asname] = alias.name  # import a.b.c as x → x → a.b.c
                else:
                    # `import a.b.c` binds the top name `a`; `a.b.c.X` then resolves by
                    # walking attributes from that root, so bind the top package to itself.
                    modules.setdefault(alias.name.split(".", 1)[0], alias.name.split(".", 1)[0])
    return ImportBindings(symbols, modules)


class ScopeStackVisitor(ast.NodeVisitor):
    """`NodeVisitor` base that tracks the enclosing `def`/`class` qualname.

    The single enclosing-scope walk that replaces the copy-pasted per-scanner
    versions (`req-tap-tree-scanner-substrate`). A subclass overrides `visit_Call`
    (or another node) and reads :meth:`current_qualname` for the drift-proof
    ``qualname`` half of a finding's anchor (`spec-tap-callsite-identity`). A
    subclass that needs extra per-scope bookkeeping (e.g. authz's gated-depth)
    overrides the relevant ``visit_*`` and calls ``super().visit_*`` so the stack
    push/pop still happens around its own logic.
    """

    def __init__(self) -> None:
        self.scope_stack: list[str] = []

    def current_qualname(self) -> str:
        return ".".join(self.scope_stack) if self.scope_stack else "<module>"

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope_stack.append(node.name)
        self.generic_visit(node)
        self.scope_stack.pop()


# =============================================================================
# ORM write-shape vocabulary — the one spelling of "what a class-level write
# looks like", shared by the direct-write scanner (`tap.direct_write_coverage`)
# and the credential-bind scanner (`tap_auth.credential_bind_coverage`). The two
# vocabularies drifted apart exactly once (`update_or_create` present in one,
# `aupdate_or_create` in neither) — which is the blind-spot shape this section
# exists to end: a method added here is recognized by every consumer at once.
# Consumers keep their OWN model-resolution (`is_target`): runtime-enumerated
# managed-model index vs the hardcoded WebAuthn pair are genuinely different
# facts and must not merge.
# =============================================================================

#: Manager-level writes: `<Model>.objects.<method>(...)`.
MANAGER_WRITES: frozenset[str] = frozenset(
    {
        "create",
        "acreate",
        "get_or_create",
        "aget_or_create",
        "update_or_create",
        "aupdate_or_create",
        "bulk_create",
        "bulk_update",
        "update",
    }
)
#: Terminal queryset writes: `<Model>.objects.filter(...)....<method>()`.
TERMINAL_WRITES: frozenset[str] = frozenset({"delete", "update", "adelete", "aupdate"})
#: Construct-then-save: `<Model>(...).<method>(...)`.
INSTANCE_SAVES: frozenset[str] = frozenset({"save", "asave"})

_MANAGER_ATTRS = ("objects", "all_objects")


def _write_manager_target[T](node: ast.expr, is_target: Callable[[ast.expr], T | None]) -> T | None:
    """`is_target`'s answer for the model in `<Model>.objects` / `<Model>.all_objects`."""
    if isinstance(node, ast.Attribute) and node.attr in _MANAGER_ATTRS:
        return is_target(node.value)
    return None


def _write_chain_target[T](node: ast.expr, is_target: Callable[[ast.expr], T | None]) -> T | None:
    """`is_target`'s answer if the attr/call chain roots at `<Model>.objects` — so a
    terminal `.delete()`/`.update()` on it is a queryset write to that model."""
    while True:
        found = _write_manager_target(node, is_target)
        if found is not None:
            return found
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            node = node.value
        else:
            return None


def orm_write_target[T](call: ast.Call, *, is_target: Callable[[ast.expr], T | None]) -> tuple[T, str] | None:
    """`(target, op)` if `call` is a statically-resolvable class-level ORM write, else None.

    The three recognized shapes (the write half of `req-tap-auth-policy-9` Rule B,
    and the bind shapes of `req-tap-auth-credential-bind-provenance`):

      <Model>.objects.<MANAGER_WRITES>(...)
      <Model>.objects.filter(...)....<TERMINAL_WRITES>()   (chain-walked)
      <Model>(...).save(...) / .asave(...)                 (construct-then-save)

    ``is_target`` is the consumer's model-resolution: it maps a candidate model
    reference node (`Name` / `Attribute`) to a consumer-defined value (a name, the
    ref node itself) or ``None`` for "not one of mine". Instance writes through a
    variable (`obj.save()`) are out of reach by design — their type is not knowable
    statically; the runtime write backstop owns them.
    """
    func = call.func
    if not isinstance(func, ast.Attribute):
        return None
    method = func.attr
    if method in MANAGER_WRITES:
        found = _write_manager_target(func.value, is_target)
        if found is not None:
            return (found, method)
    if method in TERMINAL_WRITES:
        found = _write_chain_target(func.value, is_target)
        if found is not None:
            return (found, method)
    if method in INSTANCE_SAVES and isinstance(func.value, ast.Call):
        found = is_target(func.value.func)
        if found is not None:
            return (found, method)
    return None
