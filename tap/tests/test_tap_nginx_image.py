"""The `tap-nginx` edge image is built like `tap-web`, renders a hardened configuration, and refuses to start on
an undeclared setting.

Spec: `specs/spec-tap-deploy-aws-core.md` § "The TLS Edge (`tap-nginx`)" (`req-tap-aws-tls-edge`), ruling D2
(2026-12-02): open-source nginx on the same digest-pinned Wolfi base, the same `ossl-builder` stage and the
same activation script as `tap-web`, with nginx and nothing else. Hardening ruled in aws-box Q87, Q89a and Q89b
(2026-12-04).

PROVEN HERE (text and subprocesses): the three "same" facts of `req-tap-aws-tls-edge-5` read off both
Dockerfiles; that the edge installs no Python, copies in no TAP code, pins every package and runs as a non-root
USER; that the configuration the entrypoint renders for a sample environment carries every security-relevant
line; that the entrypoint refuses each missing, malformed or unsupported setting, and timeouts out of order,
before it touches anything; and that the publish and release lanes plan tap-nginx exactly when the commit's
tree has docker/nginx/Dockerfile (their own step bodies, run against stubs). NOT PROVEN HERE: the built image's
behaviour (handshakes, the FIPS refusals, the per-start certificate, 444 on a foreign Host), which needs the
image and was observed on a local build (Issue# 1570 - tap); and the crypto-BOM half of `-5`, which no lane
runs against this image yet.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WEB = _REPO_ROOT / "Dockerfile"
_EDGE = _REPO_ROOT / "docker" / "nginx" / "Dockerfile"
_ENTRYPOINT = _REPO_ROOT / "docker" / "nginx" / "entrypoint.sh"
_WORKFLOWS = _REPO_ROOT / ".github" / "workflows"
_PUBLISH = _WORKFLOWS / "publish-images.yml"
_RELEASE = _WORKFLOWS / "publish-release-tags.yml"

_PIN = re.compile(r"^ARG WOLFI_BASE=(?P<ref>\S+)$", re.MULTILINE)
_OSSL_COPY = "COPY docker/openssl-release-keys.asc docker/build-openssl-fips.sh /opt/ossl/"
_OSSL_RUN = "RUN /opt/ossl/build-openssl-fips.sh"
_FIPS_SO_COPY = "COPY --from=ossl-builder /usr/local/lib/ossl-modules/fips.so /usr/lib/ossl-modules/fips.so"
_ACTIVATION_COPY = "COPY docker/activate-fips-system-wide.sh docker/prove-fips-governs.sh /opt/ossl/"
_ACTIVATION_RUN = "RUN sh /opt/ossl/activate-fips-system-wide.sh"

#: Everything the edge image may COPY from the build context: the shared FIPS build and activation
#: scripts, its own entrypoint and its static error pages. Anything else (`COPY . .`, a tap*/ package,
#: pyproject.toml) is TAP code or its toolchain, which the edge must not carry.
_ALLOWED_CONTEXT_SOURCES = {
    "docker/openssl-release-keys.asc",
    "docker/build-openssl-fips.sh",
    "docker/activate-fips-system-wide.sh",
    "docker/prove-fips-governs.sh",
    "docker/nginx/entrypoint.sh",
    "docker/nginx/errors/",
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
    assert _stage(edge, "final")[0] == "FROM fips-${TAP_FIPS}-${TAP_FIPS_ACTIVATION} AS final"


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


def test_the_edge_runs_as_a_non_root_user() -> None:
    """The final stage ends on a numeric non-root USER; nothing in the container runs as root."""
    final = _stage(_text(_EDGE), "final")
    users = [line for line in final if line.startswith("USER ")]
    assert users == ["USER 101:101"], f"the final stage's USER is {users}"
    assert final[-3:] == [
        "USER 101:101",
        "STOPSIGNAL SIGQUIT",
        'ENTRYPOINT ["/usr/local/bin/tap-nginx-entrypoint"]',
    ], "the final stage must end: USER switch, then STOPSIGNAL and ENTRYPOINT, with no RUN after the switch"
    assert not any(line.startswith("ENTRYPOINT") for stage in ("base",) for line in _stage(_text(_EDGE), stage))


# --- the entrypoint ------------------------------------------------------------------------------
# Every check runs before the entrypoint creates, mints or writes anything, and --render-config prints the
# configuration without doing any of that, so the script is run here directly.

_SAMPLE = {
    "TAP_NGINX_TLS_MODE": "tls-self-issued",
    "TAP_NGINX_SERVER_NAME": "tap.example.internal",
    "TAP_NGINX_UPSTREAM": "172.31.99.10:8000",
    "TAP_NGINX_TRUSTED_PROXY_CIDRS": "172.31.99.0/24,10.0.2.0/24",
    "TAP_NGINX_CERT_VALIDITY_DAYS": "7",
    "TAP_NGINX_CLIENT_HEADER_TIMEOUT": "10s",
    "TAP_NGINX_CLIENT_BODY_TIMEOUT": "10s",
    "TAP_NGINX_SEND_TIMEOUT": "10s",
    "TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT": "5s",
    "TAP_NGINX_UPSTREAM_READ_TIMEOUT": "65s",
    "TAP_NGINX_KEEPALIVE_TIMEOUT": "75s",
    "TAP_NGINX_CLIENT_MAX_BODY_SIZE": "2621440",
    "TAP_NGINX_MAX_HEADERS": "100",
    "TAP_NGINX_HSTS_MAX_AGE": "31536000",
}


def _run_entrypoint(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    clean = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env}
    return subprocess.run(  # nosec B603 B607  # noqa: S603, S607 — a literal argv, no shell string
        ["sh", str(_ENTRYPOINT), *args], env=clean, capture_output=True, text=True, timeout=30, check=False
    )


def _rendered() -> str:
    result = _run_entrypoint(_SAMPLE, "--render-config")
    assert result.returncode == 0, result.stderr
    return result.stdout


def _server_blocks(conf: str) -> list[str]:
    """The text of each top-level `server { ... }` block, by brace depth."""
    blocks, depth, start = [], 0, None
    for match in re.finditer(r"\bserver \{|\{|\}", conf):
        token = match.group(0)
        if token == "server {" and depth == 1:
            start = match.start()
        depth += 1 if token.endswith("{") else -1
        if token == "}" and depth == 1 and start is not None:
            blocks.append(conf[start : match.end()])
            start = None
    return blocks


@pytest.mark.parametrize(
    "line",
    [
        # TLS: protocols, the commercial suites and groups, no tickets or early data.
        "ssl_protocols TLSv1.2 TLSv1.3;",
        "ssl_ciphers ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-ECDSA-AES128-GCM-SHA256;",
        "ssl_conf_command Ciphersuites TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256;",
        "ssl_ecdh_curve X25519MLKEM768:SecP384r1MLKEM1024:secp384r1:prime256v1;",
        "ssl_session_tickets off;",
        "ssl_early_data off;",
        # The upstream by address, buffered, one request per connection.
        "server 172.31.99.10:8000;",
        "proxy_request_buffering on;",
        "proxy_buffering on;",
        "proxy_ignore_headers X-Accel-Buffering;",
        "proxy_http_version 1.1;",
        "proxy_set_header Connection close;",
        # What gunicorn is told; nothing passed through from the client.
        "proxy_set_header Host $server_name;",
        "proxy_set_header X-Forwarded-Host $server_name;",
        "proxy_set_header X-Forwarded-Proto https;",
        "proxy_set_header X-Forwarded-For $remote_addr;",
        "proxy_set_header X-Request-ID $request_id;",
        'proxy_set_header X-Forwarded-Ssl "";',
        'proxy_set_header X-Forwarded-Protocol "";',
        'proxy_set_header Forwarded "";',
        'proxy_set_header X-Real-IP "";',
        "proxy_hide_header Strict-Transport-Security;",
        "proxy_hide_header X-Powered-By;",
        # The client address, believed only from the trusted subnets.
        "set_real_ip_from 172.31.99.0/24;",
        "set_real_ip_from 10.0.2.0/24;",
        "real_ip_header X-Forwarded-For;",
        "real_ip_recursive on;",
        # Limits and timeouts.
        "client_header_timeout 10s;",
        "client_body_timeout 10s;",
        "send_timeout 10s;",
        "keepalive_timeout 75s;",
        "proxy_connect_timeout 5s;",
        "proxy_read_timeout 65s;",
        "reset_timedout_connection on;",
        "client_max_body_size 2621440;",
        "max_headers 100;",
        "limit_except GET HEAD POST PUT PATCH DELETE OPTIONS {",
        # Temp paths in the one writable tree; the error pages; no version.
        "client_body_temp_path /run/tap-nginx/tmp/client_body;",
        "proxy_temp_path /run/tap-nginx/tmp/proxy;",
        "error_page 502 503 504 /.tap-nginx/errors/maintenance.html;",
        "server_tokens off;",
        "access_log /dev/stdout tap_json;",
    ],
)
def test_the_rendered_configuration_carries_each_security_line(line: str) -> None:
    assert line in _rendered()


def test_the_rendered_configuration_leaves_out_what_was_ruled_out() -> None:
    conf = "\n".join(line for line in _rendered().splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"^\s*user\s", conf, re.M), "the container is non-root; there is nothing to drop"
    for absent in (
        "resolver",  # the upstream is an address (Q87)
        "proxy_max_temp_file_size",  # left at nginx's default; the tmpfs is the bound (PR# 1637 - tap)
        "includeSubDomains",
        "preload",
        "ssl_stapling on",
        "proxy_intercept_errors on",
        "$request ",
        "$args",
        "$http_referer",
        "$http_cookie",
        "$http_authorization",
        "web:8000",
    ):
        assert absent not in conf, f"the rendered configuration contains {absent!r}"


def test_only_the_declared_name_is_served_and_the_rest_is_closed() -> None:
    plain, catch_all, tap = _server_blocks(_rendered())
    assert "listen 8080 default_server;" in plain and "return 301 https://$server_name$request_uri;" in plain
    assert "Strict-Transport-Security" not in plain, "HSTS belongs on the TLS server only"
    assert "listen 8443 ssl default_server;" in catch_all and "server_name _;" in catch_all
    assert "location = /.tap-nginx/alive" in catch_all, "the ALB health check sends the target IP as Host"
    assert catch_all.count("return 444;") == 2 and "proxy_pass" not in catch_all
    assert "server_name tap.example.internal;" in tap and "proxy_pass http://tap_web;" in tap
    assert 'add_header Strict-Transport-Security "max-age=31536000" always;' in tap
    assert "error_page 497 =301 https://$server_name$request_uri;" in tap
    assert "$host" not in plain + catch_all + tap.replace('"host":"$host"', "")


def test_the_access_log_is_json_without_query_strings() -> None:
    conf = _rendered()
    fields = re.search(r"log_format tap_json escape=json (?P<body>.*?);\n", conf, re.S)
    assert fields, "no tap_json log_format"
    body = "".join(re.findall(r"'([^']*)'", fields.group("body")))
    body = re.sub(r"\$(\w+)", lambda m: "0" if m.group(1) in {"status", "request_length", "bytes_sent"} else "x", body)
    record = json.loads(body.replace('"request_time":x', '"request_time":0'))
    assert {"uri", "method", "status", "request_id", "remote_addr", "realip_remote_addr", "ssl_curve"} <= set(record)


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"TAP_NGINX_TLS_MODE": None}, "TAP_NGINX_TLS_MODE is required"),
        ({"TAP_NGINX_TLS_MODE": "acme-http-01"}, "TLS mode 'acme-http-01' is not supported"),
        ({"TAP_NGINX_TLS_MODE": "tls"}, "TLS mode 'tls' is not supported"),
        ({"TAP_NGINX_SERVER_NAME": None}, "TAP_NGINX_SERVER_NAME is required"),
        ({"TAP_NGINX_SERVER_NAME": "_"}, "TAP_NGINX_SERVER_NAME='_'"),
        ({"TAP_NGINX_SERVER_NAME": "a.example;b"}, "TAP_NGINX_SERVER_NAME='a.example;b'"),
        ({"TAP_NGINX_UPSTREAM": None}, "TAP_NGINX_UPSTREAM is required"),
        ({"TAP_NGINX_UPSTREAM": "web:8000"}, "TAP_NGINX_UPSTREAM='web:8000'"),
        ({"TAP_NGINX_UPSTREAM": "10.0.0.256:8000"}, "TAP_NGINX_UPSTREAM='10.0.0.256:8000'"),
        ({"TAP_NGINX_UPSTREAM": "10.0.0.1:70000"}, "has a port above 65535"),
        ({"TAP_NGINX_TRUSTED_PROXY_CIDRS": None}, "TAP_NGINX_TRUSTED_PROXY_CIDRS is required"),
        ({"TAP_NGINX_TRUSTED_PROXY_CIDRS": "10.0.0.0/33"}, "TAP_NGINX_TRUSTED_PROXY_CIDRS='10.0.0.0/33'"),
        ({"TAP_NGINX_TRUSTED_PROXY_CIDRS": "10.0.0.0/8,"}, "TAP_NGINX_TRUSTED_PROXY_CIDRS='10.0.0.0/8,'"),
        ({"TAP_NGINX_TRUSTED_PROXY_CIDRS": "10.0.0.1"}, "TAP_NGINX_TRUSTED_PROXY_CIDRS='10.0.0.1'"),
        ({"TAP_NGINX_CERT_VALIDITY_DAYS": None}, "TAP_NGINX_CERT_VALIDITY_DAYS is required"),
        ({"TAP_NGINX_CERT_VALIDITY_DAYS": "0"}, "TAP_NGINX_CERT_VALIDITY_DAYS='0'"),
        ({"TAP_NGINX_CLIENT_HEADER_TIMEOUT": ""}, "TAP_NGINX_CLIENT_HEADER_TIMEOUT is required"),
        ({"TAP_NGINX_CLIENT_BODY_TIMEOUT": "ten"}, "TAP_NGINX_CLIENT_BODY_TIMEOUT='ten'"),
        ({"TAP_NGINX_SEND_TIMEOUT": None}, "TAP_NGINX_SEND_TIMEOUT is required"),
        ({"TAP_NGINX_SEND_TIMEOUT": "0s"}, "TAP_NGINX_SEND_TIMEOUT='0s'"),
        ({"TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT": None}, "TAP_NGINX_UPSTREAM_CONNECT_TIMEOUT is required"),
        ({"TAP_NGINX_UPSTREAM_READ_TIMEOUT": None}, "TAP_NGINX_UPSTREAM_READ_TIMEOUT is required"),
        ({"TAP_NGINX_KEEPALIVE_TIMEOUT": None}, "TAP_NGINX_KEEPALIVE_TIMEOUT is required"),
        ({"TAP_NGINX_KEEPALIVE_TIMEOUT": "75"}, None),  # bare seconds are nginx's own unit: accepted
        ({"TAP_NGINX_CLIENT_MAX_BODY_SIZE": "0"}, "TAP_NGINX_CLIENT_MAX_BODY_SIZE='0'"),
        ({"TAP_NGINX_MAX_HEADERS": None}, "TAP_NGINX_MAX_HEADERS is required"),
        ({"TAP_NGINX_MAX_HEADERS": "0"}, "TAP_NGINX_MAX_HEADERS='0'"),
        ({"TAP_NGINX_HSTS_MAX_AGE": "0"}, "TAP_NGINX_HSTS_MAX_AGE='0'"),
        ({"TAP_NGINX_CLIENT_HEADER_TIMEOUT": "10s; return 200"}, "TAP_NGINX_CLIENT_HEADER_TIMEOUT='10s; return 200'"),
        ({"TAP_NGINX_CLIENT_MAX_BODY_SIZE": "1m\nevil"}, "TAP_NGINX_CLIENT_MAX_BODY_SIZE contains a line break"),
        # The timeout chain: upstream read must be below keepalive, whatever the units.
        ({"TAP_NGINX_UPSTREAM_READ_TIMEOUT": "80s"}, "must be below TAP_NGINX_KEEPALIVE_TIMEOUT"),
        ({"TAP_NGINX_UPSTREAM_READ_TIMEOUT": "75s"}, "must be below TAP_NGINX_KEEPALIVE_TIMEOUT"),
        ({"TAP_NGINX_KEEPALIVE_TIMEOUT": "1m"}, "must be below TAP_NGINX_KEEPALIVE_TIMEOUT"),
        ({"TAP_NGINX_UPSTREAM_READ_TIMEOUT": "64999ms"}, None),
    ],
    ids=lambda v: repr(v) if isinstance(v, dict) else "",
)
def test_the_entrypoint_refuses_an_undeclared_or_malformed_setting(
    change: dict[str, str | None], named: str | None
) -> None:
    env = {k: v for k, v in {**_SAMPLE, **change}.items() if v is not None}
    result = _run_entrypoint(env, "--render-config")
    if named is None:
        assert result.returncode == 0, result.stderr
        return
    assert result.returncode == 1, f"rendered (or failed differently): rc={result.returncode} {result.stderr}"
    assert result.stderr.startswith("tap-nginx: refusing to start: "), result.stderr
    assert named in result.stderr, result.stderr


def test_the_entrypoint_refuses_an_unknown_argument() -> None:
    result = _run_entrypoint(_SAMPLE, "--render-config", "extra")
    assert result.returncode == 1 and "unexpected arguments" in result.stderr


# --- the publish and release lanes ---------------------------------------------------------------


def _step(workflow: Path, job: str, step_id: str) -> dict[str, Any]:
    jobs = yaml.safe_load(_text(workflow))["jobs"]
    step = next(s for s in jobs[job]["steps"] if s.get("id") == step_id)
    assert isinstance(step, dict), f"{workflow.name} {job}.{step_id} is not a mapping"
    return step


def _plan(tmp_path: Path, with_edge: bool) -> dict[str, Any]:
    """Run publish-images' own plan step in a tree with or without docker/nginx/Dockerfile."""
    for path in ("Dockerfile", "docker/postgres/Dockerfile", "docker/nginx/Dockerfile"):
        if path == "docker/nginx/Dockerfile" and not with_edge:
            continue
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("FROM scratch\n", encoding="utf-8")
    output = tmp_path / "github_output"
    # nosemgrep — argv is bash running the committed workflow step body, which is what this test exercises
    result = subprocess.run(  # nosec B603 B607  # noqa: S603, S607 — the committed step body IS the test  # nosemgrep
        ["bash", "-c", str(_step(_PUBLISH, "plan", "plan")["run"])],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(output)},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    return {key: json.loads(value) for key, value in values.items()} | {"log": result.stdout}


def test_every_publish_lane_reads_the_plan() -> None:
    jobs = yaml.safe_load(_text(_PUBLISH))["jobs"]
    assert jobs["build"]["strategy"]["matrix"] == {"include": "${{ fromJSON(needs.plan.outputs.build) }}"}
    assert jobs["sbom"]["strategy"]["matrix"] == {"include": "${{ fromJSON(needs.plan.outputs.sbom) }}"}
    for job in ("manifest", "attest-sbom", "promote-latest", "scan"):
        assert jobs[job]["strategy"]["matrix"]["image"] == "${{ fromJSON(needs.plan.outputs.images) }}", job
    for job in ("build", "manifest", "sbom", "attest-sbom", "promote-latest", "scan"):
        needs = jobs[job]["needs"]
        assert "plan" in ([needs] if isinstance(needs, str) else needs), f"{job} does not need plan"


def test_the_plan_builds_the_edge_beside_web_and_db(tmp_path: Path) -> None:
    plan = _plan(tmp_path, with_edge=True)
    assert plan["images"] == ["tap-web", "tap-db", "tap-nginx"]
    assert {
        "image": "tap-nginx",
        "arch": "arm64",
        "runner": "ubuntu-24.04-arm",
        "dockerfile": "docker/nginx/Dockerfile",
    } in plan["build"]
    assert len(plan["build"]) == 6
    assert {
        "image": "tap-nginx",
        "supplemental": "docker/nginx/sbom-supplemental.json",
        "dockerfile": "docker/nginx/Dockerfile",
    } in plan["sbom"]


def test_a_commit_from_before_the_edge_still_publishes_web_and_db(tmp_path: Path) -> None:
    plan = _plan(tmp_path, with_edge=False)
    assert plan["images"] == ["tap-web", "tap-db"]
    assert {leg["image"] for leg in plan["build"]} == {"tap-web", "tap-db"}
    assert "tap-nginx is not built for this commit" in str(plan["log"])


def test_the_plan_refuses_a_tree_without_the_web_dockerfile(tmp_path: Path) -> None:
    (tmp_path / "docker" / "postgres").mkdir(parents=True)
    (tmp_path / "docker" / "postgres" / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    # nosemgrep — argv is bash running the committed workflow step body, which is what this test exercises
    result = subprocess.run(  # nosec B603 B607  # noqa: S603, S607  # nosemgrep
        ["bash", "-c", str(_step(_PUBLISH, "plan", "plan")["run"])],
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_OUTPUT": str(tmp_path / "out")},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1 and "tap-web: Dockerfile is missing" in result.stdout


_GIT_STUB = """#!/bin/sh
case "$1" in
  cat-file) [ "$STUB_HAS_EDGE" = 1 ] ;;
  *) exit 2 ;;
esac
"""
_DOCKER_STUB = """#!/bin/sh
echo "$*" >> "$STUB_CALLS"
exit 0
"""


def _candidate(tmp_path: Path, has_edge: bool) -> tuple[dict[str, str], str]:
    """Run publish-release-tags' own candidate step with stub git and docker."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, source in (("git", _GIT_STUB), ("docker", _DOCKER_STUB)):
        (bin_dir / name).write_text(source, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    calls, output = tmp_path / "calls", tmp_path / "github_output"
    # nosemgrep — argv is bash running the committed workflow step body, which is what this test exercises
    result = subprocess.run(  # nosec B603 B607  # noqa: S603, S607 — the committed step body IS the test  # nosemgrep
        ["bash", "-c", str(_step(_RELEASE, "candidate", "resolve")["run"])],
        env={
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "COMMIT": "207c54c3aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "VERSION": "1.2.3",
            "REGISTRY": "ghcr.io",
            "OWNER": "unified-systems-com",
            "GITHUB_OUTPUT": str(output),
            "STUB_CALLS": str(calls),
            "STUB_HAS_EDGE": "1" if has_edge else "0",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())
    return values, calls.read_text(encoding="utf-8") + result.stdout


def test_a_release_with_the_edge_waits_for_and_gates_its_manifest(tmp_path: Path) -> None:
    values, log = _candidate(tmp_path, has_edge=True)
    assert json.loads(values["images"]) == ["tap-web", "tap-db", "tap-nginx"]
    assert "ghcr.io/unified-systems-com/tap-nginx:sha-207c54c" in log


def test_a_release_from_before_the_edge_does_not_wait_for_it(tmp_path: Path) -> None:
    values, log = _candidate(tmp_path, has_edge=False)
    assert json.loads(values["images"]) == ["tap-web", "tap-db"]
    assert "tap-nginx:sha-" not in log and "releases without tap-nginx" in log
    assert "ghcr.io/unified-systems-com/tap-db:sha-207c54c" in log


def test_every_release_lane_reads_the_candidates_images() -> None:
    jobs = yaml.safe_load(_text(_RELEASE))["jobs"]
    for job in ("release-cve-scan", "release-cve-sarif", "retag"):
        assert jobs[job]["strategy"]["matrix"]["image"] == "${{ fromJSON(needs.candidate.outputs.images) }}", job
        needs = jobs[job]["needs"]
        assert "candidate" in ([needs] if isinstance(needs, str) else needs), f"{job} does not need candidate"
