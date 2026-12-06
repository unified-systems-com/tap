"""Configuration seeds checked before they reach the grid (req-tap-cares-runconfig-seed-guard).

One check, two callers: the `schedule-grift-targets` guard at authoring time, over every installed
plugin's bundles, and boot preflight, over the plugins a profile seeds, before any grid write.

- seed-guard-5: every seeded `CONFIGURES` edge names its component by natural key
  (`to_key` `{"entity_type": "collector", "key": {"collector_registry": ...}}`,
  `{"entity_type": "emitter", "key": {"emitter_registry": ...}}`, or
  `{"entity_type": "action", "key": {"action_registry": ...}}`), and that key is a registered
  collector, emitter or action. An edge naming its component by entity id is refused
  (req-tap-cares-action-node-3 for an action, whose id is assigned and differs on every grid).
- Seeding never arms (req-tap-cares-runconfig-emitter-arming-3): a seeded configuration that
  carries an arming field is refused.
- seed-guard-2: a `NOT_CONFIGURABLE` collector, emitter or action has exactly one seeded
  `not_configurable` configuration; a configurable one has none (its configurations are an
  operator's). req-tap-cares-runconfig-action-4 states it for an action.
- seed-guard-1: every bundle `SCHEDULED_TARGET` resolves to a seeded run configuration (or a boot
  profile entry's id, passed in) that configures a registered collector or action
  (req-tap-cares-action-schedule-3). A bundle schedule on an emitter's configuration is refused:
  that refusal is the emitter's alone and does not extend to an action's.

A component whose class declares neither choice is not judged here: refusing undeclared classes is
registration's rule (req-tap-cares-runconfig-schema-4), switched on in the release PR. A component
registered by no installed plugin is not judged either.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

CONFIGURES = "CONFIGURES"
SCHEDULED_TARGET = "SCHEDULED_TARGET"
# RunConfiguration.ARMING_FIELDS, kept here so the authoring guard needs no model import.
ARMING_FIELDS = (
    "send_authority",
    "armed_emitter_version",
    "armed_source_hash",
    "armed_history_id",
    "armed_version",
    "armed_secret_ref",
)
# RunConfiguration.ACTIVATION_FIELDS, kept here for the same reason: seeding never activates
# (req-tap-cares-receiver-activation-1).
ACTIVATION_FIELDS = (
    "desired_state",
    "activated_receiver_version",
    "activated_source_hash",
    "activated_history_id",
    "activated_version",
    "activated_secret_ref",
    "activated_dependencies",
    "activated_dependencies_digest",
    "activated_tools_digest",
)
# The natural-key field a seeded CONFIGURES edge names its component by, per component kind.
_REGISTRY_FIELD = {
    "collector": "collector_registry",
    "emitter": "emitter_registry",
    "action": "action_registry",
    "receiver": "receiver_registry",
}


@dataclass
class SeedPicture:
    """What a set of plugin bundles seeds: configurations, their CONFIGURES edges, and schedule targets."""

    configurations: dict[str, tuple[str, str]] = field(default_factory=dict)  # id -> (configurability, where)
    armed: list[tuple[str, list[str], str]] = field(default_factory=list)  # (config id, arming fields, where)
    activated: list[tuple[str, list[str], str]] = field(default_factory=list)  # (config id, activation fields, where)
    configures: list[tuple[str, Any, str]] = field(default_factory=list)  # (config id, endpoint, where)
    schedule_targets: list[tuple[str, str]] = field(default_factory=list)  # (target id, where)


def configuration_bundles(config: Any) -> list[str]:
    """The names, in manifest order, of a plugin's bundles that seed a run configuration.

    Boot seeds these before its live collector preflight (req-tap-cares-runconfig-seed-guard-6): a
    collector cannot run, even to self-test, without its configuration.
    """
    manifest = getattr(config, "manifest", None)
    if manifest is None:
        return []
    names: list[str] = []
    for bundle in manifest.grift:
        doc = json.loads((manifest.plugin_root / bundle.path).read_text())
        if any(
            node.get("entity", {}).get("entity_type") == "run_configuration"
            for batch in doc.get("batches", [])
            for node in batch.get("nodes", [])
        ):
            names.append(bundle.name)
    return names


def read_bundles(plugins: Iterable[Any], bundles: Mapping[str, Collection[str] | None] | None = None) -> SeedPicture:
    """Read the GRIFT bundles the given plugin configs declare, each plugin once.

    `bundles` maps a plugin slug to the names of the bundles to read; a slug mapped to ``None``, or
    absent when `bundles` is ``None``, has every bundle read.
    """
    picture = SeedPicture()
    seen: set[str] = set()
    for config in plugins:
        manifest = getattr(config, "manifest", None)
        if manifest is None or manifest.slug in seen:
            continue
        seen.add(manifest.slug)
        selected = None if bundles is None else bundles.get(manifest.slug)
        for bundle in manifest.grift:
            if selected is not None and bundle.name not in selected:
                continue
            doc = json.loads((manifest.plugin_root / bundle.path).read_text())
            for b, batch in enumerate(doc.get("batches", [])):
                for n, node in enumerate(batch.get("nodes", [])):
                    entity = node.get("entity", {})
                    if entity.get("entity_type") == "run_configuration":
                        where = f"{manifest.slug}/{bundle.name} $.batches[{b}].nodes[{n}]"
                        configurability = str(node.get("node", {}).get("configurability", ""))
                        picture.configurations[str(entity.get("entity_id"))] = (configurability, where)
                        arming = sorted(set(node.get("node", {})) & set(ARMING_FIELDS))
                        if arming:
                            picture.armed.append((str(entity.get("entity_id")), arming, where))
                        activated = sorted(set(node.get("node", {})) & set(ACTIVATION_FIELDS))
                        if activated:
                            picture.activated.append((str(entity.get("entity_id")), activated, where))
                for e, edge in enumerate(batch.get("edges", [])):
                    body = edge.get("edge", {})
                    where = f"{manifest.slug}/{bundle.name} $.batches[{b}].edges[{e}]"
                    if body.get("edge_type") == CONFIGURES:
                        endpoint = (
                            body.get("to_key") if "to_key" in body else {"to_entity_id": body.get("to_entity_id")}
                        )
                        picture.configures.append((str(body.get("from_entity_id")), endpoint, where))
                    elif body.get("edge_type") == SCHEDULED_TARGET:
                        picture.schedule_targets.append((str(body.get("to_entity_id")), where))
    return picture


def seed_problems(
    plugins: Iterable[Any],
    *,
    bundles: Mapping[str, Collection[str] | None] | None = None,
    profile_configurations: Iterable[str] = (),
    registered: Iterable[str] | None = None,
) -> list[str]:
    """Every seed-guard problem in the given plugins' bundles, each naming the component and where.

    `bundles` narrows each plugin to the bundles a boot profile actually seeds (see `read_bundles`):
    a profile that seeds a plugin's schedule but not its configuration is judged on what it seeds.
    """
    from django.core.exceptions import ImproperlyConfigured

    from tap_cares.exceptions import TapCaresError
    from tap_cares.receivers.registry import receiver_declaration, receiver_registry
    from tap_cares.registry import action_registry, collector_registry, emitter_registry
    from tap_cares.run_configuration import check_declaration

    plugins = list(plugins)
    if registered is not None:
        registered = set(registered)  # read once: a caller may pass a one-shot iterable
    keys = (
        set(registered)
        if registered is not None
        else set(collector_registry.keys())
        | set(emitter_registry.keys())
        | set(action_registry.keys())
        | set(receiver_registry.keys())
    )
    # An endpoint is checked against the registry of the kind it names: a key registered only as a
    # collector does not make an `action` endpoint resolve. A caller that passes `registered` gives
    # one flat set, and is checked against that.
    kind_keys: dict[str, set[str]] = (
        {kind: set(registered) for kind in _REGISTRY_FIELD}
        if registered is not None
        else {
            "collector": set(collector_registry.keys()),
            "emitter": set(emitter_registry.keys()),
            "action": set(action_registry.keys()),
            "receiver": set(receiver_registry.keys()),
        }
    )
    slugs = {c.manifest.slug for c in plugins if getattr(c, "manifest", None) is not None}
    # Judged for seeds (-2): only the components these plugins register. A profile that seeds one
    # plugin is not blamed for another's.
    owned = {k for k in keys if k.split(":", 1)[0] in slugs}
    picture = read_bundles(plugins, bundles)
    problems: list[str] = []
    for config_id, arming, where in picture.armed:
        problems.append(
            f"{where}: seeded configuration {config_id} carries arming field(s) {', '.join(arming)}; seeding never "
            "arms, an operator arms with arm_emitter (req-tap-cares-runconfig-emitter-arming-3)"
        )
    for config_id, fields, where in picture.activated:
        problems.append(
            f"{where}: seeded configuration {config_id} carries activation field(s) {', '.join(fields)}; seeding "
            "never activates, an operator activates with activate_receiver (req-tap-cares-receiver-activation-1)"
        )

    seeded_for: dict[tuple[str, str], list[str]] = {}  # (kind, registry key) -> config ids its seeds configure
    emitter_configs: set[str] = set()  # seeded configurations that CONFIGURE an emitter
    receiver_configs: set[str] = set()  # seeded configurations that CONFIGURE a receiver
    target_of: dict[str, str] = {}
    for config_id, endpoint, where in picture.configures:
        key = None
        kind = endpoint.get("entity_type") if isinstance(endpoint, dict) else None
        if kind in _REGISTRY_FIELD:
            key = (endpoint.get("key") or {}).get(_REGISTRY_FIELD[kind])
        if not key:
            problems.append(
                f"{where}: a seeded CONFIGURES edge names its component by {endpoint!r}; it must name it by natural "
                'key, {"entity_type": "collector", "key": {"collector_registry": "<scope>:<key>"}}, '
                '{"entity_type": "emitter", "key": {"emitter_registry": "<scope>:<key>"}}, '
                '{"entity_type": "action", "key": {"action_registry": "<scope>:<key>"}} or '
                '{"entity_type": "receiver", "key": {"receiver_registry": "<scope>:<key>"}} '
                "(req-tap-cares-runconfig-seed-guard-5, req-tap-cares-action-node-3)"
            )
            continue
        if key not in kind_keys[str(kind)]:
            other = sorted(k for k, held in kind_keys.items() if k != kind and key in held)
            also = f"; it is registered as {' and '.join(other)}" if other else ""
            problems.append(
                f"{where}: CONFIGURES names {kind} {key!r}, which no installed plugin registers as a {kind}{also} "
                "(req-tap-cares-runconfig-seed-guard-5)"
            )
            continue
        seeded_for.setdefault((str(kind), key), []).append(config_id)
        target_of[config_id] = key
        if kind == "emitter":
            emitter_configs.add(config_id)
        elif kind == "receiver":
            receiver_configs.add(config_id)

    # Each kind is judged from its own registry and the seeds that name that kind: a key is never
    # read from another kind's registry. A key no registry in this process holds (one passed in
    # `registered`) has no declaration to read and is not judged.
    for key in sorted(owned):
        for kind, registry in (
            ("collector", collector_registry),
            ("emitter", emitter_registry),
            ("action", action_registry),
            ("receiver", receiver_registry),
        ):
            if key not in registry.keys():
                continue
            try:
                entry: Any = registry.get(key)
                # A receiver's registry holds its registration; its class is the declaration's.
                declaration = receiver_declaration(entry.cls) if kind == "receiver" else check_declaration(entry)
            except (ImproperlyConfigured, LookupError, TapCaresError):
                continue  # undeclared or unreadable: registration's rule, enforced in the release PR
            seeded = seeded_for.get((kind, key), [])
            if declaration.configurable and seeded:
                problems.append(
                    f"{key} is configurable, and plugin bundles seed {len(seeded)} configuration(s) for it "
                    f"({', '.join(seeded)}); a configurable component's configurations are an operator's "
                    "(req-tap-cares-runconfig-seed-guard-2)"
                )
            if not declaration.configurable:
                fixed = [c for c in seeded if picture.configurations.get(c, ("", ""))[0] == "not_configurable"]
                if len(fixed) != 1 or len(seeded) != 1:
                    problems.append(
                        f"{key} is NOT_CONFIGURABLE and its plugin must seed exactly one not_configurable "
                        f"configuration for it; the bundles seed {len(seeded)} ({', '.join(seeded) or 'none'}) "
                        "(req-tap-cares-runconfig-seed-guard-2)"
                    )

    known = set(picture.configurations) | {str(c) for c in profile_configurations}
    for target, where in picture.schedule_targets:
        if target not in known:
            problems.append(
                f"{where}: SCHEDULED_TARGET {target} is not a run configuration a plugin bundle seeds or a boot "
                "profile declares (req-tap-cares-runconfig-seed-guard-1)"
            )
        elif target in emitter_configs:
            problems.append(
                f"{where}: SCHEDULED_TARGET {target} is an emitter's run configuration; no plugin bundle schedules "
                "an emitter, an operator does under cares.schedule_emitters (req-tap-cares-runconfig-seed-guard-1)"
            )
        elif target in receiver_configs:
            problems.append(
                f"{where}: SCHEDULED_TARGET {target} is a receiver's run configuration; a receiver is not "
                "schedulable (req-tap-cares-receiver-shape-3)"
            )
        elif target in picture.configurations and target not in target_of:
            problems.append(
                f"{where}: SCHEDULED_TARGET {target} is a seeded configuration with no CONFIGURES edge to a "
                "registered collector or action (req-tap-cares-runconfig-seed-guard-1)"
            )
    return problems
