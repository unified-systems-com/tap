"""Tests for the `guards` management command's flag dispatch.

Regression coverage for the silent flag-drop found by the ai-guards session
(2026-08-23): `--sync-accounting --sync-evidence` ran only the first sync and
said nothing about the second — the handler returned after the first matching
flag. Cost two red gate runs on PR #117 before it was caught. Sync flags must
COMPOSE: every requested sync runs in one invocation.

The sync targets are committed repo files, so these tests pin the dispatch
seam (which sync methods run) rather than executing real syncs against the
working tree.
"""

from __future__ import annotations

from django.core.management import call_command

from tap_boot.management.commands.guards import Command


def _spy_syncs(monkeypatch) -> list[str]:
    """Replace every _sync_* method with a recorder; returns the call log."""
    calls: list[str] = []
    for name in ("_sync_accounting", "_sync_evidence", "_sync_mypy", "_sync_map"):
        monkeypatch.setattr(Command, name, lambda self, _n=name: calls.append(_n))
    return calls


def test_combined_sync_flags_all_run(monkeypatch) -> None:
    """--sync-accounting --sync-evidence runs BOTH syncs — the regression case."""
    calls = _spy_syncs(monkeypatch)
    call_command("guards", "--sync-accounting", "--sync-evidence")
    assert calls == ["_sync_accounting", "_sync_evidence"]


def test_all_four_sync_flags_compose(monkeypatch) -> None:
    calls = _spy_syncs(monkeypatch)
    call_command("guards", "--sync-accounting", "--sync-evidence", "--sync-mypy", "--sync-map")
    assert calls == ["_sync_accounting", "_sync_evidence", "_sync_mypy", "_sync_map"]


def test_single_sync_flag_runs_only_itself(monkeypatch) -> None:
    calls = _spy_syncs(monkeypatch)
    call_command("guards", "--sync-evidence")
    assert calls == ["_sync_evidence"]


def _capture(*flags: str) -> str:
    from io import StringIO

    out = StringIO()
    call_command("guards", *flags, stdout=out)
    return out.getvalue()


def test_accounting_print_flag_renders_on_demand() -> None:
    out = _capture("--accounting")
    assert "requirements ·" in out and "Unaccounted" in out


def test_evidence_print_flag_renders_on_demand() -> None:
    out = _capture("--evidence")
    assert "carry evidence" in out


def test_both_print_flags_compose() -> None:
    """Print flags compose like the sync flags — first-match-returns is the bug
    class this command already paid for once (PR #117)."""
    out = _capture("--accounting", "--evidence")
    assert "Unaccounted" in out and "carry evidence" in out


class _FakeGuard:
    def __init__(self, slug: str, message: str | None = None) -> None:
        self.slug, self._message = slug, message

    def check(self) -> None:
        if self._message is not None:
            raise AssertionError(self._message)


def _fake_guards(monkeypatch, *guards: _FakeGuard) -> None:
    monkeypatch.setattr("tap.guards.discovery.discover_guards", lambda: list(guards))


def test_only_runs_the_named_guard_and_passes(monkeypatch) -> None:
    """`--only` is what a CI lane runs to hold one guard (tap#2082): exit 0 on pass."""
    _fake_guards(monkeypatch, _FakeGuard("wanted"), _FakeGuard("other", "never run"))
    out = _capture("--only", "wanted")
    assert "wanted  PASS" in out and "other" not in out


def test_only_fails_the_command_with_the_full_message(monkeypatch) -> None:
    """`--check` exits 0 on a failed guard; `--only` must not, or a lane step proves nothing."""
    import pytest
    from django.core.management.base import CommandError

    _fake_guards(monkeypatch, _FakeGuard("leaky", "Core names a plugin (2):\n  slug: x @ a.py:1\n  route: /y @ b.js:2"))
    from io import StringIO

    out = StringIO()
    with pytest.raises(CommandError, match="1 guard\\(s\\) failed: leaky"):
        call_command("guards", "--only", "leaky", stdout=out)
    assert "leaky  FAIL" in out.getvalue() and "route: /y @ b.js:2" in out.getvalue()


def test_only_refuses_an_unknown_slug_and_other_flags(monkeypatch) -> None:
    """An unknown slug is an error, never a silent pass; and `--only` does not compose with other actions."""
    import pytest
    from django.core.management.base import CommandError

    _fake_guards(monkeypatch, _FakeGuard("known"))
    with pytest.raises(CommandError, match="No registered guard named: missing"):
        call_command("guards", "--only", "missing")
    with pytest.raises(CommandError, match="--only runs alone"):
        call_command("guards", "--only", "known", "--check")
