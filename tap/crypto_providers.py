"""The curated crypto-provider registry — the reviewable decision surface of the crypto-BOM gate.

The FIPS invariant is NOT "everything uses OpenSSL." It is: **every cryptographic *provider* that
can execute inside the deployed artifact is the validated module (the system OpenSSL provider at the
pinned version — validated, or a recorded unvalidated build, per `tap.fips_pins`), or that
ecosystem's validated equivalent — or is proven unreached, or explicitly named out-of-boundary.**
OpenSSL is merely the provider TAP's *Python* uses; a Go binary, a Rust crate on `ring`/`aws-lc-rs`,
a `libsodium`/`pynacl` wheel, or a JVM's BouncyCastle each carries its OWN crypto that is invisible to
`OPENSSL_CONF` and would silently run non-FIPS crypto with no error (doc-fips-assessment-record.md L17).

`tap.crypto_bom` scans an environment (core's venv + image binaries, or a single plugin's closure —
because plugins run in the same process/image and it does us no good to make core FIPS-capable if a
plugin leaks) and fingerprints the crypto providers actually present. This module is the *data* it
checks against: (1) the byte SIGNATURES that detect each provider, and (2) the DISPOSITIONS that say,
for each provider found, whether it is acceptable and why. Adding a disposition is the reviewable act —
exactly like `tap.guards.surfaces.DECLARED_SURFACES`. A provider detected with NO disposition fails the
gate (fail-closed): a new dependency or binary carrying an unclassified crypto provider cannot ship
until a human classifies it.

Scope (decided 2026-07-21): Python + subprocess Go tools + Rust extensions. JVM/BouncyCastle is out of
scope until a plugin actually brings a JVM; its signatures are listed so the gate *detects* one and
fails-closed rather than missing it.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from enum import StrEnum

#: The requirement this gate realizes (spec-cicd-hardening.md).
CRYPTO_BOM_RID = "req-fips-crypto-bom"


class Boundary(StrEnum):
    """A provider's disposition relative to the FIPS cryptographic boundary."""

    #: Routes through the validated module (the system OpenSSL provider at a CMVP-validated
    #: version, per `tap.fips_pins`) or an ecosystem-validated one.
    VALIDATED = "validated"
    #: Routes through the system OpenSSL provider while the PINNED version carries no CMVP
    #: certificate: FIPS mode on, approved-algorithms-only, built from OpenSSL's FIPS code line —
    #: a recorded security-driven build (decision D17). Not a failure, and not VALIDATED: the
    #: distinct state exists so presence can never be read as a certificate.
    FIPS_MODE_UNVALIDATED_BUILD = "fips-mode-unvalidated-build"
    #: Provisioning / supply-chain crypto (package fetch + hash verify), named-accepted as outside
    #: the *operational* boundary — like apk's own signature checks. Disclosed, not hidden.
    OUT_OF_BOUNDARY = "out-of-boundary"
    #: Present in the artifact but never executes a security operation (e.g. a Go binary linked with
    #: crypto/tls from the stdlib that only ever setuids). Must carry a reachability argument.
    UNREACHED = "unreached"
    #: An explicit FIPS opt-out (`usedforsecurity=False`, or a `-fips`/`fips=no`/`provider=default`
    #: property query) reviewed as NOT a security function: the non-approved algorithm it reaches
    #: protects nothing (FIPS 140-3 IG 2.4.A). With the `default` provider loaded beside `fips`, an
    #: opt-out can reach ANY algorithm, so each one is inventoried and needs this recorded reason
    #: (req-fips-optout-inventory, decision D21). Not a failure; an undispositioned opt-out is.
    NON_SECURITY_USE = "non-security-use"
    #: Non-validated crypto inside the operational boundary — the gate FAILS on this. It is recorded
    #: (not merely absent) so a known-bad provider is tracked with its remediation, not silently green.
    MUST_FIX = "must-fix"


@dataclass(frozen=True)
class Signature:
    """A byte-signature that detects a crypto provider in a native (ELF) artifact.

    ALL needles must be present for a match (AND semantics) — this is how `go-crypto` is
    disambiguated from a stray `crypto/tls` string in a non-Go binary (it also requires the Go
    build-info magic). Multiple Signatures may map to the same `provider` (OR at the provider level).
    """

    provider: str
    needles: tuple[bytes, ...]
    #: "validated-openssl" (routes through system OpenSSL), "embedded-openssl" (a bundled/static
    #: OpenSSL banner — suspicious unless it IS the system libcrypto), or "non-openssl".
    kind: str
    note: str


# Ordered detection signatures. Byte-searched in each ELF artifact.
SIGNATURES: tuple[Signature, ...] = (
    # --- routes through the SYSTEM OpenSSL (the pinned FIPS provider) ------------------------------
    # A DT_NEEDED reference to the system libcrypto, directly or transitively via a system library
    # that itself dynamically links the one system libcrypto (there is exactly one on the image):
    # libssl (TLS), libpq (psycopg[c] → L17), libcurl (git's HTTPS). Any of these = validated.
    # (The bundled-OpenSSL class is caught reliably by the separate-libcrypto-FILE check in
    # crypto_bom, and a statically-bundled cryptography wheel is caught by the tap.fips boot
    # self-check — so an embedded OpenSSL *version banner* is deliberately NOT used as a signal: it
    # is build metadata, e.g. `git` embeds the system "OpenSSL 3.6.3" string it was built against.)
    Signature("openssl-system", (b"libcrypto.so.3",), "validated-openssl", "links system libcrypto"),
    Signature("openssl-system", (b"libssl.so.3",), "validated-openssl", "links system libssl → system libcrypto"),
    Signature("openssl-system", (b"libpq.so.5",), "validated-openssl", "links system libpq → system libcrypto"),
    Signature("openssl-system", (b"libcurl.so.4",), "validated-openssl", "links system libcurl → system libcrypto"),
    # --- non-OpenSSL providers (each MUST be dispositioned; invisible to OPENSSL_CONF) -------------
    Signature(
        "go-crypto",
        (b"Go buildinf:", b"crypto/tls"),
        "non-openssl",
        "Go stdlib crypto (needs GODEBUG=fips140/boringcrypto)",
    ),
    Signature("rust-ring", (b"ring_core_",), "non-openssl", "Rust `ring` (BoringSSL-derived; not FIPS)"),
    Signature(
        "rust-aws-lc-rs",
        (b"aws_lc_",),
        "non-openssl",
        "Rust aws-lc-rs (aws-lc IS CMVP-validatable via its FIPS feature)",
    ),
    Signature("libsodium", (b"sodium_init",), "non-openssl", "libsodium / PyNaCl (not FIPS)"),
    Signature("mbedtls", (b"mbedtls_ssl_init",), "non-openssl", "mbed TLS (separate validation)"),
    Signature("wolfssl", (b"wolfSSL_Init",), "non-openssl", "wolfSSL (separate validation)"),
    Signature("gnutls", (b"gnutls_global_init",), "non-openssl", "GnuTLS (not our validated module)"),
    Signature("nss", (b"NSS_Initialize",), "non-openssl", "Mozilla NSS (separate validation)"),
    Signature("boringssl", (b"BoringSSL",), "non-openssl", "BoringSSL (not our validated module)"),
    # JVM/BouncyCastle: out of scope, but detected so the gate fails-closed if a plugin brings a JVM.
    Signature(
        "bouncycastle", (b"org/bouncycastle/",), "non-openssl", "BouncyCastle — use BC-FIPS (out of current scope)"
    ),
)


@dataclass(frozen=True)
class Disposition:
    """A reviewed decision: this provider, on artifacts matching this glob, is acceptable because…

    `artifact` is an fnmatch glob over the artifact's absolute path (native binaries) or the
    distribution name (Python-name findings). `provider` is the detected provider, or "*" for any.
    """

    artifact: str
    provider: str
    boundary: Boundary | None
    rationale: str
    rid: str
    #: True for the OpenSSL-routed entries: `boundary` is a placeholder and the real disposition comes
    #: from `system_openssl_boundary()` at classification time (lazy — see there).
    derived: bool = False
    #: Opt-out entries only (FIPS_OPT_OUTS): how many opt-outs the reviewed scope holds. One more than
    #: reviewed fails every finding in that scope, so an opt-out added inside an already-reviewed
    #: function is a new review, not an inherited approval.
    count: int | None = None
    #: Opt-out entries only: `tap.spec_trace.code_hash_of` over the reviewed unit (the outermost
    #: function enclosing the opt-out). Any code change to that function re-arms the review, even one
    #: that adds no opt-out; formatting, comments and docstrings do not.
    digest: str | None = None


@dataclass(frozen=True)
class Waiver:
    """An OPERATOR (deployment-side) decision to accept a specific non-validated crypto provider in a
    FIPS-mode system, WITH a mandatory justification.

    Authority — the load-bearing design decision: a plugin AUTHOR cannot waive a system security
    property. Letting a plugin mark *itself* FIPS-exempt would let a careless or hostile plugin
    silently opt out of the deployment's FIPS posture — the exact leak the crypto-BOM closes. So a
    waiver is DEPLOYMENT-scoped: it lives in the boot profile's `fips_waivers` (operator-controlled),
    names the plugin/artifact + provider being excused, and REQUIRES a `reason`. Every FIPS exception
    is therefore explicit and auditable, never silent (spec-security-posture: name the risks left open).
    The plugin author's role is only to *declare* posture (factual), which the conformance scan verifies.
    """

    #: fnmatch glob over a finding's artifact (an absolute path, or `dist:<name>`, or a plugin slug).
    artifact: str
    #: The provider being excused, or "*" for any provider on the matched artifact.
    provider: str
    #: Mandatory human justification — an empty reason is rejected at load (you cannot waive silently).
    reason: str


@functools.cache
def system_openssl_boundary() -> tuple[Boundary | None, str]:
    """The disposition of everything that routes through the system OpenSSL, DERIVED — never assumed.

    Resolved lazily and cached for the process: it may observe the active provider with a subprocess
    (`openssl list -providers`), so it must never run at import time — a registry import stays pure.

    Classified against the provider version that is RUNNING (the active `fips` provider, when
    observable; the pin otherwise — `tap.fips_pins.running_version`), looked up in the CMVP table
    the pin script owns: VALIDATED when that version carries a certificate; the distinct
    FIPS_MODE_UNVALIDATED_BUILD when it does not (D17); None — unclassified, so the gate fails
    closed — when the pins cannot be read at all. A pin that is ahead of (or behind) the running
    provider is named in the rationale: the image predates the code, or the reverse.
    """
    from tap.fips_pins import PinsUnreadable, read_pins, running_version

    try:
        pins = read_pins()
    except PinsUnreadable as exc:
        return None, f"FIPS provider pins NOT OBSERVABLE ({exc}) — cannot classify OpenSSL-routed crypto"
    version, source = running_version(pins)
    validation = pins.validated.get(version)
    drift = (
        ""
        if version == pins.version
        else f" [pin says {pins.version}; the {source} provider is {version} — image and code differ]"
    )
    if validation:
        return Boundary.VALIDATED, (
            f"Routes through the system OpenSSL — the validated provider (OpenSSL {version} FIPS provider, "
            f"{validation.describe()}; {source} version; tap.fips proves it is enforced at boot){drift}. "
            "Directly, or transitively via the system libpq."
        )
    return Boundary.FIPS_MODE_UNVALIDATED_BUILD, (
        f"Routes through the system OpenSSL in FIPS mode — OpenSSL {version} FIPS provider ({source} version), "
        f"not CMVP-validated as shipped (security-driven build of the FIPS code line, decision D17){drift}. "
        "Approved-algorithms-only is enforced (tap.fips), the certificate is not claimed."
    )


# The dispositions. A finding with no matching disposition is UNKNOWN → the gate fails (fail-closed).
DISPOSITIONS: tuple[Disposition, ...] = (
    # Any artifact that routes through the system OpenSSL / system libpq takes the DERIVED system
    # boundary (validated or the unvalidated-build state, per the pin), proven enforced by tap.fips.
    Disposition(
        "*",
        "openssl-system",
        None,
        "(derived at classification time from the pin and the active provider — system_openssl_boundary())",
        CRYPTO_BOM_RID,
        derived=True,
    ),
    # Python distributions whose crypto is the system OpenSSL (dispositioned by name, since the link is
    # via the build config / an indirect libpq chain rather than always a direct DT_NEEDED).
    Disposition(
        "cryptography",
        "*",
        None,
        "Built --no-binary against the system OpenSSL (D7/L9); its _rust.abi3.so links "
        "libcrypto.so.3, verified by the tap.fips cryptography self-check.",
        CRYPTO_BOM_RID,
        derived=True,
    ),
    Disposition(
        "psycopg-c",
        "*",
        None,
        "psycopg[c] links the system libpq → system OpenSSL (L17 — replaced psycopg[binary]'s "
        "bundled OpenSSL, which broke SCRAM under FIPS).",
        CRYPTO_BOM_RID,
        derived=True,
    ),
    Disposition(
        "psycopg",
        "*",
        None,
        "The psycopg meta-package; the installed C implementation is psycopg-c (system libpq).",
        CRYPTO_BOM_RID,
        derived=True,
    ),
    # uv: a provisioning tool. Its rustls + aws-lc-rs do TLS to the package index and SHA-256 hash
    # verification at INSTALL time — supply-chain integrity, not operational crypto in the request path.
    Disposition(
        "*/uv",
        "rust-aws-lc-rs",
        Boundary.OUT_OF_BOUNDARY,
        "uv is a provisioning tool: its aws-lc-rs TLS + package-hash verification run at install "
        "time, not in the operational request path — supply-chain integrity, like apk's own "
        "signature checks. aws-lc IS CMVP-validated, so enabling uv's FIPS build is the "
        "escalation if provisioning is ever ruled in-boundary.",
        CRYPTO_BOM_RID,
    ),
    Disposition(
        "*/uvx", "rust-aws-lc-rs", Boundary.OUT_OF_BOUNDARY, "uvx ships with uv; same rationale.", CRYPTO_BOM_RID
    ),
    # gosu (db image): drops privileges root→postgres and execs; the Go crypto/tls linked from the
    # stdlib is never invoked — it does no TLS. Present-but-unreached.
    Disposition(
        "*/gosu",
        "go-crypto",
        Boundary.UNREACHED,
        "gosu setuids from root to the postgres user and execs postgres; the Go stdlib's "
        "crypto/tls is linked but never called — gosu opens no TLS connection.",
        CRYPTO_BOM_RID,
    ),
)


#: Python distributions known to carry NON-system-OpenSSL crypto (bundled native or pure-Python), so
#: the name check flags them even when byte-fingerprinting cannot reach them (pure-Python has no .so;
#: some link indirectly). Each, if ever installed, must earn a Disposition or be removed. This is the
#: belt to the fingerprinter's braces for the crypto TAP does not currently pull.
KNOWN_NONFIPS_DISTRIBUTIONS: frozenset[str] = frozenset(
    {
        "pynacl",  # libsodium
        "bcrypt",  # its own blowfish impl
        "pycryptodome",  # its own primitives
        "pycryptodomex",
        "ed25519",  # pure-python / ref10
        "nacl",
        "cryptg",
        # Pure-Python crypto that the ELF fingerprinter cannot see — no native extension to scan
        # (req-fips-crypto-bom-source). Caught here by installed-DIST name (direct or transitive).
        "ecdsa",  # pure-Python ECDSA (python-jose's default backend)
        "rsa",  # pure-Python RSA
        "python-jose",  # may use the pure-Python ecdsa/rsa backends
        "passlib",  # pure-Python password-hashing schemes
        "argon2-cffi",  # Argon2 — not a FIPS-approved algorithm
        "blake3",  # BLAKE3 — not FIPS-approved
    }
)


# --- Source-level crypto detection (req-fips-crypto-bom-source) --------------------------------------
# The ELF fingerprinter sees NATIVE crypto; the dist-name check sees KNOWN installed packages. Neither
# sees crypto that is PURE-PYTHON and vendored/renamed, nor a weak primitive USED in our own source.
# These drive the AST source scan (tap.crypto_bom.scan_source): the Python analog of the ELF signatures.

#: Top-level import module names that mean NON-VALIDATED crypto MAY execute. `hashlib`/`hmac`/`secrets`/
#: `ssl`/`cryptography`/`psycopg` are deliberately absent — they route through the system OpenSSL
#: (the pinned FIPS provider) or are stdlib-OpenSSL-backed, so importing them is fine. Importing one of these is a finding
#: that must be dispositioned or removed. (Same fail-open-on-a-novel-NAME residual as the ELF signatures.)
NONVALIDATED_CRYPTO_IMPORTS: dict[str, str] = {
    "ecdsa": "pure-Python ECDSA — not the validated module",
    "rsa": "pure-Python RSA — not the validated module",
    "nacl": "PyNaCl / libsodium — not FIPS",
    "Crypto": "pycryptodome — its own primitives, not FIPS",
    "Cryptodome": "pycryptodomex — its own primitives, not FIPS",
    "jose": "python-jose — may use pure-Python ecdsa/rsa backends, not FIPS",
    "passlib": "passlib — pure-Python password schemes, not FIPS",
    "bcrypt": "bcrypt — its own blowfish, not FIPS",
    "argon2": "argon2 — not a FIPS-approved algorithm",
    "blake3": "blake3 — not FIPS-approved",
    "nacl.signing": "PyNaCl signing — not FIPS",
}

#: A bare non-approved digest used for SECURITY (default `usedforsecurity=True`) is a latent runtime
#: bomb under FIPS — it raises only when the path executes. The source scan flags it at build time
#: (automating the assessment record's F13). MD5 is the one that hard-fails; SHA-1 is FIPS-approved as
#: a hash, so it is NOT flagged. `usedforsecurity=False` (the auditor-recognized non-security signal)
#: is exempt.
WEAK_DIGEST_CALLS: frozenset[str] = frozenset({"md5"})

# --- FIPS opt-out inventory (req-fips-optout-inventory, decision D21) --------------------------------
OPTOUT_RID = "req-fips-optout-inventory"
#: The provider name every opt-out finding carries.
FIPS_OPT_OUT = "fips-opt-out"
#: Characters a property-query clause may contain (OpenSSL property syntax: names, `-`, `?`, `=`,
#: `!=`, and quoted values). A string with anything else is prose, not a query.
_PROPQUERY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_.=?!'\"")
#: Values that AFFIRM the fips property; any other comparison steps outside `fips=yes`.
_FIPS_AFFIRMED = frozenset({"yes", "true", "1"})
#: Providers a `provider=` clause may name without leaving the FIPS boundary.
_BOUNDARY_PROVIDERS = frozenset({"fips", "base"})


def _clause_opts_out(clause: str) -> bool:
    """One normalised clause: does it remove, negate or bypass `fips=yes`?"""
    body = clause.removeprefix("?")  # an optional clause opts out exactly as a required one does
    if body.startswith("-"):  # `-fips` removes the requirement
        return body[1:] == "fips"
    name, op, value = body, "", ""
    for candidate in ("!=", "="):
        if candidate in body:
            name, value = body.split(candidate, 1)
            op = candidate
            break
    value = value.strip("'\"")
    if name == "fips":
        return not (op == "" or (op == "=" and value in _FIPS_AFFIRMED))
    if name == "provider":
        return op == "!=" or (op == "=" and value not in _BOUNDARY_PROVIDERS)
    return False


def is_optout_propquery(text: str) -> bool:
    """True if `text` is an OpenSSL property query with a clause that steps outside `fips=yes`.

    Every clause is parsed rather than matched against known spellings, so `-fips`, `fips=no`,
    `fips!=yes`, `?fips=no` and `fips="no"` are all caught, as is a `provider` clause naming anything
    but `fips` or `base` (`provider=default`, `provider=legacy`, `provider!=fips`). Each comma-
    separated clause must look like a property clause, so prose that merely mentions FIPS is not a
    query. A plain split, not a regex (no backtracking on long input)."""
    clauses = ["".join(c.split()).lower() for c in text.split(",")]
    if not all(c and set(c) <= _PROPQUERY_CHARS for c in clauses):
        return False
    return any(_clause_opts_out(c) for c in clauses)


#: Every reviewed opt-out: an fnmatch glob over `<path>::<enclosing qualname>` and the reason the
#: algorithm it reaches protects nothing. A file AND a function, never a line number, so an upstream
#: edit that moves a call does not churn this table, while an opt-out added to another function of
#: the same file, or to a new file, is a new finding. Each also records the digest of the code it
#: reviewed, so an upgrade that edits a reviewed function re-arms its review (a dependency bump that
#: leaves the function alone does not). Stamp a digest only after re-reading the function: the scan's
#: failure message prints the current one.
FIPS_OPT_OUTS: tuple[Disposition, ...] = (
    Disposition(
        "django/db/backends/utils.py::names_digest",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "MD5 shortens long index and constraint names during migrate, on every boot. An identifier, "
        "not a protection (assessment record §5.1).",
        OPTOUT_RID,
        count=1,
        digest="a526ea8927899ddfff0b00d35b2d1d8f727570b48166f17a74f6c178b343e71e",
    ),
    Disposition(
        "django/utils/cache.py::set_response_etag",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "An MD5 ETag over a response body the server already holds: a change detector, not a "
        "protection. Unreached today (no ConditionalGetMiddleware).",
        OPTOUT_RID,
        count=1,
        digest="f11a5cc56001ece8806cb1d30ca8d132e0a41352ecdb84ffebafdb6417682f0d",
    ),
    Disposition(
        "django/utils/cache.py::_generate_cache_key",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "An MD5 cache key over the request URL and varying headers: a lookup key, not a protection. "
        "Unreached today (no cache_page or per-site cache).",
        OPTOUT_RID,
        count=2,
        digest="6374ef7258c7325aad1f1fcf4c127f75dcc72e09082cd6c0bfa75e5773556e8e",
    ),
    Disposition(
        "django/utils/cache.py::_generate_cache_header_key",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "An MD5 cache key for the stored header list of a cached URL: a lookup key, not a protection. "
        "Unreached today (no cache_page or per-site cache).",
        OPTOUT_RID,
        count=1,
        digest="140d1016e5414d9a17bddffb8ae766b34bf39715533cbb493c017d8a2d6c4bed",
    ),
    Disposition(
        "django/core/cache/utils.py::make_template_fragment_key",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "A cache lookup key for a template fragment, computed from its name and vary-on values. "
        "Unreached today (no {% cache %} tag).",
        OPTOUT_RID,
        count=1,
        digest="ccbf8972e160acd88b6d8a11ae3a6a9177cb071a2136ee4e714f523a86536759",
    ),
    Disposition(
        "django/core/cache/backends/filebased.py::FileBasedCache._key_to_file",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "The file-based cache names each entry's file by an MD5 of its key, a lookup path only. "
        "Unreached today (TAP uses DatabaseCache).",
        OPTOUT_RID,
        count=1,
        digest="480e2560918310fa15d7f9949d93a11f83213b887c1b32f84345e0b0b7feadf5",
    ),
    Disposition(
        "django/contrib/staticfiles/storage.py::HashedFilesMixin.file_hash",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "Hashed static file names for cache busting, a content fingerprint in a URL that protects "
        "nothing. Unreached today (not ManifestStaticFilesStorage).",
        OPTOUT_RID,
        count=1,
        digest="b569ff1d6b5c6863deff24e55420946da8f9e7c16968b97fdd4904db6b15060c",
    ),
    Disposition(
        "django/test/runner.py::Shuffler._hash_text",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "The test runner hashes test names to derive a shuffle order: test tooling, never on a serving path.",
        OPTOUT_RID,
        count=1,
        digest="45a4d451c0e168c66ccb74f9f78dc91b3a756f399a0a0fa8023089509d24f058",
    ),
    Disposition(
        "lark/load_grammar.py::sha256_digest",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "lark hashes grammar text to key its parser cache; the function's own docstring names FIPS "
        "systems as the reason for the flag. A cache key, not a protection.",
        OPTOUT_RID,
        count=1,
        digest="e7b68b30ee36fbaca318419af6b21c06f0262f2ffa6e5a1a67c5c09c50821605",
    ),
    Disposition(
        "coverage/misc.py::Hasher.__init__",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "coverage.py's Hasher fingerprints measurement settings to key its data: a development tool, "
        "never on a serving path.",
        OPTOUT_RID,
        count=1,
        digest="e8a9be6f9ca6994c2cf58b0d6e035b48c53326fb2a49ce3a90fb8fd2fe467b59",
    ),
    Disposition(
        "coverage/data.py::hash_for_data_file",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "coverage.py hashes a data file to tell combined runs apart: a development tool, never on a serving path.",
        OPTOUT_RID,
        count=1,
        digest="2bbea061ac23f712f196015715c56ea418ee1a8698a73f057cdefeae3bd7ded5",
    ),
    Disposition(
        "coverage/files.py::flat_rootname",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "coverage.py hashes a source directory into a flat report file name: a development tool, "
        "never on a serving path.",
        OPTOUT_RID,
        count=1,
        digest="2cc7a2d3528812904de05aa4380ef3f90d021386e54268d193452c08c001c7d3",
    ),
    Disposition(
        "coverage/lcovreport.py::line_hash",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "The LCOV file format specifies an MD5 per source line; coverage.py writes it: a development "
        "tool, never on a serving path.",
        OPTOUT_RID,
        count=1,
        digest="b83788e315a5548ea7016f1b1438a5e53a4de9d4573bfb6c8758dea7b83872c7",
    ),
    Disposition(
        "requests/auth.py::HTTPDigestAuth.build_digest_header*",
        FIPS_OPT_OUT,
        Boundary.UNREACHED,
        "HTTPDigestAuth computes MD5/SHA-1 with usedforsecurity=False inside an AUTHENTICATION protocol, "
        "which IS a security use, so this is not a non-security disposition. It is unreached: nothing "
        "in TAP or any installed plugin constructs HTTPDigestAuth, and the source scan fails any that "
        "does (REACHED_OPT_OUT_TRIPWIRES).",
        OPTOUT_RID,
        count=5,
        digest="e0ccadadcd5b03d693c990df879c5d4e36628cc225ce43496be7d50dee64f172",
    ),
)

#: Names whose use in TAP or plugin source would REACH an opt-out that serves a security function.
#: The opt-out itself sits in a dependency and is dispositioned UNREACHED above; touching the name
#: turns it into a must-fix finding instead of a silent non-security claim.
REACHED_OPT_OUT_TRIPWIRES: dict[str, str] = {
    "HTTPDigestAuth": "requests' HTTP Digest auth hashes credentials with MD5/SHA-1 under "
    "usedforsecurity=False — a security use FIPS mode does not permit",
}

# --- WASM-runtime tripwire (req-fips-crypto-bom-source) ---------------------------------------------
# WebAssembly crypto cannot execute without a host runtime, and in Python that runtime is a package —
# which is native + named, so the runtime is the tripwire (like the JVM's libjvm.so), not the opaque
# `.wasm` module. Detecting the runtime forces the "we don't yet reason about WASM crypto" review.
WASM_RUNTIME_IMPORTS: frozenset[str] = frozenset({"wasmtime", "wasmer", "wasmer_compiler_cranelift", "pywasm", "wasm3"})
KNOWN_WASM_DISTRIBUTIONS: frozenset[str] = frozenset(
    {"wasmtime", "wasmer", "wasmer-compiler-cranelift", "pywasm", "wasm3"}
)


# --- JVM-arrival tripwire ---------------------------------------------------------------------------
# Java is deliberately OUT of the current scope, but its ARRIVAL must not be silent: Java crypto does
# NOT go through OpenSSL — it uses JCA providers (SunJCE, and BouncyCastle, which for FIPS must be
# BC-FIPS), entirely invisible to the ELF fingerprinter (jars/classes are not ELF). So the moment a
# JVM appears in the image or a plugin's closure, the gate fails-closed with a "now build the Java
# crypto layer" finding, rather than shipping a JVM that silently does non-FIPS crypto. These are the
# arrival signals (req-fips-crypto-bom residual (a)).
JVM_RUNTIME_FILES: frozenset[str] = frozenset({"libjvm.so"})
JVM_EXECUTABLES: frozenset[str] = frozenset({"java", "javac", "jar", "jarsigner", "jshell", "keytool"})
JVM_ARTIFACT_SUFFIXES: tuple[str, ...] = (".jar", ".class")
#: Python distributions that embed or bridge to a JVM (they pull/spawn one), catching Java's arrival
#: at the dependency layer even before a JVM binary is on disk.
KNOWN_JVM_DISTRIBUTIONS: frozenset[str] = frozenset({"jpype1", "jpype", "pyjnius", "jep", "py4j", "jaydebeapi"})
