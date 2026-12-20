"""SAML dependency under FIPS (tap_auth/specs/spec-tap-auth-saml-v0.md, req-tap-auth-saml-dependency).

The SAML provider type checks signatures through `xmlsec` (python3-saml's backend). These tests
prove the dependency itself is shaped right before any provider uses it:

  - `xmlsec` and `lxml` build from source, so their wheels' bundled OpenSSL and libxml2 never
    load (-3);
  - importing `xmlsec` maps no second OpenSSL core, and the boot gate imports it before it
    counts cores (-1);
  - FIPS refuses SHA-1 signing but not SHA-1 verification (-2), so python3-saml's policy (-6)
    and TAP's own allow-list (-7) each refuse SHA-1, each tested with the other off (Q159a).

They run in the session stack, against the image's own libraries.
"""

from __future__ import annotations

import importlib.metadata
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tap import fips
from tap_auth.providers.saml_algorithms import SamlAlgorithmRefused, check_signature_algorithms
from tap_auth.tests import saml_signing

_REPO = Path(__file__).resolve().parents[2]
_SOURCE_BUILT = ("lxml", "xmlsec")


@pytest.mark.spec("req-tap-auth-saml-dependency-3")
def test_xmlsec_and_lxml_are_forced_source_builds() -> None:
    pyproject = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    no_binary = pyproject["tool"]["uv"]["no-binary-package"]
    assert set(_SOURCE_BUILT) <= set(no_binary)


@pytest.mark.spec("req-tap-auth-saml-dependency-3")
@pytest.mark.parametrize("dist", _SOURCE_BUILT)
def test_installed_xmlsec_and_lxml_were_built_here(dist: str) -> None:
    """A wheel from PyPI is tagged manylinux/musllinux and carries a `<name>.libs` directory of
    bundled libraries. A local source build is tagged plain `linux_*` and bundles nothing."""
    distribution = importlib.metadata.distribution(dist)
    wheel = distribution.read_text("WHEEL") or ""
    tags = [line.split(":", 1)[1].strip() for line in wheel.splitlines() if line.startswith("Tag:")]
    assert tags, f"{dist}: no Tag line in its WHEEL metadata"
    assert all(tag.split("-")[-1].startswith("linux_") for tag in tags), f"{dist} came from a published wheel: {tags}"
    bundled = [str(f) for f in distribution.files or () if str(f).split("/", 1)[0].endswith(".libs")]
    assert not bundled, f"{dist} bundles its own libraries: {bundled}"


@pytest.mark.spec("req-tap-auth-saml-dependency-1")
def test_the_boot_gate_imports_xmlsec_before_counting_cores() -> None:
    assert "xmlsec" in fips.CRYPTO_LINKED_MODULES


@pytest.mark.spec("req-tap-auth-saml-dependency-1")
def test_xmlsec_maps_the_one_system_openssl_core() -> None:
    """Measured, not inferred: after importing `xmlsec` (and so libxmlsec1's OpenSSL backend),
    this process maps exactly one libcrypto, and xmlsec and lxml share one libxml2."""
    import lxml.etree
    import xmlsec

    maps = Path("/proc/self/maps").read_text(encoding="utf-8")
    assert "libxmlsec1-openssl" in maps, "xmlsec imported without mapping its OpenSSL backend"
    cores = fips.openssl_cores(maps)
    assert len(cores) == 1, f"more than one OpenSSL core after importing xmlsec: {sorted(cores)}"
    assert xmlsec.get_libxml_version() == lxml.etree.LIBXML_VERSION
    fips._assert_single_openssl_core()


# --- Signatures: what FIPS refuses, and what the two policy layers refuse (Q159a) ----------------

_NO_FIPS_CNF = "openssl_conf = o\n[o]\nproviders = p\n[p]\ndefault = d\n[d]\nactivate = 1\n"


def _run(op: str, *args: str, fips_loaded: bool, tmp_path: Path) -> str:
    """One helper operation in a child process, under the image's FIPS configuration or under a
    `default`-provider-only one. Returns the helper's single result line."""
    env = {k: v for k, v in os.environ.items() if k != "OPENSSL_CONF"}
    if not fips_loaded:
        cnf = tmp_path / "no-fips.cnf"
        cnf.write_text(_NO_FIPS_CNF, encoding="utf-8")
        env["OPENSSL_CONF"] = str(cnf)
    result = subprocess.run(  # nosec B603  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — this interpreter, a fixed test module, an operation name and test-made paths; no shell
        [sys.executable, "-m", "tap_auth.tests.saml_signing", op, *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=_REPO,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout.strip().splitlines()[-1]


@pytest.fixture
def signed(tmp_path: Path):
    """Key and certificate made at test time; returns a function that signs the synthetic Response.
    SHA-1 documents are signed with FIPS not loaded, because FIPS refuses SHA-1 signing."""
    assert _run("keygen", str(tmp_path), fips_loaded=True, tmp_path=tmp_path) == "ok"

    def _sign(sig: str, digest: str) -> Path:
        out = tmp_path / f"{sig.rsplit('#', 1)[-1]}-{digest.rsplit('#', 1)[-1]}.xml"
        fips_loaded = sig != saml_signing.RSA_SHA1 and digest != saml_signing.SHA1
        assert _run("sign", str(tmp_path), sig, digest, str(out), fips_loaded=fips_loaded, tmp_path=tmp_path) == "ok"
        return out

    return _sign


def test_the_two_configurations_are_what_they_claim(tmp_path: Path) -> None:
    """The control the rest stand on: the child under the image config has FIPS loaded, the
    child under the override does not."""
    assert "FIPS" in _run("providers", fips_loaded=True, tmp_path=tmp_path)
    assert "FIPS" not in _run("providers", fips_loaded=False, tmp_path=tmp_path)


@pytest.mark.spec("req-tap-auth-saml-dependency-2")
def test_fips_signs_and_verifies_sha256_and_refuses_sha1_signing(tmp_path: Path, signed) -> None:
    sha256 = signed(saml_signing.RSA_SHA256, saml_signing.SHA256)
    assert _run("verify", str(tmp_path), str(sha256), fips_loaded=True, tmp_path=tmp_path) == "ok"
    # Only the signature algorithm differs from the SHA-256 control above: same key, SHA-256 digest.
    # Without FIPS the same call signs, so the refusal is FIPS refusing RSA-SHA1 at the signing
    # step (xmlsec.Error), not a setup failure the helper would also report as `refused`.
    args = ("sign", str(tmp_path), saml_signing.RSA_SHA1, saml_signing.SHA256)
    assert _run(*args, str(tmp_path / "no-fips-sha1.xml"), fips_loaded=False, tmp_path=tmp_path) == "ok"
    refused = _run(*args, str(tmp_path / "fips-sha1.xml"), fips_loaded=True, tmp_path=tmp_path)
    assert refused.startswith("refused Error"), f"FIPS did not refuse RSA-SHA1 signing: {refused}"


@pytest.mark.spec("req-tap-auth-saml-dependency-2")
def test_fips_still_verifies_a_sha1_signature(tmp_path: Path, signed) -> None:
    """Measured 2026-12-15 and recorded so it cannot be assumed away again: FIPS 140-3 allows
    SHA-1 for verifying legacy signatures, so the crypto backend is NOT what refuses SHA-1. If this
    ever starts refusing, the policy layers below are still required; update the spec note."""
    sha1 = signed(saml_signing.RSA_SHA1, saml_signing.SHA1)
    assert _run("verify", str(tmp_path), str(sha1), fips_loaded=True, tmp_path=tmp_path) == "ok"


@pytest.mark.spec("req-tap-auth-saml-dependency-6")
@pytest.mark.parametrize("fips_loaded", [False, True], ids=["fips-not-loaded", "fips-loaded"])
def test_python3_saml_policy_alone_refuses_sha1(tmp_path: Path, signed, fips_loaded: bool) -> None:
    """python3-saml's `rejectDeprecatedAlgorithm`, with TAP's check not in the path. Off, the same
    document passes the policy step: the refusal is the policy's and nothing else's."""
    from onelogin.saml2.errors import OneLogin_Saml2_ValidationError as Refusal

    cases = (
        (signed(saml_signing.RSA_SHA1, saml_signing.SHA1), Refusal.DEPRECATED_SIGNATURE_METHOD),
        (signed(saml_signing.RSA_SHA256, saml_signing.SHA1), Refusal.DEPRECATED_DIGEST_METHOD),
    )
    for doc, code in cases:
        on = _run("policy", str(doc), "1", fips_loaded=fips_loaded, tmp_path=tmp_path)
        off = _run("policy", str(doc), "0", fips_loaded=fips_loaded, tmp_path=tmp_path)
        assert on == f"refused OneLogin_Saml2_ValidationError {code}", on
        assert off == "ok", off
    sha256 = signed(saml_signing.RSA_SHA256, saml_signing.SHA256)
    assert _run("policy", str(sha256), "1", fips_loaded=fips_loaded, tmp_path=tmp_path) == "ok"


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_tap_check_alone_refuses_sha1_where_python3_saml_policy_is_off(tmp_path: Path, signed) -> None:
    """TAP's allow-list, with python3-saml's policy switched off: the policy passes the document,
    and TAP's check is what refuses it."""
    for doc in (signed(saml_signing.RSA_SHA1, saml_signing.SHA1), signed(saml_signing.RSA_SHA256, saml_signing.SHA1)):
        assert _run("policy", str(doc), "0", fips_loaded=True, tmp_path=tmp_path) == "ok"
        with pytest.raises(SamlAlgorithmRefused, match="signature_algorithm_refused"):
            check_signature_algorithms(doc.read_bytes())
    check_signature_algorithms(signed(saml_signing.RSA_SHA256, saml_signing.SHA256).read_bytes())


def _with_signature(sig: str | None, digest: str | None, *, second: tuple[str, str] | None = None) -> bytes:
    def block(s: str | None, d: str | None) -> str:
        sm = f'<ds:SignatureMethod Algorithm="{s}"/>' if s else "<ds:SignatureMethod/>"
        dm = f'<ds:DigestMethod Algorithm="{d}"/>' if d else "<ds:DigestMethod/>"
        return f'<ds:Signature><ds:SignedInfo>{sm}<ds:Reference URI="#_a">{dm}</ds:Reference></ds:SignedInfo></ds:Signature>'

    extra = block(*second) if second else ""
    return (f'<r xmlns:ds="{saml_signing.DS}"><a ID="_a">{block(sig, digest)}</a><b>{extra}</b></r>').encode()


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
@pytest.mark.parametrize(
    "document",
    [
        pytest.param(_with_signature(None, saml_signing.SHA256), id="no-signature-algorithm"),
        pytest.param(_with_signature(saml_signing.RSA_SHA256, None), id="no-digest-algorithm"),
        pytest.param(_with_signature("http://www.w3.org/2000/09/xmldsig#dsa-sha1", saml_signing.SHA256), id="dsa-sha1"),
        pytest.param(_with_signature("http://www.w3.org/2000/09/xmldsig#hmac-sha1", saml_signing.SHA256), id="hmac"),
        pytest.param(
            _with_signature(saml_signing.RSA_SHA256, "http://www.w3.org/2001/04/xmldsig-more#md5"), id="md5-digest"
        ),
        pytest.param(
            _with_signature(
                saml_signing.RSA_SHA256, saml_signing.SHA256, second=(saml_signing.RSA_SHA1, saml_signing.SHA1)
            ),
            id="weak-second-signature",
        ),
        pytest.param(
            f'<r xmlns:ds="{saml_signing.DS}"><ds:Signature><ds:SignedInfo/></ds:Signature></r>'.encode(),
            id="signature-without-methods",
        ),
        pytest.param(b'<!DOCTYPE r [<!ENTITY x "y">]><r>&x;</r>', id="dtd"),
        pytest.param(b"<r><unclosed></r>", id="malformed"),
    ],
)
def test_tap_check_refuses_everything_outside_the_allow_list(document: bytes) -> None:
    with pytest.raises(SamlAlgorithmRefused, match="signature_algorithm_refused"):
        check_signature_algorithms(document)


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
@pytest.mark.parametrize(
    ("sig", "digest"),
    [
        ("http://www.w3.org/2001/04/xmldsig-more#rsa-sha256", "http://www.w3.org/2001/04/xmlenc#sha256"),
        ("http://www.w3.org/2001/04/xmldsig-more#rsa-sha384", "http://www.w3.org/2001/04/xmldsig-more#sha384"),
        ("http://www.w3.org/2001/04/xmldsig-more#rsa-sha512", "http://www.w3.org/2001/04/xmlenc#sha512"),
    ],
)
def test_tap_check_accepts_rsa_over_sha2(sig: str, digest: str) -> None:
    check_signature_algorithms(_with_signature(sig, digest))


def _signature(inner: str) -> bytes:
    return f'<r xmlns:ds="{saml_signing.DS}" xmlns:xenc="http://www.w3.org/2001/04/xmlenc#">{inner}</r>'.encode()


_GOOD_SIGNED_INFO = (
    f'<ds:SignatureMethod Algorithm="{saml_signing.RSA_SHA256}"/>'
    f'<ds:Reference URI="#_a"><ds:DigestMethod Algorithm="{saml_signing.SHA256}"/></ds:Reference>'
)


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
@pytest.mark.parametrize(
    "document",
    [
        pytest.param(
            _signature(
                f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}"
                '<ds:Reference URI="#_b"/></ds:SignedInfo></ds:Signature>'
            ),
            id="second-reference-without-digest",
        ),
        pytest.param(
            _signature(
                f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}</ds:SignedInfo>"
                f'<ds:KeyInfo><ds:DigestMethod Algorithm="{saml_signing.SHA1}"/></ds:KeyInfo></ds:Signature>'
            ),
            id="weak-digest-elsewhere-in-the-signature",
        ),
        pytest.param(
            _signature(
                f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}</ds:SignedInfo>"
                f'<ds:Object><ds:SignatureMethod Algorithm="{saml_signing.RSA_SHA1}"/></ds:Object></ds:Signature>'
            ),
            id="weak-method-elsewhere-in-the-signature",
        ),
    ],
)
def test_tap_check_reads_every_method_inside_a_signature(document: bytes) -> None:
    """Codex review, PR# 1985 - tap: not only the fixed SignedInfo paths, and every Reference."""
    with pytest.raises(SamlAlgorithmRefused, match="signature_algorithm_refused"):
        check_signature_algorithms(document)


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_a_digest_outside_any_signature_is_not_a_signature_algorithm() -> None:
    """RSA-OAEP key transport in an encrypted assertion names its own digest, often SHA-1; it is
    not a signature algorithm, so this check leaves it to the decryption step."""
    check_signature_algorithms(
        _signature(
            f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}</ds:SignedInfo></ds:Signature>"
            '<xenc:EncryptedKey><xenc:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#rsa-oaep-mgf1p">'
            f'<ds:DigestMethod Algorithm="{saml_signing.SHA1}"/></xenc:EncryptionMethod></xenc:EncryptedKey>'
        )
    )


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_a_refusal_repeats_only_a_known_identifier() -> None:
    """Codex and Grok review, PR# 1985 - tap: the `Algorithm` value is untrusted input, W3C-shaped or not."""
    with pytest.raises(SamlAlgorithmRefused) as refused:
        check_signature_algorithms(_with_signature(saml_signing.RSA_SHA1, saml_signing.SHA256))
    assert saml_signing.RSA_SHA1 in str(refused.value)
    planted = "x<script>_LEAK_CANARY</script>"
    with pytest.raises(SamlAlgorithmRefused) as refused:
        check_signature_algorithms(_with_signature(planted.replace("<", "&lt;"), saml_signing.SHA256))
    assert "_LEAK_CANARY" not in str(refused.value)
    assert "does not recognise" in str(refused.value)
    shaped = "https://www.w3.org/caller-chosen-path_LEAK_CANARY"
    with pytest.raises(SamlAlgorithmRefused) as refused:
        check_signature_algorithms(_with_signature(shaped, saml_signing.SHA256))
    assert "_LEAK_CANARY" not in str(refused.value)


def _signed_info_with(transform_xml: str) -> bytes:
    return _signature(
        f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}</ds:SignedInfo>{transform_xml}</ds:Signature>"
    ).replace(
        b'<ds:Reference URI="#_a">',
        b'<ds:Reference URI="#_a"><ds:Transforms>' + transform_xml.encode() + b"</ds:Transforms>",
    )


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
@pytest.mark.parametrize(
    "inner",
    [
        pytest.param('<ds:Transform Algorithm="http://www.w3.org/TR/1999/REC-xslt-19991116"/>', id="xslt"),
        pytest.param('<ds:Transform Algorithm="http://www.w3.org/TR/1999/REC-xpath-19991116"/>', id="xpath"),
    ],
)
def test_tap_check_refuses_a_transform_outside_the_allow_list(inner: str) -> None:
    """XSLT and XPath run inside verification; refused before it (AI review, PR# 2017 - tap)."""
    with pytest.raises(SamlAlgorithmRefused, match="Transform"):
        check_signature_algorithms(_signed_info_with(inner))


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_tap_check_refuses_a_retrieval_method() -> None:
    document = _signature(
        f"<ds:Signature><ds:SignedInfo>{_GOOD_SIGNED_INFO}</ds:SignedInfo>"
        '<ds:KeyInfo><ds:RetrievalMethod URI="https://attacker.example/key"/></ds:KeyInfo></ds:Signature>'
    )
    with pytest.raises(SamlAlgorithmRefused, match="RetrievalMethod"):
        check_signature_algorithms(document)


@pytest.mark.spec("req-tap-auth-saml-dependency-7")
def test_tap_check_accepts_the_transforms_saml_signatures_use() -> None:
    standard = (
        '<ds:Transform Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature"/>'
        '<ds:Transform Algorithm="http://www.w3.org/2001/10/xml-exc-c14n#"/>'
    )
    check_signature_algorithms(_signed_info_with(standard))
