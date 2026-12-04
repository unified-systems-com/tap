"""SBOM generation lane — pure-function tests (spec-cicd-sbom.md).

scripts/sbom/generate.py's orchestration (docker + syft) runs only in the
publish pipeline; everything decision-bearing — supplemental loading/schema,
injection into both formats, conformance minimum-elements, canaries, vendored
schema validation — is a pure function tested here.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("sbom_generate", _REPO_ROOT / "scripts" / "sbom" / "generate.py")
assert _spec is not None and _spec.loader is not None
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)

WEB_SUPPLEMENTAL = _REPO_ROOT / "docker" / "sbom-supplemental.json"
DB_SUPPLEMENTAL = _REPO_ROOT / "docker" / "postgres" / "sbom-supplemental.json"
NGINX_SUPPLEMENTAL = _REPO_ROOT / "docker" / "nginx" / "sbom-supplemental.json"

#: The Dockerfile that builds each image — the authoring site for every copied-image
#: component's version and digest since tap#225.
DOCKERFILES = {
    WEB_SUPPLEMENTAL: _REPO_ROOT / "Dockerfile",
    DB_SUPPLEMENTAL: _REPO_ROOT / "docker" / "postgres" / "Dockerfile",
    NGINX_SUPPLEMENTAL: _REPO_ROOT / "docker" / "nginx" / "Dockerfile",
}


def _supplemental(path: Path) -> dict[str, object]:
    """Load AND derive — the shape generation actually injects (tap#225).

    ``load_supplemental`` alone no longer yields a usable component: a copied-image
    entry has no version until the Dockerfile pin is joined to it. Tests that assert on
    injected content must go through the same join the publish lane does, or they would
    pass against a manifest shape that is never generated from.
    """
    manifest: dict[str, object] = gen.derive_copied_image_facts(gen.load_supplemental(path), DOCKERFILES[path])
    return manifest


def _minimal_cdx(components: list[dict[str, object]]) -> dict[str, object]:
    """A minimal-but-conformant CycloneDX 1.6 document, as syft would emit."""
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": "urn:uuid:3e671687-395b-41f5-a30f-a58921a69b79",
        "version": 1,
        "metadata": {
            "timestamp": "2026-08-20T00:00:00Z",
            "tools": {"components": [{"type": "application", "name": "syft", "version": "1.51.0"}]},
        },
        "components": components,
        "dependencies": [{"ref": components[0]["bom-ref"]}] if components else [],
    }


def _component(name: str, version: str = "1.0", **extra: object) -> dict[str, object]:
    return {
        "type": "library",
        "bom-ref": f"pkg:{name}",
        "name": name,
        "version": version,
        "purl": f"pkg:generic/{name}@{version}",
        **extra,
    }


def _web_base_components() -> list[dict[str, object]]:
    return [
        _component("tap", "0.1.3"),
        _component("django", "6.0.8"),
        _component("openssl-4.0", "4.0.3"),
        # The js-vendor lockfile closure (req-cicd-sbom-13): canaried so a
        # silently-dropped package-lock seam reds the publish.
        _component("htmx.org", "2.0.4"),
        _component("echarts", "6.1.0"),
        _component("tabulator-tables", "6.3.0"),
        _component("cytoscape", "3.30.4"),
    ]


FAKE_HASHES = {"openssl-fips-provider": "a" * 64, "uv": "b" * 64, "uvx": "c" * 64}


# --- supplemental manifests -------------------------------------------------


@pytest.mark.parametrize("path", [WEB_SUPPLEMENTAL, DB_SUPPLEMENTAL, NGINX_SUPPLEMENTAL], ids=["web", "db", "nginx"])
@pytest.mark.spec("req-cicd-sbom-3-1")
def test_committed_supplemental_manifests_validate(path: Path) -> None:
    manifest = gen.load_supplemental(path)
    assert manifest["format"] == "tap-sbom-supplemental/1"


def test_web_supplemental_declares_the_three_components() -> None:
    names = [c["name"] for c in gen.load_supplemental(WEB_SUPPLEMENTAL)["components"]]
    assert names == ["openssl-fips-provider", "uv", "uvx"]


@pytest.mark.spec("req-cicd-sbom-3-2")
def test_supplemental_schema_rejects_missing_required_field(tmp_path: Path) -> None:
    import jsonschema

    broken = json.loads(WEB_SUPPLEMENTAL.read_text())
    del broken["components"][0]["license"]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(broken))
    with pytest.raises(jsonschema.ValidationError):
        gen.load_supplemental(bad)


# --- injection + schema validation ------------------------------------------


@pytest.mark.spec("req-cicd-sbom-3-3")
def test_injected_cdx_schema_validates_and_carries_hashes() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components()), supplemental, FAKE_HASHES, coverage="test coverage")
    gen.validate_schema(doc, "cyclonedx")
    injected = {
        c["name"]: c
        for c in doc["components"]
        if any(p.get("name") == "tap:supplemental" for p in c.get("properties", []))
    }
    assert set(injected) == {"openssl-fips-provider", "uv", "uvx"}
    assert injected["uv"]["hashes"] == [{"alg": "SHA-256", "content": "b" * 64}]
    assert any(p["name"] == "tap:coverage" for p in doc["metadata"]["properties"])
    # The provider's validation status is DERIVED from the pin, never authored in the manifest.
    from tap.fips_pins import read_pins

    props = {p["name"]: p["value"] for p in injected["openssl-fips-provider"]["properties"]}
    assert props["tap:fips-validation"] == read_pins().status_clause()
    assert "tap:fips-validation" not in {p["name"] for p in injected["uv"]["properties"]}


@pytest.mark.spec("req-fips-pin-currency-8")
def test_fips_validation_property_refuses_a_disagreeing_manifest() -> None:
    """A manifest version off the pin, or a hand-written certificate that disagrees, fails closed."""
    from tap.fips_pins import read_pins

    pins = read_pins()
    base = {
        "name": "openssl-fips-provider",
        "source_kind": "self-built",
        "path": "/usr/lib/ossl-modules/fips.so",
        "version": pins.version,
        "_description": "x",
    }
    assert gen.fips_validation_property(base) == {"name": "tap:fips-validation", "value": pins.status_clause()}
    assert gen.fips_validation_property({**base, "name": "uv", "path": "/bin/uv"}) is None
    assert gen.fips_validation_property({**base, "name": "other-fips-thing", "path": "/usr/lib/other.so"}) is None
    with pytest.raises(SystemExit):
        gen.fips_validation_property({**base, "version": "0.0.0"})
    with pytest.raises(SystemExit):
        gen.fips_validation_property({k: v for k, v in base.items() if k != "version"})
    with pytest.raises(SystemExit):
        gen.fips_validation_property({**base, "_description": "validated as CMVP #9999"})
    # The bare phrase is a claim too: refused whenever the pinned version has no certificate.
    phrase = {**base, "_description": "our FIPS-validated provider"}
    if pins.validation is None:
        with pytest.raises(SystemExit):
            gen.fips_validation_property(phrase)
    else:
        assert gen.fips_validation_property(phrase) is not None


@pytest.mark.spec("req-cicd-sbom-3-3")
def test_injected_spdx_schema_validates_with_describes_edges() -> None:
    supplemental = _supplemental(DB_SUPPLEMENTAL)
    base = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": "tap-db",
        "documentNamespace": "https://example.invalid/tap-db",
        "creationInfo": {"created": "2026-08-20T00:00:00Z", "creators": ["Tool: syft-1.51.0"]},
        "packages": [],
    }
    doc = gen.inject_spdx(base, supplemental, FAKE_HASHES)
    gen.validate_schema(doc, "spdx")
    assert doc["packages"][0]["SPDXID"] == "SPDXRef-TapSupplemental-openssl-fips-provider"
    assert doc["relationships"][0]["relationshipType"] == "DESCRIBES"


# --- conformance (req-cicd-sbom-11) ------------------------------------------


@pytest.mark.spec("req-cicd-sbom-11-1")
def test_minimum_elements_pass_on_conformant_doc() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components()), supplemental, FAKE_HASHES, coverage="x")
    assert gen.check_minimum_elements(doc) == []


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda d: d.pop("serialNumber"), "serialNumber"),
        (lambda d: d["metadata"].pop("timestamp"), "timestamp"),
        (lambda d: d.pop("dependencies"), "dependency relationships"),
        (lambda d: d["metadata"].pop("properties"), "tap:coverage"),
        (lambda d: d["components"][0].pop("version"), "missing name or version"),
    ],
)
@pytest.mark.spec("req-cicd-sbom-11-1")
def test_minimum_elements_fail_closed(mutate, expected: str) -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components()), supplemental, FAKE_HASHES, coverage="x")
    mutate(doc)
    problems = gen.check_minimum_elements(doc)
    assert any(expected in p for p in problems), problems


@pytest.mark.spec("req-cicd-sbom-11-2")
def test_purl_flood_detected() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    bare: list[dict[str, object]] = [
        {"type": "library", "bom-ref": f"b{i}", "name": f"c{i}", "version": "1"} for i in range(7)
    ]
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components() + bare), supplemental, FAKE_HASHES, coverage="x")
    assert any("lack purl/CPE" in p for p in gen.check_minimum_elements(doc))


# --- canaries (req-cicd-sbom-7) ----------------------------------------------


@pytest.mark.spec("req-cicd-sbom-12-6")
def test_source_built_derivation_from_real_config() -> None:
    """Derived, never declared: the real pyproject + lock name the set. The
    motivating FIPS members must be present with the right reasons."""
    root = Path(__file__).resolve().parents[2]
    sb = gen.derive_source_built(root / "pyproject.toml", root / "uv.lock")
    assert "no-binary-package" in sb["cryptography"]
    assert "sdist-only" in sb["psycopg-c"]


@pytest.mark.spec("req-cicd-sbom-12-6")
def test_source_built_derivation_rejects_paths_outside_tree() -> None:
    """CLI-supplied derivation inputs must stay inside the working tree
    (privileged publish job; agentic path-traversal hardening)."""
    with pytest.raises(ValueError):
        gen.derive_source_built(Path("/etc/passwd"), Path("/etc/hosts"))


@pytest.mark.spec("req-cicd-sbom-12-6")
def test_source_built_derivation_synthetic(tmp_path: Path) -> None:
    py = tmp_path / "pyproject.toml"
    py.write_text('[tool.uv]\nno-binary-package = ["Some.Forced_Pkg"]\n', encoding="utf-8")
    lock = tmp_path / "uv.lock"
    lock.write_text(
        '[[package]]\nname = "wheely"\n[package.sdist]\nurl = "x"\n[[package.wheels]]\nurl = "y"\n'
        '[[package]]\nname = "sdist-only-pkg"\n[package.sdist]\nurl = "x"\n',
        encoding="utf-8",
    )
    sb = gen.derive_source_built(py, lock, root=tmp_path)
    assert set(sb) == {"some-forced-pkg", "sdist-only-pkg"}  # PEP 503-normalized; wheely excluded


@pytest.mark.spec("req-cicd-sbom-12-6")
def test_source_built_marking_and_absence_fails_closed() -> None:
    cdx = _minimal_cdx([_component("cryptography", "46.0.0")])
    spdx = {"packages": [{"SPDXID": "x", "name": "cryptography"}]}
    problems = gen.mark_source_built(cdx, spdx, {"cryptography": "forced", "ghost-pkg": "sdist-only"})
    components = cdx["components"]
    assert isinstance(components, list)
    comp = components[0]
    marks = {p["name"]: p["value"] for p in comp.get("properties", [])}
    assert marks.get("tap:source-built") == "true" and marks.get("tap:source-built-reason") == "forced"
    assert "tap:source-built" in spdx["packages"][0].get("comment", "")
    assert len(problems) == 1 and "ghost-pkg" in problems[0]


@pytest.mark.spec("req-cicd-sbom-13-1")
def test_js_closure_libraries_are_web_canaries() -> None:
    """A dropped package-lock seam must red the publish, never shrink the SBOM."""
    required = set(gen.CANARIES["tap-web"]["required"])
    assert {"htmx.org", "echarts", "tabulator-tables", "cytoscape"} <= required


@pytest.mark.spec("req-cicd-sbom-13-2")
def test_js_declaration_is_exact_pinned_with_integrity() -> None:
    """package.json holds exact pins; every lock resolution carries an integrity hash."""
    import json as _json
    import re as _re

    root = Path(__file__).resolve().parents[2]
    manifest = _json.loads((root / "package.json").read_text(encoding="utf-8"))
    for name, version in manifest["dependencies"].items():
        assert _re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version), f"{name} is not exact-pinned: {version!r}"
    lock = _json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    resolved = {k: v for k, v in lock["packages"].items() if k}
    assert resolved, "lock has no resolved packages"
    for name, entry in resolved.items():
        assert entry.get("integrity", "").startswith("sha"), f"{name} lacks an integrity hash"


@pytest.mark.spec("req-cicd-sbom-7-1")
def test_the_openssl_canary_names_the_package_the_image_installs() -> None:
    """Wolfi names the OpenSSL line in the package (`openssl-4.0`), so the canary must follow it.

    The canary read `openssl` after both images moved to `openssl-4.0` (tap#1390), and every
    publish-images run on main went red from 2026-11-28, so v0.6.0 and v0.6.1 never published."""
    import re as _re

    root = Path(__file__).resolve().parents[2]
    installed = set(
        _re.findall(r"^\s+(openssl-[0-9]+\.[0-9]+)=", (root / "Dockerfile").read_text(encoding="utf-8"), _re.M)
    )
    assert len(installed) == 1, f"expected one pinned OpenSSL line in the Dockerfile, found {sorted(installed)}"
    required = {n for n in gen.CANARIES["tap-web"]["required"] if n.startswith("openssl")}
    assert required == installed


@pytest.mark.spec("req-cicd-sbom-7-1")
def test_the_nginx_canaries_name_the_packages_the_edge_image_installs() -> None:
    """tap-nginx's canaries are nginx and its one OpenSSL line, both read from docker/nginx/Dockerfile.

    The same trap as the web canary above: a canary naming a package the image no longer installs
    reds every publish, and one naming nothing the image ships proves nothing."""
    import re as _re

    text = DOCKERFILES[NGINX_SUPPLEMENTAL].read_text(encoding="utf-8")
    pinned = set(_re.findall(r"^\s+([a-z0-9.-]+)=\S+ \\$", text, _re.M))
    openssl_lines = {n for n in pinned if _re.fullmatch(r"openssl-[0-9]+\.[0-9]+", n)}
    assert (
        len(openssl_lines) == 1
    ), f"expected one pinned OpenSSL line in docker/nginx/Dockerfile, found {openssl_lines}"
    required = set(gen.CANARIES["tap-nginx"]["required"])
    assert required == {"nginx-mainline"} | openssl_lines
    assert required <= pinned


@pytest.mark.spec("req-cicd-sbom-7-1")
def test_canaries_pass_on_honest_web_doc() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components()), supplemental, FAKE_HASHES, coverage="x")
    assert gen.check_canaries(doc, "tap-web", supplemental) == []


@pytest.mark.spec("req-cicd-sbom-7-2")
def test_dropped_supplemental_component_is_a_red() -> None:  # every declared entry is a canary
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = _minimal_cdx(_web_base_components())  # no injection performed
    problems = gen.check_canaries(doc, "tap-web", supplemental)
    assert any("openssl-fips-provider" in p for p in problems)


@pytest.mark.spec("req-cicd-sbom-7-3")
def test_missing_tap_itself_is_a_red() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(
        _minimal_cdx([_component("django", "6.0.8"), _component("openssl-4.0", "4.0.3")]),
        supplemental,
        FAKE_HASHES,
        coverage="x",
    )
    assert any("tap" == p.split(": ")[-1] for p in gen.check_canaries(doc, "tap-web", supplemental))


@pytest.mark.spec("req-cicd-sbom-7-4")
def test_phantom_name_is_a_red() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(
        _minimal_cdx(_web_base_components() + [_component("my-test-package")]), supplemental, FAKE_HASHES, coverage="x"
    )
    assert any("forbidden phantom" in p for p in gen.check_canaries(doc, "tap-web", supplemental))


@pytest.mark.spec("req-cicd-sbom-7-4")
def test_forbidden_location_is_a_red() -> None:
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    smuggled = _component("sneaky")
    smuggled["evidence"] = {"occurrences": [{"location": "/opt/uv-cache-seed/archive-v0/x/METADATA"}]}
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components() + [smuggled]), supplemental, FAKE_HASHES, coverage="x")
    assert any("forbidden /opt/uv-cache-seed" in p for p in gen.check_canaries(doc, "tap-web", supplemental))


@pytest.mark.spec("req-cicd-sbom-11-3")
def test_minimum_elements_accepts_legacy_tools_array() -> None:
    """CycloneDX also serializes metadata.tools as a legacy array — no AttributeError."""
    supplemental = _supplemental(WEB_SUPPLEMENTAL)
    doc = gen.inject_cdx(_minimal_cdx(_web_base_components()), supplemental, FAKE_HASHES, coverage="x")
    doc["metadata"]["tools"] = [{"name": "syft", "version": "1.51.0"}]
    assert not any("metadata.tools" in p for p in gen.check_minimum_elements(doc))


# --- copied-image derivation (tap#225) --------------------------------------
#
# The version of a copied binary is authored in exactly one place — the Dockerfile
# COPY --from pin — and joined to its manifest entry at generation. These tests hold
# that join closed at both ends: the derived value must come from the Dockerfile, and
# the manifest must not be able to state one.


def _uv_pin_from_dockerfile() -> tuple[str, str]:
    """(version, full ref) for /bin/uv, read straight out of the Dockerfile.

    Read independently of the code under test — a test that asked
    `derive_copied_image_facts` what it derived would assert only that it is
    self-consistent.
    """
    for line in (_REPO_ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines():
        if line.startswith("COPY --from=ghcr.io/astral-sh/uv:"):
            ref = line.split("=", 1)[1].split()[0]
            return ref.split("@")[0].split(":")[-1], ref
    raise AssertionError("no uv COPY --from site in the Dockerfile")


@pytest.mark.spec("req-cicd-sbom-3-4")
def test_copied_image_facts_come_from_the_dockerfile_pin() -> None:
    version, ref = _uv_pin_from_dockerfile()
    components = _supplemental(WEB_SUPPLEMENTAL)["components"]
    assert isinstance(components, list)
    by_name = {c["name"]: c for c in components}
    for name in ("uv", "uvx"):
        assert by_name[name]["version"] == version
        assert by_name[name]["source"] == ref
        assert by_name[name]["purl"] == f"pkg:github/astral-sh/uv@{version}"
    # The dir-destination site lands BOTH binaries; neither may be left behind.
    assert by_name["uv"]["version"] == by_name["uvx"]["version"]


@pytest.mark.spec("req-cicd-sbom-3-4")
def test_a_bumped_pin_needs_no_second_edit(tmp_path: Path) -> None:
    """The done-test of tap#225: move the pin, the SBOM entry moves with it."""
    manifest = {
        "components": [
            {"name": "uv", "source_kind": "copied-image", "path": "/bin/uv", "purl_base": "pkg:github/astral-sh/uv"}
        ]
    }
    df = tmp_path / "Dockerfile"
    df.write_text(f"COPY --from=ghcr.io/astral-sh/uv:9.9.9@sha256:{'a' * 64} /uv /uvx /bin/\n", encoding="utf-8")
    comp = gen.derive_copied_image_facts(manifest, df)["components"][0]
    assert comp["version"] == "9.9.9"
    assert comp["purl"] == "pkg:github/astral-sh/uv@9.9.9"


@pytest.mark.spec("req-cicd-sbom-3-5")
@pytest.mark.parametrize("field", ["version", "source", "purl"])
def test_a_copied_image_component_may_not_author_a_derived_field(tmp_path: Path, field: str) -> None:
    """Removing the second copy only helps if it cannot quietly come back."""
    comp = {
        "name": "uv",
        "source_kind": "copied-image",
        "path": "/bin/uv",
        "purl_base": "pkg:github/astral-sh/uv",
        field: "0.0.1",
    }
    df = tmp_path / "Dockerfile"
    df.write_text(f"COPY --from=ghcr.io/astral-sh/uv:1.2.3@sha256:{'a' * 64} /uv /bin/uv\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        gen.derive_copied_image_facts({"components": [comp]}, df)


@pytest.mark.spec("req-cicd-sbom-3-5")
@pytest.mark.parametrize(
    "site",
    [
        "COPY --from=builder /uv /bin/uv",  # a build stage states no version
        "COPY --from=ghcr.io/astral-sh/uv:1.2.3 /uv /bin/uv",  # tag, no digest
        f"COPY --from=ghcr.io/astral-sh/uv@sha256:{'a' * 64} /uv /bin/uv",  # digest, no tag
        "COPY --from=ghcr.io/astral-sh/uv:1.2.3@sha256:deadbeef /uv /bin/uv",  # truncated digest
        "COPY --from=ghcr.io/astral-sh/uv:1.2.3@sha256:" + "a" * 64 + " /uv /bin/somewhere-else",  # wrong path
    ],
    ids=["build-stage", "no-digest", "no-tag", "short-digest", "path-mismatch"],
)
def test_an_underivable_component_fails_closed(tmp_path: Path, site: str) -> None:
    """NOT OBSERVABLE is not absent: a provenance that cannot be derived must stop the
    publish, never publish as though it were known."""
    df = tmp_path / "Dockerfile"
    df.write_text(site + "\n", encoding="utf-8")
    manifest = {
        "components": [
            {"name": "uv", "source_kind": "copied-image", "path": "/bin/uv", "purl_base": "pkg:github/astral-sh/uv"}
        ]
    }
    with pytest.raises(SystemExit):
        gen.derive_copied_image_facts(manifest, df)


@pytest.mark.spec("req-cicd-sbom-3-5")
def test_a_later_unpinned_copy_cannot_inherit_the_pinned_provenance(tmp_path: Path) -> None:
    """The LAST writer of a path is what ships, so it is what must be pinned.

    Codex seat on PR #627: picking "the pinned site" lets an overwriting
    `COPY --from=builder` inherit an upstream image's version and digest for bytes that
    never came from it — pinned provenance attested over different content.
    """
    manifest = {
        "components": [
            {"name": "uv", "source_kind": "copied-image", "path": "/bin/uv", "purl_base": "pkg:github/astral-sh/uv"}
        ]
    }
    df = tmp_path / "Dockerfile"
    df.write_text(
        f"COPY --from=ghcr.io/astral-sh/uv:1.2.3@sha256:{'a' * 64} /uv /bin/uv\n"
        "COPY --from=builder /different-bytes /bin/uv\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        gen.derive_copied_image_facts(manifest, df)


@pytest.mark.spec("req-cicd-sbom-3-5")
def test_two_pinned_writers_of_one_path_are_also_a_red(tmp_path: Path) -> None:
    """Ambiguity is refused, not resolved — even when both candidates are pinned.

    Which write survives depends on the stage graph and the build target, neither of
    which a COPY parser models. Picking the textually last one would be an assumption
    dressed as a derivation (Codex seat, PR #627).
    """
    manifest = {
        "components": [
            {"name": "uv", "source_kind": "copied-image", "path": "/bin/uv", "purl_base": "pkg:github/astral-sh/uv"}
        ]
    }
    df = tmp_path / "Dockerfile"
    df.write_text(
        f"COPY --from=ghcr.io/astral-sh/uv:1.2.3@sha256:{'a' * 64} /uv /bin/uv\n"
        f"COPY --from=ghcr.io/astral-sh/uv:4.5.6@sha256:{'b' * 64} /uv /bin/uv\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit):
        gen.derive_copied_image_facts(manifest, df)


@pytest.mark.spec("req-cicd-sbom-3-5")
@pytest.mark.parametrize(
    "base",
    ["pkg:github/astral-sh/uv@0.12.3", "pkg:github/astral-sh/uv?repository_url=x", "pkg:github/astral-sh/uv#sub"],
    ids=["version", "qualifier", "fragment"],
)
def test_schema_rejects_a_purl_base_that_smuggles_a_version(tmp_path: Path, base: str) -> None:
    """`purl_base` exists to be version-free; a base that already carries one would render
    `…@0.12.3@0.12.16` and hand a matcher the stale half (Codex seat, PR #627)."""
    import jsonschema

    broken = json.loads(WEB_SUPPLEMENTAL.read_text())
    next(c for c in broken["components"] if c["name"] == "uv")["purl_base"] = base
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(broken))
    with pytest.raises(jsonschema.ValidationError):
        gen.load_supplemental(bad)


@pytest.mark.spec("req-cicd-sbom-3-5")
def test_schema_forbids_a_copied_image_component_declaring_a_version(tmp_path: Path) -> None:
    """The schema is the first of the two ends: the manifest cannot even be written."""
    import jsonschema

    broken = json.loads(WEB_SUPPLEMENTAL.read_text())
    uv = next(c for c in broken["components"] if c["name"] == "uv")
    uv["version"] = "0.12.3"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(broken))
    with pytest.raises(jsonschema.ValidationError):
        gen.load_supplemental(bad)


@pytest.mark.spec("req-cicd-sbom-3-5")
def test_schema_requires_purl_base_on_a_copied_image_component(tmp_path: Path) -> None:
    import jsonschema

    broken = json.loads(WEB_SUPPLEMENTAL.read_text())
    uv = next(c for c in broken["components"] if c["name"] == "uv")
    del uv["purl_base"]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(broken))
    with pytest.raises(jsonschema.ValidationError):
        gen.load_supplemental(bad)


@pytest.mark.spec("req-cicd-sbom-3-6")
@pytest.mark.parametrize("field", ["source", "purl", "cpe"])
def test_self_built_identity_fields_must_name_the_pinned_version(field: str) -> None:
    """A stale `cpe` is the quiet one: it matches the advisory feed for a version the
    image does not ship, and reads as coverage while doing it."""
    from tap.fips_pins import read_pins

    pins = read_pins()
    base = {
        "name": "openssl-fips-provider",
        "source_kind": "self-built",
        "path": "/usr/lib/ossl-modules/fips.so",
        "version": pins.version,
        "_description": "x",
    }
    honest = {
        "source": f"https://example.invalid/openssl-{pins.version}/openssl-{pins.version}.tar.gz",
        "purl": f"pkg:generic/openssl-fips-provider@{pins.version}",
        "cpe": f"cpe:2.3:a:openssl:openssl:{pins.version}:*:*:*:*:*:*:*",
    }
    assert gen.fips_validation_property({**base, field: honest[field]}) is not None
    with pytest.raises(SystemExit):
        gen.fips_validation_property({**base, field: honest[field].replace(pins.version, "0.0.0")})


@pytest.mark.spec("req-cicd-sbom-3-6")
@pytest.mark.parametrize("field", ["source", "purl", "cpe"])
def test_a_stale_identity_field_cannot_pass_by_carrying_the_pin_elsewhere(field: str) -> None:
    """The check must PARSE each field, not search it.

    Codex seat on PR #627: a substring test is this whole PR's defect wearing the fix's
    clothes. `pkg:generic/openssl@0.0.0?download_url=…-3.0.22.tar.gz` contains the pin and
    still sends every matcher to 0.0.0 — the stale-CPE failure mode, one level down.
    """
    from tap.fips_pins import read_pins

    pins = read_pins()
    base = {
        "name": "openssl-fips-provider",
        "source_kind": "self-built",
        "path": "/usr/lib/ossl-modules/fips.so",
        "version": pins.version,
        "_description": "x",
    }
    smuggled = {
        # stale release path, pin hidden in a query string
        "source": f"https://example.invalid/openssl-0.0.0/openssl-0.0.0.tar.gz?seen={pins.version}",
        # stale purl version, pin hidden in a qualifier
        "purl": f"pkg:generic/openssl-fips-provider@0.0.0?download_url=openssl-{pins.version}.tar.gz",
        # stale CPE version field, pin parked in the update/edition columns
        "cpe": f"cpe:2.3:a:openssl:openssl:0.0.0:{pins.version}:*:*:*:*:*:*",
    }
    with pytest.raises(SystemExit):
        gen.fips_validation_property({**base, field: smuggled[field]})


@pytest.mark.spec("req-cicd-sbom-12-1")
def test_the_reconciliation_gate_defines_no_parser_of_its_own() -> None:
    """Two readers of the same Dockerfile sites; a second parser could drift so that a
    site the gate reconciles is not a site the derivation reads.

    Asserted over `oob_detect.py`'s SOURCE rather than by identity: each module
    path-imports its own `generate.py` instance, so the two function objects are
    legitimately distinct and `is` would be false for a correct tree. The invariant that
    actually matters is structural — no second definition exists to drift.
    """
    source = (_REPO_ROOT / "scripts" / "sbom" / "oob_detect.py").read_text(encoding="utf-8")
    assert "parse_copy_sites = _gen.parse_copy_sites" in source
    assert "def parse_copy_sites(" not in source
    assert "def _logical_lines(" not in source


@pytest.mark.spec("req-cicd-sbom-33-1")
def test_the_wheel_seed_is_copied_out_of_the_image_never_run(monkeypatch, tmp_path):
    """An arm64 image cannot execute on the amd64 runner (`docker run` exits 255, which failed every publish from 10-20).
    The seed is read with create + cp + rm, so it works for either architecture."""
    from types import SimpleNamespace

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "create"]:
            return SimpleNamespace(stdout=b"ctr1\n", stderr=b"")
        if cmd[:2] == ["docker", "cp"]:
            dist = Path(cmd[3]) / "h" / "idna-3.10.dist-info"
            dist.mkdir(parents=True)
            (dist / "WHEEL").write_text("Tag: py3-none-any\n")
            (dist / "METADATA").write_text("License-Expression: BSD-3-Clause\n")
        return SimpleNamespace(stdout=b"", stderr=b"")

    monkeypatch.setattr(gen.subprocess, "run", fake_run)
    text = gen.read_wheel_seed("ghcr.io/example/tap-web@sha256:" + "0" * 64)
    assert "@@ idna-3.10.dist-info" in text and "License-Expression: BSD-3-Clause" in text
    assert [c[:2] for c in calls] == [["docker", "create"], ["docker", "cp"], ["docker", "rm"]]
    assert all(c[1] != "run" for c in calls)


@pytest.mark.spec("req-cicd-sbom-33-1")
def test_an_image_with_no_seed_reads_as_empty_but_other_copy_failures_stop_the_run(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    def make(stderr: bytes):
        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["docker", "create"]:
                return SimpleNamespace(stdout=b"ctr1\n", stderr=b"")
            if cmd[:2] == ["docker", "cp"]:
                raise subprocess.CalledProcessError(1, cmd, stderr=stderr)
            return SimpleNamespace(stdout=b"", stderr=b"")

        return fake_run

    monkeypatch.setattr(gen.subprocess, "run", make(b"Error: Could not find the file /opt/uv-cache-seed/archive-v0"))
    assert gen.read_wheel_seed("img") == ""
    monkeypatch.setattr(gen.subprocess, "run", make(b"Error response from daemon: no space left on device"))
    with pytest.raises(subprocess.CalledProcessError):
        gen.read_wheel_seed("img")
