"""The promote's road follows the caller's GitHub permission (tap#2118, req-dev-multisession-promote-script-4b).

`scripts/promote-road` is exercised through a fake `gh` on PATH, so no network is needed. The contributor road's
shape is pinned at the text it must keep: it never pushes to the repository, never arms or polls a merge, and never
takes the bootstrap direct push. The fork marker must not satisfy the maintainer marker check.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROAD = REPO / "scripts" / "promote-road"
PROMOTE = (REPO / "scripts" / "promote-to-main.sh").read_text(encoding="utf-8")
BODY = (REPO / "scripts" / "promote-pr-body").read_text(encoding="utf-8")


def _fake_gh(bin_dir: Path, *, permission: str | None, fail: bool = False) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    gh = bin_dir / "gh"
    if fail:
        body = "exit 1\n"
    else:
        body = f"printf '%s' '{permission or ''}'\n"
    gh.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    gh.chmod(0o755)


def _origin_repo(tmp_path: Path, url: str | None) -> Path:
    """A throwaway repository whose origin is `url` (or none), so the road reads its repository from origin."""
    repo = tmp_path / "clone"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    if url is not None:
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
    return repo


def _road(tmp_path: Path, *, permission: str | None, fail: bool = False, url: str | None = "https://github.com/unified-systems-com/tap.git") -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    _fake_gh(bin_dir, permission=permission, fail=fail)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    return subprocess.run(["bash", str(ROAD)], capture_output=True, text=True, env=env, check=False, cwd=_origin_repo(tmp_path, url))


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_a_clone_with_no_github_origin_stops_the_road(tmp_path: Path) -> None:
    result = _road(tmp_path, permission="ADMIN", url=None)
    assert result.returncode == 2
    assert result.stdout.strip() == ""


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
@pytest.mark.parametrize("permission", ["ADMIN", "MAINTAIN", "WRITE"])
def test_a_push_capable_account_takes_the_maintainer_road(tmp_path: Path, permission: str) -> None:
    result = _road(tmp_path, permission=permission)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "maintainer"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
@pytest.mark.parametrize("permission", ["READ", "TRIAGE"])
def test_an_account_without_push_takes_the_contributor_road(tmp_path: Path, permission: str) -> None:
    result = _road(tmp_path, permission=permission)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "contributor"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_an_unrecognised_permission_stops_the_promote_rather_than_guessing(tmp_path: Path) -> None:
    result = _road(tmp_path, permission="SOMETHING_NEW")
    assert result.returncode == 2
    assert result.stdout.strip() == ""
    assert "refusing to choose a road" in result.stderr


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_a_failed_permission_read_stops_the_promote(tmp_path: Path) -> None:
    result = _road(tmp_path, permission=None, fail=True)
    assert result.returncode == 2
    assert result.stdout.strip() == ""


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_never_pushes_to_the_repository_or_merges(tmp_path: Path) -> None:
    start = PROMOTE.index("contributor_road() {")
    end = PROMOTE.index("\n}\n", start)
    road = PROMOTE[start:end]
    assert "git push origin" not in road
    assert "--auto" not in road
    assert "gh pr merge" not in road
    assert "--disable-auto" not in road
    assert "git push --atomic" not in road
    assert 'git push --no-follow-tags "$FORK_URL"' in road
    assert '--head "$LOGIN:$BRANCH"' in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_refuses_the_bootstrap_direct_push_when_the_gate_is_absent() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert "git cat-file -e" in road and "never pushes directly" in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_skip_local_is_refused_on_the_maintainer_road() -> None:
    assert '[[ "$SKIP_LOCAL" -eq 1 && "$ROAD" != "contributor" ]]' in PROMOTE
    assert "--skip-local) SKIP_LOCAL=1" in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_marker_is_distinct_from_the_maintainer_marker() -> None:
    from_body = BODY.split('FORK_OPENED_BY_MARKER = "', 1)[1].split('"', 1)[0]
    maintainer = "<!-- tap:opened-by=promote-to-main -->"
    assert from_body == "<!-- tap:opened-by=promote-to-main/fork -->"
    # check-pr-opened-by looks for the maintainer marker as a substring: a fork marker must not satisfy it.
    assert maintainer not in from_body


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_maintainer_road_still_arms_auto_merge() -> None:
    assert "gh pr merge \"$PR_NUM\" --auto --merge --match-head-commit" in PROMOTE
    assert 'TAP_TEST_JOBS="${TAP_TEST_JOBS:-3}" scripts/test --fast-relevant' in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_takes_any_branch_name_and_has_no_branch_switch() -> None:
    """Q317b: no CONTRIBUTOR_BRANCH switch; the branch check refuses a non-session branch only on the maintainer road."""
    assert "CONTRIBUTOR_BRANCH" not in PROMOTE
    assert '[[ "$OTHER_BRANCH" -eq 1 ]]' in PROMOTE
    assert '[[ "$ROAD" == "maintainer" ]]' in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_title_has_no_attribution_suffix_and_the_maintainer_keeps_it() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert '_via=""' in road
    assert "scripts/pr-via" not in road
    assert "scripts/pr-via" in PROMOTE and "[via %s]" in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_a_rerun_that_is_not_a_fast_forward_is_refused_with_a_one_step_recovery() -> None:
    """Round 1 (tap#2120): a refused push overwrites nothing and names one copy-pasteable step for a robot to take."""
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert 'git push --no-follow-tags "$FORK_URL"' in road and "--force" not in road
    assert 'git branch -m $RECOVER_QUOTED && scripts/promote-to-main.sh' in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_must_be_a_fork_of_this_repository_before_anything_is_pushed() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert "isFork,parent" in road and "not a fork of" in road
    assert road.index("isFork,parent") < road.index('git push --no-follow-tags "$FORK_URL"')


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_every_github_call_on_the_road_names_origin_s_repository() -> None:
    assert 'gh repo view "$slug" --json viewerPermission' in ROAD.read_text(encoding="utf-8")
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert 'UPSTREAM="$(origin_slug)"' in road
    assert "gh repo view --json nameWithOwner" not in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_derived_body_is_published_before_the_advisory_lane_runs() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert road.index('publish_fork_body "pending') < road.index("run_local_gates fast skip-cheap")
    assert road.count("publish_fork_body") >= 3


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_dry_run_names_the_contributor_steps_not_the_maintainers() -> None:
    assert 'if [[ "$ROAD" == "contributor" ]]; then' in PROMOTE
    assert "nothing is pushed to this repository and no auto-merge is armed" in PROMOTE


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_recovery_line_quotes_the_new_branch_name() -> None:
    """Round 2 (tap#2120): git allows $ and ; in branch names, so the printed recovery line quotes the name with %q."""
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert "printf -v RECOVER_QUOTED '%q'" in road
    assert "git branch -m $RECOVER_QUOTED" in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_contributor_road_pushes_to_the_verified_url_with_no_named_remote() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert 'git push --no-follow-tags "$FORK_URL" "$BRANCH:$BRANCH"' in road
    assert "git remote set-url tap-fork" not in road


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_pr_lookup_is_scoped_to_main() -> None:
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    fn = _fork_pr_number_text(road)
    assert "-f base=main" in fn


_FAKE_GH_API = r'''
import json
import sys

DATA = __DATA__
ALLOWED = {"-X", "-f", "-q", "--paginate"}


def fail(msg):
    sys.stderr.write("fake gh: " + msg + "\n")
    sys.exit(2)


args = sys.argv[1:]
if not args or args[0] != "api":
    fail("unexpected subcommand: %r" % (args[:1],))
fields, flt, method, paginate, path = {}, None, None, False, None
i = 1
while i < len(args):
    a = args[i]
    if a == "-X":
        method = args[i + 1]
        i += 2
    elif a == "-f":
        key, _, value = args[i + 1].partition("=")
        fields[key] = value
        i += 2
    elif a == "-q":
        flt = args[i + 1]
        i += 2
    elif a == "--paginate":
        paginate = True
        i += 1
    elif a.startswith("-"):
        fail("unexpected flag: %r" % a)
    else:
        path = a
        i += 1
if method != "GET":
    fail("expected -X GET, got %r" % method)
if path is None or not path.startswith("repos/"):
    fail("unexpected path: %r" % path)
if set(fields) - {"state", "base", "head"}:
    fail("unexpected field(s): %r" % sorted(set(fields) - {"state", "base", "head"}))
if "head" not in fields or ":" not in fields["head"]:
    fail("missing or malformed head field: %r" % fields.get("head"))
if flt != ".[].number":
    fail("unknown filter: %r" % flt)
owner, _, ref = fields["head"].partition(":")
out = []
for pr in json.load(open(DATA)):
    try:
        p_owner = pr["head"]["repo"]["owner"]["login"]
        p_ref = pr["head"]["ref"]
        p_base = pr["base"]["ref"]
        p_state = pr.get("state", "open")
        number = pr["number"]
    except KeyError as missing:
        fail("PR record lacks field %s" % missing)
    if p_owner == owner and p_ref == ref and p_base == fields.get("base", "main") and p_state == fields.get("state", "open"):
        out.append(str(number))
sys.stdout.write("".join(n + "\n" for n in out))
'''


def _fork_pr_number_text(road: str) -> str:
    """The whole nested function, opening line through its closing brace (the road is a function, so its
    closing brace is the indented one)."""
    start = road.index("  fork_pr_number() {")
    return road[start : road.index("\n  }\n", start) + len("\n  }")]


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_pr_lookup_asks_the_pulls_api_for_the_exact_head_and_never_lists() -> None:
    """tap#2121: `gh pr list` returns 30 results by default, so a caller's own PR can fall outside them. The lookup
    must ask the pulls API for the exact head (<owner>:<branch>) and follow every page with --paginate.
    """
    start = PROMOTE.index("contributor_road() {")
    fn = _fork_pr_number_text(PROMOTE[start : PROMOTE.index("\n}\n", start)])
    assert 'repos/$UPSTREAM/pulls"' in fn
    assert '-f head="$LOGIN:$BRANCH"' in fn
    assert "-X GET" in fn
    assert "--paginate" in fn
    assert "gh pr list" not in fn
    assert "| head" not in fn, "the lookup must capture the whole output, not pipe it into head (SIGPIPE under pipefail)"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
@pytest.mark.parametrize("branch", ["feat/x", "feat/c++"])
def test_a_caller_pr_beyond_the_first_thirty_results_is_still_found(tmp_path: Path, branch: str) -> None:
    """tap#2121: fake `gh` models the two behaviours that matter. `gh pr list` returns only the first 30 PRs
    (its default), so the old lookup misses PR 7 at position 35. `gh api` filters on the exact head, as GitHub does.
    The extracted lookup must return 7.
    """
    import json as _json

    prs = [
        {"number": n, "head": {"ref": branch, "repo": {"owner": {"login": "other"}}}, "base": {"ref": "main"}}
        for n in range(100, 135)
    ]
    prs.insert(35, {"number": 7, "head": {"ref": branch, "repo": {"owner": {"login": "george-fork"}}}, "base": {"ref": "main"}})
    data = tmp_path / "prs.json"
    data.write_text(_json.dumps(prs), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # The fake gh is python3 (the test image has python3, not jq). It implements exactly the call the road makes and
    # fails loudly, with exit 2 and a message on stderr, on anything it does not expect, so an environment difference
    # shows as a named error and never as an empty answer.
    fake = tmp_path / "fake_gh.py"
    fake.write_text(_FAKE_GH_API.replace("__DATA__", repr(str(data))), encoding="utf-8")
    gh = bin_dir / "gh"
    gh.write_text(f'#!/bin/sh\nexec python3 -I "{fake}" "$@"\n', encoding="utf-8")
    gh.chmod(0o755)
    start = PROMOTE.index("contributor_road() {")
    fn = _fork_pr_number_text(PROMOTE[start : PROMOTE.index("\n}\n", start)])
    # The harness is written to a file and run with a static argv: nothing built into a `bash -c` string.
    harness = tmp_path / "lookup.sh"
    harness.write_text(
        f"UPSTREAM=unified-systems-com/tap LOGIN=george-fork BRANCH={branch}\n" f"{fn}\n" "fork_pr_number\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    run = subprocess.run(["bash", str(harness)], capture_output=True, text=True, env=env, check=False)
    assert run.stdout.strip() == "7", run.stderr


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_a_remote_with_a_pushurl_is_not_used_by_the_push(tmp_path: Path) -> None:
    """Round 2 (tap#2120): the push goes to the verified URL. A named remote whose pushurl points elsewhere must not
    receive it. This runs the same push shape the road uses, against real repositories."""
    verified = tmp_path / "verified-fork.git"
    elsewhere = tmp_path / "elsewhere.git"
    for bare in (verified, elsewhere):
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.email", "t@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(clone), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(clone), "remote", "add", "tap-fork", str(verified)], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "remote.tap-fork.pushurl", str(elsewhere)], check=True)
    # The road's push: the verified URL, not the named remote.
    subprocess.run(["git", "-C", str(clone), "push", "-q", str(verified), "HEAD:session/x"], check=True)
    head_in_verified = subprocess.run(["git", "-C", str(verified), "rev-parse", "--verify", "-q", "session/x"], capture_output=True, text=True)
    head_in_elsewhere = subprocess.run(["git", "-C", str(elsewhere), "rev-parse", "--verify", "-q", "session/x"], capture_output=True, text=True)
    assert head_in_verified.returncode == 0
    assert head_in_elsewhere.returncode != 0, "a pushurl on a named remote must not receive the road's push"


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_the_fork_push_sends_the_branch_and_no_tags_even_when_follow_tags_is_set(tmp_path: Path) -> None:
    """Round 3 (tap#2120): the advertised push scope is the branch. With push.followTags set, a reachable annotated tag
    must not ride along, so the road's push uses --no-follow-tags. Runs the road's push shape against real repositories."""
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    assert 'git push --no-follow-tags "$FORK_URL" "$BRANCH:$BRANCH"' in road
    fork = tmp_path / "fork.git"
    subprocess.run(["git", "init", "-q", "--bare", str(fork)], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.email", "t@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "push.followTags", "true"], check=True)
    subprocess.run(["git", "-C", str(clone), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(clone), "tag", "-a", "v-test", "-m", "annotated"], check=True)
    subprocess.run(["git", "-C", str(clone), "push", "--no-follow-tags", str(fork), "HEAD:session/x"], check=True)
    tags = subprocess.run(["git", "-C", str(fork), "tag", "--list", "v-test"], capture_output=True, text=True, check=True)
    branch = subprocess.run(["git", "-C", str(fork), "rev-parse", "--verify", "-q", "session/x"], capture_output=True, text=True)
    assert branch.returncode == 0, "the branch is pushed"
    assert tags.stdout.strip() == "", "no tag rides along with the branch"


# ----------------------------------------------------------------------------
# tap#2124: contributor_road's gh calls against real `gh` (not the happy-path
# fake used elsewhere in this module). Both defects landed in #2120 because the
# fake didn't model real-gh behavior — flag rejection or `--json parent` shape.
# ----------------------------------------------------------------------------


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_fork_creation_drops_the_unsupported_remote_flag() -> None:
    """tap#2124: real `gh repo fork <repo> --remote=false` exits with 'the --remote flag is
    unsupported when a repository argument is provided'. The road's fork-create call must
    therefore NOT pass `--remote` in any form; `--clone=false` alone is the supported shape.
    """
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    fork_call_line = next(line for line in road.splitlines() if "gh repo fork" in line and "UPSTREAM" in line)
    assert "--clone=false" in fork_call_line
    assert "--remote" not in fork_call_line, (
        "gh refuses --remote when a positional repository argument is given; the road must not pass it"
    )


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_fork_creation_surfaces_the_gh_stderr_on_failure() -> None:
    """tap#2124: the original call silenced stderr (`>/dev/null 2>&1`), so a real-gh refusal
    (unsupported flag combination, auth scope, org policy) reached the caller as a bare
    'Could not create your fork <slug>' with no actionable detail. Capture gh's stderr and
    include it in the fail message so the next real-gh refusal is diagnosable from the output.
    """
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    create_block = road.split("Creating your fork", 1)[1].split("fi\n", 1)[0]
    # The gh stderr is captured into a variable AND included in the fail message.
    assert "FORK_CREATE_ERR=" in create_block and "gh repo fork" in create_block
    assert 'Could not create your fork $FORK: ${FORK_CREATE_ERR' in create_block
    # Silencing-both pattern must not be reintroduced on the gh call itself.
    assert ">/dev/null 2>&1 || fail" not in create_block


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_fork_verification_jq_composes_slug_from_actual_fields() -> None:
    """tap#2124: `gh repo view --json parent` returns `{"id":..., "name":..., "owner":{"login":...}}`
    — there is no `nameWithOwner` at `.parent`, so the original `.parent.nameWithOwner // ""` always
    yielded the empty string and the subsequent equality check always failed on a correct fork.
    """
    start = PROMOTE.index("contributor_road() {")
    road = PROMOTE[start : PROMOTE.index("\n}\n", start)]
    verify_block = road.split("FORK_INFO=", 1)[1].split("\n", 3)[0:4]
    joined = "\n".join(verify_block)
    assert ".parent.nameWithOwner" not in joined, "the broken field path must not return"
    assert ".parent.owner.login" in joined and ".parent.name" in joined


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_fork_verification_jq_expression_actually_works_on_a_realistic_parent_shape() -> None:
    """tap#2124: the above test pins the text; this one pins the SEMANTICS by running `jq`
    against the real shape `gh repo view --json isFork,parent` returns (recorded verbatim from
    a real call on 2026-12-23 against balavec/tap). The current expression must produce
    'true <owner>/<repo>'; the broken one must produce 'true ' (trailing space, empty slug)."""
    import json

    import shutil

    if shutil.which("jq") is None:
        pytest.skip("jq not on PATH")

    realistic = json.dumps(
        {
            "isFork": True,
            "parent": {
                "id": "R_kgDORI0Dow",
                "name": "tap",
                "owner": {"id": "O_kgDOErxBMg", "login": "unified-systems-com"},
            },
        }
    )

    current = '(.isFork | tostring) + " " + (if .parent then (.parent.owner.login + "/" + .parent.name) else "" end)'
    broken = '(.isFork | tostring) + " " + (.parent.nameWithOwner // "")'

    out_current = subprocess.run(["jq", "-r", current], input=realistic, capture_output=True, text=True, check=True)
    out_broken = subprocess.run(["jq", "-r", broken], input=realistic, capture_output=True, text=True, check=True)

    assert out_current.stdout.strip() == "true unified-systems-com/tap"
    # Pin the broken behavior too — the comparison the road does is `== "true <upstream>"`,
    # which never matched because the broken expression dropped the slug.
    assert out_broken.stdout.strip() == "true"  # trailing space collapsed by .strip(); slug is empty


@pytest.mark.spec("req-dev-multisession-promote-script-4b")
def test_fork_verification_jq_expression_handles_a_non_fork() -> None:
    """tap#2124: a repo that is not a fork has no `.parent`. The expression must produce the
    empty slug ('false ') so the equality check `== "true <upstream>"` cleanly refuses it
    — not raise a null-dereference jq error."""
    import json

    import shutil

    if shutil.which("jq") is None:
        pytest.skip("jq not on PATH")

    not_a_fork = json.dumps({"isFork": False, "parent": None})
    current = '(.isFork | tostring) + " " + (if .parent then (.parent.owner.login + "/" + .parent.name) else "" end)'
    out = subprocess.run(["jq", "-r", current], input=not_a_fork, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "false"
