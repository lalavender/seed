"""导出配置 JSON schema 到 schemas/。"""

import json
from pathlib import Path

from coding_agent.core.config_schemas import (
    keybindings_schema,
    models_schema,
    settings_schema,
)


def main() -> None:
    output = Path("schemas")
    output.mkdir(exist_ok=True)
    for name, schema in (
        ("settings.schema.json", settings_schema()),
        ("keybindings.schema.json", keybindings_schema()),
        ("models.schema.json", models_schema()),
    ):
        (output / name).write_text(
            json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
