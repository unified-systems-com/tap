"""Bootstrap pointer parsing + stage-0 fetch (spec-tap-boot-bootstrap).

A bootstrap pointer names an artifact + a boot record inside it:

    <source-ref>#<record>[@<algo>:<hex>]        (req-boot-bootstrap-pointer-grammar)

``<source-ref>`` (before ``#``) is resolved by the source machinery to a versioned artifact;
``#<record>`` selects ``boot/<record>.boot.json`` from inside it; the trailing ``@<algo>:<hex>``
is the reserved fail-closed digest guard. This module owns the **git arm** of stage-0: pull ONLY
the one boot record out of the artifact WITHOUT installing or importing the package
(``req-boot-bootstrap-stage0``), verify it against the repo's shipped ``[[boot.records]]`` sha256
(the cheap integrity edge), and write just that staged record to a caller-chosen path. The normal
``--boot-file`` staging then consumes it as an ordinary local profile; nothing else persists.

**Host-runnable, pure stdlib** (``subprocess``/``json``/``tomllib``/``hashlib``/``tempfile``): it
resolves on the host during ``spawn-session``, before the session container exists, so it must not
import the jsonschema-backed ``tap.jsonfiles``/``tap.plugin_source_auth`` (venv-only). Stage-0 is a
**blobless, no-checkout, depth-1 clone** (``--filter=blob:none``): git protocol v2 fetches the
commit + trees and lazily materializes only the single record blob on ``git show`` — as light as a
raw-content GET but **host-generic** (any git server, reusing ``GIT_ASKPASS`` auth), not coupled to
one host's API.

Credential handling here is deliberately reduced, and the reduction is now exact. The
``GIT_ASKPASS`` mechanism itself is NOT reimplemented: it is the shared stdlib
``tap.git_invocation`` leaf, the same code the install system uses (token in the child env,
never the URL or argv). What stage-0 does on its own is the *envelope read*: a stdlib
``json.loads`` that checks the ``kind`` is ``github_pat`` — cheap, no jsonschema, and
load-bearing, since without it any envelope carrying a ``token`` would have its secret handed
to whatever git host the pointer names (credential confusion). What stage-0 still cannot do is
validate the ``data`` block against the ``github_pat`` source **schema**, which needs
jsonschema (venv-only, unavailable on the host). So a well-formed envelope of the right kind
but wrong data shape is caught later, not here: the clone itself fails loud on a bad token, and
the container's install path re-resolves and fully validates the record's OWN per-entry
credentials when it git-installs the plugins.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from tap.boot_naming import RECORD_SUFFIX
from tap.boot_records import BootRecordManifestError, canonical_digest_bytes, declared_record_digests
from tap.git_invocation import DEFAULT_HOST, DEFAULT_USERNAME, GITHUB_PAT_KIND, askpass_env, run_git
from tap.git_pin import detail_looks_like_auth_failure
from tap.secret_naming import SECRET_SUFFIX
from tap.secrets_root import for_host_tool as host_tool_secrets_root
from tap.secrets_root import host_default as host_default_secrets_root  # re-exported below

#: The built-in value store: the value is inline in the envelope's ``data``. Mirrors
#: ``tap.secret_sources.DISK_SOURCE`` without importing it on the disk path.
DISK_SOURCE = "disk"
_COMMIT_RE = re.compile(r"\A[0-9a-f]{40}\Z")

#: Stage-0's git runs with system and global configuration ignored, HTTP redirects refused, and
#: terminal credential prompts disabled, so the host the token is bound to
#: (``_bind_token_to_host``) is the host git actually talks to: no ``url.*.insteadOf`` rewrite,
#: credential helper or redirect can move the request, and no missing credential can block spawn
#: on an interactive prompt that the ``spawn-session.sh`` flow never asked for (tap#2115).
_GIT_HARDENING = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_COUNT": "1",
    "GIT_CONFIG_KEY_0": "http.followRedirects",
    "GIT_CONFIG_VALUE_0": "false",
    # Stage-0 is non-interactive by contract (``scripts/spawn-session.sh`` is a one-shot CLI, not a
    # TUI). Without this, git falls back to its ``Username:`` / ``Password:`` prompt on a private
    # source the caller gave no credential for, blocking the spawn indefinitely on a TTY and timing
    # out opaquely in CI. With it, the same source fails fast with ``could not read Username ...
    # terminal prompts disabled``, which stage-0's own callers can turn into a message that names
    # ``--credential`` (tap#2115).
    "GIT_TERMINAL_PROMPT": "0",
}

#: The only variables stage-0's git inherits from its caller (Issue# 1576 - tap). An allowlist,
#: because git and libcurl honour many variables that can move or weaken a credentialed request:
#: injected configuration (``GIT_CONFIG_PARAMETERS``, ``GIT_CONFIG_KEY_n``), a template whose
#: config lands in the scratch repository (``GIT_TEMPLATE_DIR``), proxies (``https_proxy`` and
#: kin), and TLS trust (``GIT_SSL_NO_VERIFY``, ``GIT_SSL_CAINFO``). None is inherited; an egress
#: proxy, if one is ever needed, is a declaration of its own, never an ambient variable.
_INHERITED_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR")


#: The oldest git that honours ``GIT_CONFIG_GLOBAL`` and ``GIT_CONFIG_COUNT``, which carry the
#: hardening above. An older git ignores both silently, so stage-0 refuses it (Issue# 1576 - tap).
_GIT_HARDENING_MIN = (2, 31)
_GIT_VERSION_RE = re.compile(r"\Agit version (\d+)\.(\d+)")


def _require_hardening_git(env: dict[str, str]) -> None:
    """Refuse a git too old to honour stage-0's hardening, before any credentialed fetch."""
    out = _git(["version"], env).stdout.decode(errors="replace").strip()
    match = _GIT_VERSION_RE.match(out)
    if match is None or (int(match[1]), int(match[2])) < _GIT_HARDENING_MIN:
        floor = ".".join(map(str, _GIT_HARDENING_MIN))
        raise BootPointerError(
            f"stage-0 needs git {floor} or newer, which honours GIT_CONFIG_GLOBAL and GIT_CONFIG_COUNT; "
            f"this host has {out!r}"
        )


def _hardened_env(overlay: dict[str, str]) -> dict[str, str]:
    """The complete environment stage-0's git runs in: the allowlisted caller variables, the
    askpass overlay and ``_GIT_HARDENING`` (Issue# 1576 - tap)."""
    inherited = {k: os.environ[k] for k in _INHERITED_ENV if k in os.environ}
    return {**inherited, **overlay, **_GIT_HARDENING}
_SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")

__all__ = [
    "BootPointerError",
    "Pointer",
    "GitRef",
    "parse_pointer",
    "parse_git_ref",
    "stage0_fetch",
    "main",
]

#: The host-tool store default now lives in the shared `tap.secrets_root` leaf so the
#: preflight and the steps it predicts cannot look in different directories
#: (req-tap-plugin-arch-source-secret-7). Re-exported: callers still import it here.
DEFAULT_SECRETS_ROOT = host_default_secrets_root()

# tap_plugin/<slug>/boot/<name>.boot.json inside an artifact.
_RECORD_IN_ARTIFACT = re.compile(r"^tap_plugin/(?P<slug>[^/]+)/boot/(?P<name>[^/]+)\.boot\.json$")


class BootPointerError(Exception):
    """Raised on a malformed pointer, a fetch failure, or an integrity mismatch."""


@dataclass(frozen=True)
class Pointer:
    """A parsed bootstrap pointer: ``<source-ref>#<record>[@<digest>]``."""

    source_ref: str
    record: str | None  # None => default record (fail-closed if absent)
    digest: str | None  # reserved grammar (pointer-side fail-closed pin)


@dataclass(frozen=True)
class GitRef:
    """A git ``<source-ref>``: ``git+<url>@<rev>``."""

    url: str
    rev: str


def parse_pointer(raw: str) -> Pointer:
    """Parse ``<source-ref>#<record>[@<algo>:<hex>]`` (``req-boot-bootstrap-pointer-grammar``).

    TAP-IMPLEMENTS: req-boot-bootstrap-pointer-grammar@e8530556922a/769596b50231 (derivation) — the one
        parser of the pointer grammar; stage-0 and every later reader route through it
        rather than re-splitting the string."""
    raw = raw.strip()
    if not raw:
        raise BootPointerError("empty pointer")
    source_ref, sep, rest = raw.partition("#")
    record: str | None = None
    digest: str | None = None
    if sep:
        name, at, dig = rest.partition("@")
        record = name or None
        if at:
            digest = dig or None
    return Pointer(source_ref=source_ref, record=record, digest=digest)


def parse_git_ref(source_ref: str) -> GitRef | None:
    """Parse a ``git+<url>@<rev>`` source-ref, or ``None`` if it is not a git ref.

    The rev is split on the LAST ``@`` so an ``https://…`` URL (no ``@``) parses cleanly.
    """
    if not source_ref.startswith("git+"):
        return None
    body = source_ref[len("git+") :]
    url, at, rev = body.rpartition("@")
    if not at or not url or not rev:
        raise BootPointerError(f"git source-ref must be 'git+<url>@<rev>', got: {source_ref!r}")
    return GitRef(url=url, rev=rev)


# ---------------------------------------------------------------------------
# Credential (minimal, stdlib — see module docstring)
# ---------------------------------------------------------------------------


def _resolve_token(credential: str | None, secrets_root: Path | None) -> tuple[str, str, str] | None:
    """Resolve a source credential to ``(token, host, username)``, or ``None`` for public.

    ``credential`` is either a full path to a ``*.secret.json`` file (git-install secrets may
    live anywhere) or a bare name resolved under the secrets root (``TAP_SECRETS_ROOT``, default
    ``~/tap-secrets``). There is no implicit default key — the name/path is explicit.
    """
    import json

    if credential is None:
        return None

    candidate = Path(credential).expanduser()
    if candidate.is_file():
        secret_path = candidate
    else:
        # GnuPG-style host-tool precedence: --secrets-root flag > env (via the
        # canonical settings-free lookup, req-tap-cares-secrets-root-resolution)
        # > the host home default.
        root = host_tool_secrets_root(secrets_root)
        matches = sorted(root.rglob(f"{credential}{SECRET_SUFFIX}"))
        if not matches:
            raise BootPointerError(f"credential '{credential}' not found (no {credential}{SECRET_SUFFIX} under {root})")
        secret_path = matches[0]

    try:
        envelope = json.loads(secret_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BootPointerError(f"credential '{credential}' unreadable at {secret_path}: {exc}") from exc
    # Kind check before touching data.token: without it, ANY envelope carrying a
    # `token` field would have its secret handed to whatever git host the pointer
    # names — credential confusion (material for service A sent to service B).
    # Costs no jsonschema, so the host boundary is no excuse for skipping it.
    kind = envelope.get("kind")
    if kind != GITHUB_PAT_KIND:
        raise BootPointerError(
            f"credential '{credential}' ({secret_path}) has kind {kind!r}, expected '{GITHUB_PAT_KIND}'"
        )
    sourced = _sourced_data(envelope, credential)
    # Inline data only for an envelope with no source: an empty result from a store must fail
    # below, never fall back to whatever stale value sits in the file.
    data = sourced if sourced is not None else (envelope.get("data") or {})
    token = data.get("token")
    if not isinstance(token, str) or not token:
        raise BootPointerError(f"credential '{credential}' ({secret_path}) has no data.token")
    return token, str(data.get("host", DEFAULT_HOST)), str(data.get("username", DEFAULT_USERNAME))


def _sourced_data(envelope: dict[str, Any], credential: str) -> dict[str, Any] | None:
    """The value of a pointer envelope, fetched in memory (req-tap-aws-boot-record-8), or None
    for an envelope whose value is inline (no ``metadata.source``, or ``disk``).

    Goes through the same secret-source seam every other consumer uses
    (``tap.secret_sources``), imported lazily so a host run with a disk envelope stays pure
    stdlib. The fetched value is never written anywhere; the kind check above already ran, so
    the token still only goes to the host its own envelope names."""
    metadata = envelope.get("metadata") or {}
    source = metadata.get("source") if isinstance(metadata, dict) else None
    if not source or source == DISK_SOURCE:
        return None
    # Every failure here, of any type, is reported by type name only: a provider's error text
    # can carry request details, and this runs on hosts whose stderr lands in logs.
    try:
        from tap.secret_sources import resolve_sourced_data  # lazy: provider only where installed

        fetched = resolve_sourced_data(
            str(source),
            metadata.get("source_ref") or {},
            scope=str(envelope.get("scope", "")),
            key=str(envelope.get("key", "")),
        )
        return dict(fetched)
    except Exception as exc:  # noqa: BLE001 - deliberately broad; see above
        raise BootPointerError(
            f"credential '{credential}': its value could not be fetched from source {source!r} ({type(exc).__name__})"
        ) from None


def _bind_token_to_host(token: tuple[str, str, str] | None, repo_url: str) -> None:
    """Refuse to offer a token to any host but the one its own envelope names.

    The kind check stops a credential of another kind being used as a PAT; this stops a PAT
    for one host reaching another (a repository URL pointing elsewhere would otherwise get it
    through ``GIT_ASKPASS`` as soon as that server asked). Runs before git starts.
    """
    if token is None:
        return
    _token, host, _username = token
    parsed = urlparse(repo_url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != host.lower():
        raise BootPointerError(
            f"the credential is for {host!r}; it is never offered to {parsed.scheme}://{parsed.hostname or ''}"
        )


@contextmanager
def _git_askpass(token_tuple: tuple[str, str, str] | None) -> Iterator[dict[str, str]]:
    """Yield a git env overlay feeding the token via GIT_ASKPASS, or ``{}`` for public."""
    if token_tuple is None:
        yield {}
        return
    token, _host, username = token_tuple
    with askpass_env(username=username, token=token, prefix="tap-stage0-askpass-") as overlay:
        yield overlay


# ---------------------------------------------------------------------------
# Stage-0 fetch
# ---------------------------------------------------------------------------


def _git(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    """Run git for stage-0, raising BootPointerError on failure."""
    return run_git(args, env, error_cls=BootPointerError)


def _stage0_auth_hint(url: str, secrets_root: Path | None) -> str:
    """The actionable message for an auth-shaped stage-0 clone failure (tap#2115).

    Names the URL, the two edits an operator makes, and the envelope schema a new credential must
    carry. Deliberately does NOT scan ``secrets_root`` for candidate envelopes or guess which one
    to use — the operator knows which credential belongs to which source better than a heuristic
    match on ``data.host`` could.
    """
    store = str(secrets_root) if secrets_root is not None else "~/tap-secrets (or $TAP_SECRETS_ROOT)"
    return (
        f"stage-0 fetch of {url} failed authentication and no `--credential` was passed.\n"
        f"The source appears to be private. Either:\n\n"
        f"1. If PRIVATE: pass `--credential <ref>`. <ref> is either:\n"
        f"   - a bare envelope name resolved under {store}, e.g.\n"
        f"     --credential my_pat\n"
        f"   - a full path to a `*{SECRET_SUFFIX}` file, e.g.\n"
        f"     --credential /tmp/my-pat{SECRET_SUFFIX}\n"
        f"   The envelope must declare scope `tap_plugins.source`, key `<name>`, "
        f"kind `{GITHUB_PAT_KIND}`, and a non-empty `data.token`.\n\n"
        f"2. If PUBLIC: the URL is wrong or the repository was renamed/deleted. Confirm with:\n"
        f"   GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 git ls-remote {shlex.quote(url)}\n"
    )


def stage0_fetch(
    pointer: Pointer,
    out_dir: Path,
    *,
    credential: str | None = None,
    secrets_root: Path | None = None,
) -> Path:
    """Fetch the pointer's boot record into ``out_dir`` and return the staged record path.

    TAP-IMPLEMENTS: req-boot-bootstrap-stage0@c11e8f01bb11/a250055a8cde (derivation) — the pointer
        fetch: the git arm pulls only the record out of the artifact without installing it, and the
        local-path arm returns the file as-is; every pointer resolution routes through here (the
        deployment-pinned standalone mode is ``standalone_fetch``, which shares its token handling).

    The git arm does a blobless/no-checkout/depth-1 clone into a throwaway tempdir under
    ``out_dir``, pulls only the one record blob, verifies it against the artifact's declared
    ``[[boot.records]]`` sha256, writes ``<out_dir>/<record>.boot.json``, and discards the clone.
    A local ``.boot.json`` path source-ref is returned as-is (the subsumed ``--boot-file``).
    """
    if pointer.digest is not None:
        raise BootPointerError(
            "pointer-side digest guard (@<algo>:<hex>) is reserved grammar "
            "(req-boot-bootstrap-pointer-grammar-6); pin the carrier version instead"
        )

    git_ref = parse_git_ref(pointer.source_ref)
    if git_ref is None:
        local = Path(pointer.source_ref).expanduser()
        if local.is_file() and local.name.endswith(RECORD_SUFFIX):
            return local  # local-path arm: subsumes --boot-file, nothing to fetch
        raise BootPointerError(
            f"unsupported source-ref {pointer.source_ref!r}: expected 'git+<url>@<rev>' or a local "
            f"*.boot.json path (bare-slug / index / wheelhouse arms are reserved)"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    token = _resolve_token(credential, secrets_root)
    _bind_token_to_host(token, git_ref.url)
    _require_hardening_git(_hardened_env({}))  # before the credential exists: the probe never sees it
    with _git_askpass(token) as overlay:
        env = _hardened_env(overlay)
        with tempfile.TemporaryDirectory(prefix="tap-stage0-", dir=str(out_dir)) as tmp:
            clone = Path(tmp) / "repo"
            try:
                _git(
                    [
                        "clone",
                        "--quiet",
                        "--template=",  # no template: its config would land in the clone as local config
                        "--depth",
                        "1",
                        "--branch",
                        git_ref.rev,
                        "--filter=blob:none",
                        "--no-checkout",
                        git_ref.url,
                        str(clone),
                    ],
                    env,
                )
            except BootPointerError as exc:
                # tap#2115: turn an auth-shaped clone failure on a source the caller gave no
                # credential for into an actionable message that names --credential. The bare
                # "git clone ... failed (exit 128): fatal: could not read Username ..." from
                # run_git is accurate but unhelpful, and masks that the two edits — pass the
                # flag, or make the source public — are what the operator actually does. An
                # auth-shaped fail WITH a token already resolved is a different class ("the
                # credential itself is invalid/revoked"), handled by its own call site.
                if token is None and detail_looks_like_auth_failure(str(exc)):
                    raise BootPointerError(
                        _stage0_auth_hint(git_ref.url, secrets_root)
                    ) from exc
                raise
            listing = _git(["-C", str(clone), "ls-tree", "-r", "--name-only", "HEAD"], env)
            boot_paths = [line for line in listing.stdout.decode().splitlines() if _RECORD_IN_ARTIFACT.match(line)]
            available = sorted(_RECORD_IN_ARTIFACT.match(p).group("name") for p in boot_paths)  # type: ignore[union-attr]

            target = pointer.record or "default"
            matches = [p for p in boot_paths if _RECORD_IN_ARTIFACT.match(p).group("name") == target]  # type: ignore[union-attr]
            if not matches:
                if pointer.record is None:
                    raise BootPointerError(
                        f"no default record in {git_ref.url}@{git_ref.rev}; select one with #<record>. "
                        f"Available: {available or '(none)'}"
                    )
                raise BootPointerError(
                    f"record '{pointer.record}' not found in {git_ref.url}@{git_ref.rev}. "
                    f"Available: {available or '(none)'}"
                )
            record_path = matches[0]
            slug = _RECORD_IN_ARTIFACT.match(record_path).group("slug")  # type: ignore[union-attr]

            record_bytes = _git(["-C", str(clone), "show", f"HEAD:{record_path}"], env).stdout
            toml_bytes = _git(["-C", str(clone), "show", f"HEAD:tap_plugin/{slug}/tap-plugin.toml"], env).stdout
            _verify_integrity(toml_bytes, target, record_bytes, git_ref)

            out_path = out_dir / f"{target}{RECORD_SUFFIX}"
            out_path.write_bytes(record_bytes)
            return out_path


def standalone_fetch(
    repo_url: str,
    record_path: str,
    commit: str,
    sha256: str,
    out_dir: Path,
    *,
    credential: str | None = None,
    secrets_root: Path | None = None,
) -> Path:
    """Fetch one record from a plain repository by path at a full commit, verified by sha256.

    The deployment-pinned mode (``req-tap-aws-boot-record``): the record lives in its own
    repository, not inside a plugin artifact, and the deployment declares the commit and the
    record's canonical sha256 itself. A branch, a tag, a short SHA, a path that leaves the
    repository, or a digest that is not 64 hex characters is refused before anything is
    fetched. Same blobless, no-checkout fetch and the same ``GIT_ASKPASS`` token handling as
    the artifact mode; writes ``<out_dir>/<record file name>``.
    """
    if not _COMMIT_RE.match(commit):
        raise BootPointerError(f"commit {commit!r} is not a full 40-hex commit (branches and tags are refused)")
    if not _SHA256_RE.match(sha256):
        raise BootPointerError("sha256 must be 64 lowercase hex characters")
    rel = Path(record_path)
    if rel.is_absolute() or ".." in rel.parts or not rel.name.endswith(RECORD_SUFFIX):
        raise BootPointerError(f"record path {record_path!r} must be a relative path to a *{RECORD_SUFFIX} file")
    # https:// for real use; file:// only for a local repository and never with a credential
    # (a local repository needs no token, and the host binding below refuses one).
    if not (repo_url.startswith("https://") or repo_url.startswith("file://")):
        raise BootPointerError(f"repository {repo_url!r} must be an https:// URL (or file:// for a local one)")

    out_dir.mkdir(parents=True, exist_ok=True)
    token = _resolve_token(credential, secrets_root)
    _bind_token_to_host(token, repo_url)
    _require_hardening_git(_hardened_env({}))  # before the credential exists: the probe never sees it
    with _git_askpass(token) as overlay:
        env = _hardened_env(overlay)
        with tempfile.TemporaryDirectory(prefix="tap-stage0-", dir=str(out_dir)) as tmp:
            clone = Path(tmp) / "repo"
            _git(["init", "--quiet", "--template=", str(clone)], env)  # no template config
            # A named remote, so the blobless fetch leaves a promisor remote git can lazily
            # fetch the one record blob from on `show`.
            _git(["-C", str(clone), "remote", "add", "origin", repo_url], env)
            _git(["-C", str(clone), "fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", commit], env)
            kind = _git(["-C", str(clone), "cat-file", "-t", commit], env).stdout.decode().strip()
            if kind != "commit":
                raise BootPointerError(f"{commit} is a {kind or 'missing object'}, not a commit")
            record_bytes = _git(["-C", str(clone), "show", f"{commit}:{rel.as_posix()}"], env).stdout

    computed = canonical_digest_bytes(record_bytes)
    if computed != sha256:
        raise BootPointerError(
            f"integrity check FAILED for {rel.as_posix()} at {commit}: declared {sha256} != fetched {computed}"
        )
    out_path = out_dir / rel.name
    out_path.write_bytes(record_bytes)
    return out_path


def _verify_integrity(toml_bytes: bytes, record_name: str, record_bytes: bytes, git_ref: GitRef) -> None:
    """Fail closed unless the fetched record matches the artifact's declared ``[[boot.records]]`` sha256."""
    manifest = tomllib.loads(toml_bytes.decode("utf-8"))
    try:
        declared = declared_record_digests(manifest).get(record_name)
    except BootRecordManifestError as exc:
        raise BootPointerError(
            f"malformed [[boot.records]] in {git_ref.url}@{git_ref.rev} tap-plugin.toml: {exc}"
        ) from exc
    if not declared:
        raise BootPointerError(
            f"record '{record_name}' has no declared sha256 in {git_ref.url}@{git_ref.rev} tap-plugin.toml — "
            f"cannot verify integrity (was it published with `scripts/boot-record-hash --refresh`?)"
        )
    computed = canonical_digest_bytes(record_bytes)
    if computed != declared:
        raise BootPointerError(
            f"integrity check FAILED for record '{record_name}' from {git_ref.url}@{git_ref.rev}: "
            f"declared {declared} != fetched {computed} (the artifact's record content does not match its manifest)"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tap.boot_pointer", description="Resolve a bootstrap pointer (stage-0 fetch)."
    )
    parser.add_argument("pointer", nargs="?", help="<source-ref>#<record>  (e.g. git+https://…@v0.1.0#soak)")
    standalone = parser.add_argument_group(
        "standalone record", "fetch a record from a plain repository by path at a full commit (instead of a pointer)"
    )
    standalone.add_argument(
        "--repo", help="the record repository's https URL (or file:// for a local repository, never with a credential)"
    )
    standalone.add_argument("--path", help="the record's path inside the repository")
    standalone.add_argument("--commit", help="the full 40-hex commit")
    standalone.add_argument("--sha256", help="the record's canonical sha256 (64 hex)")
    parser.add_argument("--credential", help="source-secret name (under TAP_SECRETS_ROOT/~/tap-secrets) or a full path")
    parser.add_argument("--secrets-root", help="override the secrets root for a bare --credential name")
    parser.add_argument("--out", required=True, help="directory to write the staged record into")
    args = parser.parse_args(argv)

    pieces = (args.repo, args.path, args.commit, args.sha256)
    secrets_root = Path(args.secrets_root) if args.secrets_root else None
    try:
        if args.pointer and any(pieces):
            raise BootPointerError("give either a pointer or --repo/--path/--commit/--sha256, not both")
        if args.pointer:
            staged = stage0_fetch(
                parse_pointer(args.pointer), Path(args.out), credential=args.credential, secrets_root=secrets_root
            )
        elif all(pieces):
            staged = standalone_fetch(
                args.repo,
                args.path,
                args.commit,
                args.sha256,
                Path(args.out),
                credential=args.credential,
                secrets_root=secrets_root,
            )
        else:
            raise BootPointerError("a pointer, or all of --repo, --path, --commit and --sha256, is required")
    except BootPointerError as exc:
        # 4-space indent on every line so the error aligns with the ``info`` / ``fail`` output
        # of ``scripts/spawn-session.sh`` (the main caller): a one-line error stays readable, a
        # multi-line one (tap#2115's actionable hints) reads as one block instead of a prefixed
        # first line hanging off a left-aligned continuation.
        first, *rest = str(exc).split("\n")
        print(f"    boot-pointer: {first}", file=sys.stderr)
        for line in rest:
            print(f"    {line}" if line else "", file=sys.stderr)
        return 1

    print(staged)  # stdout carries ONLY the staged record path (for spawn-session to capture)
    return 0


if __name__ == "__main__":
    sys.exit(main())
