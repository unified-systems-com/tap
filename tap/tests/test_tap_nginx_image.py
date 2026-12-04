"""The `tap-nginx` edge image is built like `tap-web` and refuses to start on an undeclared setting.

Spec: `specs/spec-tap-deploy-aws.md` § "The TLS Edge (`tap-nginx`)" (`req-tap-aws-tls-edge`), ruling D2
(2026-12-02): open-source nginx on the same digest-pinned Wolfi base, the same `ossl-builder` stage and the
same activation script as `tap-web`, with nginx and nothing else.

PROVEN HERE (text and a subprocess): the three "same" facts of `req-tap-aws-tls-edge-5` read off both
Dockerfiles, that the edge image installs no Python and copies in no TAP code, that every package it installs
is pinned, that the publish lanes build, attest and SBOM it beside tap-web and tap-db, and that the entrypoint
refuses each missing, malformed or unsupported setting before it touches anything. NOT PROVEN HERE: the
built image's behaviour (handshakes, the FIPS refusals, the per-start certificate), which needs the image
and was observed on a local build (Issue# 1570 - tap); and the crypto-BOM half of `-5`, which no lane runs
against this image yet.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WEB = _REPO_ROOT / "Dockerfile"
_EDGE = _REPO_ROOT / "docker" / "nginx" / "Dockerfile"
_ENTRYPOINT = _REPO_ROOT / "docker" / "nginx" / "entrypoint.sh"
_PUBLISH = _REPO_ROOT / ".github" / "workflows" / "publish-images.yml"

_PIN = re.compile(r"^ARG WOLFI_BASE=(?P<ref>\S+)$", re.MULTILINE)
_OSSL_COPY = "COPY docker/openssl-release-keys.asc docker/build-openssl-fips.sh /opt/ossl/"
_OSSL_RUN = "RUN /opt/ossl/build-openssl-fips.sh"
_FIPS_SO_COPY = "COPY --from=ossl-builder /usr/local/lib/ossl-modules/fips.so /usr/lib/ossl-modules/fips.so"
_ACTIVATION_COPY = "COPY docker/activate-fips-system-wide.sh docker/prove-fips-governs.sh /opt/ossl/"
_ACTIVATION_RUN = "RUN sh /opt/ossl/activate-fips-system-wide.sh"

#: Everything the edge image may COPY from the build context: the shared FIPS build and activation
#: scripts, and its own entrypoint. Anything else (`COPY . .`, a tap*/ package, pyproject.toml) is TAP
#: code or its toolchain, which the edge must not carry.
_ALLOWED_CONTEXT_SOURCES = {
    "docker/openssl-release-keys.asc",
    "docker/build-openssl-fips.sh",
    "docker/activate-fips-system-wide.sh",
    "docker/prove-fips-governs.sh",
    "docker/nginx/entrypoint.sh",
}


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _instructions(text: str) -> list[str]:
    """The Dockerfile's instructions, comments and blank lines dropped, continuations joined."""
    joined = re.sub(r"\\\n", " ", "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")))
    return [re.sub(r"\s+", " ", line).strip() for line in joined.splitlines() if line.strip()]


def _stage(text: str, name: str) -> list[str]:
    """The instructions of one build stage, from its FROM up to the next FROM."""
    lines = _instructions(text)
    start = next(i for i, line in enumerate(lines) if re.fullmatch(rf"FROM \S+ AS {re.escape(name)}", line))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("FROM ")), len(lines))
    return lines[start:end]


def _apk_packages(text: str) -> list[str]:
    """Every package named on an `apk add` line, with its `=version` pin if it has one."""
    packages: list[str] = []
    for line in _instructions(text):
        for match in re.finditer(r"apk add --no-cache (?P<names>.*?);", line):
            packages.extend(token for token in match.group("names").split() if not token.startswith("-"))
    return packages


@pytest.mark.spec("req-tap-aws-tls-edge-5")
def test_the_edge_is_built_from_the_same_base_builder_and_activation_as_web() -> None:
    web, edge = _text(_WEB), _text(_EDGE)

    web_pin, edge_pin = _PIN.findall(web), _PIN.findall(edge)
    assert len(web_pin) == 1 and len(edge_pin) == 1, "each Dockerfile writes its WOLFI_BASE pin exactly once"
    assert edge_pin == web_pin, f"tap-nginx's base {edge_pin} is not tap-web's {web_pin}"

    assert _stage(edge, "ossl-builder") == _stage(web, "ossl-builder"), "the ossl-builder stages differ"
    for line in (_OSSL_COPY, _OSSL_RUN):
        assert line in _stage(edge, "ossl-builder"), f"tap-nginx's ossl-builder lacks `{line}`"

    for line in (_FIPS_SO_COPY, _ACTIVATION_COPY, _ACTIVATION_RUN):
        assert line in _instructions(web), f"tap-web no longer has `{line}`; this test's anchor moved"
        assert line in _instructions(edge), f"tap-nginx lacks `{line}`"
    assert _instructions(edge)[-1] == "FROM fips-${TAP_FIPS}-${TAP_FIPS_ACTIVATION} AS final"


@pytest.mark.spec("req-tap-aws-tls-edge-5")
def test_the_edge_installs_nginx_and_no_python_or_tap_code() -> None:
    edge = _text(_EDGE)
    packages = _apk_packages(edge)
    names = [package.split("=", 1)[0] for package in packages]
    assert "nginx-mainline" in names, "the edge image does not install nginx"
    python = [n for n in names if n.startswith(("python", "py3-")) or n in {"uv", "pip"}]
    assert python == [], f"the edge image installs Python: {python}"
    assert not re.search(r"COPY --from=\S*(uv|python)", edge), "the edge image copies in a Python toolchain"

    sources = set()
    for line in _instructions(edge):
        if line.startswith("COPY ") and "--from=" not in line:
            sources.update(line.split()[1:-1])
    assert sources <= _ALLOWED_CONTEXT_SOURCES, f"the edge image copies in more than its scripts: {sources}"


def test_every_package_the_edge_runtime_installs_is_pinned_to_a_revision() -> None:
    base = " ".join(_stage(_text(_EDGE), "base"))
    packages = _apk_packages(base + ";")
    assert packages, "no apk add found in the edge's base stage (the scan would pass vacuously)"
    unpinned = [p for p in packages if not re.fullmatch(r"[a-z0-9.+-]+=[0-9][\w.+-]*-r[0-9]+", p)]
    assert unpinned == [], f"unpinned packages in the edge's base stage: {unpinned}"
    openssl_lines = {p.split("=")[0] for p in packages if re.fullmatch(r"openssl-[0-9]+\.[0-9]+=.*", p)}
    assert openssl_lines == {"openssl-4.0"}, f"the edge must name one OpenSSL line explicitly, got {openssl_lines}"


def test_every_publish_lane_carries_the_edge_image() -> None:
    """Built, merged and attested, SBOM'd, SBOM-attested, promoted and scanned, like tap-web and tap-db."""
    jobs = yaml.safe_load(_text(_PUBLISH))["jobs"]
    for job in ("build", "manifest", "sbom", "attest-sbom", "promote-latest", "scan"):
        images = jobs[job]["strategy"]["matrix"]["image"]
        assert "tap-nginx" in images and {"tap-web", "tap-db"} <= set(images), f"{job}: {images}"
    build = {i["image"]: i for i in jobs["build"]["strategy"]["matrix"]["include"] if "image" in i}
    assert build["tap-nginx"]["dockerfile"] == "docker/nginx/Dockerfile"
    sbom = {i["image"]: i for i in jobs["sbom"]["strategy"]["matrix"]["include"]}
    assert sbom["tap-nginx"] == {
        "image": "tap-nginx",
        "supplemental": "docker/nginx/sbom-supplemental.json",
        "dockerfile": "docker/nginx/Dockerfile",
    }


# --- the entrypoint's refusals -----------------------------------------------------------------
# Every check runs before the entrypoint creates, mints or writes anything, so the script is run here
# directly: each case must exit non-zero with a message naming what is wrong.

_GOOD = {
    "TAP_NGINX_TLS_MODE": "tls-self-issued",
    "TAP_NGINX_CERT_VALIDITY_DAYS": "7",
    "TAP_NGINX_CLIENT_HEADER_TIMEOUT": "10s",
    "TAP_NGINX_CLIENT_BODY_TIMEOUT": "10s",
    "TAP_NGINX_CLIENT_MAX_BODY_SIZE": "100m",
    "TAP_NGINX_UPSTREAM_READ_TIMEOUT": "90s",
    "TAP_NGINX_HSTS_MAX_AGE": "31536000",
}


def _run_entrypoint(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    clean = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}
    return subprocess.run(  # nosec B603 B607  # noqa: S603, S607 — a literal argv, no shell string
        ["sh", str(_ENTRYPOINT)], env=clean, capture_output=True, text=True, timeout=30, check=False
    )


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"TAP_NGINX_TLS_MODE": None}, "TAP_NGINX_TLS_MODE is required"),
        ({"TAP_NGINX_TLS_MODE": "acme-http-01"}, "TLS mode 'acme-http-01' is not supported"),
        ({"TAP_NGINX_TLS_MODE": "tls"}, "TLS mode 'tls' is not supported"),
        ({"TAP_NGINX_CERT_VALIDITY_DAYS": None}, "TAP_NGINX_CERT_VALIDITY_DAYS is required"),
        ({"TAP_NGINX_CERT_VALIDITY_DAYS": "0"}, "TAP_NGINX_CERT_VALIDITY_DAYS='0'"),
        ({"TAP_NGINX_CLIENT_HEADER_TIMEOUT": ""}, "TAP_NGINX_CLIENT_HEADER_TIMEOUT is required"),
        ({"TAP_NGINX_CLIENT_BODY_TIMEOUT": "ten"}, "TAP_NGINX_CLIENT_BODY_TIMEOUT='ten'"),
        ({"TAP_NGINX_CLIENT_MAX_BODY_SIZE": "0"}, "TAP_NGINX_CLIENT_MAX_BODY_SIZE='0'"),
        ({"TAP_NGINX_UPSTREAM_READ_TIMEOUT": None}, "TAP_NGINX_UPSTREAM_READ_TIMEOUT is required"),
        ({"TAP_NGINX_HSTS_MAX_AGE": "0"}, "TAP_NGINX_HSTS_MAX_AGE='0'"),
        ({"TAP_NGINX_CLIENT_HEADER_TIMEOUT": "10s; return 200"}, "TAP_NGINX_CLIENT_HEADER_TIMEOUT='10s; return 200'"),
        ({"TAP_NGINX_CLIENT_MAX_BODY_SIZE": "1m\nevil"}, "TAP_NGINX_CLIENT_MAX_BODY_SIZE contains a line break"),
    ],
    ids=lambda v: repr(v) if isinstance(v, dict) else "",
)
def test_the_entrypoint_refuses_an_undeclared_or_malformed_setting(change: dict[str, str | None], named: str) -> None:
    env = {k: v for k, v in {**_GOOD, **change}.items() if v is not None}
    result = _run_entrypoint(env)
    assert result.returncode == 1, f"started (or failed differently): rc={result.returncode} {result.stderr}"
    assert result.stderr.startswith("tap-nginx: refusing to start: "), result.stderr
    assert named in result.stderr, result.stderr
