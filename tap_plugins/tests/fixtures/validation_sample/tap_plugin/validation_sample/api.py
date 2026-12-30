"""The sample receiver: a tap_api route that accepts a signed request and writes to the grid.

``POST /api/validation_sample/sample-receiver`` is the reference an author copies for an inbound
endpoint that an outside system calls (req-tap-cares-receiver-sample; receivers became tap_api routes,
ruling l1, tap#1766). It accepts only a signed request (``Accepts("signed_request")``): ``tap_auth``
verifies an HMAC-SHA256 of the raw body against the ``X-Sample-Signature`` header before this view
runs, under the scheme ``ValidationSampleConfig.api_signed_request_scheme()`` declares, and the request
runs as the shared ``tap_cares.receiver`` program actor. The route installs off; an operator switches it
on with ``manage.py api_route on validation_sample``.

The view accepts exactly ``{"message": "<non-empty text>"}`` and refuses anything else with ``400``,
writing nothing: a body that is not JSON, that names a member twice, that is not that one-member
object, or whose message holds a NUL or a lone surrogate. An accepted request writes one run-minted
node (``validation_sample__sample_reception``) through an opt-in reception job, which stamps the node
with the job's id, and answers ``201`` naming both.

Only the test profile installs this plugin (req-tap-cares-receiver-sample-2). Every inbound string is
data, never an instruction.

Spec: tap_cares/specs/spec-tap-cares-receiver.md
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Final

from django.http import HttpRequest
from ninja import Router

from tap_auth.ninja_auth import Accepts

API_LABEL: Final = "validation_sample"
RESULT_TYPE: Final = "validation_sample__sample_reception"
BATCH_SOURCE: Final = "plugins.validation_sample.api"

#: The reasons a body is refused with 400. Labels, never request text.
REJECT_NOT_JSON: Final = "not_json"
REJECT_DUPLICATE_MEMBER: Final = "duplicate_member"
REJECT_BAD_SHAPE: Final = "bad_shape"
REJECT_BAD_TEXT: Final = "bad_text"

# A NUL, which no text column stores, or a lone surrogate, which is not text at all.
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")

router = Router(tags=["validation_sample"])


class _Refused(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise _Refused(REJECT_DUPLICATE_MEMBER)
    return dict(pairs)


def message_of(body: bytes) -> str:
    """The body's message; raises ``_Refused`` naming why the body is refused."""
    try:
        payload = json.loads(body or b"", object_pairs_hook=_no_duplicates)
    except _Refused:
        raise
    except ValueError, RecursionError:
        raise _Refused(REJECT_NOT_JSON) from None
    if not isinstance(payload, dict) or set(payload) != {"message"}:
        raise _Refused(REJECT_BAD_SHAPE)
    message = payload["message"]
    if not isinstance(message, str) or not message:
        raise _Refused(REJECT_BAD_SHAPE)
    if _UNSTORABLE.search(message):
        raise _Refused(REJECT_BAD_TEXT)
    return message


@router.post(
    "/sample-receiver",
    auth=Accepts("signed_request"),
    response={201: dict[str, str], 400: dict[str, str]},
)
def sample_receiver(request: HttpRequest) -> tuple[int, dict[str, str]]:
    """Record the signed message as one node.

    TAP-IMPLEMENTS: req-tap-cares-receiver-sample@9625c7fb4eb6/0d6f21ea109d (derivation) — the sample
        receiver itself: a signed-only tap_api route, a validated JSON body, one run-minted node per
        accepted request through an opt-in reception job.
    """
    from tap_cares.receivers.reception import reception

    try:
        message = message_of(request.body)
    except _Refused as refused:
        return 400, {"error": refused.reason}
    node_id = str(uuid.uuid7())
    with reception(request, api_label=API_LABEL) as current:
        # `tap_run_id` is left out: the reception stamps it with its job's id.
        current.submit_grift(_document(node_id, message))
        job_id = str(current.job_id)
    return 201, {"reception_job": job_id, "node": node_id}


def _document(node_id: str, message: str) -> dict[str, Any]:
    """One GRIFT document of one batch holding the reception's one node."""
    from tap_plugin.validation_sample.models.sample_reception import display_name

    from tap_grid.grift.upgrade import build_header

    name = "validation_sample sample receiver: one reception"
    document: dict[str, Any] = {
        "metadata": {},
        "_reserved": {},
        "batches": [
            {
                "batch_entity": {
                    "entity_id": str(uuid.uuid7()),
                    "entity_type": "batch",
                    "name": name,
                    "dimensions": {},
                },
                "batch_node": {
                    "source": BATCH_SOURCE,
                    "name": name,
                    "description": "Written by one accepted request to the sample receiver: the message it carried.",
                },
                "nodes": [
                    {
                        "entity": {
                            "entity_id": node_id,
                            "entity_type": RESULT_TYPE,
                            "name": display_name(message),
                            "dimensions": {},
                        },
                        "node": {"message": message},
                    }
                ],
                "edges": [],
            }
        ],
    }
    document["metadata"] = build_header(document)
    return document
