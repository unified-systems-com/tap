"""The secret-flow scanner's rules (req-tap-cares-secrets-masker-4)."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tap.secret_flow import scan_secret_flow


def _rules(tmp_path: Path, source: str) -> list[tuple[str, str]]:
    root = tmp_path / "app"
    root.mkdir()
    (root / "mod.py").write_text(textwrap.dedent(source))
    return sorted((f.qualname, f.rule) for f in scan_secret_flow([root]))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("    except Exception:\n        raise\n", [("f", "raw-reraise")]),
        ("    except Exception as exc:\n        raise RuntimeError('x') from exc\n", [("f", "raw-reraise")]),
        ("    except Exception as exc:\n        logger.exception('[0000] x')\n", [("f", "logged-traceback")]),
        ("    except Exception as exc:\n        logger.error('[0000] x', exc_info=True)\n", [("f", "logged-traceback")]),
        ("    except Exception as exc:\n        store(str(exc))\n", [("f", "unscrubbed-text")]),
        ("    except Exception as exc:\n        store(f'{exc}')\n", [("f", "unscrubbed-text")]),
        ("    except Exception as exc:\n        store(safe_exception_text(exc))\n", []),
        ("    except Exception as exc:\n        store(redact_known_values(f'{exc}', [d]))\n", []),
        ("    except Exception as exc:\n        store(type(exc).__name__)\n", []),
        ("    except Exception as exc:\n        raise RuntimeError(safe_exception_text(exc)) from None\n", []),
        ("    except Exception as exc:\n        store(str(exc))  # TAP-SECRET-FLOW: structural only\n", []),
    ],
)
def test_handler_rules_in_a_plugin_calling_function(tmp_path, body, expected):
    source = "def f(instance):\n    try:\n        instance.emit(ctx)\n" + body
    assert _rules(tmp_path, source) == expected


@pytest.mark.parametrize(
    "call",
    ["resolve_secret(ref)", "load_secret_envelope(p)", "x.secret_data", "instance.run()", "cls.self_test(c)"],
)
def test_each_scope_marker_puts_a_function_in_scope(tmp_path, call):
    source = f"def f():\n    try:\n        {call}\n    except Exception:\n        raise\n"
    assert _rules(tmp_path, source) == [("f", "raw-reraise")]


def test_a_function_out_of_scope_is_not_checked(tmp_path):
    assert _rules(tmp_path, "def f():\n    try:\n        g()\n    except Exception:\n        raise\n") == []


def test_secret_named_dataclass_fields_must_not_print(tmp_path):
    source = """
    from dataclasses import dataclass, field

    @dataclass
    class A:
        token: str
        secret_ref: str
        api_key: str = field(repr=False)

    @dataclass
    class B:
        password: str
        def __repr__(self):
            return "B()"
    """
    assert _rules(tmp_path, source) == [("A", "repr-field")]
