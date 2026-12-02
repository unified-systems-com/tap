"""The run report, end to end and at the seal (spec-tap-cares-run.md, tap#1447 step 3).

req-tap-cares-run-report, req-tap-cares-run-conclusion, req-tap-cares-run-diagnostics,
req-tap-cares-run-extensions, req-tap-cares-run-report-pointers.
"""

from __future__ import annotations

import ast
import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest

from tap_cares import run_report
from tap_cares.collectors import CollectorBase
from tap_cares.models import CollectionJob, CollectionJobRunMode, Collector
from tap_cares.registry import reconcile_collector_nodes, register_collector
from tap_cares.run_report import RunReport, Scope, ScopeUndeclared, seal
from tap_cares.runs import RunStatus
from tap_cares.services import run_collection
from tap_cares.tests.fakes import NotConfigurable, codes, diagnostics, report_summary, seed_test_configurations

SCOPE = "tap_cares.tests.fakes"
SCHEMA_DIR = Path(__file__).resolve().parent / "schemas"


def _register(key: str, cls: type[CollectorBase]) -> Collector:
    register_collector(key=key, cls=cls, scope=SCOPE, name=f"Report {key}", description="run report fixture")
    reconcile_collector_nodes()
    seed_test_configurations()
    return cast("Collector", Collector.objects.get(collector_registry=f"{SCOPE}:{key}"))


def _run(key: str, cls: type[CollectorBase], **kwargs: Any) -> CollectionJob:
    job = run_collection(_register(key, cls), **kwargs)
    job.refresh_from_db()
    return job


A = Scope("account", "a")
B = Scope("account", "b")


# ---------------------------------------------------------------------------
# Fixture collectors
# ---------------------------------------------------------------------------


class DeclaresThenIsAbandoned(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        from tap_cares import run_lifecycle

        ctx.report.declare_scopes([A, B])
        run_lifecycle.abandon(CollectionJob, self.config.collection_job_entity_id, "abandoned", "test: closed mid-run")


_SCOPE_TOKEN = "scope-tok-" + "5e6f7a8b9c0d"  # assembled: no literal credential shape in the tree


class DeclaresACredentialScope(NotConfigurable, CollectorBase):
    """Uses a registered credential as a scope key, then reports on that scope as declared."""

    def run(self, ctx: Any) -> None:
        from tap.secret_masker import mask_value

        mask_value(_SCOPE_TOKEN)
        leaky = Scope("account", _SCOPE_TOKEN)
        ctx.report.declare_scopes([leaky, A])
        ctx.report.scope_done(leaky, "complete")
        ctx.report.scope_done(A, "complete")


class DeclaresNone(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()


class TwoWarningsOneScopeThenRaise(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B])
        ctx.report.warn("a001", "PAGE_SKIPPED", "skipped page 3", message_data={"page": 3})
        ctx.report.warn("a002", "PAGE_SKIPPED", "skipped page 7", message_data={"page": 7})
        ctx.report.scope_done(A, "complete")
        raise RuntimeError("upstream fell over")


class RaiseBeforeDeclaring(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        raise RuntimeError("raised before any declaration")


class NeverDeclares(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.set_summary("forgot to declare")


class ReportsOnlyA(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B])
        ctx.report.scope_done(A, "complete")


class ConcludesBetter(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B])
        ctx.report.scope_done(A, "complete")
        ctx.report.scope_done(B, "partial", reason="pagination_truncated")
        ctx.report.conclude("complete")


class ConcludesWorse(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        ctx.report.scope_done(A, "complete")
        ctx.report.conclude("failed", reason="data_unusable")


class ManyWarningsAllComplete(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        for page in range(5):
            ctx.report.warn("a003", "SLOW_PAGE", f"page {page} was slow")
        ctx.report.scope_done(A, "complete")


class ReportsUndeclaredScope(NotConfigurable, CollectorBase):
    seen: list[str] = []

    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        try:
            ctx.report.scope_done(B, "complete")
        except ScopeUndeclared as exc:
            ReportsUndeclaredScope.seen.append(type(exc).__name__)
        ctx.report.scope_done(A, "complete")


class UnregisteredExtension(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.report.warn("a004", "NOTE", "the value is SECRET-PAYLOAD-123")
        ctx.report.extension(f"{SCOPE}.unregistered", schema_version="1", data={"note": "SECRET-PAYLOAD-123"})


class EchoesCredential(NotConfigurable, CollectorBase):
    """Echoes a registered envelope value and a runtime-minted token under innocuous keys."""

    def run(self, ctx: Any) -> None:
        from tap.secret_masker import mask_value

        mask_value("minted-session-token-9f8e7d6c5b4a")
        ctx.report.declare_no_scopes()
        ctx.report.warn(
            "a005",
            "ECHO",
            "echoed",
            message_data={
                "nested": {"harmless": "envelope-cred-0a1b2c3d4e5f"},
                "also": "minted-session-token-9f8e7d6c5b4a",
                "keyed": {"envelope-cred-0a1b2c3d4e5f": "the credential is the key"},
            },
        )
        ctx.report.extension(f"{SCOPE}.echo", schema_version="1", data={"deep": ["envelope-cred-0a1b2c3d4e5f"]})


class EchoIntoConstrainedField(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.report.set_summary("the component's own summary")
        ctx.report.extension(f"{SCOPE}.constrained", schema_version="1", data={"code": "envelope-cred-0a1b2c3d4e5f"})


class WrongNamespace(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.report.extension("someone_else.block", schema_version="1", data={})


class GoodExtension(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_no_scopes()
        ctx.report.count("pages_fetched", 12)
        ctx.report.extension(f"{SCOPE}.echo", schema_version="1", data={"deep": ["fine"]})


# ---------------------------------------------------------------------------
# The report on a run (req-tap-cares-run-report)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestTheReportOnARun:
    @pytest.mark.spec("req-tap-cares-run-report-1")
    def test_written_in_the_close_with_the_status(self, isolate_collector_registry: Any) -> None:
        job = _run("one-close", ManyWarningsAllComplete)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("complete", "complete", "")
        assert job.report["schema_version"] == run_report.SCHEMA_VERSION
        history = list(job.history.order_by("history_id").values_list("status", "conclusion", "report"))
        # No history row ever held a report while running; the one that closed it holds all three.
        assert all(report == {} for status, _, report in history if status == "running")
        closing = [row for row in history if row[0] == "complete"]
        assert closing and closing[0][1] == "complete" and closing[0][2]["scopes"][0]["status"] == "complete"

    @pytest.mark.spec("req-tap-cares-run-report-1")
    def test_a_running_row_refuses_a_report(self) -> None:
        from django.core.exceptions import ValidationError

        with pytest.raises(ValidationError):
            CollectionJob.objects.create(name="x", description="", report={"schema_version": "1"})

    @pytest.mark.spec("req-tap-cares-run-report-3")
    def test_survives_a_raise(self, isolate_collector_registry: Any) -> None:
        job = _run("raise-after-work", TwoWarningsOneScopeThenRaise)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("failed", "failed", "error")
        assert [e["message"] for e in diagnostics(job, "warn")] == ["skipped page 3", "skipped page 7"]
        scopes = {s["key"]: s for s in job.report["scopes"]}
        assert scopes["a"]["status"] == "complete"
        assert (scopes["b"]["status"], scopes["b"]["reason"]) == ("failed", "scope_unreported")

    @pytest.mark.spec("req-tap-cares-run-report-4")
    def test_an_invalid_report_fails_the_run_and_stores_none_of_it(self, isolate_collector_registry: Any) -> None:
        job = _run("unregistered-ext", UnregisteredExtension)
        assert (job.status, job.failure_kind, job.conclusion, job.conclusion_reason) == (
            "failed",
            "invalid_output",
            "failed",
            "invalid_report",
        )
        (invalid,) = [e for e in diagnostics(job, "error") if e["message_code"] == "RUN_REPORT_INVALID"]
        assert invalid["message_data"]["path"].startswith(f"/extensions/{SCOPE}.unregistered")
        assert "SECRET-PAYLOAD-123" not in json.dumps(job.report)
        assert job.report["extensions"] == {} and diagnostics(job, "warn") == []

    @pytest.mark.spec("req-tap-cares-run-report-5")
    @pytest.mark.spec("req-tap-cares-run-report-11")
    def test_an_abandoned_run_gets_a_report(self, isolate_collector_registry: Any) -> None:
        from tap_cares import run_lifecycle

        job = CollectionJob.objects.create(name="dead", description="", status="running")
        assert run_lifecycle.abandon(CollectionJob, job.entity_id, "abandoned", "test")
        job.refresh_from_db()
        assert (job.status, job.conclusion, job.conclusion_reason) == ("abandoned", "failed", "abandoned")
        assert job.report["scopes_declared"] == "lost"
        assert codes(job, "error") == ["RUN_ABANDONED_NO_REPORT"]

    @pytest.mark.spec("req-tap-cares-run-report-5")
    def test_an_abandoned_run_shows_the_scopes_it_declared(self, isolate_collector_registry: Any) -> None:
        # Owner ruling 2026-12-01 (Q112a): the declaration is persisted when it is made.
        job = _run("declares_then_abandoned", DeclaresThenIsAbandoned)
        assert job.declared_scopes == [{"kind": "account", "key": "a"}, {"kind": "account", "key": "b"}]
        assert (job.status, job.closed_by, job.report["scopes_declared"]) == ("abandoned", "mop_up", "lost")
        assert [(s["key"], s["status"], s["reason"]) for s in job.report["scopes"]] == [
            ("a", "failed", "run_abandoned"),
            ("b", "failed", "run_abandoned"),
        ]

    @pytest.mark.spec("req-tap-cares-run-report-6")
    def test_a_declaration_is_sanitized_where_it_is_stored(self, isolate_collector_registry: Any) -> None:
        # The declaration is written at declare time, before any seal, on the row and in its history.
        job = _run("declares_credential_scope", DeclaresACredentialScope)
        assert (job.status, job.conclusion) == ("complete", "complete"), "reporting on the scope still matched"
        history = list(job.history.values_list("declared_scopes", flat=True))
        for stored in (job.declared_scopes, job.report, *history):
            assert _SCOPE_TOKEN not in json.dumps(stored, default=str)
        assert job.declared_scopes is not None and "REDACTED" in job.declared_scopes[0]["key"]

    def test_declaring_none_is_recorded_as_an_empty_list(self, isolate_collector_registry: Any) -> None:
        job = _run("declares_none", DeclaresNone)
        assert job.declared_scopes == []

    @pytest.mark.spec("req-tap-cares-run-report-6")
    def test_sanitized_at_every_depth(self, isolate_collector_registry: Any) -> None:
        from tap.secret_masker import register_secret_data

        register_secret_data("tap_cares_test_report_kind", {"token": "envelope-cred-0a1b2c3d4e5f"})
        run_report.register_report_extension(
            f"{SCOPE}.echo", SCHEMA_DIR / "report_extension_echo.schema.json", versions=("1",)
        )
        try:
            job = _run("echo", EchoesCredential)
        finally:
            run_report._forget_extension_for_testing(f"{SCOPE}.echo")
        stored = json.dumps(job.report)
        assert "envelope-cred-0a1b2c3d4e5f" not in stored
        assert "minted-session-token-9f8e7d6c5b4a" not in stored
        (entry,) = diagnostics(job, "warn")
        assert "REDACTED" in entry["message_data"]["nested"]["harmless"]
        assert "REDACTED(runtime)" in entry["message_data"]["also"]
        (keyed,) = entry["message_data"]["keyed"].items()
        assert "REDACTED" in keyed[0] and keyed[1] == "the credential is the key"
        assert "REDACTED" in job.report["extensions"][f"{SCOPE}.echo"]["data"]["deep"][0]
        assert (job.status, job.conclusion) == ("complete", "complete")

    @pytest.mark.spec("req-tap-cares-run-report-6")
    def test_validation_runs_on_the_sanitized_document(self, isolate_collector_registry: Any) -> None:
        from tap.secret_masker import register_secret_data

        register_secret_data("tap_cares_test_report_kind", {"token": "envelope-cred-0a1b2c3d4e5f"})
        run_report.register_report_extension(
            f"{SCOPE}.constrained", SCHEMA_DIR / "report_extension_constrained.schema.json", versions=("1",)
        )
        try:
            job = _run("constrained", EchoIntoConstrainedField)
        finally:
            run_report._forget_extension_for_testing(f"{SCOPE}.constrained")
        assert (job.status, job.conclusion_reason) == ("failed", "invalid_report")
        assert report_summary(job) == "" and job.report["extensions"] == {}

    @pytest.mark.spec("req-tap-cares-run-report-7")
    def test_pinned_and_versioned(self, isolate_collector_registry: Any) -> None:
        schema = json.loads(run_report.SCHEMA_PATH.read_text())

        def walk(node: Any, path: str) -> None:
            if isinstance(node, dict):
                if (
                    node.get("type") == "object"
                    and "properties" in node
                    and not path.startswith("/properties/extensions")
                ):
                    assert node.get("additionalProperties") is False, path
                for key, value in node.items():
                    if key in ("if", "then", "else", "not"):
                        continue  # conditional checks, not described properties
                    if key == "properties":
                        for name, prop in value.items():
                            assert prop.get("description") or prop.get("$ref"), f"{path}/{name} is undescribed"
                    walk(value, f"{path}/{key}")

        walk(schema, "")
        job = _run("versioned", ManyWarningsAllComplete)
        assert job.report["schema_version"] == "1"

    @pytest.mark.spec("req-tap-cares-run-report-10")
    def test_core_only_endings(self, isolate_collector_registry: Any) -> None:
        job = _run("sto", ManyWarningsAllComplete, run_mode=CollectionJobRunMode.SELF_TEST_ONLY)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("complete", "complete", "")
        assert job.report["scopes_declared"] == "core"
        assert job.report["scopes"] == [{"kind": "self_test", "key": "readiness", "status": "complete"}]

    @pytest.mark.spec("req-tap-cares-run-report-11")
    def test_a_raise_before_declaring_is_error_not_undeclared(self, isolate_collector_registry: Any) -> None:
        job = _run("early-raise", RaiseBeforeDeclaring)
        assert (job.status, job.conclusion, job.conclusion_reason, job.failure_kind) == (
            "failed",
            "failed",
            "error",
            "error",
        )
        assert job.report["scopes_declared"] == "undeclared"
        assert "SCOPES_UNDECLARED" in codes(job, "error"), "the later ending is kept as a core diagnostic"


@pytest.mark.spec("req-tap-cares-run-report-6")
def test_a_credential_used_as_a_mapping_key_is_masked() -> None:
    from tap_cares.secrets.redaction import DEFAULT_MASK

    out = run_report.sanitize({"outer": {"value-0a1b2c3d4e5f": "kept"}}, extra_values=["value-0a1b2c3d4e5f"])
    assert out == {"outer": {DEFAULT_MASK: "kept"}}
    assert "value-0a1b2c3d4e5f" not in json.dumps(out)


@pytest.mark.spec("req-tap-cares-run-report-6")
def test_keys_that_mask_alike_all_stay() -> None:
    from tap_cares.secrets.redaction import DEFAULT_MASK

    out = run_report.sanitize(
        {"first-0a1b2c3d4e5f": 1, "second-9f8e7d6c5b4a": 2, DEFAULT_MASK: 3},
        extra_values=["first-0a1b2c3d4e5f", "second-9f8e7d6c5b4a"],
    )
    assert out == {DEFAULT_MASK: 1, f"{DEFAULT_MASK} #2": 2, f"{DEFAULT_MASK} #3": 3}


@pytest.mark.spec("req-tap-cares-run-report-6")
def test_a_key_is_judged_sensitive_as_written_not_as_masked() -> None:
    from tap_cares.secrets.redaction import DEFAULT_MASK

    out = run_report.sanitize({"api_token-0a1b2c3d4e5f": "hidden"}, extra_values=["0a1b2c3d4e5f"])
    assert out == {f"api_token-{DEFAULT_MASK}": DEFAULT_MASK}


# ---------------------------------------------------------------------------
# No instance introspection (req-tap-cares-run-report-2)
# ---------------------------------------------------------------------------


def _component_uses(path: Path, function: str, verb: str) -> list[str]:
    """Every use of the component instance in `function` other than calling `verb` on it."""
    tree = ast.parse(path.read_text())
    (body,) = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == function]
    problems: list[str] = []
    parents = {child: parent for parent in ast.walk(body) for child in ast.iter_child_nodes(parent)}
    for node in ast.walk(body):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "cls":
            parent = parents.get(node)
            if not (isinstance(parent, ast.Attribute) and parent.attr == verb):
                problems.append(f"line {node.lineno}: the instance is used other than to call {verb}()")
                continue
            grand = parents.get(parent)
            if not isinstance(grand, ast.Call):
                problems.append(f"line {node.lineno}: {verb} is read, not called")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("getattr", "vars"):
            target = node.args[0] if node.args else None
            if isinstance(target, ast.Name) and target.id not in ("exc",):
                problems.append(f"line {node.lineno}: {node.func.id}({target.id}, ...)")
        if isinstance(node, ast.Attribute) and node.attr == "__dict__":
            problems.append(f"line {node.lineno}: __dict__")
    return problems


@pytest.mark.spec("req-tap-cares-run-report-2")
def test_the_task_bodies_read_nothing_off_the_instance() -> None:
    root = Path(__file__).resolve().parents[1]
    assert _component_uses(root / "tasks.py", "_run_collection_job", "run") == []
    assert _component_uses(root / "emission.py", "_run_emission_job", "emit") == []


# ---------------------------------------------------------------------------
# Conclusion and scopes (req-tap-cares-run-conclusion)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-conclusion-1")
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "conclusion", "reason", "ok"),
    [
        ("running", "", "", True),
        ("running", "complete", "", False),
        ("complete", "complete", "", True),
        ("complete", "partial", "scope_partial", True),
        ("complete", "failed", "scope_failed", True),
        ("complete", "complete", "why", False),
        ("complete", "partial", "", False),
        ("failed", "failed", "error", True),
        ("failed", "complete", "", False),
        ("abandoned", "failed", "abandoned", True),
        ("abandoned", "partial", "x", False),
        ("complete", "succeeded", "", False),
    ],
)
def test_closed_conclusion_set(status: str, conclusion: str, reason: str, ok: bool) -> None:
    from django.core.exceptions import ValidationError

    def make() -> None:
        CollectionJob.objects.create(
            name="c", description="", status=status, conclusion=conclusion, conclusion_reason=reason
        )

    if ok:
        make()
    else:
        with pytest.raises(ValidationError):
            make()


@pytest.mark.django_db
@pytest.mark.spec("req-tap-cares-run-conclusion-1")
def test_a_service_patch_meets_the_conclusion_check() -> None:
    """The check is a `pre_save` signal, and the service layer's patch saves the typed row, so a
    patch that gives a running run a conclusion is refused there as well as on a direct save."""
    from django.core.exceptions import ValidationError

    from tap_grid.services import _patch_node_internal_for_test

    job = CollectionJob.objects.create(name="patched", description="")
    try:
        result = _patch_node_internal_for_test(job.entity_id, {"conclusion": "complete"})
    except ValidationError:
        result = None
    assert result is None or not result.success, "a running run took a conclusion through the service layer"
    job.refresh_from_db()
    assert (job.status, job.conclusion) == ("running", "")


@pytest.mark.django_db(transaction=True)
class TestConclusionOnARun:
    @pytest.mark.spec("req-tap-cares-run-conclusion-2")
    def test_undeclared_scopes_fail_a_normal_return(self, isolate_collector_registry: Any) -> None:
        job = _run("undeclared", NeverDeclares)
        assert (job.status, job.failure_kind, job.conclusion, job.conclusion_reason) == (
            "failed",
            "invalid_output",
            "failed",
            "scopes_undeclared",
        )
        assert job.report["scopes_declared"] == "undeclared"

    @pytest.mark.spec("req-tap-cares-run-conclusion-3")
    def test_an_unreported_scope_fails(self, isolate_collector_registry: Any) -> None:
        job = _run("only-a", ReportsOnlyA)
        assert (job.status, job.conclusion, job.conclusion_reason) == ("complete", "partial", "scope_partial")
        b = [s for s in job.report["scopes"] if s["key"] == "b"][0]
        assert (b["status"], b["reason"]) == ("failed", "scope_unreported")

    @pytest.mark.spec("req-tap-cares-run-conclusion-4")
    def test_an_undeclared_scope_is_refused(self, isolate_collector_registry: Any) -> None:
        ReportsUndeclaredScope.seen.clear()
        job = _run("undeclared-scope", ReportsUndeclaredScope)
        assert ReportsUndeclaredScope.seen == ["ScopeUndeclared"]
        assert [s["key"] for s in job.report["scopes"]] == ["a"]
        assert job.conclusion == "complete"

    @pytest.mark.spec("req-tap-cares-run-conclusion-5")
    def test_worse_never_better(self, isolate_collector_registry: Any) -> None:
        worse = _run("worse", ConcludesWorse)
        assert (worse.status, worse.conclusion, worse.conclusion_reason) == ("complete", "failed", "data_unusable")
        better = _run("better", ConcludesBetter)
        assert (better.status, better.conclusion_reason) == ("failed", "invalid_report")

    @pytest.mark.spec("req-tap-cares-run-conclusion-6")
    def test_warnings_alone_do_not_make_partial(self, isolate_collector_registry: Any) -> None:
        job = _run("warnings", ManyWarningsAllComplete)
        assert job.conclusion == "complete"
        assert job.report["counts"]["diagnostics"]["warn"] == {"total": 5, "by_code": {"SLOW_PAGE": 5}}


@pytest.mark.spec("req-tap-cares-run-conclusion-7")
def test_an_emitter_scope_must_agree_with_its_outcome() -> None:
    report = RunReport()
    destination = Scope("destination", "d")
    report.declare_scopes([destination])
    report.scope_done(destination, "complete")
    sealed = seal(report, outcome="refused")
    assert (sealed.status, sealed.conclusion_reason) == ("failed", "invalid_report")
    agreeing = RunReport()
    agreeing.declare_scopes([destination])
    agreeing.scope_done(destination, "failed", reason="refused")
    assert seal(agreeing, outcome="refused").conclusion == "failed"


@pytest.mark.spec("req-tap-cares-run-conclusion-9")
def test_no_reader_takes_complete_as_a_good_run() -> None:
    """Every comparison of a job's status to `complete` outside the lifecycle code that writes it
    also reads `conclusion` in the same function."""
    root = Path(__file__).resolve().parents[2]
    writers = {
        ("tap_cares/tasks.py", "_core_close"),
        ("tap_cares/tasks.py", "_run_collection_job"),
        ("tap_cares/tasks.py", "_close_with_reconcile"),
        ("tap_cares/emission.py", "_run_emission_job"),
        ("tap_cares/emission.py", "close_core"),
        ("tap_cares/model_links.py", "_conclusion_from_status"),
        ("tap_cares/run_report.py", "seal"),
        ("tap_cares/run_report.py", "derive_conclusion"),
        ("tap_cares/runs.py", "conclusion_problem"),
    }
    offences: list[str] = []
    for path in sorted([*root.glob("tap_cares/**/*.py"), *root.glob("tap_boot/**/*.py")]):
        rel = str(path.relative_to(root))
        if "/tests/" in rel or "/migrations/" in rel:
            continue
        tree = ast.parse(path.read_text())
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
            source = ast.get_source_segment(path.read_text(), fn) or ""
            reads_complete = "RunStatus.COMPLETE" in source or '.status == "complete"' in source
            if reads_complete and "conclusion" not in source and (rel, fn.name) not in writers:
                offences.append(f"{rel}:{fn.lineno} {fn.name}")
    assert offences == []


# ---------------------------------------------------------------------------
# Counts and diagnostics (req-tap-cares-run-diagnostics)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-diagnostics-1")
def test_a_malformed_diagnostic_raises_into_the_component() -> None:
    import jsonschema

    report = RunReport()
    with pytest.raises(jsonschema.ValidationError):
        report.warn("not-hex", "CODE", "m")
    with pytest.raises(jsonschema.ValidationError):
        report.warn("a006", "lower_case", "m")
    report.declare_no_scopes()
    report.info("a007", "FINE", "ok", message_data={"n": 1})
    (entry,) = seal(report).report["diagnostics"]["info"]["entries"]
    assert set(entry) == {"site", "message_code", "message", "message_data"}


@pytest.mark.spec("req-tap-cares-run-diagnostics-2")
def test_counts_stay_exact_past_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mechanism, with a cap passed in: the cap's value itself is unset (-diagnostics-3)."""
    monkeypatch.setattr(run_report, "DIAGNOSTICS_CAP", 3)
    report = RunReport()
    report.declare_no_scopes()
    for n in range(7):
        report.warn("a008", "W" if n % 2 else "X", f"warning {n}")
    stored = seal(report).report
    warn = stored["diagnostics"]["warn"]
    assert [e["message"] for e in warn["entries"]] == ["warning 0", "warning 1", "warning 2"]
    assert (warn["truncated"], warn["dropped"]) == (True, 4)
    assert stored["counts"]["diagnostics"]["warn"] == {"total": 7, "by_code": {"W": 3, "X": 4}}


def test_the_measured_numbers_are_unset() -> None:
    """Neither number ships until the owner approves its measured value (-diagnostics-3, -5)."""
    assert run_report.DIAGNOSTICS_CAP is None and run_report.REPORT_SIZE_BOUND is None


def test_the_whole_report_bound_refuses_before_sanitizing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mechanism of -diagnostics-5, with a bound passed in; its value is unset."""
    monkeypatch.setattr(run_report, "REPORT_SIZE_BOUND", 400)
    report = RunReport()
    report.declare_no_scopes()
    report.set_summary("x" * 1000)
    sealed = seal(report)
    assert (sealed.status, sealed.conclusion_reason) == ("failed", "invalid_report")
    assert "x" * 50 not in json.dumps(sealed.report)


@pytest.mark.spec("req-tap-cares-run-diagnostics-4")
def test_component_counts_are_stored_as_given_and_read_by_no_core_code() -> None:
    report = RunReport()
    report.declare_no_scopes()
    report.count("tokens_used", 4)
    report.count("pages_fetched", 12)
    assert seal(report).report["counts"]["component"] == {"tokens_used": 4, "pages_fetched": 12}
    root = Path(__file__).resolve().parents[1]
    for path in root.glob("**/*.py"):
        if "/tests/" in str(path):
            continue
        text = path.read_text()
        assert '["component"][' not in text and "['component'][" not in text, path


# ---------------------------------------------------------------------------
# Extensions (req-tap-cares-run-extensions)
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
class TestExtensions:
    @pytest.mark.spec("req-tap-cares-run-extensions-1")
    def test_namespaced_by_owner(self, isolate_collector_registry: Any) -> None:
        job = _run("wrong-ns", WrongNamespace)
        assert job.conclusion_reason == "invalid_report"
        (invalid,) = [e for e in diagnostics(job, "error") if e["message_code"] == "RUN_REPORT_INVALID"]
        assert invalid["message_data"]["path"] == "/extensions/someone_else.block"

    @pytest.mark.spec("req-tap-cares-run-extensions-2")
    def test_registered_schema_per_version(self, isolate_collector_registry: Any) -> None:
        run_report.register_report_extension(
            f"{SCOPE}.echo", SCHEMA_DIR / "report_extension_echo.schema.json", versions=("1",)
        )
        try:
            good = _run("good-ext", GoodExtension)
            assert good.conclusion == "complete"
            assert good.report["extensions"][f"{SCOPE}.echo"] == {"schema_version": "1", "data": {"deep": ["fine"]}}
            assert good.report["counts"]["component"] == {"pages_fetched": 12}
        finally:
            run_report._forget_extension_for_testing(f"{SCOPE}.echo")
        unregistered = _run("unregistered-again", UnregisteredExtension)
        assert unregistered.conclusion_reason == "invalid_report"

    def test_an_unregistered_version_is_invalid(self) -> None:
        run_report.register_report_extension(
            "slug.block", SCHEMA_DIR / "report_extension_echo.schema.json", versions=("1",)
        )
        try:
            report = RunReport(owner_slug="slug")
            report.declare_no_scopes()
            report.extension("slug.block", schema_version="2", data={"deep": []})
            assert seal(report).conclusion_reason == "invalid_report"
        finally:
            run_report._forget_extension_for_testing("slug.block")


@pytest.mark.spec("req-tap-cares-run-extensions-3")
def test_core_interprets_no_extension() -> None:
    """Outside run_report's generic sanitize / validate / bound, no core code reads into extensions."""
    root = Path(__file__).resolve().parents[2]
    readers = []
    for path in [*root.glob("tap_*/**/*.py"), *root.glob("tap/**/*.py")]:
        rel = str(path.relative_to(root))
        if "/tests/" in rel or rel == "tap_cares/run_report.py":
            continue
        text = path.read_text()
        if '["extensions"]' in text or '.get("extensions")' in text:
            readers.append(rel)
    assert readers == []


# ---------------------------------------------------------------------------
# Pointers (req-tap-cares-run-report-pointers)
# ---------------------------------------------------------------------------


@pytest.mark.spec("req-tap-cares-run-report-pointers-1")
def test_no_completeness_attribute_is_copied() -> None:
    schema = json.loads(run_report.SCHEMA_PATH.read_text())
    words = {"scope_authorized", "enumeration_complete", "source_consistent", "admitted", "applied", "reconcilable"}
    assert not words & set(json.dumps(schema).replace('"', " ").split())


# ---------------------------------------------------------------------------
# Late delivery evidence (the mechanism of req-tap-cares-run-report-12)
# ---------------------------------------------------------------------------


def test_a_late_answer_amends_only_the_destination_scope() -> None:
    report = RunReport()
    destination = Scope("destination", "d")
    report.declare_scopes([destination])
    report.warn("a009", "SLOW", "slow")
    report.scope_done(destination, "failed", reason="unknown")
    sealed = seal(report, outcome="unknown").report
    amended = run_report.amend_destination(sealed, "delivered", dry_run=False, at="2026-12-01T00:00:00+00:00")
    assert amended is not None
    (scope,) = amended["scopes"]
    assert (scope["status"], scope.get("reason"), scope["amended_at"]) == (
        "complete",
        None,
        "2026-12-01T00:00:00+00:00",
    )
    before, after = copy.deepcopy(sealed), copy.deepcopy(amended)
    del before["scopes"]
    del after["scopes"]
    assert before == after
    assert run_report.validate_stored(amended) == ""


def test_seal_status_follows_the_lifecycle() -> None:
    report = RunReport()
    report.declare_no_scopes()
    assert seal(report).status == RunStatus.COMPLETE.value


# ---------------------------------------------------------------------------
# Reconciliation waits on the conclusion (req-tap-cares-run-report-9)
# ---------------------------------------------------------------------------


def _surfaces(ctx: Any) -> None:
    from django.utils import timezone

    from tap_cares.tests.test_completeness_flow import _doc

    started = timezone.now().isoformat()
    ctx.submit_grift(_doc())
    ctx.record_surface(
        relation="repository.workflows",
        subject="repo:fixture",
        interval={"first": started, "last": timezone.now().isoformat()},
        scope_authorized=True,
        enumeration_complete=True,
        source_consistent="unknown",
        admitted=True,
        applied_batches=[batch_id for batch_id, _ in ctx.produced_batches],
        reasons={"source_consistent": "fixture source makes no snapshot promise"},
    )


class SurfacesComplete(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        _surfaces(ctx)
        ctx.report.scope_done(A, "complete")


class SurfacesPartial(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A, B])
        _surfaces(ctx)
        ctx.report.scope_done(A, "complete")
        ctx.report.scope_done(B, "partial", reason="pagination_truncated")


class SurfacesStatedFailed(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        _surfaces(ctx)
        ctx.report.scope_done(A, "complete")
        ctx.report.conclude("failed", reason="data_unusable")


class SurfacesInvalidExtension(NotConfigurable, CollectorBase):
    def run(self, ctx: Any) -> None:
        ctx.report.declare_scopes([A])
        _surfaces(ctx)
        ctx.report.scope_done(A, "complete")
        ctx.report.extension(f"{SCOPE}.unregistered", schema_version="1", data={})


@pytest.mark.django_db(transaction=True)
class TestReconcileWaitsOnTheConclusion:
    """The reconcile phase runs only for a valid complete / complete seal. Its verdict record on the
    lifecycle batch is the trace that it ran; a run that may not reconcile leaves none, and its
    upserts stay committed."""

    @staticmethod
    def _verdicts(job: CollectionJob) -> Any:
        from tap_cares.tests.test_completeness_flow import _lifecycle_batch
        from tap_grid.falsifiers import verdicts_of

        return verdicts_of(_lifecycle_batch(job))

    @pytest.mark.spec("req-tap-cares-run-report-9")
    @pytest.mark.parametrize(
        ("key", "cls", "conclusion"),
        [
            ("partial", SurfacesPartial, "partial"),
            ("stated-failed", SurfacesStatedFailed, "failed"),
            ("invalid-ext", SurfacesInvalidExtension, "failed"),
        ],
    )
    def test_no_reconcile_without_a_complete_conclusion(
        self, isolate_collector_registry: Any, key: str, cls: type[CollectorBase], conclusion: str
    ) -> None:
        from tap_grid.batch import produced_batches

        job = _run(f"rec-{key}", cls)
        assert job.conclusion == conclusion
        assert self._verdicts(job) is None, "the reconcile phase did not run"
        assert produced_batches(job.entity_id)["imported"], "the run's upserts stayed committed"

    @pytest.mark.spec("req-tap-cares-run-report-9")
    def test_a_complete_conclusion_reconciles_in_the_close(self, isolate_collector_registry: Any) -> None:
        job = _run("rec-complete", SurfacesComplete)
        assert (job.status, job.conclusion) == ("complete", "complete")
        assert self._verdicts(job) is not None


@pytest.mark.django_db(transaction=True)
@pytest.mark.spec("req-tap-cares-run-report-pointers-1")
@pytest.mark.spec("req-tap-cares-run-report-pointers-2")
def test_pointers_follow_the_lifecycle_batch(isolate_collector_registry: Any) -> None:
    from tap_cares.tests.test_completeness_flow import BadSurfaceCollector, _lifecycle_batch
    from tap_grid.completeness import completeness_of

    good = _run("ptr-good", SurfacesComplete)
    assert good.report["pointers"]["completeness"] == "recorded"
    assert completeness_of(_lifecycle_batch(good)) is not None
    assert good.report["pointers"]["lifecycle_batch_id"] == str(_lifecycle_batch(good).entity_id)
    bad = _run("ptr-bad", BadSurfaceCollector)
    assert (bad.report["pointers"]["completeness"], bad.report["pointers"]["completeness_error"]) == (
        "not_recorded",
        "derived_not_authored",
    )
    assert completeness_of(_lifecycle_batch(bad)) is None
    assert bad.status == "complete", "a refused statement never fails the run"
    silent = _run("ptr-silent", ManyWarningsAllComplete)
    assert silent.report["pointers"]["completeness"] == "no_surfaces"
