"""The `gate` aggregator really aggregates (req-cicd-dco-signoff-3, req-cicd-branch-protection).

`gate` is the ONE GitHub Actions context the `main-required-checks` ruleset requires, so a job
that is not folded into it is advisory no matter how red it goes. That is not a hypothetical:
from 2026-08-12 to 2026-09-18 the `dco` job — DCO sign-off plus issue-link trailers — ran on
every PR, could go red, and blocked nothing, while CONTRIBUTING.md, CLAUDE.md and two specs all
said the checks were enforcing (tap#353). A declaration that exists but is false passes any check
that only tests presence.

The assertion is therefore DERIVED, not a hand-kept list of lane names: every job the workflow
defines must be in `gate.needs` and its result must reach gate's verdict step. A new lane added
outside the aggregator fails here on the PR that adds it, which is the only moment anyone is
looking.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "product-lines.yml"


@pytest.fixture(name="workflow")
def _workflow() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return data


def _gate(workflow: dict[str, Any]) -> dict[str, Any]:
    gate: dict[str, Any] = workflow["jobs"]["gate"]
    return gate


@pytest.mark.spec("req-cicd-dco-signoff-3")
def test_the_dco_job_is_required_through_the_gate(workflow: dict[str, Any]) -> None:
    """The named defect (tap#353): `dco` outside `gate.needs` is a check that changes nothing."""
    assert "dco" in _gate(workflow)["needs"]


# Jobs that run AFTER gate and so cannot be among its inputs. The set is exact, not a pattern: a
# second entry is a deliberate edit here, and `test_the_owner_issue_job_is_report_only` pins the
# one member to a shape that cannot weaken the verdict (schedule-only, needs gate, issues: write,
# no checkout).
DOWNSTREAM_OF_GATE = frozenset({"owner-issue"})


@pytest.mark.spec("req-cicd-dco-signoff-3")
def test_every_job_is_folded_into_the_gate(workflow: dict[str, Any]) -> None:
    """Derived, so the next lane cannot be added outside the one required context unnoticed."""
    jobs = set(workflow["jobs"]) - {"gate"} - DOWNSTREAM_OF_GATE
    missing = sorted(jobs - set(_gate(workflow)["needs"]))
    assert not missing, (
        f"{missing} run in product-lines.yml but are not in `gate`'s needs — `gate` is the only "
        "context the main-required-checks ruleset requires, so a red in those jobs blocks nothing."
    )


@pytest.mark.spec("req-cicd-dco-signoff-3")
def test_every_needed_jobs_result_reaches_the_verdict(workflow: dict[str, Any]) -> None:
    """Being in `needs` only makes a job RUN first; gate must also read its result.

    `if: always()` means gate executes even when a lane fails, so an unread result is a silent
    pass — the same presence-not-correctness shape one level down.
    """
    gate = _gate(workflow)
    assert gate.get("if") == "always()", "gate must not be skippable into a false green"
    rendered = yaml.safe_dump(gate["steps"])
    unread = sorted(job for job in gate["needs"] if f"needs.{job}.result" not in rendered)
    assert not unread, f"gate needs {unread} but never reads their result — a failure there is invisible"


def _load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((WORKFLOW.parent / name).read_text(encoding="utf-8"))
    return data


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    raw: Any = workflow  # PyYAML reads the bare `on:` key as the boolean True, not "on"
    triggers: dict[str, Any] = raw.get("on", raw.get(True)) or {}
    return triggers


def _core_ci_calls(workflow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every job in ``workflow`` that calls core-ci.yml, by job id."""
    return {
        job_id: job for job_id, job in workflow["jobs"].items() if job.get("uses") == "./.github/workflows/core-ci.yml"
    }


@pytest.mark.spec("req-dev-validation-product-line-lanes-8")
def test_the_core_ci_line_requires_the_gryphon_corpus_to_execute() -> None:
    """The corpus runs on every PR: whichever lane runs the plugin suites passes it to --require, by name."""
    jobs = _load("core-ci.yml")["jobs"]
    lane = next(s for s in jobs["line"]["steps"] if str(s.get("name", "")).startswith("Test lane"))
    assert " ".join(lane["env"]["SCOPE"].split()) == (
        "${{ inputs.specs_only && '--no-plugins --core-files tap/spec_reader_tests.txt' "
        "|| (inputs.plugin_suites_on_cold_boot && '--no-plugins' || '--require gryphon_playground') }}"
    ), "the line drops the plugin suites only on the specs tier or when cold-boot takes them, and requires the corpus otherwise"
    assert "$SCOPE" in lane["run"] and "--record boot/core_ci.boot.json" in lane["run"]
    moved = [s for s in jobs["cold-boot"]["steps"] if s.get("if") == "inputs.plugin_suites_on_cold_boot"]
    suites = next(s for s in moved if "tap.lane_run" in str(s.get("run", "")))
    assert "--no-core --require gryphon_playground" in suites["run"]
    assert "--record boot/core_ci.boot.json" in suites["run"]
    names = [s.get("name") for s in jobs["cold-boot"]["steps"]]
    assert names.index(suites["name"]) > names.index(
        "Cold-boot gate (scripts/gate — fresh scratch-DB boot cycle)"
    ), "the suites run after the gate, never beside it on the same database"


@pytest.mark.spec("req-dev-validation-product-line-lanes-8")
def test_the_plugin_suites_leave_the_line_exactly_when_cold_boot_runs(workflow: dict[str, Any]) -> None:
    """A tier that moved the suites off `line` but skipped `cold-boot` would run them nowhere.

    So the line's flag IS cold-boot's `if`, and cold-boot always takes the suites when it runs.
    A release (publish-release-tags.yml) sets neither, so its line runs everything.
    """
    jobs = workflow["jobs"]
    assert jobs["line"]["with"]["plugin_suites_on_cold_boot"] == "${{ " + jobs["cold-boot"]["if"] + " }}"
    assert jobs["cold-boot"]["with"]["plugin_suites_on_cold_boot"] is True
    for job in _core_ci_calls(_load("publish-release-tags.yml")).values():
        assert "plugin_suites_on_cold_boot" not in job["with"], "a release gates on the whole line"


@pytest.mark.spec("req-dev-validation-product-line-lanes-8")
def test_cold_boot_boots_core_ci_on_the_full_and_boot_tiers(workflow: dict[str, Any]) -> None:
    """cold-boot proves core's own set, on every tier that can move boot — never the union."""
    caller = workflow["jobs"]["cold-boot"]
    assert "tier == 'full'" in caller["if"] and "tier == 'boot'" in caller["if"]
    assert caller["with"]["lane"] == "cold-boot"
    job = _load("core-ci.yml")["jobs"]["cold-boot"]
    assert job["env"]["TAP_BOOT_PROFILE"] == "core_ci"
    # No cross-run uv cache (tap#933): the lane boots on a volume seeded from its own image.
    assert not [s for s in job["steps"] if "actions/cache" in str(s.get("uses", ""))]


@pytest.mark.spec("req-dev-validation-product-line-lanes-8")
def test_gate_accepts_a_cold_boot_skip_only_on_the_tier(workflow: dict[str, Any]) -> None:
    """No other job's result can buy cold-boot's skip: its arm reads cold-boot's result and the tier, nothing else."""
    rendered = "\n".join(step.get("run", "") for step in _gate(workflow)["steps"])
    arm = rendered[rendered.index('case "$R_COLD" in') :]
    arm = arm[: arm.index("esac")]
    assert set(re.findall(r"\$R_[A-Z]+", arm)) == {"$R_COLD"}, "cold-boot's skip must be justified by the tier alone"


@pytest.mark.spec("req-dev-validation-product-line-lanes-1")
def test_core_ci_is_the_only_line_in_tap_checks(workflow: dict[str, Any]) -> None:
    """Product lines are proven in their own repos (tap#638): no product profile rides tap's PR checks.

    The `line` job is a call to core-ci.yml, not a matrix: there is no row a product line
    could be added back into without it showing up here.
    """
    calls = _core_ci_calls(workflow)
    assert {job_id: job["with"]["lane"] for job_id, job in calls.items()} == {
        "line": "line",
        "cold-boot": "cold-boot",
        "from-zero": "from-zero",
        "upgrade": "upgrade",
    }
    assert "strategy" not in workflow["jobs"]["line"]
    assert "matrix" not in workflow["jobs"]["setup"].get("outputs", {})
    # One line, so no line to choose. The one dispatch input is how many shards that line runs
    # (req-dev-validation-product-line-lanes-15), which selects no product.
    dispatch_inputs = (_triggers(workflow)["workflow_dispatch"] or {}).get("inputs") or {}
    assert set(dispatch_inputs) <= {"core_ci_shards"}, "one line: nothing to choose but its shard count"


@pytest.mark.spec("req-dev-validation-product-line-lanes-11")
def test_core_ci_is_defined_once_and_fails_closed_on_an_unknown_lane() -> None:
    """One definition, selected per call — and a call whose every job skipped must not read green."""
    core = _load("core-ci.yml")
    assert set(_triggers(core)) == {"workflow_call"}
    jobs = core["jobs"]
    assert jobs["line"]["if"] == "inputs.lane == 'line'"
    assert jobs["cold-boot"]["if"] == "inputs.lane == 'cold-boot'"
    assert jobs["from-zero"]["if"] == "inputs.lane == 'from-zero'"
    # upgrade runs only with a declared source release; anything else is lane-check's refusal.
    assert jobs["upgrade"]["if"] == (
        "inputs.lane == 'upgrade' && (inputs.upgrade_from == 'latest-release' || inputs.upgrade_from == 'previous-release')"
    )
    check = jobs["lane-check"]
    assert " ".join(check["if"].split()) == (
        "(inputs.lane != 'line' && inputs.lane != 'cold-boot' && inputs.lane != 'from-zero' && inputs.lane != 'upgrade')"
        " || (inputs.lane == 'upgrade' && inputs.upgrade_from != 'latest-release' && inputs.upgrade_from != 'previous-release')"
        " || (inputs.lane != 'upgrade' && inputs.upgrade_from != '')"
    )
    assert "exit 1" in "\n".join(step.get("run", "") for step in check["steps"])
    for job_id in ("line", "cold-boot", "from-zero", "upgrade"):
        checkout = jobs[job_id]["steps"][0]
        assert checkout["uses"].startswith("actions/checkout@")
        assert (
            checkout["with"]["ref"] == "${{ inputs.ref || github.sha }}"
        ), f"{job_id} must validate the ref it is given"
    # No copy of the job bodies survives in the PR workflow: nothing there runs them itself.
    runs = [
        str(step.get("run", ""))
        for job in yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"].values()
        for step in job.get("steps") or []
    ]
    assert not [r for r in runs if "tap.lane_run" in r or re.search(r"scripts/gate(?!-lean)", r)]
    assert not [
        r for r in runs if "tap.schema_parity" in r
    ], "the migration lanes' bodies live in core-ci.yml (tap#1420)"


@pytest.mark.spec("req-dev-validation-product-line-lanes-11")
def test_a_release_gates_on_core_ci_not_on_the_union() -> None:
    """publish-release-tags.yml runs every core_ci lane on the release commit, and retag needs them.

    The from-zero and upgrade lanes since tap#1420: before it a release never migrated. The upgrade
    starts from the newest tag behind the candidate, read from its own history; the candidate itself
    is untagged until every gate has passed (tap#1683).
    """
    release = _load("publish-release-tags.yml")
    calls = _core_ci_calls(release)
    assert sorted(job["with"]["lane"] for job in calls.values()) == ["cold-boot", "from-zero", "line", "upgrade"]
    upgrade = next(job for job in calls.values() if job["with"]["lane"] == "upgrade")
    assert upgrade["with"]["upgrade_from"] == "previous-release"
    for job in calls.values():
        assert (
            job["with"]["ref"] == "${{ needs.release-commit.outputs.commit }}"
        ), "the release candidate is the release commit release-commit resolved"
        # actions: read because core-ci.yml's line job requests it (sharded durations) and GitHub checks
        # every nested job against the caller's grant; still read-only, nothing more.
        assert job["permissions"] == {"contents": "read", "actions": "read"}
    for gated in ("candidate", "retag"):
        needs = release["jobs"][gated]["needs"]
        needs = [needs] if isinstance(needs, str) else needs
        assert set(calls) <= set(needs), f"{gated} does not wait for core_ci: {needs}"
    used = sorted(str(job.get("uses", "")) for job in release["jobs"].values() if job.get("uses"))
    assert set(used) == {"./.github/workflows/core-ci.yml"}, f"a tap release gates on core only: {used}"


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
def test_the_battery_runs_nightly_against_main(workflow: dict[str, Any]) -> None:
    """tap#791: a `schedule`, so main's own content is tested — and no `push` trigger (maintainer's call)."""
    triggers = _triggers(workflow)
    assert triggers["schedule"] == [{"cron": "23 8 * * *"}]
    assert "push" not in triggers
    # Nothing in setup may key off the event: the nightly gets the same tier logic a PR does, and
    # on main that is the empty diff, which change-tier fails closed to `full`.
    pick = next(s for s in workflow["jobs"]["setup"]["steps"] if s.get("id") == "pick")
    assert "event_name" not in str(pick) and "$EVENT" not in pick["run"]
    assert "scripts/change-tier origin/main" in pick["run"]


def _cron_field_matches(field: str, value: int) -> bool:
    """Whether one cron field (``*``, ``a``, ``a-b``, ``*/n``, ``a-b/n``, comma lists) can take ``value``."""
    for part in field.split(","):
        span, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if span == "*":
            low, high = 0, value
        elif "-" in span:
            low_text, high_text = span.split("-", 1)
            low, high = int(low_text), int(high_text)
        else:
            low = int(span)
            high = low if not step_text else value
        if low <= value <= high and (value - low) % step == 0:
            return True
    return False


def _workflow_crons() -> dict[str, list[str]]:
    """Every `schedule` cron in every workflow file (`.yml` and `.yaml`), read as YAML, keyed by file name."""
    found: dict[str, list[str]] = {}
    paths = sorted([*WORKFLOW.parent.glob("*.yml"), *WORKFLOW.parent.glob("*.yaml")])
    for path in paths:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        triggers = raw.get("on", raw.get(True)) or {}
        schedule = triggers.get("schedule", []) if isinstance(triggers, dict) else []
        found[path.name] = [str(entry["cron"]) for entry in schedule or []]
    return found


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
def test_the_nightly_cron_is_clear_of_every_other_cron() -> None:
    """Derived from the workflow directory: no other cron can fire at 08:23 UTC, on any day.

    Compared by what each cron CAN match (minute and hour fields), not by string equality, so
    `23 8 * * 1` or `*/1 8 * * *` elsewhere is a collision too.
    """
    crons = _workflow_crons()
    assert crons.pop(WORKFLOW.name) == ["23 8 * * *"]
    others = [(name, cron) for name, entries in crons.items() for cron in entries]
    assert others, "found no other cron at all — the scan is not reading the workflows"
    clashes = [
        (name, cron)
        for name, cron in others
        if _cron_field_matches(cron.split()[0], 23) and _cron_field_matches(cron.split()[1], 8)
    ]
    assert not clashes, f"these crons can fire at 08:23 UTC alongside the nightly: {clashes}"


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("23", 23, True),
        ("*", 23, True),
        ("*/1", 23, True),
        ("20-25", 23, True),
        ("1,23", 23, True),
        ("0/23", 23, True),
        ("24", 23, False),
        ("*/5", 23, False),
        ("30-40", 23, False),
    ],
)
def test_the_cron_field_matcher(field: str, value: int, expected: bool) -> None:
    """The collision test is only as good as this matcher, so it gets its own known answers."""
    assert _cron_field_matches(field, value) is expected


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
def test_the_owner_issue_job_is_report_only(workflow: dict[str, Any]) -> None:
    """The one job outside gate: after it, schedule-only, `issues: write` only, and no repo code checked out."""
    assert DOWNSTREAM_OF_GATE <= set(workflow["jobs"])
    caller = workflow["jobs"]["owner-issue"]
    assert caller["needs"] == ["gate"]
    assert caller["if"] == "always() && github.event_name == 'schedule'"
    assert caller["permissions"] == {"issues": "write"}
    # The body is the reporter shared with the plugin nightlies (tap#1421), at this commit.
    assert caller["uses"] == "./.github/workflows/owner-issue.yml"
    assert caller["with"]["result"] == "${{ needs.gate.result }}"
    assert caller["with"]["concurrency_group"] == "product-lines-owner-issue"
    assert "owner-issue" not in _gate(workflow)["needs"]
    shared = _load("owner-issue.yml")
    assert shared["permissions"] == {}
    (job,) = shared["jobs"].values()
    assert job["permissions"] == {"issues": "write"}
    assert len(job["steps"]) == 1, "one inline script: a second step would hold the same token unpinned"
    assert not [s for s in job["steps"] if "uses" in s], "the owner-issue job must not check out or run actions"
    assert job["concurrency"]["cancel-in-progress"] is False
    assert "${{" not in job["steps"][0]["run"], "inputs reach the script through env only"


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
def test_the_owner_issue_is_found_by_author_and_marker_not_title(workflow: dict[str, Any]) -> None:
    """Anyone can open an issue titled "Nightly red: tap main"; only the Actions bot's, carrying the marker, is ours."""
    marker = workflow["jobs"]["owner-issue"]["with"]["marker"]
    assert marker.startswith("<!--") and marker.endswith("-->")
    job = _load("owner-issue.yml")["jobs"]["owner-issue"]
    script = job["steps"][0]["run"]
    assert job["env"]["MARKER"] == "${{ inputs.marker }}"
    listing = script[script.index("gh issue list") : script.index("existing=")]
    assert '--limit "$LIMIT"' in listing
    assert '"$count" -ge "$LIMIT"' in script, "a listing that hit --limit must fail, not read as 'no issue'"
    selector = script[script.index("existing=") : script.index("verdict=")]
    assert 'author.login == "app/github-actions"' in selector and "is_bot == true" in selector
    assert "contains($m)" in selector and '--arg m "$MARKER"' in selector
    assert "title" not in selector.lower(), "the existing issue must never be matched by title"
    create = script[script.index("gh issue create") - 600 : script.index("gh issue create")]
    assert '"$MARKER"' in create, "a filed issue must carry the marker, or the next night cannot find it"


@pytest.mark.spec("req-dev-validation-product-line-lanes-12")
def test_the_owner_issue_opens_only_on_failure_and_closes_only_on_success(workflow: dict[str, Any]) -> None:
    """A cancelled or skipped gate proved nothing, so it neither files nor closes."""
    script = _load("owner-issue.yml")["jobs"]["owner-issue"]["steps"][0]["run"]
    arms = script[script.index('case "$verdict" in') :]
    success = arms[arms.index("success)") : arms.index("skipped|cancelled)")]
    other = arms[arms.index("skipped|cancelled)") : arms.index("*)")]
    red = arms[arms.index("*)") : arms.index("esac")]
    assert "gh issue close" in success and "gh issue create" not in success
    assert "gh issue" not in other
    assert "gh issue create" in red and "gh issue close" not in red
    # Core main's nightly reported a red without failing the reporting job; that is kept.
    assert workflow["jobs"]["owner-issue"]["with"]["fail_on_red"] is False


@pytest.mark.spec("req-dev-validation-product-line-lanes-7")
def test_the_specs_tier_runs_only_the_spec_readers_and_every_other_lane_checks_the_list(
    workflow: dict[str, Any],
) -> None:
    """The narrowing applies to exactly the specs tier, and is audited everywhere else."""
    assert workflow["jobs"]["line"]["with"]["specs_only"] == "${{ needs.setup.outputs.tier == 'specs' }}"
    assert "specs_only" not in workflow["jobs"]["cold-boot"]["with"]
    lane = next(
        s for s in _load("core-ci.yml")["jobs"]["line"]["steps"] if str(s.get("name", "")).startswith("Test lane")
    )
    assert lane["env"]["AUDIT"] == "${{ !inputs.specs_only && '/tmp/spec-readers' || '' }}"
    assert "-p tap.spec_read_audit" in lane["run"]
    assert 'python -m tap.spec_read_audit --check "$TAP_SPEC_READ_AUDIT"' in lane["run"]
    for job in _core_ci_calls(_load("publish-release-tags.yml")).values():
        assert "specs_only" not in job["with"], "a release never narrows"
