"""tap_grid system checks — deployment-configuration guards.

req-grid-search-readonly-role.sec. The search-readonly role's password has a
dev-only default so `docker compose up` works out of the box. That convenience is
load-bearing for onboarding and worth keeping — but `tap_boot.orchestrator`
PROVISIONS the Postgres role with whatever the setting resolves to, on every boot,
so a deployment that never sets `TAP_SEARCH_READONLY_PASSWORD` ends up with a live
database login whose password is a literal in a public repository, on a port
`docker-compose.yml` publishes to the host.

The role is least-privilege (SELECT on grid tables + spine), so the exposure is
read access to grid contents rather than takeover. That is still not a default
anyone should reach production with.

This is the fourth instance of one shape found during the #123 Sonar triage: a
value that is *documented* as dev-only, with nothing enforcing it. The others were
`Invitation.public_id` ("the log-safe lookup handle", unchecked on the way in), the
plugin slug alphabet (asserted in a comment while flowing into subprocess argv),
and the FIPS provider's source (a "validated CMVP #4282" claim over an unverified
download). Documentation is not a control.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.checks import Error, Tags, register

from tap.dev_credentials import matches_dev_stack_digest


@register(Tags.security)
def check_secret_key_is_not_the_dev_default(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Refuse to run outside DEBUG while SECRET_KEY is the development stack's key.

    Same shape as the search-readonly guard below, for a worse secret: SECRET_KEY
    signs session cookies and CSRF tokens, so a known value means forged sessions for
    any user. The value is a literal in a PUBLIC repository.

    `tap_boot.posture.check_deploy_posture` also covers this, and since tap#272 that gate
    runs for every profile — but it runs at BOOT. This runs on every management command,
    which is the reason to keep both for now: `docker/entrypoint.sh` runs `createcachetable`
    and `migrate` before boot, so a misconfigured deployment mutates its schema before the
    boot gate gets a word in. The two are not a derive-twice pair by accident; both ask
    `tap.dev_credentials.matches_dev_stack_digest` against the one digest constant rather
    than each growing a comparison of its own.

    Empty is no longer reachable here: `tap/settings.py` refuses to finish importing with
    `SECRET_KEY` unset or blank (req-tap-serving-fail-closed), so the only way to be wrong
    is to be the development stack's value. The old empty branch was removed rather than
    left as a check that can never fire.
    """
    if settings.DEBUG:
        return []
    if not matches_dev_stack_digest(settings.SECRET_KEY, settings.DEV_STACK_SIGNING_FINGERPRINT):
        return []
    return [
        Error(
            "SECRET_KEY is still the development stack's key while DEBUG is off. It signs "
            "session cookies and CSRF tokens, so a known value lets an attacker forge a "
            "session for any user — and the value is a literal in a public repository.",
            hint=(
                "Set SECRET_KEY to a generated secret in the deployment environment. "
                "Django's own security.W009 additionally wants 50+ characters with at "
                "least 5 distinct ones."
            ),
            id="tap_grid.E003",
        )
    ]


@register(Tags.security)
def check_search_readonly_password_is_not_the_dev_default(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Refuse to run outside DEBUG while the search-readonly password is the default.

    Fail-closed by design: this returns an `Error`, not a `Warning`, so every
    management command aborts — including `manage.py boot`, whose grid-infra phase
    (`tap_boot.orchestrator._phase_grid_infra`) is what actually provisions the role.
    A warning would scroll past in boot output, which is exactly how the value would
    reach production in the first place.

    No-ops under DEBUG, so local development and the test suite are unaffected.
    """
    if settings.DEBUG:
        return []
    password = settings.SEARCH_READONLY_PASSWORD
    # EMPTY IS NOT "NOT THE DEFAULT". Setting TAP_SEARCH_READONLY_PASSWORD="" satisfies a
    # bare inequality against the dev default while provisioning the role with NO password,
    # which is strictly worse than the published one. The first version of this check tested
    # only inequality and let that through — the deploy-posture gate two modules away
    # (tap_boot/posture.py::check_deploy_posture) already guards SECRET_KEY with
    # `not settings.SECRET_KEY or ...`, and this should have matched it.
    if password and password != settings.DEV_DEFAULT_SEARCH_READONLY_PASSWORD:
        return []
    if not password:
        return [
            Error(
                "TAP_SEARCH_READONLY_PASSWORD is empty while DEBUG is off. tap_boot provisions "
                "the Postgres search-readonly role with this value at every boot, so this "
                "deployment would create a database login with no password at all.",
                hint=(
                    "Set TAP_SEARCH_READONLY_PASSWORD to a generated secret. Unsetting it falls "
                    "back to the published dev default, which this check also refuses — the "
                    "value has to be a real one."
                ),
                id="tap_grid.E002",
            )
        ]
    return [
        Error(
            "TAP_SEARCH_READONLY_PASSWORD is still the dev-only default while DEBUG is off. "
            "tap_boot provisions the Postgres search-readonly role with this value at every "
            "boot, so this deployment would expose a database login whose password is a "
            "literal in a public repository.",
            hint=(
                "Set TAP_SEARCH_READONLY_PASSWORD to a generated secret in the deployment "
                "environment. It does not need to be memorable or rotated on a schedule — it "
                "is the credential for a least-privilege read-only role — it only needs to "
                "not be the published default."
            ),
            id="tap_grid.E001",
        )
    ]


def defined_edge_types() -> set[str]:
    """Every edge type that exists on this stack: core's, every constraint registration, and
    every loaded plugin manifest's edges (wildcard edges register no constraint and live only
    in their manifest, so both sources are needed)."""
    from django.apps import apps

    from tap_grid.constraints import list_registered_edge_types
    from tap_grid.core_edges import CORE_EDGE_TYPES

    defined: set[str] = set(CORE_EDGE_TYPES) | set(list_registered_edge_types())
    for app in apps.get_app_configs():
        manifest = getattr(app, "_manifest", None)
        for edge in getattr(manifest, "edges", None) or []:
            defined.add(edge.slug)
    return defined


def declared_edge_types() -> list[Any]:
    """Every edge type every registered model declares, with the model and attribute."""
    from tap.edge_declarations import DECLARATION_ATTRIBUTES, declarations_of
    from tap_grid.registry import get_model_class, list_entity_types

    out: list[Any] = []
    for entity_type in sorted(list_entity_types()):
        model = get_model_class(entity_type)
        attributes = {a: getattr(model, a, None) for a in DECLARATION_ATTRIBUTES if getattr(model, a, None)}
        out.extend(declarations_of(entity_type, f"{model.__module__}.{model.__qualname__}", attributes))
    return out


@register(Tags.models)
def check_edge_declarations_resolve(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Every edge type a model declares must be a defined edge type (Issue# 583 - tap).

    OUTBOUND_EDGES, INBOUND_EDGES, CONTAINMENT_EDGES, each HOTLINKS entry's ``edge_type`` and
    each role of a COMPOUND_EDGE (req-grid-edge-compound-3) name edge types by slug. Renaming an edge definition leaves every declaration reading as
    valid while the cascade follows an edge nothing will ever carry — a declaration that
    exists but is false. A hotlink is held to the same rule (req-grid-hotlink-model-5,
    Issue# 910 - tap): its edges are real grid edges, so the type they carry must be a
    defined one, not a string only the hotlink knows. This runs after
    every app is ready, so the defined set is the whole stack's. Fail-closed: an Error, not
    a Warning, because the false declaration is silent everywhere else.
    """
    from tap.edge_declarations import unresolved

    problems = unresolved(declared_edge_types(), defined_edge_types())
    return [
        Error(
            f"{d.owner}.{d.attribute} names edge type {d.edge_type!r}, which no loaded plugin manifest or core "
            f"defines ({d.where}).",
            hint=(
                "The edge definition was renamed or removed, or its plugin is not installed. Fix the declaration "
                "or restore the definition; validate_plugin reports the same check per plugin at author time."
            ),
            id="tap_grid.E004",
        )
        for d in problems
    ]


def compound_edge_problems() -> list[str]:
    """Every middle-node declaration whose role edge could never be written onto the middle node.

    Resolution is E004's (``COMPOUND_EDGE`` is a declaration attribute like the others). This adds
    the one thing E004 cannot see: under the permission union (``req-grid-edge-constraints``) a
    role edge reaches the middle node only if the edge definition admits the middle type at its
    end — the target end of the source edge, the source end of every other role — or the middle
    node's own ``INBOUND_EDGES`` / ``OUTBOUND_EDGES`` does. A role nothing admits is a
    declaration that exists and is false: the delete walk would follow an edge no write can make.
    A declaration that no longer parses is reported here too, since a monkeypatch or a later
    attribute assignment bypasses the class-creation guard.
    """
    from tap_grid.compound_edges import CompoundEdgeDeclarationError, compound_edge_of
    from tap_grid.constraints import WILDCARD, get_constraints, get_edge_type_constraints
    from tap_grid.registry import get_model_class, list_entity_types

    problems: list[str] = []
    for entity_type in sorted(list_entity_types()):
        model = get_model_class(entity_type)
        try:
            declared = compound_edge_of(model)
        except CompoundEdgeDeclarationError as exc:
            problems.append(f"{entity_type}: {exc}")
            continue
        if declared is None:
            continue
        node = get_constraints(entity_type)
        for role, edge_type in declared.role_edges().items():
            into_middle = declared.middle_is_target(role)
            edge = get_edge_type_constraints(edge_type)
            side = None if edge is None else (edge.targets if into_middle else edge.sources)
            by_edge = side is WILDCARD or (isinstance(side, set) and entity_type in side)
            own = None if node is None else (node.inbound if into_middle else node.outbound)
            blocked = own is not None and not own  # INBOUND_EDGES = [] / OUTBOUND_EDGES = []: nothing overrides it
            by_node = own is None or edge_type in own
            if blocked or not (by_edge or by_node):
                problems.append(
                    f"{entity_type}.COMPOUND_EDGE[{role!r}] is {edge_type!r}, which can never "
                    f"{'reach' if into_middle else 'leave'} a {entity_type} node: neither the edge definition's "
                    f"{'targets' if into_middle else 'sources'} nor the model's "
                    f"{'INBOUND_EDGES' if into_middle else 'OUTBOUND_EDGES'} admit it"
                )
    return problems


@register(Tags.models)
def check_compound_edge_roles_admit_the_middle(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Every compound edge's role edges can be written onto its middle node (req-grid-edge-compound-3).

    Fail-closed, like E004: a role edge that no write can ever attach to the middle node makes
    the retire rule, the closure read and the viz runtime all follow something that cannot exist.
    """
    return [
        Error(
            problem,
            hint=(
                "List the middle type at the right end of the role edge's definition (or leave that end open), or "
                "permit the edge in the middle model's INBOUND_EDGES / OUTBOUND_EDGES."
            ),
            id="tap_grid.E006",
        )
        for problem in compound_edge_problems()
    ]


def grid_models_not_defaulting_to_live(models: Any) -> list[str]:
    """Describe every grid model whose default manager, or ``objects``, is not ``LiveManager``.

    ``LiveManager`` is declared once, on ``BaseModel``, and inherited. Django lets a subclass
    replace it — ``objects = models.Manager()``, or ``Meta.default_manager_name`` pointing at
    ``all_objects`` — and nothing else would notice: every read through that model's default
    manager would silently include tombstones. The exact type is required, not a subclass, so a
    manager cannot change what "live" means by overriding ``get_queryset``.
    """
    from tap_grid.models import LiveManager

    problems: list[str] = []
    for model in models:
        label = f"{model.__module__}.{model.__qualname__}"
        default = type(model._default_manager)
        if default is not LiveManager:
            problems.append(f"{label}: default manager is {default.__name__}, not LiveManager")
        objects = getattr(model, "objects", None)
        if objects is not None and type(objects) is not LiveManager:
            problems.append(f"{label}: `objects` is {type(objects).__name__}, not LiveManager")
    return problems


def registered_grid_models() -> list[Any]:
    """Every registered TAP-managed model (the entity-type registry), in slug order."""
    from tap_grid.registry import get_model_class, list_entity_types

    return [get_model_class(entity_type) for entity_type in sorted(list_entity_types())]


@register(Tags.models)
def check_grid_models_default_to_live_manager(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Every registered grid model's default manager is ``LiveManager`` (req-grid-traversal-exec-read-scope-14).

    Gryphon no longer relies on it — the read scope applies liveness itself — but every other
    application read does (`req-grid-entity-tombstone-managers`), and a model that overrode it
    would return tombstoned rows with no error and a plausible count. Fail-closed: an Error.
    """
    return [
        Error(
            problem,
            hint=(
                "Remove the manager override. Grid models inherit `objects = LiveManager()` from BaseModel; "
                "use `all_objects` explicitly where tombstoned rows are wanted."
            ),
            id="tap_grid.E005",
        )
        for problem in grid_models_not_defaulting_to_live(registered_grid_models())
    ]


@register(Tags.models)
def check_every_field_reaches_history(app_configs: Any, **kwargs: Any) -> list[Error]:
    """Every installed model's fields all reach its history model (req-grid-history-fields-2).

    django-simple-history overwrites a copied field whose name it uses itself (``instance``,
    ``next_record``, ``history_date`` …) with no error, and makemigrations stays clean, so the
    history of that field is silently never recorded (Issue# 1743 - tap). Fail-closed: an Error,
    from a comparison of the built classes (``tap_grid.history.history_field_problems``).
    """
    from tap_grid.history import history_field_problems

    return [
        Error(
            str(problem),
            hint=(
                "Rename the field: the history model defines that name itself (tap_grid.history.history_reserved_names "
                "lists them for a model), so its history would never be recorded."
            ),
            id="tap_grid.E007",
        )
        for problem in history_field_problems()
    ]


@register(Tags.models)
def check_reserved_field_prefix(app_configs: Any, **kwargs: Any) -> list[Error]:
    """The ``tap_`` field prefix is core's, in both directions (req-grid-node-reserved-prefix-4).

    A ``tap_`` field on a grid model that no core mixin supplies, or one a model redefines, clashes
    with a field core adds later; an unprefixed field newly added to a core mixin lands on every
    plugin model with nothing to warn of the clash. Fail-closed: an Error, from one comparison of
    the built classes (``tap_grid.reserved_prefix.problems``), the same one ``validate_plugin`` runs.
    """
    from tap_grid.reserved_prefix import problems

    return [Error(str(problem), id="tap_grid.E008") for problem in problems()]
