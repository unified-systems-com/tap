"""Where schema-from-models is switched on, and where the real migrations still run (tap#1258).

On in CI and dev stacks and every install, replayed on a trigger: each of those is a line in a
file that is easy to lose in an edit, so each is pinned here against the requirement it serves.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ENV = "TAP_BOOT_INSTALL__SCHEMA_FROM_MODELS"


def _code_lines(path: str) -> list[str]:
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.lstrip().startswith("#")]


def _web_env(compose: str) -> dict[str, Any]:
    environment: dict[str, Any] = yaml.safe_load((ROOT / compose).read_text(encoding="utf-8"))["services"]["web"][
        "environment"
    ]
    return environment


@pytest.mark.spec("req-boot-schema-from-models-6")
def test_ci_defaults_on_and_the_dev_compose_passes_it_through_empty() -> None:
    assert _web_env("docker-compose.ci.yml")[ENV] == "${" + ENV + ":-true}"
    # Empty in the base file: an install that sets nothing takes the default, which is on (D3).
    assert _web_env("docker-compose.yml")[ENV] == "${" + ENV + ":-}"


@pytest.mark.spec("req-boot-schema-from-models-6")
def test_a_dev_spawn_writes_it_on() -> None:
    lines = _code_lines("scripts/spawn-session.sh")
    start = lines.index("cat > .env.local <<EOF")
    block = lines[start : lines.index("EOF", start)]
    assert f"{ENV}=true" in block


@pytest.mark.spec("req-boot-schema-from-models-2")
def test_the_entrypoint_builds_after_createcachetable_and_before_the_workers() -> None:
    lines = _code_lines("docker/entrypoint.sh")
    text = "\n".join(lines)

    def first(pattern: str) -> int:
        return next(i for i, line in enumerate(lines) if re.search(pattern, line))

    resolve = first(r"python -m tap\.preboot --profile \"\$BOOT_PROFILE_ID\" --schema-from-models")
    assert first(r"manage\.py createcachetable") < resolve < first(r'manage\.py "\$MIGRATE_COMMAND" --noinput')
    assert first(r'manage\.py "\$MIGRATE_COMMAND"') < first(r"manage\.py steady_queue &")
    assert 'MIGRATE_COMMAND="migrate_from_models"' in text and 'MIGRATE_COMMAND="migrate"' in text
    assert "manage.py migrate --noinput" not in text, "a second, unconditional migrate would undo the choice"


@pytest.mark.spec("req-boot-schema-floor-5")
def test_the_entrypoint_runs_the_schema_preflight_before_it_chooses_a_road() -> None:
    lines = _code_lines("docker/entrypoint.sh")

    def first(pattern: str) -> int:
        return next(i for i, line in enumerate(lines) if re.search(pattern, line))

    preflight = first(r"manage\.py check_schema_floor \|\| schema_floor_rc=\$\?")
    assert preflight < first(r"manage\.py createcachetable")
    assert preflight < first(r"python -m tap\.preboot --profile \"\$BOOT_PROFILE_ID\" --schema-from-models")
    assert preflight < first(r'manage\.py "\$MIGRATE_COMMAND" --noinput')


def _schema_floor_block() -> str:
    """The entrypoint's preflight block, from ``schema_floor_rc=0`` to its closing ``fi``."""
    lines = (ROOT / "docker/entrypoint.sh").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "schema_floor_rc=0")
    end = next(i for i in range(start, len(lines)) if lines[i].strip() == "fi")
    return "\n".join(lines[start : end + 1])


@pytest.mark.spec("req-boot-schema-floor-7")
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (0, None),
        (3, "TAP-ABORT: migrate: the compatibility floor refused this database or a plugin's migrations"),
        (1, "TAP-ABORT: migrate: the schema preflight failed before reaching a verdict (exit 1)"),
        (2, "TAP-ABORT: migrate: the schema preflight failed before reaching a verdict (exit 2)"),
    ],
)
def test_only_the_floor_s_own_exit_status_is_reported_as_a_refusal(status: int, expected: str | None) -> None:
    """Run the entrypoint's real block under bash, with the command replaced by a fixed exit status."""
    import subprocess

    block = _schema_floor_block()
    command = '"${TAP_LOCKED[@]}" uv run python manage.py check_schema_floor'
    assert block.count(command) == 1
    script = "set -e\nTAP_LOCKED=()\n" + 'emit_abort() { echo "TAP-ABORT: $1: $2" >&2; }\n'
    script += block.replace(command, f"(exit {status})") + "\necho PASSED\n"
    result = subprocess.run(  # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit.dangerous-subprocess-use-audit — executing the committed entrypoint block with its one command replaced by a literal exit status IS the test; argv list, no shell=True  # nosec B603 B607  # noqa: S603, S607
        ["bash", "-c", script], capture_output=True, text=True, check=False
    )
    if expected is None:
        assert result.returncode == 0 and result.stdout.strip() == "PASSED" and not result.stderr
    else:
        assert result.returncode == 1 and "PASSED" not in result.stdout
        assert result.stderr.startswith(expected)
        assert "predates" not in result.stderr or status == 3


@pytest.mark.spec("req-boot-schema-from-models-4")
def test_the_test_template_is_built_from_the_models() -> None:
    text = "\n".join(_code_lines("scripts/build-test-template"))
    assert "BUILD_COMMAND=migrate_from_models" in text
    assert 'manage.py "$BUILD_COMMAND" --noinput' in text


@pytest.mark.spec("req-boot-schema-from-models-5")
def test_one_lane_replays_the_real_migrations_on_a_trigger_and_proves_parity() -> None:
    """core-ci.yml's `from-zero` lane, run by product-lines on its trigger and by every release (tap#1420)."""
    lane = yaml.safe_load((ROOT / ".github/workflows/core-ci.yml").read_text(encoding="utf-8"))["jobs"]["from-zero"]
    assert lane["env"][ENV] == "false" and lane["env"]["TAP_BOOT_PROFILE"] == "core_ci"
    runs = "\n".join(str(step.get("run", "")) for step in lane["steps"])
    assert "python -m tap.schema_parity'" in runs and "--upgraded" not in runs
    workflow = yaml.safe_load((ROOT / ".github/workflows/product-lines.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["from-zero"]
    assert job["if"] == "needs.setup.outputs.from_zero == 'true'", "on its trigger only, every event"
    assert job["with"] == {"lane": "from-zero"}
    gate = workflow["jobs"]["gate"]
    assert "from-zero" in gate["needs"]
    verdict = "\n".join(str(step.get("run", "")) for step in gate["steps"])
    arm = verdict[verdict.index('case "$R_FROM_ZERO" in') :]
    arm = arm[: arm.index("esac")]
    assert '[ "$FROM_ZERO" = "false" ] || die' in arm, "a skip passes only where the trigger did not fire"
    triggers = next(step for step in workflow["jobs"]["setup"]["steps"] if step.get("id") == "triggers")
    assert "python3 -m tap.ci_triggers --base origin/main --head HEAD" in triggers["run"]
    release = yaml.safe_load((ROOT / ".github/workflows/publish-release-tags.yml").read_text(encoding="utf-8"))
    assert release["jobs"]["core-ci-from-zero"]["with"]["lane"] == "from-zero"


@pytest.mark.spec("req-boot-upgrade-parity-7")
def test_one_lane_upgrades_the_supported_releases_database_to_head() -> None:
    """core-ci.yml's `upgrade` lane: mint on the release's own code and images, upgrade on head (tap#1420)."""
    lane = yaml.safe_load((ROOT / ".github/workflows/core-ci.yml").read_text(encoding="utf-8"))["jobs"]["upgrade"]
    steps = lane["steps"]
    uses = [str(step.get("uses", "")) for step in steps]
    release = uses.index("./.github/actions/ci-release-images")
    assert steps[release]["with"]["from"] == "${{ inputs.upgrade_from }}"
    checkout = steps[release + 1]
    assert (
        checkout["with"]["ref"] == "${{ steps.release.outputs.commit }}" and checkout["with"]["path"] == "upgrade-from"
    )
    runs = [str(step.get("run", "")) for step in steps]
    mint = next(i for i, r in enumerate(runs) if "--mint-fixture" in r)
    assert steps[mint]["working-directory"] == "upgrade-from", "the release's own code mints the fixture"
    assert (
        steps[mint]["env"]["COMPOSE_FILE"] == "docker-compose.yml"
    ), "on the release's own compose, not the CI overlay"
    assert steps[mint]["env"]["TAP_WEB_IMAGE"] == "${{ steps.release.outputs.web-image }}"
    assert steps[mint]["env"]["TAP_DB_IMAGE"] == "${{ steps.release.outputs.db-image }}"
    parity = next(i for i, r in enumerate(runs) if "--upgraded --source-dump" in r)
    assert mint < parity and "rm -rf upgrade-from" in "\n".join(runs[mint:parity])
    assert (
        uses.index("./.github/actions/ci-web-image") < release
    ), "the head image is built before the release tree exists"
    workflow = yaml.safe_load((ROOT / ".github/workflows/product-lines.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["upgrade"]
    assert job["if"] == (
        "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
        " || needs.setup.outputs.upgrade == 'true'"
    )
    assert job["with"] == {"lane": "upgrade", "upgrade_from": "latest-release"}
    verdict = "\n".join(str(step.get("run", "")) for step in workflow["jobs"]["gate"]["steps"])
    arm = verdict[verdict.index('case "$R_UPGRADE" in') :]
    arm = arm[: arm.index('*) die "upgrade finished')]
    assert "schedule | workflow_dispatch) die" in arm, "a skip on the nightly must not read green"
    assert '[ "$UPGRADE" = "false" ] || die' in arm, "a skip where the trigger fired must not read green"
