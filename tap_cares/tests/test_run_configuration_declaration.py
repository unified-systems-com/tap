"""Run-configuration declarations, the form-safe subset, migration and the author helpers.

Pure-Python tests: no database. Spec: tap_cares/specs/spec-tap-cares-run-configuration.md.
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from tap_cares.run_configuration import (
    CONFIGURABLE,
    NOT_CONFIGURABLE,
    NOT_CONFIGURABLE_VALUE,
    ConfigurationDeclarationError,
    SettingsInvalidError,
    assert_config_schema,
    assert_migrates,
    check_declaration,
    form_safe_violations,
    migrate_settings,
    validation_errors,
)

SCHEMA: dict[str, Any] = {
    "$id": "https://example.test/sample/v1",
    "type": "object",
    "additionalProperties": False,
    "required": ["regions"],
    "properties": {
        "regions": {"type": "array", "items": {"type": "string"}, "order": 1},
        "note": {"type": "string", "multiline": True},
    },
}


class _Overlap:
    OVERLAP_WITHIN_CONFIGURATION: ClassVar[bool] = False
    OVERLAP_ACROSS_CONFIGURATIONS: ClassVar[bool] = True


class Configurable(_Overlap):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 1


class NotConfigurable(_Overlap):
    RUN_CONFIGURATION = NOT_CONFIGURABLE


def _refused(cls: type, *fragments: str) -> str:
    with pytest.raises(ConfigurationDeclarationError) as info:
        check_declaration(cls)
    message = str(info.value)
    for fragment in fragments:
        assert fragment in message, message
    return message


# req-tap-cares-runconfig-schema-4


@pytest.mark.parametrize("cls", [Configurable, NotConfigurable])
def test_one_declaration_accepted(cls: type) -> None:
    decl = check_declaration(cls)
    assert decl.configurability == (CONFIGURABLE if cls is Configurable else NOT_CONFIGURABLE_VALUE)


def test_neither_refused_naming_both_choices() -> None:
    class Neither(_Overlap):
        pass

    _refused(Neither, "declares neither", "CONFIG_SCHEMA", "NOT_CONFIGURABLE")


def test_both_refused_naming_both_choices() -> None:
    class Both(Configurable):
        RUN_CONFIGURATION = NOT_CONFIGURABLE

    _refused(Both, "declares both", "CONFIG_SCHEMA", "NOT_CONFIGURABLE")


@pytest.mark.parametrize("marker", [False, None, True, "not_configurable"])
def test_marker_is_only_the_named_constant(marker: Any) -> None:
    cls = type("Marked", (_Overlap,), {"RUN_CONFIGURATION": marker})
    _refused(cls, "only value is tap_cares.NOT_CONFIGURABLE")


# req-tap-cares-runconfig-schema-1


def test_schema_without_version_refused() -> None:
    cls = type("NoVersion", (_Overlap,), {"CONFIG_SCHEMA": SCHEMA})
    _refused(cls, "without CONFIG_SCHEMA_VERSION")


def test_version_without_schema_refused() -> None:
    cls = type("NoSchema", (_Overlap,), {"CONFIG_SCHEMA_VERSION": 1})
    _refused(cls, "without CONFIG_SCHEMA")


@pytest.mark.parametrize("version", [0, -1, "1", 1.0, True])
def test_version_must_be_positive_int(version: Any) -> None:
    cls = type("BadVersion", (_Overlap,), {"CONFIG_SCHEMA": SCHEMA, "CONFIG_SCHEMA_VERSION": version})
    _refused(cls, "integer of 1 or more")


def test_schema_needs_id_and_object_type() -> None:
    schema = {"type": "array"}
    cls = type("BadSchema", (_Overlap,), {"CONFIG_SCHEMA": schema, "CONFIG_SCHEMA_VERSION": 1})
    _refused(cls, '"$id"', '"object"')


def test_invalid_json_schema_refused() -> None:
    schema = {**SCHEMA, "properties": {"x": {"type": "not-a-type"}}}
    cls = type("Invalid", (_Overlap,), {"CONFIG_SCHEMA": schema, "CONFIG_SCHEMA_VERSION": 1})
    _refused(cls, "not a valid JSON Schema")


# req-tap-cares-runconfig-schema-2 and -3


@pytest.mark.parametrize(
    "fragment",
    [
        {"anyOf": [{"type": "string"}]},
        {"allOf": [{"type": "string"}]},
        {"not": {"type": "string"}},
        {"if": {"type": "string"}, "then": {"type": "string"}, "else": {"type": "string"}},
        {"type": "object", "patternProperties": {"^a": {"type": "string"}}},
        {"type": "array", "prefixItems": [{"type": "string"}]},
        {"type": "object", "dependentRequired": {"a": ["b"]}},
        {"type": "object", "dependentSchemas": {"a": {"required": ["b"]}}},
    ],
)
def test_forbidden_keyword_refused_nested(fragment: dict[str, Any]) -> None:
    schema = {**SCHEMA, "properties": {"outer": {"type": "object", "properties": {"inner": fragment}}}}
    problems = form_safe_violations(schema)
    assert problems and all("outside the form-safe subset" in p for p in problems)
    assert any("$.properties.outer.properties.inner" in p for p in problems)


def _choice(kind: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "required": ["kind"],
        "properties": {"kind": {"const": kind}, **(extra or {})},
    }


def test_const_discriminated_one_of_accepted_with_hints() -> None:
    schema = {
        **SCHEMA,
        "properties": {
            "scope": {"oneOf": [_choice("tags", {"tag_ids": {"type": "array"}}), _choice("groups")], "order": 2},
        },
    }
    assert form_safe_violations(schema) == []


@pytest.mark.parametrize(
    "options",
    [
        [{"type": "string"}, {"type": "integer"}],  # not objects
        [
            _choice("a"),
            {"type": "object", "properties": {"other": {"const": "b"}}, "required": ["other"]},
        ],  # no shared const
        [_choice("same"), _choice("same")],  # consts do not discriminate
        [_choice("only")],  # not a choice
    ],
)
def test_undiscriminated_one_of_refused(options: list[Any]) -> None:
    schema = {**SCHEMA, "properties": {"scope": {"oneOf": options}}}
    assert any("oneOf" in p for p in form_safe_violations(schema))


@pytest.mark.parametrize("secret", [{"type": "string", "writeOnly": True}, {"type": "string", "format": "password"}])
def test_secret_typed_field_refused(secret: dict[str, Any]) -> None:
    cls = type(
        "Secret",
        (_Overlap,),
        {"CONFIG_SCHEMA": {**SCHEMA, "properties": {"token": secret}}, "CONFIG_SCHEMA_VERSION": 1},
    )
    _refused(cls, "a secret is never in a configuration")


# req-tap-cares-runconfig-concurrency-1


@pytest.mark.parametrize("missing", ["OVERLAP_WITHIN_CONFIGURATION", "OVERLAP_ACROSS_CONFIGURATIONS"])
def test_overlap_booleans_required(missing: str) -> None:
    attrs = {
        "RUN_CONFIGURATION": NOT_CONFIGURABLE,
        "OVERLAP_WITHIN_CONFIGURATION": False,
        "OVERLAP_ACROSS_CONFIGURATIONS": False,
    }
    del attrs[missing]
    _refused(type("NoOverlap", (), attrs), missing, "nothing defaults it")


def test_overlap_must_be_bool_not_truthy() -> None:
    cls = type(
        "Truthy",
        (),
        {
            "RUN_CONFIGURATION": NOT_CONFIGURABLE,
            "OVERLAP_WITHIN_CONFIGURATION": 1,
            "OVERLAP_ACROSS_CONFIGURATIONS": False,
        },
    )
    _refused(cls, "must be True or False")


# req-tap-cares-runconfig-schema-migration-6


def _v3(steps: dict[int, Any]) -> type:
    return type("V3", (_Overlap,), {"CONFIG_SCHEMA": SCHEMA, "CONFIG_SCHEMA_VERSION": 3, "CONFIG_MIGRATIONS": steps})


def test_gapped_chain_refused_naming_the_step() -> None:
    _refused(_v3({2: lambda s: s}), "no step 2->3")


def test_full_chain_accepted() -> None:
    assert check_declaration(_v3({2: lambda s: s, 3: lambda s: s})).schema_version == 3


def test_step_outside_range_refused() -> None:
    _refused(_v3({2: lambda s: s, 3: lambda s: s, 4: lambda s: s}), "CONFIG_MIGRATIONS[4] is outside 2..3")


def test_migrations_on_not_configurable_refused() -> None:
    class Odd(NotConfigurable):
        CONFIG_MIGRATIONS: ClassVar[dict[int, Any]] = {}

    _refused(Odd, "CONFIG_MIGRATIONS is declared on a NOT_CONFIGURABLE class")


# Validation and migration (req-tap-cares-runconfig-validation, -schema-migration)


def test_validation_errors_name_each_field() -> None:
    decl = check_declaration(Configurable)
    errors = validation_errors(decl, {"regions": [1], "extra": True})
    paths = {p for p, _ in errors}
    assert "regions.0" in paths
    assert "" in paths  # additionalProperties is reported at the root


def test_not_configurable_accepts_only_empty() -> None:
    decl = check_declaration(NotConfigurable)
    assert validation_errors(decl, {}) == []
    assert validation_errors(decl, {"a": 1})


def _renamed_region(settings: dict[str, Any]) -> dict[str, Any]:
    settings["regions"] = [settings.pop("region")]
    return settings


class V2(_Overlap):
    CONFIG_SCHEMA: ClassVar[dict[str, Any]] = SCHEMA
    CONFIG_SCHEMA_VERSION: ClassVar[int] = 2
    CONFIG_MIGRATIONS: ClassVar[dict[int, Any]] = {2: _renamed_region}


def test_migration_applies_steps_and_does_not_mutate_input() -> None:
    original = {"region": "us-east-1"}
    migrated = migrate_settings(check_declaration(V2), original, 1)
    assert migrated == {"regions": ["us-east-1"]}
    assert original == {"region": "us-east-1"}


def test_migration_that_raises_is_unmigratable() -> None:
    with pytest.raises(SettingsInvalidError, match="raised KeyError"):
        migrate_settings(check_declaration(V2), {"nope": 1}, 1)


def test_migrated_result_failing_schema_is_invalid_never_stripped() -> None:
    with pytest.raises(SettingsInvalidError) as info:
        migrate_settings(check_declaration(V2), {"region": "x", "unknown": 1}, 1)
    assert info.value.errors


def test_newer_than_code_is_invalid() -> None:
    with pytest.raises(SettingsInvalidError, match="newer than the code"):
        migrate_settings(check_declaration(V2), {"regions": []}, 3)


# Author helpers (req-tap-cares-runconfig-schema-migration-8)


def test_assert_config_schema_fails_like_registration() -> None:
    class Neither(_Overlap):
        pass

    with pytest.raises(AssertionError, match="declares neither"):
        assert_config_schema(Neither)
    assert assert_config_schema(Configurable).configurable


def test_assert_migrates_passes_and_fails() -> None:
    assert_migrates(V2, {"region": "a"}, {"regions": ["a"]})
    with pytest.raises(AssertionError, match="!= expected"):
        assert_migrates(V2, {"region": "a"}, {"regions": ["b"]})
    with pytest.raises(AssertionError, match="fail the current schema"):
        assert_migrates(V2, {"region": "a", "bad": 1}, {"regions": ["a"], "bad": 1})


def test_not_configurable_constant_is_a_singleton() -> None:
    import pickle

    assert repr(NOT_CONFIGURABLE) == "NOT_CONFIGURABLE"
    # nosemgrep — round-trips an in-process sentinel; no untrusted bytes are unpickled
    assert pickle.loads(pickle.dumps(NOT_CONFIGURABLE, protocol=pickle.HIGHEST_PROTOCOL)) is NOT_CONFIGURABLE  # nosemgrep
