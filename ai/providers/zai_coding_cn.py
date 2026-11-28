"""Z.AI Coding CN provider 定义。"""

import json
from pathlib import Path

from ..api import as_streams, openai_completions
from ..auth.helpers import env_api_key_auth
from ..auth.types import ProviderAuth
from ..model.model_catalog import (
    ModelGroups,
    flatten_chat_model_catalog,
    flatten_classifier_model_catalog,
    flatten_image_model_catalog,
)
from ..model.models import CreateProviderOptions, Provider, create_provider

_values: ModelGroups = json.loads(
    (Path(__file__).parent / "data" / "zai-coding-cn.json").read_text(encoding="utf-8")
)

ZAI_CODING_CN_MODELS = flatten_chat_model_catalog("zai-coding-cn", _values)
ZAI_CODING_CN_IMAGE_MODELS = flatten_image_model_catalog("zai-coding-cn", _values)
ZAI_CODING_CN_CLASSIFIER_MODELS = flatten_classifier_model_catalog(
    "zai-coding-cn", _values
)


def zai_coding_cn_provider() -> Provider:
    return create_provider(
        CreateProviderOptions(
            id="zai-coding-cn",
            name="Z.AI Coding CN",
            base_url="https://open.bigmodel.cn/api/coding/paas/v4",
            auth=ProviderAuth(
                api_key=env_api_key_auth(
                    "Z.AI Coding CN API key", ["ZAI_CODING_CN_API_KEY"]
                )
            ),
            models=list(ZAI_CODING_CN_MODELS.values()),
            api=as_streams(openai_completions),
        )
    )
