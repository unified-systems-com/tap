"""TAP's ``saml_finish_acs``: allauth's finish step, with TAP's checks between validation and login.

Governed by ``tap_auth/specs/spec-tap-auth-saml-v0.md`` (req-tap-auth-saml-assertion); the spec wins.

allauth's ``FinishACSView.dispatch`` validates the Response with python3-saml and then completes the login in
the same method, so there is no hook between the two. TAP mounts this view in its place
(``tap_auth.allauth_surface.PROVIDER_VIEW_OVERRIDES``). It is allauth 65.23's sequence with two steps added
after python3-saml has validated the signature and before anything is logged in:

1. ``tap_auth.saml_assertion.checked_request_id`` reads the validated, signed assertion and refuses it with
   one code per failure (audience, one bearer confirmation holding every check, time window, signed
   ``InResponseTo``);
2. the outstanding request for that ID, this provider and this browser session is consumed once.

``tap_auth/tests/test_saml_assertion.py`` pins allauth's own ``dispatch`` by hash, so an allauth upgrade
that changes it fails a test and this copy is reviewed against it.
"""

from __future__ import annotations

import binascii
import logging
from typing import Any, cast

from allauth.account.internal.decorators import login_not_required
from allauth.core.internal import httpkit
from allauth.socialaccount.helpers import complete_social_login, render_authentication_error
from allauth.socialaccount.providers.base.constants import AuthError
from allauth.socialaccount.providers.saml.utils import build_auth
from allauth.socialaccount.providers.saml.views import FinishACSView
from allauth.socialaccount.sessions import LoginSession
from django.http import HttpRequest, HttpResponse
from django.utils.decorators import method_decorator
from onelogin.saml2.errors import OneLogin_Saml2_Error

logger = logging.getLogger(__name__)


@method_decorator(login_not_required, name="dispatch")
class TapFinishACSView(FinishACSView):
    """allauth's finish step with TAP's signed-data checks and single-use consume."""

    def dispatch(self, request: HttpRequest, organization_slug: Any) -> HttpResponse:
        from tap_auth.providers.saml import acs_url
        from tap_auth.saml_assertion import SamlRefused, checked_request_id, consume_request

        acs_session = LoginSession(request, "saml_acs_session", "saml-acs-session")
        acs_request = None
        acs_request_data = acs_session.store.get("request")
        if acs_request_data:
            acs_request = httpkit.deserialize_request(acs_request_data, HttpRequest())
        # The raw Response leaves the session before anything else, the provider lookup included: that lookup
        # can fetch IdP metadata and fail, and a failure must not leave the Response stored (assertion-7).
        acs_session.delete()
        provider = self.get_provider(organization_slug)
        if not acs_request:
            logger.error("[5a80] SAML finish: the ACS session is missing (provider=%r)", provider.app.provider_id)
            return cast(HttpResponse, render_authentication_error(request, provider))

        auth = build_auth(acs_request, provider)
        errors: list[str] = []
        error_reason = None
        try:
            auth.process_response(request_id=None)  # TAP checks the signed InResponseTo itself, below
        except binascii.Error:
            errors, error_reason = ["invalid_response"], "Invalid response"
        except OneLogin_Saml2_Error as exc:
            errors, error_reason = ["error"], str(exc)
        if not errors:
            errors = auth.get_errors()
        if errors:
            error_reason = auth.get_last_error_reason() or error_reason
            # The reason names the failed check; python3-saml's reasons carry no attribute values.
            # python3-saml's reason can quote values from the untrusted Response; %r keeps control characters and
            # line breaks out of the log (AI review, PR# 2017 - tap).
            logger.error("[5a81] SAML response refused: %s: %r", ", ".join(errors), error_reason)
            return cast(
                HttpResponse,
                render_authentication_error(
                    request, provider, extra_context={"saml_errors": errors, "saml_last_error_reason": error_reason}
                ),
            )
        if not auth.is_authenticated():
            return cast(HttpResponse, render_authentication_error(request, provider, error=AuthError.CANCELLED))

        provider_id = provider.app.provider_id or provider.app.client_id
        try:
            request_id = checked_request_id(
                auth.get_last_response_xml(),
                sp_entity_id=provider.app.settings["sp"]["entity_id"],
                acs_url=acs_url(provider_id),
            )
            if not request.session.session_key or not consume_request(
                request_id, provider_id, request.session.session_key
            ):
                raise SamlRefused("request_state_consumed")
        except SamlRefused as exc:
            logger.warning("[5a82] SAML response refused: provider=%r reason=%s", provider_id, exc.code)
            return cast(
                HttpResponse,
                render_authentication_error(
                    request, provider, extra_context={"saml_errors": [exc.code], "saml_last_error_reason": exc.code}
                ),
            )

        login = provider.sociallogin_from_response(request, auth)
        # The state is looked up by the SIGNED InResponseTo, which checked_request_id has matched to the outer
        # one allauth would have used. IdP-initiated responses carry none and never reach here.
        login.state = provider.unstash_redirect_state(request, request_id)
        return cast(HttpResponse, complete_social_login(request, login))


finish_acs = TapFinishACSView.as_view()
