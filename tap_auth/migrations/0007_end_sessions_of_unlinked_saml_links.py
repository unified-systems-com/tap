"""End, once, the sessions the removed SAML session middleware would still have ended (tap#2049).

Its reverse ends the sessions of every user whose salt was rotated, before 0006's reverse drops the salt.
Its own migration, apart from 0006's schema change: a migration after the baseline that rewrites rows does
nothing else (req-boot-upgrade-parity-9).
"""

from typing import Any

from django.db import migrations

#: The session key the removed SAML session middleware checked (tap_auth.adapter, before tap#2049).
_LINK_KEY = "tap_saml_link"


def end_sessions_of_unlinked_saml_links(apps: Any, schema_editor: Any) -> None:
    """Delete the unexpired sessions the removed middleware would still have ended (req-tap-auth-saml-session-4).

    Before this release a session from a SAML sign-in carried its link, and a middleware signed it out on its next
    request once that link was no longer active for that user. A session the unlink's scan missed, and which made
    no request since, would become valid again without the middleware. This ends exactly those, once; every other
    session is untouched, so the upgrade signs nobody else out.
    """
    from django.contrib.auth import SESSION_KEY
    from django.contrib.sessions.backends.db import SessionStore
    from django.utils import timezone

    session_model = apps.get_model("sessions", "Session")
    link_model = apps.get_model("tap_auth", "ExternalIdentity")
    store = SessionStore()
    for session in session_model.objects.filter(expire_date__gte=timezone.now()).iterator():
        data = store.decode(session.session_data)
        link_pk = data.get(_LINK_KEY)
        if link_pk is None:
            continue
        live = link_model.objects.filter(pk=link_pk, status="active", user_id=data.get(SESSION_KEY)).exists()
        if not live:
            session.delete()


def end_sessions_of_rotated_users(apps: Any, schema_editor: Any) -> None:
    """On rollback, delete every session of a user whose salt was rotated, before 0006's reverse drops the salt.

    An unlink rotates the salt and leaves the session rows; only the salt makes their stored hash wrong. Dropping
    the column restores Django's own hash, which would make a session revoked by an unlink valid again, a session
    from any sign-in method, which the old middleware never checked (AI review, PR# 2057 - tap). Every session of
    such a user is deleted: its hash changes with the column either way, so this signs out only users whose
    sessions would change anyway.
    """
    from django.contrib.auth import SESSION_KEY
    from django.contrib.sessions.backends.db import SessionStore

    session_model = apps.get_model("sessions", "Session")
    user_model = apps.get_model("tap_auth", "User")
    rotated = {str(pk) for pk in user_model.objects.exclude(session_auth_salt="").values_list("pk", flat=True)}
    if not rotated:
        return
    store = SessionStore()
    for session in session_model.objects.iterator():
        if str(store.decode(session.session_data).get(SESSION_KEY)) in rotated:
            session.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("tap_auth", "0006_user_session_auth_salt"),
        ("sessions", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(end_sessions_of_unlinked_saml_links, end_sessions_of_rotated_users),
    ]
