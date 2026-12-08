"""配置 schema 骨架。"""

from coding_agent.core.config_schemas import (
    keybindings_schema,
    models_schema,
    settings_schema,
)


def test_schemas_are_json_serializable_objects() -> None:
    for schema in (settings_schema(), keybindings_schema(), models_schema()):
        assert schema["$schema"].startswith("https://json-schema.org/")
        assert schema["$id"].startswith("https://seed.dev/schemas/")
        assert schema["type"] == "object"


def test_settings_schema_covers_quiet_startup_header() -> None:
    properties = settings_schema()["properties"]
    assert properties["quietStartup"]["oneOf"][1] == {"const": "header"}


def test_settings_schema_rejects_invalid_quiet_startup() -> None:
    from coding_agent.core.config_schemas import validate_settings_schema

    errors = validate_settings_schema({"quietStartup": "nope"})

    assert errors


def test_settings_schema_accepts_valid_values() -> None:
    from coding_agent.core.config_schemas import validate_settings_schema

    assert (
        validate_settings_schema(
            {"quietStartup": "header", "defaultTools": ["read", "+grep"]}
        )
        == []
    )
