"""Workflow least-privilege guard — `spec-cicd-hardening.md` (`req-cicd-runner-least-privilege`).

TAP-IMPLEMENTS: req-cicd-runner-least-privilege@ad437daa3f2c/2d4192de4eed (enforcement) — the
    guard that fails any workflow job without an explicit least-privilege permissions block.

The job is the token boundary: every GitHub Actions job gets its own `GITHUB_TOKEN`,
scoped by `permissions:` blocks. This guard pins the three structural invariants over
`.github/workflows/*.yml`:

1. **Explicit permissions** (`-2`): every workflow declares a top-level `permissions:`
   block; top-level grants are read-only; write scopes appear only at job level.
2. **Write-job co-tenancy** (`-3`): in a job whose effective token carries any write
   scope, every third-party `uses:` step requires a review-visible
   `# guard-allow: req-cicd-runner-least-privilege — <reason>` annotation inside that
   job's block (one annotation covers the job — the annotated steps ARE the job's
   write, e.g. the `docker/*` publish steps). First-party (`actions/*`, `github/*`),
   local (`./…`) and same-org refs are exempt. Additionally, every `actions/checkout`
   in a write-scoped job must set `persist-credentials: false` — the practical token
   leak is the credential checkout persists into `.git` config, where any later step
   can read it.
3. **SHA-pinned externals** (`-4`): every external `uses:` ref (not local, not
   same-org) is a 40-hex commit SHA, with a `# v<version>` comment on the line for
   human legibility. Same-org refs stay tag-based by design (`-5` — the compensating
   control is the `v*` tag ruleset, tracked there); mutable third-party tags are the
   2026-03-19 trivy-action compromise vector.

Parsing is PyYAML `safe_load` (dev-group dependency; parses only our own committed
files) for structure, plus the raw text for what YAML cannot see: comments (the
`guard-allow` annotations, the `# v` pin comments) and job line ranges.

Local composite actions (`.github/actions/<name>/action.yml`) are read THROUGH, not
exempted: a step that calls one runs that action's own `uses:` steps under the calling job's
token, so its third-party refs count for the job's `-3` co-tenancy and checkout rules, and
every external ref inside an action file is held to `-4` like a workflow's (tap#1421, D9:
moving a step into a shared action must not move it out of this guard's sight). A local ref
that names an action this scan cannot read fails closed.

Scope limits (named in the spec): `GITHUB_TOKEN` grants only — App-token power is
out of band; static declarations, not runtime data flow; core repo workflows and the
core repo's own composite actions only.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from tap.guards.base import REPO_ROOT, Guard

WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
ACTIONS_DIR = REPO_ROOT / ".github" / "actions"

RID = "req-cicd-runner-least-privilege"
ANNOTATION = f"guard-allow: {RID}"

#: Prefixes whose actions are exempt from the co-tenancy annotation requirement
#: (GitHub-owned namespaces). They are NOT exempt from SHA-pinning.
_FIRST_PARTY_PREFIXES = ("actions/", "github/")
#: Our own org — reusable-workflow refs stay tag-based (`-5`); exempt from both.
_SAME_ORG_PREFIX = "unified-systems-com/"

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _is_local(ref: str) -> bool:
    return ref.startswith("./")


def _is_same_org(ref: str) -> bool:
    return ref.startswith(_SAME_ORG_PREFIX)


def _is_first_party(ref: str) -> bool:
    return ref.startswith(_FIRST_PARTY_PREFIXES)


#: A local ref naming a composite action of this repository. plugin-ci.yml and product-health.yml
#: run in a CALLER's workspace, so they check this repository out under a subdirectory and call
#: `./<dir>/.github/actions/<name>`; the action's identity is the `.github/actions/<name>` tail.
_LOCAL_ACTION_RE = re.compile(r"^\./(?:[\w.-]+/)*\.github/actions/([\w.-]+)/?$")


def local_action_name(ref: str) -> str | None:
    """The composite action a local `uses:` ref names, or None (not local, or a reusable workflow)."""
    m = _LOCAL_ACTION_RE.match(ref.strip())
    return m.group(1) if m else None


def load_local_action(name: str, actions_dir: Path = ACTIONS_DIR) -> tuple[str, dict[str, Any]] | None:
    """(raw text, parsed) of `.github/actions/<name>/action.yml`, or None when it cannot be read."""
    import yaml

    for filename in ("action.yml", "action.yaml"):
        path = actions_dir / name / filename
        if path.is_file():
            raw = path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw)
            return (raw, data) if isinstance(data, dict) else None
    return None


def _action_steps(data: dict[str, Any]) -> list[dict[str, Any]]:
    runs = data.get("runs") or {}
    steps = runs.get("steps") if isinstance(runs, dict) else None
    return [s for s in steps or [] if isinstance(s, dict)]


def expand_local_actions(
    steps: list[Any], actions_dir: Path = ACTIONS_DIR, _seen: tuple[str, ...] = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """The steps a job actually runs: each local composite action replaced by its own steps.

    Returns (steps, names of local actions that could not be read). An inlined step keeps its own
    `if:`; the calling step's `if:` is ANDed onto it, so a condition on the call still scopes what
    the action runs. A cycle stops at the repeated action.
    """
    out: list[dict[str, Any]] = []
    missing: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        name = local_action_name(str(step.get("uses", "")))
        if name is None:
            out.append(step)
            continue
        if name in _seen:
            continue
        loaded = load_local_action(name, actions_dir)
        if loaded is None:
            missing.append(name)
            continue
        inner, inner_missing = expand_local_actions(_action_steps(loaded[1]), actions_dir, (*_seen, name))
        missing.extend(inner_missing)
        outer_if = step.get("if")
        for inner_step in inner:
            merged = dict(inner_step)
            if outer_if is not None:
                own = merged.get("if")
                merged["if"] = outer_if if own is None else f"({_strip_expr(outer_if)}) && ({_strip_expr(own)})"
            out.append(merged)
    return out, missing


def _strip_expr(value: Any) -> str:
    text = str(value).strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    return " ".join(text.split())


def _grants_write(permissions: Any) -> bool:
    """True if a `permissions:` value grants any write scope."""
    if permissions is None:
        return False
    if isinstance(permissions, str):
        return permissions.strip() == "write-all"
    if isinstance(permissions, dict):
        return any(str(level).strip() == "write" for level in permissions.values())
    return False


def _job_line_ranges(raw_lines: list[str]) -> dict[str, tuple[int, int]]:
    """Map job name -> (start, end) line indexes, from the raw text.

    Jobs are two-space-indented keys under a top-level `jobs:` key. Comments and
    blank lines between jobs are attributed to the following job (harmless here).
    """
    ranges: dict[str, tuple[int, int]] = {}
    in_jobs = False
    current: str | None = None
    start = 0
    for i, line in enumerate(raw_lines):
        if re.match(r"^jobs:\s*(#.*)?$", line):
            in_jobs = True
            continue
        if in_jobs and re.match(r"^[A-Za-z_#-]", line):  # next top-level key ends jobs
            if not line.lstrip().startswith("#"):
                if current is not None:
                    ranges[current] = (start, i)
                    current = None
                in_jobs = False
            continue
        if in_jobs:
            m = re.match(r"^  ([A-Za-z0-9_-]+):\s*(#.*)?$", line)
            if m:
                if current is not None:
                    ranges[current] = (start, i)
                current = m.group(1)
                start = i
    if current is not None:
        ranges[current] = (start, len(raw_lines))
    return ranges


def _pin_problem(ref: str, lines: list[str]) -> str | None:
    """Why an external `uses:` ref breaks `-4` (SHA pin plus a `# v` comment on its line), or None."""
    pinned = ref.rsplit("@", 1)
    if len(pinned) != 2 or not _SHA_RE.match(pinned[1]):
        return (
            f"`uses: {ref}` is not pinned to a 40-hex commit SHA ({RID}-4). Mutable tags are the "
            f"trivy-action-compromise vector; Renovate maintains the pins — do not hand-write tags."
        )
    uses_lines = [ln for ln in lines if ref in ln]
    if uses_lines and not any("# v" in ln for ln in uses_lines):
        return (
            f"`uses: …@{pinned[1][:12]}…` has no `# v<version>` comment — a bare SHA is illegible "
            f"to reviewers ({RID}-4)."
        )
    return None


def scan_workflow(path: Path, raw: str, data: dict[str, Any], actions_dir: Path = ACTIONS_DIR) -> list[str]:
    """Return violation messages for one parsed workflow file."""
    violations: list[str] = []
    rel = path.name
    raw_lines = raw.splitlines()

    # -2: explicit, read-only top level ---------------------------------------
    if "permissions" not in data:
        violations.append(
            f"{rel}: no top-level `permissions:` block — every workflow must declare its "
            f"token grants explicitly ({RID}-2); inherited defaults are not a posture."
        )
    elif _grants_write(data.get("permissions")):
        violations.append(
            f"{rel}: top-level `permissions:` grants a write scope — write scopes belong at "
            f"job level, in a job that contains nothing else ({RID}-2)."
        )

    jobs: dict[str, Any] = data.get("jobs") or {}
    job_ranges = _job_line_ranges(raw_lines)

    for job_name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        effective_perms = job.get("permissions", data.get("permissions"))
        write_job = _grants_write(effective_perms)
        j_start, j_end = job_ranges.get(job_name, (0, len(raw_lines)))
        job_block = "\n".join(raw_lines[j_start:j_end])
        job_annotated = ANNOTATION in job_block

        # (ref, step, via): `via` names the local composite action a ref was reached through;
        # its `-4` pin is checked in that action's own file (scan_actions), not here.
        refs: list[tuple[str, Any, str | None]] = []
        if isinstance(job.get("uses"), str):  # reusable-workflow call
            refs.append((job["uses"], None, None))
        for step in job.get("steps") or []:
            if isinstance(step, dict) and isinstance(step.get("uses"), str):
                refs.append((step["uses"], step, None))
                name = local_action_name(step["uses"])
                if name is None:
                    continue
                inner, missing = expand_local_actions([step], actions_dir)
                for absent in missing:
                    violations.append(
                        f"{rel} job `{job_name}`: local action `{absent}` cannot be read from "
                        f".github/actions/ — the steps it runs under this job's token are unchecked ({RID})."
                    )
                refs.extend((s["uses"], s, name) for s in inner if isinstance(s.get("uses"), str))

        for ref, step, via in refs:
            if _is_local(ref) or _is_same_org(ref):
                continue
            via_note = f" (via local action `{via}`)" if via else ""

            # -4: SHA pin + legibility comment (an action's own refs: scan_actions) --
            if via is None:
                problem = _pin_problem(ref, raw_lines[j_start:j_end])
                if problem:
                    violations.append(f"{rel} job `{job_name}`: {problem}")

            # -3: co-tenancy in write jobs ------------------------------------
            if write_job and not _is_first_party(ref):
                if not job_annotated:
                    violations.append(
                        f"{rel} job `{job_name}`: third-party `uses: {ref}`{via_note} shares a job whose "
                        f"token carries a write scope, with no `# {ANNOTATION}` annotation in the "
                        f"job ({RID}-3). Either move the step to a read-only job, or annotate the "
                        f"justified co-tenancy with its reason."
                    )

            # -3: checkout must not persist the token in write jobs -----------
            if write_job and ref.startswith("actions/checkout@") and step is not None:
                with_block = step.get("with") or {}
                if with_block.get("persist-credentials") is not False:
                    violations.append(
                        f"{rel} job `{job_name}`: `actions/checkout`{via_note} in a write-scoped job must set "
                        f"`persist-credentials: false` — otherwise the job token is readable from "
                        f"`.git` config by every later step ({RID}-3)."
                    )
    return violations


def scan_actions(actions_dir: Path = ACTIONS_DIR) -> list[str]:
    """`-4` over every local composite action: each external ref it runs is SHA-pinned and legible.

    The `-3` rules need the calling job's token, so they are applied where an action is called
    (scan_workflow reads the action's steps through); the pin is a property of the file itself.
    """
    violations: list[str] = []
    if not actions_dir.is_dir():
        return violations
    for action in sorted(p for p in actions_dir.iterdir() if p.is_dir()):
        loaded = load_local_action(action.name, actions_dir)
        rel = f".github/actions/{action.name}"
        if loaded is None:
            violations.append(f"{rel}: no readable action.yml — a local action this guard cannot read ({RID}).")
            continue
        raw, data = loaded
        for step in _action_steps(data):
            ref = step.get("uses")
            if not isinstance(ref, str) or _is_local(ref) or _is_same_org(ref):
                continue
            problem = _pin_problem(ref, raw.splitlines())
            if problem:
                violations.append(f"{rel}: {problem}")
    return violations


def scan_workflows(workflows_dir: Path = WORKFLOWS_DIR, actions_dir: Path = ACTIONS_DIR) -> list[str]:
    """Scan every workflow file and every local action; returns all violations (empty = clean)."""
    import yaml

    violations: list[str] = scan_actions(actions_dir)
    for path in sorted(workflows_dir.glob("*.yml")) + sorted(workflows_dir.glob("*.yaml")):
        raw = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            violations.append(f"{path.name}: does not parse to a mapping — not a workflow?")
            continue
        violations.extend(scan_workflow(path, raw, data, actions_dir))
    return violations


class WorkflowLeastPrivilegeGuard(Guard):
    slug = "workflow-least-privilege"
    map_row = "Workflow least privilege (token boundary)"
    rid = RID
    description = (
        "A workflow job's GITHUB_TOKEN is the write-capable credential a compromised third-party "
        "action would steal. This enforces the token boundary: explicit read-only defaults, write "
        "scopes isolated in annotated single-purpose jobs, checkout credentials never persisted "
        "where write tokens live, and every external action frozen to a reviewed commit SHA "
        "(mutable tags are the 2026-03-19 trivy-action compromise vector)."
    )

    def check(self) -> None:
        violations = scan_workflows()
        assert not violations, (  # nosec B101
            "Workflow least-privilege violations (spec-cicd-hardening.md " + RID + "):\n  " + "\n  ".join(violations)
        )
