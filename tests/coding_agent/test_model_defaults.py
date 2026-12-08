"""provider 标识与默认模型的键必须一致。"""

from coding_agent.core.model_access import BUILT_IN_PROVIDER_DISPLAY_NAMES
from coding_agent.core.model_resolution import default_model_per_provider


def test_azure_uses_the_registered_provider_id() -> None:
    assert default_model_per_provider["azure"] == "gpt-6.2-sol"
    assert "azure-openai-responses" not in default_model_per_provider
    assert BUILT_IN_PROVIDER_DISPLAY_NAMES["azure"] == "Azure OpenAI"


def test_updated_defaults_are_present() -> None:
    assert default_model_per_provider["openai"] == "gpt-6.2-sol"
    assert default_model_per_provider["openai-codex"] == "gpt-6.2-sol"
    assert default_model_per_provider["ant-ling"] == "Ling-3.1-flash"
    assert default_model_per_provider["mistral"] == "mistral-medium-latest"
