"""Secret-flow ratchet: `req-tap-cares-secrets-masker-4`.

Exception text or a printable field that can carry a credential out of TAP. In functions that hold
secret material or run plugin code, the scanner (`tap.secret_flow`) flags a raw re-raise, a logged
traceback, and exception text used without a sanitizer. Anywhere, it flags a dataclass field whose
name says it is secret material and that still prints in the class's repr. The runtime masker
(`tap.secret_masker`) scrubs log lines; these are the paths it cannot see: a record a run writes,
and the task queue's own failure table. The flagged set must equal `baselines/secret_flow.txt`,
which ratchets toward zero.
"""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from tap.guards.base import REPO_ROOT
from tap.guards.callsite import CallsiteRatchet, RemediationUnit, disambiguate
from tap.source_scan import CallSite, CallsiteIdentity


class SecretFlowRatchet(CallsiteRatchet):
    slug = "secret-flow"
    map_row = "Secret flow"
    rid = "req-tap-cares-secrets-masker-4"
    description = (
        "Exception text from code that holds a credential, or a field that prints one, can carry it "
        "into a run record or the task queue's failure table, where no log scrub reaches. This flags "
        "raw re-raises, logged tracebacks and unsanitized exception text in secret-holding and "
        "plugin-calling functions, and secret-named dataclass fields that print in a repr; it "
        "ratchets toward zero."
    )
    baseline_path: ClassVar[Path] = Path(__file__).resolve().parent / "baselines" / "secret_flow.txt"
    #: Per-function and per-rule: one boundary fix clears a function's raw re-raises.
    remediation_unit: ClassVar[RemediationUnit] = RemediationUnit.PER_ANCHOR
    new_hint = (
        "Store exception text through tap.secret_masker.safe_exception_text, raise a scrubbed error "
        "`from None` instead of re-raising, log without exc_info, and give a secret-bearing dataclass "
        "field `field(repr=False)`. If the text provably cannot hold a credential, annotate the line "
        "`# TAP-SECRET-FLOW: <reason>`."
    )

    def collect(self) -> list[CallsiteIdentity]:
        from tap.secret_flow import scan_secret_flow
        from tap.source_scan import first_party_source_roots

        identities = [
            CallsiteIdentity(
                location=CallSite(f.path, f.lineno),
                anchor=f.anchor(REPO_ROOT),
                discriminator=f.discriminator(REPO_ROOT),
            )
            for f in scan_secret_flow(first_party_source_roots(REPO_ROOT))
        ]
        return disambiguate(identities)
