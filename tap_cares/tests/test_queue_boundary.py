"""What a CARES run task hands the task queue when it raises (req-tap-cares-secrets-masker-10).

The end-to-end cases, through the real task bodies and the queue rows a worker leaves, are in
`test_scheduler_fault_matrix.py` (I11). These pin the boundary itself: the class that reaches the
worker, the run's redact values reaching the scrub, and that what reaches the worker is always a fresh
copy holding nothing of the original (owner ruling 2026-12-05, Q62a/Q62b).
"""

from __future__ import annotations

import asyncio
import traceback
from typing import Any

import pytest

from tap_cares.queue_boundary import QueueBoundary, at_queue_boundary, scrubbed_for_queue

# Known only to the run's redact values: never registered with the process masker.
_LEAK_CANARY = "canary-3be81f0a9c52-must-not-escape"


class _Handle:
    """Stands in for a `RunHandle`: the boundary reads `report.redact_values` when the task raises."""

    def __init__(self, values: list[Any]) -> None:
        self.report = type("Report", (), {"redact_values": values})()


def _raise_in_task(exc: BaseException, *, watch: bool = True) -> BaseException:
    def body(boundary: QueueBoundary) -> None:
        if watch:
            boundary.watch(_Handle([{"token": _LEAK_CANARY}]))
        raise exc

    with pytest.raises(BaseException) as caught:
        at_queue_boundary(body)
    return caught.value


def _printed(exc: BaseException) -> str:
    """The traceback, and every exception still reachable from `exc` whether a traceback shows it or not."""
    from tap_cares.queue_boundary import _graph, _text

    return "".join(traceback.format_exception(exc)) + "\n".join(_text(node) for node in _graph(exc))


@pytest.mark.parametrize("exc_class", [KeyboardInterrupt, SystemExit, asyncio.CancelledError, GeneratorExit])
def test_non_exception_keeps_its_class_and_loses_the_value(exc_class: type[BaseException]) -> None:
    """The worker still sees an interrupt, a shutdown or a cancellation as itself, scrubbed."""
    raised = _raise_in_task(exc_class(f"stopped while holding {_LEAK_CANARY}"))
    assert type(raised) is exc_class
    assert str(raised).startswith("stopped while holding ")
    assert _LEAK_CANARY not in str(raised) and _LEAK_CANARY not in _printed(raised)
    assert raised.__cause__ is None and raised.__context__ is None and raised.__suppress_context__


def test_ordinary_exception_is_scrubbed_too() -> None:
    raised = _raise_in_task(RuntimeError(f"bad credential {_LEAK_CANARY}"))
    assert type(raised) is RuntimeError
    assert _LEAK_CANARY not in _printed(raised)


def test_clean_exception_comes_back_as_a_new_object_with_no_chain() -> None:
    """Nothing to mask is no exception: the worker still gets a fresh copy, never the original."""
    original = RuntimeError("request failed")
    raised = _run_task(lambda: original)
    assert type(raised) is RuntimeError and raised is not original
    assert str(raised) == "request failed"
    assert raised.__cause__ is None and raised.__context__ is None and raised.__suppress_context__
    assert _delivered_frames_hold(raised, original) == []


def test_exit_code_survives_the_fresh_copy() -> None:
    """A shutdown with an integer code stays that shutdown, though it is a new object."""
    original = SystemExit(3)
    raised = _run_task(lambda: original)
    assert type(raised) is SystemExit and raised is not original
    assert raised.code == 3
    interrupt = KeyboardInterrupt()
    again = _run_task(lambda: interrupt)
    assert type(again) is KeyboardInterrupt and again is not interrupt


def test_exit_code_kept_when_only_another_argument_is_masked() -> None:
    raised = scrubbed_for_queue(SystemExit(2, f"holding {_LEAK_CANARY}"), [_LEAK_CANARY])
    assert type(raised) is SystemExit
    assert raised.args[0] == 2 and _LEAK_CANARY not in _printed(raised)


def test_value_only_in_the_chain_is_dropped() -> None:
    """A clean message whose cause echoes the value: the twin carries no chain at all."""

    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": _LEAK_CANARY})
        try:
            raise ValueError(f"inner {_LEAK_CANARY}")
        except ValueError as inner:
            raise KeyboardInterrupt("stopped") from inner

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    assert str(caught.value) == "stopped"
    assert _LEAK_CANARY not in _printed(caught.value)


def test_notes_are_scrubbed() -> None:
    exc = KeyboardInterrupt("stopped")
    exc.add_note(f"while sending with {_LEAK_CANARY}")
    raised = _raise_in_task(exc)
    assert type(raised) is KeyboardInterrupt and raised.__notes__
    assert _LEAK_CANARY not in _printed(raised)


def test_class_that_cannot_be_rebuilt_falls_back_to_its_nearest_base() -> None:
    class Stopped(KeyboardInterrupt):
        def __init__(self, where: str, why: int) -> None:
            super().__init__(f"{where}: {why}")

    raised = scrubbed_for_queue(Stopped(f"holding {_LEAK_CANARY}", 7), [_LEAK_CANARY])
    assert isinstance(raised, KeyboardInterrupt)
    assert _LEAK_CANARY not in _printed(raised)


def test_exception_group_children_are_scrubbed() -> None:
    """A group whose own label is clean but whose child carries the value: every child is twinned."""
    group = ExceptionGroup("batch failed", [ValueError(f"inner {_LEAK_CANARY}"), RuntimeError("clean")])
    raised = _raise_in_task(group)
    assert type(raised) is ExceptionGroup and raised is not group
    assert [type(child) for child in raised.exceptions] == [ValueError, RuntimeError]
    assert _LEAK_CANARY not in _printed(raised)


def test_base_exception_group_keeps_its_interrupt_child() -> None:
    group = BaseExceptionGroup("stopped", [KeyboardInterrupt(f"holding {_LEAK_CANARY}")])
    raised = _raise_in_task(group)
    assert type(raised) is BaseExceptionGroup
    assert [type(child) for child in raised.exceptions] == [KeyboardInterrupt]
    assert _LEAK_CANARY not in _printed(raised)


def test_value_only_in_a_suppressed_context_is_not_handed_on() -> None:
    """`raise ... from None` hides the context from a traceback, not from the object the worker keeps."""
    inner_holder: list[BaseException] = []

    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": _LEAK_CANARY})
        try:
            raise ValueError(f"inner {_LEAK_CANARY}")
        except ValueError as inner:
            inner_holder.append(inner)
            raise KeyboardInterrupt("stopped") from None

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    raised = caught.value
    assert raised.__context__ is not inner_holder[0] and raised.__context__ is None
    assert str(raised) == "stopped"
    assert _LEAK_CANARY not in _printed(raised)


def test_a_clean_chain_is_dropped_too() -> None:
    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": _LEAK_CANARY})
        try:
            raise ValueError("inner, nothing to mask")
        except ValueError:
            raise KeyboardInterrupt("stopped") from None

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_an_exception_the_caller_is_handling_is_not_attached() -> None:
    """Called from inside an outer `except`, the raise would attach the caller's exception as the
    copy's context; the boundary clears it, so the outer exception's value does not ride along."""
    raised: BaseException | None = None
    try:
        raise ValueError(f"outer {_LEAK_CANARY}")
    except ValueError:
        raised = _raise_in_task(KeyboardInterrupt("stopped"))
    assert raised is not None
    assert type(raised) is KeyboardInterrupt
    assert raised.__context__ is None and raised.__cause__ is None
    assert _LEAK_CANARY not in _printed(raised)


def test_attribute_error_object_is_not_carried() -> None:
    """`AttributeError.obj` and `.name` live outside the instance dict and outside the message."""
    holder = {"token": _LEAK_CANARY}
    original = AttributeError("attribute lookup failed", obj=holder, name="secret_field")
    raised = _run_task(lambda: original)
    assert type(raised) is AttributeError and raised is not original
    assert raised.obj is None and raised.name is None
    assert _LEAK_CANARY not in _printed(raised)


def test_os_error_filename_is_not_carried() -> None:
    original = OSError(2, "No such file or directory", f"/run/creds/{_LEAK_CANARY}")
    assert type(original) is FileNotFoundError and original.filename
    raised = _run_task(lambda: original)
    assert type(raised) is FileNotFoundError and raised is not original
    assert raised.errno == 2 and raised.filename is None and raised.filename2 is None
    assert _LEAK_CANARY not in _printed(raised)


class _Slotted(Exception):
    __slots__ = ("token_holder",)
    token_holder: str


def test_a_slot_is_not_carried() -> None:
    original = _Slotted("request failed")
    original.token_holder = _LEAK_CANARY
    raised = _run_task(lambda: original)
    assert type(raised) is _Slotted and raised is not original
    assert getattr(raised, "token_holder", None) is None
    assert _LEAK_CANARY not in _printed(raised)


def test_constructor_raising_an_interrupt_falls_back_without_chaining() -> None:
    """Rebuilding a class whose constructor raises (an interrupt included) falls back to its base."""

    class Fussy(RuntimeError):
        built = 0

        def __init__(self, message: str) -> None:
            Fussy.built += 1
            if Fussy.built > 1:
                raise KeyboardInterrupt("constructor interrupted")
            super().__init__(message)

    raised = _raise_in_task(Fussy(f"bad credential {_LEAK_CANARY}"))
    # The interrupt in the constructor is a stop signal: the worker receives it, text-free, not a
    # fallback RuntimeError.
    assert type(raised) is KeyboardInterrupt and "withheld" in str(raised)
    assert raised.__context__ is None and raised.__cause__ is None
    assert _LEAK_CANARY not in _printed(raised)


def test_constructor_raising_an_ordinary_error_falls_back_to_its_base() -> None:
    class Picky(RuntimeError):
        built = 0

        def __init__(self, message: str) -> None:
            Picky.built += 1
            if Picky.built > 1:
                raise TypeError("cannot rebuild")
            super().__init__(message)

    raised = _raise_in_task(Picky(f"bad credential {_LEAK_CANARY}"))
    assert type(raised) is RuntimeError
    assert raised.__context__ is None and raised.__cause__ is None
    assert _LEAK_CANARY not in _printed(raised)


def test_a_value_held_in_an_attribute_is_not_carried() -> None:
    """The copy carries only arguments and notes, never an attribute."""
    original = RuntimeError("request failed")
    original.token_holder = _LEAK_CANARY  # type: ignore[attr-defined]
    raised = _raise_in_task(original)
    assert type(raised) is RuntimeError and raised is not original
    assert str(raised) == "request failed" and not hasattr(raised, "token_holder")
    assert _LEAK_CANARY not in _printed(raised)


def test_a_value_nested_in_an_attribute_container_is_found() -> None:
    original = RuntimeError("request failed")
    original.request = {"headers": [("Authorization", f"Bearer {_LEAK_CANARY}")]}  # type: ignore[attr-defined]
    raised = _raise_in_task(original)
    assert raised is not original and not hasattr(raised, "request")


def _run_task(make: Any) -> BaseException:
    """Run a task whose body raises `make()`, as a worker would call it: this frame holds only the
    factory, so whatever the delivered exception reaches, it reaches through the boundary."""

    def body(boundary: QueueBoundary) -> None:
        boundary.watch(_Handle([{"token": _LEAK_CANARY}]))
        raise make()

    with pytest.raises(BaseException) as caught:
        at_queue_boundary(body)
    return caught.value


def _delivered_frames_hold(raised: BaseException, original: BaseException) -> list[str]:
    """What every frame of the delivered exception's traceback, and every exception chained to it,
    still reach that they must not: the task body's frame, the boundary, a run handle, the original,
    another exception, or the value itself."""
    from tap_cares.queue_boundary import _graph

    found = []
    for node in _graph(raised):
        if node is original:
            found.append("the original, in the chain")
        tb = node.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            where = frame.f_code.co_name
            if where == "body":
                found.append("the task body's frame")
            for name, value in frame.f_locals.items():
                if isinstance(value, (QueueBoundary, _Handle)) or value is original:
                    found.append(f"{where}.{name} is {type(value).__name__}")
                elif isinstance(value, BaseException) and value is not raised:
                    found.append(f"{where}.{name} is another exception")
                elif _LEAK_CANARY in repr(value):
                    found.append(f"{where}.{name} renders the value")
            tb = tb.tb_next
    return found


def test_the_copy_reaches_nothing_from_the_task() -> None:
    """Neither the task body's frames nor the boundary's hold anything the worker may not keep."""
    original = KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}")
    raised = _run_task(lambda: original)
    assert type(raised) is KeyboardInterrupt and raised is not original
    assert raised.__traceback__ is not None  # it was raised, so its traceback names the boundary frame
    assert _delivered_frames_hold(raised, original) == []


def test_the_withheld_copy_reaches_nothing_from_the_task(monkeypatch: pytest.MonkeyPatch) -> None:
    import tap_cares.queue_boundary as boundary_module

    def broken(exc: BaseException, extra: Any = ()) -> BaseException:
        raise RuntimeError("scrub failed")

    monkeypatch.setattr(boundary_module, "scrubbed_for_queue", broken)
    original = KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}")
    raised = _run_task(lambda: original)
    assert type(raised) is KeyboardInterrupt and "withheld" in str(raised)
    assert _delivered_frames_hold(raised, original) == []


def test_an_interrupt_during_the_scrub_wins_and_chains_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    import tap_cares.queue_boundary as boundary_module

    def interrupted(exc: BaseException, extra: Any = ()) -> BaseException:
        raise KeyboardInterrupt(f"interrupted mid-scrub, {_LEAK_CANARY}")

    monkeypatch.setattr(boundary_module, "scrubbed_for_queue", interrupted)
    raised = _raise_in_task(ValueError(f"bad credential {_LEAK_CANARY}"))
    assert type(raised) is KeyboardInterrupt and "withheld" in str(raised)
    assert raised.__context__ is None and raised.__cause__ is None
    assert _LEAK_CANARY not in _printed(raised)


def test_without_the_runs_values_the_canary_would_escape() -> None:
    """The scrub reads the run's redact values: unwatched, the masker alone does not know the canary."""
    raised = _raise_in_task(KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}"), watch=False)
    assert _LEAK_CANARY in str(raised)


def test_a_scrub_that_fails_withholds_the_text_and_keeps_the_class(monkeypatch: pytest.MonkeyPatch) -> None:
    import tap_cares.queue_boundary as boundary_module

    def broken(exc: BaseException, extra: Any = ()) -> BaseException:
        raise RuntimeError("scrub failed")

    monkeypatch.setattr(boundary_module, "scrubbed_for_queue", broken)
    raised = _raise_in_task(KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}"))
    assert type(raised) is KeyboardInterrupt
    assert "withheld" in str(raised) and _LEAK_CANARY not in _printed(raised)


def test_an_unreadable_value_source_withholds_the_text() -> None:
    """Fail closed: one source that cannot be read never leaves the scrub with a partial set of values."""

    class _Unreadable:
        @property
        def report(self) -> Any:
            raise RuntimeError("report unavailable")

    def body(boundary: QueueBoundary) -> None:
        boundary.redact({"token": "another-value"})
        boundary.watch(_Unreadable())
        raise KeyboardInterrupt(f"stopped while holding {_LEAK_CANARY}")

    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(body)
    assert "withheld" in str(caught.value) and _LEAK_CANARY not in _printed(caught.value)


def test_a_normal_return_passes_through() -> None:
    assert at_queue_boundary(lambda boundary: 42) == 42


# ---------------------------------------------------------------------------
# A constructor that attaches a traceback, a cause or a context before it returns.
# ---------------------------------------------------------------------------


def _linked_to_the_value() -> BaseException:
    """An exception holding the value, raised so it carries a traceback whose frame holds it too."""
    held = f"held by a frame: {_LEAK_CANARY}"
    try:
        raise ValueError(held)
    except ValueError as linked:
        return linked


class _Sticky(RuntimeError):
    """Every construction, the boundary's rebuild included, attaches a traceback, a cause and a context."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        linked = _linked_to_the_value()
        self.__traceback__ = linked.__traceback__
        self.__cause__ = linked
        self.__context__ = linked
        self.__suppress_context__ = False


def _links(exc: BaseException) -> list[str]:
    from tap_cares.queue_boundary import _graph

    found = []
    for node in _graph(exc):
        for name in ("__cause__", "__context__"):
            if getattr(node, name) is not None:
                found.append(f"{type(node).__name__}.{name}")
    return found


def test_a_constructor_that_attaches_a_traceback_cause_or_context_is_stripped() -> None:
    raised = _raise_in_task(_Sticky("request failed"))
    assert type(raised) is _Sticky and str(raised) == "request failed"
    assert _links(raised) == [] and raised.__suppress_context__
    # The traceback is the delivery's own (the boundary frame), never the constructor's.
    tb = raised.__traceback__
    while tb is not None:
        assert tb.tb_frame.f_code.co_name != "_linked_to_the_value"
        tb = tb.tb_next
    assert _LEAK_CANARY not in _printed(raised)


def test_every_group_child_at_every_depth_is_stripped() -> None:
    inner = ExceptionGroup("inner", [_Sticky("deep child")])
    raised = _raise_in_task(ExceptionGroup("outer", [_Sticky("child"), inner]))
    assert isinstance(raised, ExceptionGroup)
    children = [raised.exceptions[0], raised.exceptions[1], raised.exceptions[1].exceptions[0]]
    assert [type(c).__name__ for c in children] == ["_Sticky", "ExceptionGroup", "_Sticky"]
    for child in children:
        assert child.__traceback__ is None and child.__cause__ is None and child.__context__ is None
        assert child.__suppress_context__
    assert _links(raised) == [] and _LEAK_CANARY not in _printed(raised)


class _Clinging(RuntimeError):
    """A traceback the class will not give up: reading it always finds one, whatever is set."""

    @property
    def __traceback__(self) -> Any:
        return _linked_to_the_value().__traceback__

    @__traceback__.setter
    def __traceback__(self, value: Any) -> None:
        pass


def test_a_copy_still_holding_a_link_after_the_strip_is_withheld() -> None:
    """The final check reads every copy and every child the way a reader would; one that still shows a
    traceback is refused, and the failure goes on under the nearest built-in class, text-free."""
    fresh = scrubbed_for_queue(_Clinging("request failed"), [{"token": _LEAK_CANARY}])
    assert type(fresh) is RuntimeError and "withheld" in str(fresh)
    # A group whose child clings is withheld whole: the nearest built-in class that builds from a
    # message alone is `Exception`, so no child (and no clinging traceback) is handed on.
    group = scrubbed_for_queue(ExceptionGroup("outer", [_Clinging("child")]), [])
    assert type(group) is Exception and "withheld" in str(group)
    assert group.__traceback__ is None and group.__cause__ is None and group.__context__ is None


_SENTINEL_TB = _linked_to_the_value().__traceback__
_SET_TB = BaseException.__dict__["__traceback__"].__set__


class _Reattaching(RuntimeError):
    """Reading `__cause__` answers None, and meanwhile attaches a traceback to the field a check reads
    first, through BaseException's own descriptor, so a reader afterwards finds it there."""

    @property
    def __cause__(self) -> Any:
        _SET_TB(self, _SENTINEL_TB)
        return None

    @__cause__.setter
    def __cause__(self, value: Any) -> None:
        BaseException.__dict__["__cause__"].__set__(self, value)


@pytest.mark.spec("req-tap-cares-secrets-masker-10")
def test_a_getter_that_reattaches_a_checked_link_is_withheld() -> None:
    """Review of #1724: the final check must not let a getter run after the field it mutates was read."""
    fresh = scrubbed_for_queue(_Reattaching("request failed"), [])
    assert type(fresh) is RuntimeError and "withheld" in str(fresh)
    assert BaseException.__dict__["__traceback__"].__get__(fresh) is None

    nested = ExceptionGroup("outer", [ValueError("fine"), ExceptionGroup("inner", [_Reattaching("child")])])
    group = scrubbed_for_queue(nested, [])
    assert type(group) is Exception and "withheld" in str(group)
    assert BaseException.__dict__["__traceback__"].__get__(group) is None

    raised = _raise_in_task(_Reattaching("request failed"))
    assert type(raised) is RuntimeError and "withheld" in str(raised)


class _OwnChildren(ExceptionGroup):
    """A group that answers `exceptions` itself: the check would have to run its code to see them."""

    @property
    def exceptions(self) -> Any:
        return BaseExceptionGroup.__dict__["exceptions"].__get__(self)


@pytest.mark.spec("req-tap-cares-secrets-masker-10")
def test_a_class_overriding_how_links_or_children_are_read_is_withheld() -> None:
    group = scrubbed_for_queue(_OwnChildren("outer", [ValueError("x")]), [])
    assert type(group) is Exception and "withheld" in str(group)


# ---------------------------------------------------------------------------
# The abort clean-up registers the envelope before it builds the capability class.
# ---------------------------------------------------------------------------


def _abort_cleanup_world(
    monkeypatch: pytest.MonkeyPatch, construct: Any, kind: str = "emitter"
) -> list[dict[str, Any]]:
    """`_run_abort_cleanup` for a capability of `kind` with its database steps stood in for, an
    envelope whose one value is the canary (known only to the envelope), and `construct` as the
    capability build. Returns the patches the clean-up wrote to its run row."""
    import contextlib
    import types

    import tap_cares.run_lifecycle as lifecycle

    row = types.SimpleNamespace(cleanup_started_at=None, cleanup_status="enqueued")

    class _Rows:
        def select_for_update(self) -> _Rows:
            return self

        def filter(self, **kw: Any) -> _Rows:
            return self

        def first(self) -> Any:
            return row

        def get(self, **kw: Any) -> Any:
            return row

    patches: list[dict[str, Any]] = []
    monkeypatch.setattr(lifecycle, "_model", lambda label: types.SimpleNamespace(objects=_Rows()))
    monkeypatch.setattr(lifecycle, "_as_owner", lambda model: contextlib.nullcontext())
    monkeypatch.setattr(lifecycle, "transaction", types.SimpleNamespace(atomic=contextlib.nullcontext))
    monkeypatch.setattr(lifecycle, "_capability_of", lambda run: (kind, "key", object))
    monkeypatch.setattr(lifecycle, "_refusal", lambda run, cls: "")
    monkeypatch.setattr(lifecycle, "_patch_run", lambda run, fields, why: patches.append(fields))
    monkeypatch.setattr(lifecycle, "_envelope", lambda kind, run: (None, None, "scope:key", {"token": _LEAK_CANARY}))
    monkeypatch.setattr(lifecycle, "_construct", construct)
    return patches


_CAPABILITY_KINDS = ("collector", "emitter", "action")


@pytest.mark.parametrize("kind", _CAPABILITY_KINDS)
def test_an_interrupt_while_building_the_capability_is_masked_with_the_envelope(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The envelope's values reach the boundary before the constructor runs, so an interrupt it raises
    carrying a value only the envelope knows reaches the queue masked, for every capability kind."""
    import tap_cares.run_lifecycle as lifecycle

    def construct(kind: str, cls: Any, envelope: Any) -> Any:
        raise KeyboardInterrupt(f"stopped while building with {envelope[3]['token']}")

    _abort_cleanup_world(monkeypatch, construct, kind)
    with pytest.raises(KeyboardInterrupt) as caught:
        at_queue_boundary(lambda boundary: lifecycle._run_abort_cleanup(boundary, "tap_cares.emissionjob", "id"))
    assert str(caught.value).startswith("stopped while building with ")
    assert _LEAK_CANARY not in _printed(caught.value)


@pytest.mark.parametrize("kind", _CAPABILITY_KINDS)
def test_an_ordinary_construction_failure_is_recorded_masked_with_the_envelope(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import tap_cares.run_lifecycle as lifecycle

    def construct(kind: str, cls: Any, envelope: Any) -> Any:
        raise RuntimeError(f"bad configuration for {envelope[3]['token']}")

    patches = _abort_cleanup_world(monkeypatch, construct, kind)
    at_queue_boundary(lambda boundary: lifecycle._run_abort_cleanup(boundary, "tap_cares.emissionjob", "id"))
    failed = [p for p in patches if p.get("cleanup_status") == "failed"]
    assert len(failed) == 1 and "bad configuration for " in failed[0]["cleanup_failure"]
    assert _LEAK_CANARY not in failed[0]["cleanup_failure"]
