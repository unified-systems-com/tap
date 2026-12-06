"""``ctx.submit_grift_batches`` in inline mode (req-tap-cares-collector-parallel, Issue# 1588 - tap).

One call imports a phase of independent single-batch documents and returns one outcome per
document it took, in input order. With ``import_workers = 1`` it runs in the run's own process,
through the import ``submit_grift`` uses, and must leave what a serial ``submit_grift`` on each
document leaves. These run the real importer.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from django.db import transaction

from tap_cares import parallel_import
from tap_cares.collectors.base import CollectorBase
from tap_cares.exceptions import GriftRejectedError, ParallelImportRefused
from tap_cares.run_context import CollectionContext, RunContext
from tap_cares.tests.fakes import fake_config
from tap_grid.models import Batch, Entity
from tap_grid.tests.test_grift import _batch_container, _minimal_doc

WEB = {"tap.graph": "web"}


class _Parallel(CollectorBase):
    PARALLEL_IMPORT = True

    def run(self, ctx: Any) -> None:  # abstract; the tests call the context directly
        raise NotImplementedError


class _Serial(CollectorBase):
    def run(self, ctx: Any) -> None:
        raise NotImplementedError


def _context(cls: type = _Parallel, *, workers: int | None = 1, config: Any = None, run: Any = None) -> CollectionContext:
    return CollectionContext(
        config or fake_config(),
        collector_class=cls,
        registry_key="",
        run=run,
        import_workers=workers,
    )


def _panel(slug: str, entity_id: str | None = None) -> dict[str, Any]:
    return {
        "entity": {
            "entity_id": entity_id or str(uuid.uuid7()),
            "entity_type": "panel",
            "name": slug,
            "dimensions": WEB,
        },
        "node": {"name": slug, "slug": slug, "description": "", "view": "tap_web/panel_error.html"},
    }


def _doc(*nodes: dict[str, Any], batch: str | None = None) -> dict[str, Any]:
    return _minimal_doc([_batch_container(batch or str(uuid.uuid7()), nodes=list(nodes))])


def _rejected_doc() -> dict[str, Any]:
    """Two nodes under one entity id: the importer rejects the whole batch."""
    shared = str(uuid.uuid7())
    return _doc(_panel("twin-a", shared), _panel("twin-b", shared))


def _batch_id(document: dict[str, Any]) -> str:
    return str(document["batches"][0]["batch_entity"]["entity_id"])


def _in_grid(document: dict[str, Any]) -> bool:
    return bool(Batch.all_objects.filter(entity_id=_batch_id(document)).exists())


def _rejections(ctx: CollectionContext) -> list[dict[str, Any]]:
    return [e for e in ctx.report.entries("error") if e["message_code"] == "GRIFT_BATCH_REJECTED"]


pytestmark = pytest.mark.django_db


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_one_outcome_per_document_in_input_order() -> None:
    already = _doc(_panel("seen-before"))
    assert _context().submit_grift(already).counts.batches_imported == 1
    documents = [_doc(_panel("first")), already, _rejected_doc(), _doc(_panel("last"))]
    ctx = _context()

    outcomes = ctx.submit_grift_batches(documents, on_rejection="return")

    assert [o.index for o in outcomes] == [0, 1, 2, 3]
    assert [o.disposition for o in outcomes] == ["committed", "skipped", "rejected", "committed"]
    assert [o.batch_entity_id for o in outcomes] == [_batch_id(d) for d in documents]
    assert outcomes[2].errors and outcomes[2].errors == tuple(outcomes[2].result.errors)
    assert not outcomes.stopped_early and outcomes.stop_reason == ""
    assert not outcomes.all_landed, "a rejected document is not in the grid"
    assert _in_grid(documents[0]) and _in_grid(documents[3]) and not _in_grid(documents[2])
    assert _rejections(ctx) == [], "under 'return' the caller owns the errors, as with submit_grift"
    assert ctx.produced_batches == [
        (_batch_id(documents[0]), "imported"),
        (_batch_id(documents[1]), "skipped"),
        (_batch_id(documents[3]), "imported"),
    ]


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_phase_that_all_lands_passes_the_gate() -> None:
    outcomes = _context().submit_grift_batches((_doc(_panel(f"n{i}")) for i in range(3)), on_rejection="abort")
    assert [o.disposition for o in outcomes] == ["committed"] * 3
    assert outcomes.all_landed


@pytest.mark.spec("req-tap-cares-collector-parallel-3")
def test_inline_leaves_what_serial_submit_grift_leaves() -> None:
    """Same documents, once through submit_grift each and once through the call: same report, batches, stamps."""
    documents = [_doc(_panel("a")), _doc(_panel("b")), _rejected_doc(), _doc(_panel("c"))]

    def left(ctx: CollectionContext) -> dict[str, Any]:
        stamps = {
            str(batch_id): metadata
            for batch_id, metadata in cast("Any", Batch)
            .all_objects.filter(entity_id__in=[_batch_id(d) for d in documents])
            .values_list("entity_id", "metadata")
        }
        entries = [
            {k: v for k, v in entry.items() if k not in ("at", "sequence")}
            for level in ("error", "warn", "info")
            for entry in ctx.report.entries(level)
        ]
        panels = sorted(Entity.objects.filter(entity_type="panel").values_list("name", flat=True))
        return {"produced": ctx.produced_batches, "stamps": stamps, "report": entries, "panels": panels}

    one_run = fake_config()  # both contexts are the same run, so their batch stamps can be compared
    with transaction.atomic():
        serial = _context(config=one_run)
        for document in documents:
            serial.submit_grift(document, on_rejection="return")
        serially = left(serial)
        transaction.set_rollback(True)
    with transaction.atomic():
        batched = _context(config=one_run)
        batched.submit_grift_batches(documents, on_rejection="return")
        in_one_call = left(batched)
        transaction.set_rollback(True)

    assert serially["produced"] and serially["stamps"], "the serial run must have imported something"
    assert in_one_call == serially


@pytest.mark.spec("req-tap-cares-collector-parallel-4")
def test_abort_stops_at_the_rejection_and_takes_no_further_document() -> None:
    taken: list[str] = []
    after = _doc(_panel("never-taken"))

    def documents() -> Iterator[dict[str, Any]]:
        for name, document in (("first", _doc(_panel("first"))), ("bad", _rejected_doc()), ("after", after)):
            taken.append(name)
            yield document

    ctx = _context()
    with pytest.raises(GriftRejectedError) as raised:
        ctx.submit_grift_batches(documents(), on_rejection="abort")

    assert taken == ["first", "bad"], "core must not advance the iterable past the rejection"
    assert not _in_grid(after)
    outcomes = raised.value.outcomes
    assert isinstance(outcomes, parallel_import.GriftBatchOutcomes)
    assert [o.disposition for o in outcomes] == ["committed", "rejected"]
    assert outcomes.stopped_early and outcomes.stop_reason == "rejection"
    assert not outcomes.all_landed
    assert len(_rejections(ctx)) == 1, "one GRIFT_BATCH_REJECTED, as submit_grift records under abort"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_the_iterable_is_read_one_document_at_a_time() -> None:
    """A document is taken only when the one before it has its outcome: its batch is already in the grid."""
    built: list[dict[str, Any]] = []
    seen_before_next: list[bool] = []

    def documents() -> Iterator[dict[str, Any]]:
        for i in range(3):
            if built:
                seen_before_next.append(_in_grid(built[-1]))
            built.append(_doc(_panel(f"lazy-{i}")))
            yield built[-1]

    _context().submit_grift_batches(documents(), on_rejection="abort")
    assert seen_before_next == [True, True]


@pytest.mark.spec("req-tap-cares-collector-parallel-7")
@pytest.mark.parametrize(
    ("cls", "workers", "complaint"),
    [
        pytest.param(_Serial, 1, "does not declare PARALLEL_IMPORT = True", id="the component does not declare it"),
        pytest.param(_Parallel, None, "declares no import_workers", id="the configuration declares no workers"),
        pytest.param(
            _Parallel, 4, "worker processes are not built yet", id="more than one worker, before the pool exists"
        ),
        pytest.param(_Parallel, 0, "worker processes are not built yet", id="a count that is not one: zero"),
        pytest.param(_Parallel, -1, "worker processes are not built yet", id="a count that is not one: negative"),
    ],
)
def test_the_call_refuses_without_its_declarations(cls: type, workers: int | None, complaint: str) -> None:
    document = _doc(_panel("refused"))
    with pytest.raises(ParallelImportRefused, match=complaint):
        _context(cls, workers=workers).submit_grift_batches([document], on_rejection="abort")
    assert not _in_grid(document), "a refused call imports nothing"


def test_on_rejection_has_no_default_and_only_two_values() -> None:
    ctx = _context()
    on_rejection = inspect.signature(ctx.submit_grift_batches).parameters["on_rejection"]
    assert on_rejection.default is inspect.Parameter.empty and on_rejection.kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(ParallelImportRefused, match="nothing defaults it"):
        ctx.submit_grift_batches([_doc(_panel("y"))], on_rejection="ignore")


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_document_that_is_not_one_batch_is_refused_whole_and_says_what_already_landed() -> None:
    first = _doc(_panel("landed-first"))
    two = _minimal_doc(
        [
            _batch_container(str(uuid.uuid7()), nodes=[_panel("two-a")]),
            _batch_container(str(uuid.uuid7()), nodes=[_panel("two-b")]),
        ]
    )
    with pytest.raises(ParallelImportRefused, match="carries 2 batch") as raised:
        _context().submit_grift_batches([first, two], on_rejection="return")
    assert not Entity.objects.filter(entity_type="panel", name__in=["two-a", "two-b"]).exists()
    outcomes = raised.value.outcomes
    assert isinstance(outcomes, parallel_import.GriftBatchOutcomes)
    assert [o.disposition for o in outcomes] == ["committed"] and outcomes.stopped_early
    assert outcomes.stop_reason == "malformed_document", "a malformed call is not an import rejection"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_a_batch_with_no_entity_id_ends_the_call_even_under_return() -> None:
    """A malformed document is not a rejected import: it gets no outcome and nothing after it is taken."""
    first, after = _doc(_panel("before-nameless")), _doc(_panel("after-nameless"))
    nameless = _doc(_panel("nameless"))
    del nameless["batches"][0]["batch_entity"]["entity_id"]
    with pytest.raises(ParallelImportRefused, match="names no batch entity id") as raised:
        _context().submit_grift_batches([first, nameless, after], on_rejection="return")
    assert _in_grid(first) and not _in_grid(after)
    assert not Entity.objects.filter(entity_type="panel", name="nameless").exists()
    outcomes = raised.value.outcomes
    assert isinstance(outcomes, parallel_import.GriftBatchOutcomes)
    assert [o.disposition for o in outcomes] == ["committed"] and outcomes.stopped_early
    assert outcomes.stop_reason == "malformed_document", "a malformed call is not an import rejection"


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_an_error_from_the_iterable_propagates_and_carries_what_already_landed() -> None:
    """A generator that fetches as it goes can fail between documents; the caller must still learn what landed."""
    first = _doc(_panel("before-the-fetch-failed"))

    class FetchFailed(RuntimeError):
        pass

    def documents() -> Iterator[dict[str, Any]]:
        yield first
        raise FetchFailed("the vendor's next page timed out")

    with pytest.raises(FetchFailed) as raised:
        _context().submit_grift_batches(documents(), on_rejection="abort")
    assert _in_grid(first)
    outcomes = raised.value.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert isinstance(outcomes, parallel_import.GriftBatchOutcomes)
    assert [o.disposition for o in outcomes] == ["committed"]
    assert outcomes.stopped_early and outcomes.stop_reason == "iterable_error"
    assert not outcomes.all_landed


@pytest.mark.spec("req-tap-cares-collector-parallel-1")
def test_an_exception_from_an_import_carries_the_outcomes_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A rejection comes back in the result; an import that raises must not hide what landed before it."""
    first, second = _doc(_panel("landed-before-the-crash")), _doc(_panel("its-import-raised"))
    ctx = _context()
    real = ctx.import_grift

    class ImporterBroke(RuntimeError):
        pass

    def import_grift(document: Any, *, dangling_edge_mode: str) -> Any:
        if document["batches"][0]["batch_entity"]["entity_id"] == _batch_id(second):
            raise ImporterBroke("the importer raised")
        return real(document, dangling_edge_mode=dangling_edge_mode)

    monkeypatch.setattr(ctx, "import_grift", import_grift)
    with pytest.raises(ImporterBroke) as raised:
        ctx.submit_grift_batches([first, second], on_rejection="return")
    assert _in_grid(first)
    outcomes = raised.value.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert [o.disposition for o in outcomes] == ["committed"], "the document that raised gets no outcome"
    assert outcomes.stopped_early and outcomes.stop_reason == "import_error"


def test_an_error_that_refuses_a_new_attribute_still_escapes_as_itself() -> None:
    class Sealed(RuntimeError):
        def __setattr__(self, name: str, value: Any) -> None:
            raise TypeError("this exception takes no new attributes")

    def documents() -> Iterator[dict[str, Any]]:
        yield _doc(_panel("before-the-sealed-error"))
        raise Sealed("the fetch failed")

    # Such a type takes neither the attribute nor a note, so the outcomes cannot ride on it. What
    # must hold is that the component's own error is the one that escapes, not a TypeError from core.
    with pytest.raises(Sealed, match="the fetch failed"):
        _context().submit_grift_batches(documents(), on_rejection="abort")


def test_an_error_that_takes_no_attribute_carries_the_outcomes_in_a_note() -> None:
    class NotesOnly(RuntimeError):
        """Refuses every new attribute except the notes ``add_note`` keeps."""

        def __setattr__(self, name: str, value: Any) -> None:
            if name != "__notes__":
                raise AttributeError(f"{type(self).__name__} takes no attribute {name!r}")
            super().__setattr__(name, value)

    before = _doc(_panel("before-the-error"))

    def documents() -> Iterator[dict[str, Any]]:
        yield before
        raise NotesOnly("the fetch failed")

    with pytest.raises(NotesOnly) as raised:
        _context().submit_grift_batches(documents(), on_rejection="abort")
    assert not hasattr(raised.value, "submit_grift_batches_outcomes")
    [note] = raised.value.__notes__
    # The note is all a caller has, so it names each document's batch and what became of it.
    assert "committed" in note and _batch_id(before) in note and "iterable_error" in note


def test_an_annotation_that_raises_outside_exception_does_not_replace_the_error() -> None:
    """PR# 1694 - tap, Codex: a hook raising a BaseException must not leave in place of the original."""

    class Interrupts(RuntimeError):
        def __setattr__(self, name: str, value: Any) -> None:
            raise KeyboardInterrupt("raised by the exception's own hook")

    def documents() -> Iterator[dict[str, Any]]:
        yield _doc(_panel("before-the-interrupting-error"))
        raise Interrupts("the fetch failed")

    with pytest.raises(Interrupts, match="the fetch failed"):
        _context().submit_grift_batches(documents(), on_rejection="abort")


def test_the_outcomes_print_each_documents_batch() -> None:
    documents = [_doc(_panel("shown-a")), _rejected_doc()]
    outcomes = _context().submit_grift_batches(documents, on_rejection="return")
    shown = repr(outcomes)
    assert f"0: committed {_batch_id(documents[0])}" in shown and f"1: rejected {_batch_id(documents[1])}" in shown
    stopped = parallel_import.GriftBatchOutcomes(outcomes, stopped_early=True, stop_reason="rejection")
    assert repr(stopped).endswith("stopped early: rejection>")


def test_a_result_that_says_nothing_carries_the_outcomes_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """PR# 1694 - tap, Grok: the importer defect's error carries what landed, like any import error."""
    first, second = _doc(_panel("landed-first")), _doc(_panel("says-nothing"))
    ctx = _context()
    real = ctx.import_grift

    class Nothing:
        errors: tuple[Any, ...] = ()
        imported_batches: tuple[Any, ...] = ()
        skipped_batches: tuple[Any, ...] = ()

    def import_grift(document: Any, *, dangling_edge_mode: str) -> Any:
        if document["batches"][0]["batch_entity"]["entity_id"] == _batch_id(second):
            return Nothing()
        return real(document, dangling_edge_mode=dangling_edge_mode)

    monkeypatch.setattr(ctx, "import_grift", import_grift)
    with pytest.raises(RuntimeError, match="no error, no imported batch and no skipped batch") as raised:
        ctx.submit_grift_batches([first, second], on_rejection="return")
    outcomes = raised.value.submit_grift_batches_outcomes  # type: ignore[attr-defined]
    assert [o.disposition for o in outcomes] == ["committed"]
    assert outcomes.stopped_early and outcomes.stop_reason == "import_error"


def test_a_context_that_imports_no_grift_refuses_the_call() -> None:
    with pytest.raises(ParallelImportRefused, match="imports no GRIFT"):
        RunContext().submit_grift_batches([], on_rejection="abort")


def test_a_component_must_declare_parallel_import_as_a_boolean() -> None:
    from tap_cares.run_configuration import ConfigurationDeclarationError, check_declaration
    from tap_cares.tests.fakes import NotConfigurable

    class Declares(NotConfigurable, CollectorBase):
        PARALLEL_IMPORT = True

        def run(self, ctx: Any) -> None:
            raise NotImplementedError

    class Undeclared(NotConfigurable, CollectorBase):
        def run(self, ctx: Any) -> None:
            raise NotImplementedError

    class Wrong(NotConfigurable, CollectorBase):
        PARALLEL_IMPORT = "yes"

        def run(self, ctx: Any) -> None:
            raise NotImplementedError

    assert check_declaration(Declares).parallel_import is True
    assert check_declaration(Undeclared).parallel_import is False
    with pytest.raises(ConfigurationDeclarationError, match="PARALLEL_IMPORT"):
        check_declaration(Wrong)
