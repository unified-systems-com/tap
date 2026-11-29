"""Unit tests for the workflow least-privilege scanner (req-cicd-runner-least-privilege).

Synthetic workflow fixtures exercise each predicate both ways. The live repo's
workflows are asserted clean by the harness itself (`test_guards.py` runs every
registered guard's `check()`), so these tests own the scanner logic, not the tree.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from tap.guards.workflow_least_privilege import scan_actions, scan_workflow

_SHA = "0" * 40


def _scan(raw: str, name: str = "wf.yml") -> list[str]:
    return scan_workflow(Path(name), raw, yaml.safe_load(raw))


def _clean_workflow() -> str:
    return f"""
name: t
on: push
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{_SHA} # v7
"""


def test_clean_workflow_passes():
    assert _scan(_clean_workflow()) == []


def test_missing_toplevel_permissions_flagged():
    raw = f"""
name: t
on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{_SHA} # v7
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "no top-level `permissions:`" in violations[0]


def test_toplevel_write_flagged():
    raw = f"""
name: t
on: push
permissions:
  contents: write
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{_SHA} # v7
"""
    violations = _scan(raw)
    # top-level write + checkout-in-(now write-scoped)-job without persist-credentials
    assert any("top-level `permissions:` grants a write scope" in v for v in violations)


def test_tag_pinned_external_flagged():
    raw = """
name: t
on: push
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: some-org/some-action@v3
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "not pinned to a 40-hex commit SHA" in violations[0]


def test_sha_without_version_comment_flagged():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: some-org/some-action@{_SHA}
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "has no `# v<version>` comment" in violations[0]


def test_local_and_same_org_refs_exempt():
    raw = """
name: t
on: push
permissions:
  contents: read
jobs:
  local:
    uses: ./.github/workflows/reusable.yml
  org:
    uses: unified-systems-com/tap/.github/workflows/plugin-ci.yml@v1
"""
    assert _scan(raw) == []


def test_unannotated_third_party_in_write_job_flagged():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      packages: write
    steps:
      - uses: some-org/pusher@{_SHA} # v1
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "shares a job whose token carries a write scope" in violations[0]


def test_annotated_third_party_in_write_job_passes():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      packages: write
    steps:
      # guard-allow: req-cicd-runner-least-privilege — this step IS the write.
      - uses: some-org/pusher@{_SHA} # v1
"""
    assert _scan(raw) == []


def test_third_party_in_readonly_job_needs_no_annotation():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: some-org/scanner@{_SHA} # v1
"""
    assert _scan(raw) == []


def test_checkout_persisting_credentials_in_write_job_flagged():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      packages: write
    steps:
      - uses: actions/checkout@{_SHA} # v7
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "persist-credentials: false" in violations[0]


def test_checkout_nonpersisting_in_write_job_passes():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      packages: write
    steps:
      - uses: actions/checkout@{_SHA} # v7
        with:
          persist-credentials: false
"""
    assert _scan(raw) == []


def test_first_party_write_step_needs_no_annotation():
    raw = f"""
name: t
on: push
permissions:
  contents: read
jobs:
  attest:
    runs-on: ubuntu-latest
    permissions:
      id-token: write
    steps:
      - uses: actions/attest-build-provenance@{_SHA} # v4
"""
    assert _scan(raw) == []


def test_writeall_string_form_is_write():
    raw = f"""
name: t
on: push
permissions: read-all
jobs:
  danger:
    runs-on: ubuntu-latest
    permissions: write-all
    steps:
      - uses: some-org/tool@{_SHA} # v1
"""
    violations = _scan(raw)
    assert len(violations) == 1 and "write scope" in violations[0]


# --- local composite actions are read through (tap#1421, D9) ------------------------------------


def _actions(tmp_path: Path, **actions: str) -> Path:
    """An actions dir holding `<name>/action.yml` for each keyword."""
    root = tmp_path / "actions"
    for name, body in actions.items():
        (root / name).mkdir(parents=True)
        (root / name / "action.yml").write_text(body, encoding="utf-8")
    return root


_SCANNER_ACTION = f"""
name: scan
runs:
  using: composite
  steps:
    - uses: some-org/scanner@{_SHA} # v1
"""


def _write_job_calling(ref: str, annotated: bool = False) -> str:
    note = (
        "      # guard-allow: req-cicd-runner-least-privilege — the scan shares the upload's job.\n"
        if annotated
        else ""
    )
    return f"""
name: t
on: push
permissions:
  contents: read
jobs:
  scan:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      security-events: write
    steps:
{note}      - uses: {ref}
"""


def test_a_third_party_ref_inside_a_local_action_counts_for_the_calling_write_job(tmp_path):
    """Moving a scanner into a shared action must not move it out of the co-tenancy rule."""
    actions = _actions(tmp_path, scan=_SCANNER_ACTION)
    raw = _write_job_calling("./.github/actions/scan")
    violations = scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), actions)
    assert len(violations) == 1
    assert "some-org/scanner" in violations[0] and "via local action `scan`" in violations[0]
    raw = _write_job_calling("./.github/actions/scan", annotated=True)
    assert scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), actions) == []


def test_an_action_called_from_a_checkout_subdirectory_is_the_same_action(tmp_path):
    """plugin-ci.yml calls `./.tap-ci-actions/.github/actions/<name>` from its own commit's checkout."""
    actions = _actions(tmp_path, scan=_SCANNER_ACTION)
    raw = _write_job_calling("./.tap-ci-actions/.github/actions/scan")
    violations = scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), actions)
    assert len(violations) == 1 and "via local action `scan`" in violations[0]


def test_a_local_action_the_scan_cannot_read_fails_closed(tmp_path):
    raw = _write_job_calling("./.github/actions/absent")
    violations = scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), _actions(tmp_path))
    assert len(violations) == 1 and "`absent` cannot be read" in violations[0]


def test_a_nested_local_action_is_read_through_too(tmp_path):
    outer = """
name: outer
runs:
  using: composite
  steps:
    - uses: ./.github/actions/scan
"""
    actions = _actions(tmp_path, scan=_SCANNER_ACTION, outer=outer)
    raw = _write_job_calling("./.github/actions/outer")
    violations = scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), actions)
    assert len(violations) == 1 and "some-org/scanner" in violations[0]


def test_a_reusable_workflow_ref_is_not_a_local_action(tmp_path):
    raw = """
name: t
on: push
permissions:
  contents: read
jobs:
  call:
    uses: ./.github/workflows/owner-issue.yml
"""
    assert scan_workflow(Path("wf.yml"), raw, yaml.safe_load(raw), _actions(tmp_path)) == []


def test_every_external_ref_in_an_action_file_is_sha_pinned_and_legible(tmp_path):
    actions = _actions(
        tmp_path,
        good=_SCANNER_ACTION,
        tag="name: t\nruns:\n  using: composite\n  steps:\n    - uses: some-org/scanner@v1\n",
        bare=f"name: t\nruns:\n  using: composite\n  steps:\n    - uses: some-org/scanner@{_SHA}\n",
    )
    violations = scan_actions(actions)
    assert len(violations) == 2
    assert any(".github/actions/tag" in v and "not pinned" in v for v in violations)
    assert any(".github/actions/bare" in v and "# v<version>" in v for v in violations)


def test_the_repositorys_own_actions_are_clean():
    assert scan_actions() == []
