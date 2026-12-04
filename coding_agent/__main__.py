"""``seed`` 命令行入口。"""

import asyncio
import os
import sys
import warnings

from .app_config import APP_NAME
from .env import SEED_CODING_AGENT
from .main import main


# ── 运行流程入口 ──────────────────────────────────────────────────────
# seed 命令 → cli() → asyncio.run(main()) → 详见 coding_agent/main.py
# ──────────────────────────────────────────────────────────────────────
def cli(argv: list[str] | None = None) -> None:
    sys.argv[0] = APP_NAME
    os.environ[SEED_CODING_AGENT] = "true"
    warnings.simplefilter("ignore")
    asyncio.run(main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    cli()
