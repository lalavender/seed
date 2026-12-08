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
