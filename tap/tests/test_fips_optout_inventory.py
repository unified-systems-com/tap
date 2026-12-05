"""Every explicit FIPS opt-out is accounted for (req-fips-optout-inventory, decision D21).

Both images load OpenSSL's `default` provider beside `fips` and `base`, under
`default_properties = fips=yes`. An ordinary request still reaches only the FIPS module; only a
request that opts out (`usedforsecurity=False`, a `-fips` / `fips=no` / `provider=default` property
query) reaches `default`, and from there it can reach ANY algorithm. So the posture holds only if no
opt-out serves a security function, and that is checked, not assumed: the crypto-BOM inventories
every opt-out in TAP source and in TAP's own locked dependencies, and each needs a reviewed reason.
A plugin and what only a plugin pulls in are not inventoried until tap#1413 (-6).

The runtime probes run in a fresh subprocess, for the reason tap/tests/test_fips_pedantic.py gives:
a refused fetch poisons the process's default library context (L18).
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tap import crypto_bom
from tap.crypto_providers import FIPS_OPT_OUT, FIPS_OPT_OUTS, Boundary, Disposition
from tap.spec_trace import code_hash_of, full_code_hash_of

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTIVATION_SCRIPT = REPO_ROOT / "docker" / "activate-fips-system-wide.sh"
PROOF_SCRIPT = REPO_ROOT / "docker" / "prove-fips-governs.sh"
DOCKERFILES = (
    REPO_ROOT / "Dockerfile",
    REPO_ROOT / "docker" / "postgres" / "Dockerfile",
    REPO_ROOT / "docker" / "nginx" / "Dockerfile",
)


def _pyfile(root: Path, name: str, body: str) -> Path:
    path = root / name
    path.write_text(body, encoding="utf-8")
    return path


def _digest(body: str, function: str | None = None) -> str:
    """The digest a review of `function` in `body` records (the whole module when None)."""
    tree = ast.parse(body)
    if function is None:
        return full_code_hash_of(tree)
    return full_code_hash_of(next(n for n in ast.walk(tree) if getattr(n, "name", None) == function))


@pytest.mark.spec("req-fips-optout-inventory-1")
@pytest.mark.parametrize(
    ("body", "flagged"),
    [
        ("import hashlib\nhashlib.md5(b'x', usedforsecurity=False)\n", True),
        ("import hashlib\nhashlib.new('sha3_256', usedforsecurity=False)\n", True),
        ("Q = '-fips'\n", True),
        ("Q = 'provider=default'\n", True),
        ("Q = 'provider=default,fips=no'\n", True),
        ("Q = 'fips = no'\n", True),
        ("Q = 'fips!=yes'\n", True),
        ("Q = '?fips=no'\n", True),
        ("Q = 'fips=\"no\"'\n", True),
        ("Q = 'provider=legacy'\n", True),
        ("Q = 'provider!=fips'\n", True),
        ("Q = 'provider=fips'\n", False),
        ("Q = 'provider=base,fips=yes'\n", False),
        ("Q = 'fips'\n", False),
        ("Q = 'FIPS=no'\n", True),
        ("Q = 'PROVIDER=default'\n", True),
        ("import hashlib\nhashlib.md5(b'x', usedforsecurity=0)\n", True),
        ("import hashlib\nhashlib.md5(b'x', usedforsecurity=bool(0))\n", True),
        ("import hashlib\nflag = False\nhashlib.md5(b'x', usedforsecurity=flag)\n", True),
        ("import hashlib\nhashlib.md5(b'x', **{'usedforsecurity': False})\n", True),
        ("import hashlib\nhashlib.md5(b'x', usedforsecurity=True)\n", False),
        ("Q = 'fips=yes'\n", False),
        ("DOC = 'runs in FIPS mode; see the fips provider'\n", False),
        ("import hashlib\nhashlib.sha256(b'x')\n", False),
    ],
)
def test_every_opt_out_is_a_finding(tmp_path, body: str, flagged: bool) -> None:
    _pyfile(tmp_path, "m.py", body)
    findings = [f for f in crypto_bom._optout_findings([tmp_path]) if f.provider == FIPS_OPT_OUT]
    assert bool(findings) is flagged
    for f in findings:
        assert f.artifact.startswith(str(tmp_path / "m.py") + ":")


@pytest.mark.spec("req-fips-optout-inventory-1")
def test_a_candidate_that_does_not_parse_is_recorded_not_skipped(tmp_path) -> None:
    _pyfile(tmp_path, "py2.py", "Q = 'fips=no'\nprint 'not python 3'\n")
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert finding.boundary is Boundary.UNREACHED and "does not parse" in finding.detail


@pytest.mark.spec("req-fips-optout-inventory-1")
def test_an_unreadable_candidate_fails_closed(tmp_path, monkeypatch) -> None:
    path = _pyfile(tmp_path, "locked.py", "Q = 'fips=no'\n")
    real_read_bytes = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self == path:
            raise PermissionError("denied")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert finding.boundary is None and finding.is_failure and "unreadable" in finding.detail


@pytest.mark.spec("req-fips-optout-inventory-5")
def test_tap_s_own_tests_and_the_self_check_are_not_inventoried(tmp_path) -> None:
    own = tmp_path / "tap_grid"
    (own / "tests").mkdir(parents=True)
    _pyfile(own / "tests", "test_x.py", "import hashlib\nhashlib.md5(b'x', usedforsecurity=False)\n")
    (tmp_path / "tap").mkdir()
    _pyfile(tmp_path / "tap", "fips.py", "import _hashlib\n_hashlib.new('md5', b'x', usedforsecurity=False)\n")
    assert crypto_bom._optout_findings([tmp_path], own_test_roots=[own]) == []


@pytest.mark.spec("req-fips-optout-inventory-5")
@pytest.mark.parametrize("where", [("tests", "helpers.py"), ("pkg", "test_x.py")])
def test_a_dependency_s_test_code_is_inventoried(tmp_path, where: tuple[str, str]) -> None:
    """A dependency or plugin ships its tests beside its code, importable; only TAP's own suite is exempt."""
    dep = tmp_path / "site-packages" / "somedep" / where[0]
    dep.mkdir(parents=True)
    _pyfile(dep, where[1], "import hashlib\nhashlib.md5(b'x', usedforsecurity=False)\n")
    own = tmp_path / "tap_grid"
    own.mkdir()
    [finding] = crypto_bom._optout_findings([tmp_path / "site-packages", own], own_test_roots=[own])
    assert finding.is_failure and "FIPS_OPT_OUTS" in finding.detail


@pytest.mark.spec("req-fips-optout-inventory-2")
def test_an_undispositioned_opt_out_fails_the_gate(tmp_path) -> None:
    _pyfile(tmp_path, "new_dep.py", "import hashlib\nhashlib.md5(b'x', usedforsecurity=False)\n")
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert finding.boundary is None and finding.is_failure
    assert "FIPS_OPT_OUTS" in finding.detail


@pytest.mark.spec("req-fips-optout-inventory-2")
def test_a_reviewed_opt_out_is_recorded_not_failed(tmp_path, monkeypatch) -> None:
    body = "import hashlib\nhashlib.md5(b'x', usedforsecurity=False)\n"
    _pyfile(tmp_path, "cachekey.py", body)
    reviewed = Disposition(
        "*/cachekey.py::", FIPS_OPT_OUT, Boundary.NON_SECURITY_USE, "cache key", "rid", count=1, digest=_digest(body)
    )
    monkeypatch.setattr(crypto_bom, "FIPS_OPT_OUTS", (reviewed,))
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert finding.boundary is Boundary.NON_SECURITY_USE and not finding.is_failure
    assert finding.detail == "cache key"


@pytest.mark.spec("req-fips-optout-inventory-2")
def test_a_review_covers_one_function_not_the_whole_file(tmp_path, monkeypatch) -> None:
    (tmp_path / "django" / "utils").mkdir(parents=True)
    body = (
        "from hashlib import md5\n"
        "def set_response_etag(r):\n    return md5(r, usedforsecurity=False)\n"
        "def sign_session(r):\n    return md5(r, usedforsecurity=False)\n"
    )
    _pyfile(tmp_path / "django" / "utils", "cache.py", body)
    reviewed = Disposition(
        "django/utils/cache.py::set_response_etag",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "etag",
        "rid",
        count=1,
        digest=_digest(body, "set_response_etag"),
    )
    monkeypatch.setattr(crypto_bom, "FIPS_OPT_OUTS", (reviewed,))
    by_line = {f.artifact.rsplit(":", 1)[1]: f for f in crypto_bom._optout_findings([tmp_path])}
    assert not by_line["3"].is_failure, "the reviewed function stays reviewed"
    assert by_line["5"].is_failure and "sign_session" in by_line["5"].detail, "a new function is a new finding"


@pytest.mark.spec("req-fips-optout-inventory-2")
def test_an_opt_out_added_inside_a_reviewed_function_fails(tmp_path, monkeypatch) -> None:
    (tmp_path / "django" / "utils").mkdir(parents=True)
    body = (
        "from hashlib import md5\n"
        "def set_response_etag(r):\n"
        "    Q = 'provider=default'\n"
        "    return md5(r, usedforsecurity=False)\n"
    )
    _pyfile(tmp_path / "django" / "utils", "cache.py", body)
    # The digest matches the code as it stands, so only the count can fail it.
    reviewed = Disposition(
        "django/utils/cache.py::set_response_etag",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "etag",
        "rid",
        count=1,
        digest=_digest(body, "set_response_etag"),
    )
    monkeypatch.setattr(crypto_bom, "FIPS_OPT_OUTS", (reviewed,))
    findings = crypto_bom._optout_findings([tmp_path])
    assert len(findings) == 2 and all(f.is_failure for f in findings)
    assert "2 opt-outs" in findings[0].detail and "1 were reviewed" in findings[0].detail


@pytest.mark.spec("req-fips-optout-inventory-1")
def test_a_long_string_is_still_parsed(tmp_path) -> None:
    _pyfile(tmp_path, "long.py", "Q = 'fips=no,' + 'a' * 0\nR = '" + "fips=no," + "a" * 200 + "'\n")
    assert [f for f in crypto_bom._optout_findings([tmp_path]) if f.is_failure]


@pytest.mark.spec("req-fips-optout-inventory-2")
def test_every_reviewed_opt_out_carries_a_reason() -> None:
    assert FIPS_OPT_OUTS, "the inventory is empty — the scan or the table is broken"
    for d in FIPS_OPT_OUTS:
        assert d.provider == FIPS_OPT_OUT and d.boundary in (Boundary.NON_SECURITY_USE, Boundary.UNREACHED), d
        path, sep, scope = d.artifact.partition("::")
        assert sep and scope and ":" not in path, f"name a file and its function, never a line: {d.artifact}"
        assert len(d.rationale.split()) >= 8, f"{d.artifact}: a reason, not a label"
        assert isinstance(d.count, int) and d.count >= 1, f"{d.artifact}: state how many opt-outs were reviewed"
        assert d.digest and len(d.digest) == 64, f"{d.artifact}: record the digest of the code that was reviewed"


_REVIEWED = (
    "from hashlib import md5\n"
    "def set_response_etag(r):\n"
    "    def helper(b):\n"
    "        return md5(b, usedforsecurity=False)\n"
    "    return helper(r.content)\n"
)


def _reviewed_etag() -> Disposition:
    return Disposition(
        "django/utils/cache.py::set_response_etag*",
        FIPS_OPT_OUT,
        Boundary.NON_SECURITY_USE,
        "etag",
        "rid",
        count=1,
        digest=_digest(_REVIEWED, "set_response_etag"),
    )


@pytest.mark.spec("req-fips-optout-inventory-4")
@pytest.mark.parametrize(
    ("edit", "rearmed"),
    [
        # A code change anywhere in the reviewed function, even with the opt-out itself untouched.
        (("return helper(r.content)", "return helper(r.headers)"), True),
        # The nested helper's edit re-arms its parent's review: the unit is the outermost function.
        (("return md5(b, usedforsecurity=False)", "return md5(b + b, usedforsecurity=False)"), True),
        # Comments and formatting are not code.
        (("    return helper(r.content)\n", "    return helper( r.content )  # etag\n"), False),
    ],
)
def test_an_edit_to_a_reviewed_function_re_arms_its_review(
    tmp_path, monkeypatch, edit: tuple[str, str], rearmed: bool
) -> None:
    (tmp_path / "django" / "utils").mkdir(parents=True)
    _pyfile(tmp_path / "django" / "utils", "cache.py", _REVIEWED.replace(*edit))
    monkeypatch.setattr(crypto_bom, "FIPS_OPT_OUTS", (_reviewed_etag(),))
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert finding.is_failure is rearmed, finding.detail
    if rearmed:
        assert "reviewed code changed" in finding.detail and "digest" in finding.detail


@pytest.mark.spec("req-fips-optout-inventory-4")
def test_the_review_digest_is_full_length_over_the_claim_stamp_material() -> None:
    """Full SHA-256, so a collision search is out of reach; same material, so it extends the 12-hex stamp."""
    unit = ast.parse(_REVIEWED).body[0]
    assert len(full_code_hash_of(unit)) == 64
    assert full_code_hash_of(unit)[:12] == code_hash_of(unit)


@pytest.mark.spec("req-fips-optout-inventory-4")
def test_an_edit_elsewhere_in_the_file_keeps_the_review(tmp_path, monkeypatch) -> None:
    (tmp_path / "django" / "utils").mkdir(parents=True)
    _pyfile(tmp_path / "django" / "utils", "cache.py", _REVIEWED + "def unrelated():\n    return 2\n")
    monkeypatch.setattr(crypto_bom, "FIPS_OPT_OUTS", (_reviewed_etag(),))
    [finding] = crypto_bom._optout_findings([tmp_path])
    assert not finding.is_failure, finding.detail


@pytest.mark.spec("req-fips-optout-inventory-2")
@pytest.mark.parametrize(
    "body",
    [
        "from requests.auth import HTTPDigestAuth\n",
        "import requests\nrequests.get('u', auth=requests.auth.HTTPDigestAuth('a', 'b'))\n",
        "import requests.auth\nauth = getattr(requests.auth, 'HTTPDigestAuth')('u', 'p')\n",
    ],
)
def test_reaching_a_security_opt_out_is_must_fix(tmp_path, body: str) -> None:
    _pyfile(tmp_path, "plugin.py", body)
    reached = [f for f in crypto_bom._source_findings([tmp_path]) if f.provider == f"{FIPS_OPT_OUT}-reached"]
    assert reached and all(f.boundary is Boundary.MUST_FIX and f.is_failure for f in reached)


@pytest.mark.spec("req-fips-optout-inventory-2")
@pytest.mark.skipif(not Path("/app/.venv").is_dir(), reason="needs the image's installed environment")
def test_the_installed_environment_has_no_unreviewed_opt_out() -> None:
    unreviewed = [f for f in crypto_bom.core_report().findings if f.provider == FIPS_OPT_OUT and f.is_failure]
    assert not unreviewed, "\n".join(f"{f.artifact}: {f.detail}" for f in unreviewed)


@pytest.mark.spec("req-fips-optout-inventory-3")
def test_activation_keeps_default_behind_fips_yes() -> None:
    text = ACTIVATION_SCRIPT.read_text(encoding="utf-8")
    assert "require 'default = default_sect'" in text
    assert "require 'default_properties = fips=yes'" in text
    assert "require_absent 'legacy = legacy_sect'" in text, "Chainguard's legacy provider must stay off"
    assert 'sh "$(dirname "$0")/prove-fips-governs.sh"' in text, "the system activation must run the proof"


@pytest.mark.spec("req-fips-optout-inventory-3")
def test_the_proof_has_refusals_and_positive_controls() -> None:
    text = PROOF_SCRIPT.read_text(encoding="utf-8")
    assert "if md5; then fatal" in text and "if chacha20; then fatal" in text, "plain requests must be refused"
    assert "md5 -propquery '-fips' || fatal" in text, "the explicit non-security MD5 path must work"
    assert "chacha20 -propquery '-fips' || fatal" in text, "the ChaCha20 refusal needs its positive control"
    assert "$(seq" not in text, "no tool whose absence turns a probe into a false pass"


@pytest.mark.spec("req-fips-optout-inventory-3")
@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: str(p.relative_to(REPO_ROOT)))
def test_both_activations_load_default_and_run_the_proof(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")
    assert "'default = default_sect'" in text and "'default_properties = fips=yes'" in text, dockerfile
    assert "RUN sh /opt/ossl/prove-fips-governs.sh" in text, f"{dockerfile}: the rollback activation must run the proof"
    assert "COPY docker/activate-fips-system-wide.sh docker/prove-fips-governs.sh /opt/ossl/" in text, dockerfile


# Exit codes: 0 = as required, 1 = an ordinary request reached a non-approved algorithm,
# 2 = the explicit non-security path failed.
PROBE = """
import hashlib, sys
try:
    hashlib.md5(b"x")
    print("plain md5 ALLOWED"); sys.exit(1)
except ValueError:
    pass
try:
    hashlib.md5(b"x", usedforsecurity=False)
except ValueError as exc:
    print(f"non-security md5 failed: {exc!r}"); sys.exit(2)
"""


@pytest.mark.spec("req-fips-optout-inventory-3")
@pytest.mark.skipif(os.environ.get("TAP_FIPS_MODE") != "1", reason="the image declares FIPS off")
def test_only_an_explicit_opt_out_reaches_md5() -> None:
    result = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — a fresh interpreter IS the test (L18); argv list, no shell, a literal probe  # nosec B603  # noqa: S603
        [sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, f"{result.stdout}{result.stderr}"


SCOPE = pytest.mark.spec("req-fips-optout-inventory-6")

_LOCK = {
    "package": [
        {
            "name": "tap",
            "dependencies": [{"name": "Django"}, {"name": "psycopg", "extra": ["c"]}],
            "dev-dependencies": {"dev": [{"name": "coverage"}]},
        },
        {"name": "django", "dependencies": [{"name": "asgiref"}]},
        {"name": "asgiref"},
        {"name": "psycopg", "optional-dependencies": {"c": [{"name": "psycopg-c"}], "s3": [{"name": "boto3"}]}},
        {"name": "psycopg-c"},
        {"name": "coverage"},
        {"name": "boto3", "dependencies": [{"name": "botocore"}]},
        {"name": "botocore"},
    ]
}


@SCOPE
def test_the_core_closure_follows_dependencies_groups_and_requested_extras_only() -> None:
    closure = crypto_bom.core_locked_closure(_LOCK)
    assert closure == {"django", "asgiref", "psycopg", "psycopg-c", "coverage"}
    assert "botocore" not in closure, "an extra nobody requested is not core's"


@SCOPE
def test_a_lock_without_tap_is_refused() -> None:
    with pytest.raises(ValueError):
        crypto_bom.core_locked_closure({"package": [{"name": "django"}]})


@SCOPE
def test_a_forked_name_contributes_every_record_and_an_unknown_reference_refuses() -> None:
    forked = {
        "package": [
            {"name": "tap", "dependencies": [{"name": "lib"}], "dependency-groups": {"dev": [{"name": "pytest"}]}},
            {"name": "lib", "version": "1", "dependencies": [{"name": "old-dep"}]},
            {"name": "lib", "version": "2", "dependencies": [{"name": "new-dep"}]},
            {"name": "old-dep"},
            {"name": "new-dep"},
            {"name": "pytest"},
        ]
    }
    assert crypto_bom.core_locked_closure(forked) == {"lib", "old-dep", "new-dep", "pytest"}
    dangling = {"package": [{"name": "tap", "dependencies": [{"name": "ghost"}]}]}
    with pytest.raises(ValueError, match="ghost"):
        crypto_bom.core_locked_closure(dangling)
    with pytest.raises(ValueError, match="locks no dependencies"):
        crypto_bom.core_locked_closure({"package": [{"name": "tap"}]})


@SCOPE
def test_names_are_canonicalised_as_pep_503_does() -> None:
    assert crypto_bom._norm_dist("Zope..Interface__x") == "zope-interface-x"


@SCOPE
def test_a_locked_dependency_without_a_file_list_widens_the_inventory(tmp_path, monkeypatch) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text('[[package]]\nname = "tap"\ndependencies = [{ name = "lib" }]\n\n[[package]]\nname = "lib"\n')

    class _NoRecord:
        metadata = {"Name": "lib"}
        files = None

    monkeypatch.setattr("importlib.metadata.distributions", lambda: [_NoRecord()])
    monkeypatch.setattr(crypto_bom, "_dependency_source_roots", lambda: (tmp_path,))
    assert crypto_bom._core_dependency_source_roots(lock) == (tmp_path,)


@SCOPE
def test_an_unreadable_lock_widens_the_inventory(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(crypto_bom, "_dependency_source_roots", lambda: (tmp_path,))
    assert crypto_bom._core_dependency_source_roots(tmp_path / "missing.lock") == (tmp_path,)


@SCOPE
def test_a_plugin_s_opt_out_is_not_inventoried(tmp_path) -> None:
    _pyfile(tmp_path, "collector.py", "import hashlib\n\ndef f(b):\n    return hashlib.md5(b, usedforsecurity=False)\n")
    report = crypto_bom.scan_plugin(tmp_path)
    assert not [f for f in report.findings if f.provider == FIPS_OPT_OUT]


@SCOPE
@pytest.mark.skipif(not Path("/app/uv.lock").is_file(), reason="needs the image's installed environment")
def test_the_installed_core_closure_is_read_from_the_lock() -> None:
    roots = crypto_bom._core_dependency_source_roots()
    assert any("/django/" in str(r) for r in roots), "django is core's and must be inventoried"
    assert not any("/tap_plugin/" in str(r) or "/botocore/" in str(r) for r in roots)
    found = {f.artifact for f in crypto_bom._optout_findings(roots) if f.provider == FIPS_OPT_OUT}
    assert any("django/db/backends/utils.py" in a for a in found), "a reviewed core-dependency opt-out is still found"
