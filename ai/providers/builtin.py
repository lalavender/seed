"""内置 provider 的声明式注册表.

协议实现与鉴权差异集中在这里；模型目录统一由 :mod:`ai.utils.model_support`
从 ``data/*.json`` 惰性加载。Radius 因有动态目录和自定义工厂，单独保留。
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import TYPE_CHECKING, Any, cast

from ..auth.helpers import LazyOAuthInput, env_api_key_auth, lazy_o_auth
from ..auth.oauth.load import (
    load_anthropic_o_auth,
    load_git_hub_copilot_o_auth,
    load_kimi_coding_o_auth,
    load_meta_o_auth,
    load_open_ai_chat_gpto_auth,
    load_open_ai_codex_o_auth,
    load_open_router_o_auth,
    load_xai_o_auth,
)
from ..auth.types import (
    Credential,
    OAuthAuth,
    ProviderAuth,
)
from ..types import (
    Api,
    Model,
    ModelType,
    ProviderClassifier,
    ProviderImages,
    ProviderStreams,
)
from ..utils.model_support import load_provider_models
from .amazon_bedrock import bedrock_auth
from .anthropic import anthropic_api_key_auth
from .cloudflare_auth import cloudflare_ai_gateway_auth, cloudflare_workers_ai_auth
from .github_copilot import filter_copilot_models
from .google_vertex import vertex_auth

if TYPE_CHECKING:
    from ..model.registry import Provider

type OAuthLoader = Callable[[], Awaitable[OAuthAuth]]
type ProviderFactoryInput = Callable[[], ProviderAuth] | None
type ProviderApi = ProviderStreams | dict[str, ProviderStreams]
type ApiLoader = Callable[[], ProviderApi]
type ImagesLoader = Callable[[], dict[str, ProviderImages]]
type ClassifiersLoader = Callable[[], dict[str, ProviderClassifier]]


def _module(name: str) -> Any:
    """按需导入 ``ai.api.<name>``；调用发生在构造 provider 时."""
    return import_module(f"ai.api.{name}")


def _api(name: str) -> ApiLoader:
    def load() -> ProviderStreams:
        return cast("ProviderStreams", _module(name))

    return load


def _api_map(entries: dict[str, str], wrap: tuple[str, str] | None = None) -> ApiLoader:
    def load() -> dict[str, ProviderStreams]:
        streams = {
            api: cast("ProviderStreams", _module(module))
            for api, module in entries.items()
        }
        if wrap is None:
            return streams
        module_name, function_name = wrap
        wrapper = getattr(import_module(module_name, __package__), function_name)
        return {api: wrapper(stream) for api, stream in streams.items()}

    return load


def _classifiers(
    entries: dict[str, str], wrap: tuple[str, str] | None = None
) -> ClassifiersLoader:
    def load() -> dict[str, ProviderClassifier]:
        classifiers = {
            api: cast("ProviderClassifier", _module(module))
            for api, module in entries.items()
        }
        if wrap is None:
            return classifiers
        module_name, function_name = wrap
        wrapper = getattr(import_module(module_name, __package__), function_name)
        return {
            api: cast("ProviderClassifier", wrapper(classifier))
            for api, classifier in classifiers.items()
        }

    return load


def _images(entries: dict[str, str]) -> ImagesLoader:
    def load() -> dict[str, ProviderImages]:
        return {
            api: cast("ProviderImages", _module(module))
            for api, module in entries.items()
        }

    return load


@dataclass(frozen=True)
class OAuthSpec:
    """声明式 OAuth 登录配置."""

    name: str
    load: OAuthLoader
    is_subscription: bool = False
    login_label: str | None = None


@dataclass(frozen=True)
class ProviderSpec:
    """一个内置 provider 的元数据、鉴权、模型类型和协议实现."""

    id: str
    name: str
    api_key: tuple[str, tuple[str, ...]] | None = None
    base_url: str | None = None
    model_types: tuple[ModelType, ...] = ("chat",)
    api: ApiLoader | None = None
    oauth: OAuthSpec | None = None
    auth_factory: ProviderFactoryInput = None
    images: ImagesLoader | None = None
    classifiers: ClassifiersLoader | None = None
    filter_models: (
        Callable[[Sequence[Model[Api]], Credential | None], Sequence[Model[Api]]] | None
    ) = None


_ANTHROPIC_OAUTH = OAuthSpec(
    "Anthropic (Claude Pro/Max)",
    load_anthropic_o_auth,
    is_subscription=True,
)
_GITHUB_COPILOT_OAUTH = OAuthSpec(
    "GitHub Copilot", load_git_hub_copilot_o_auth, is_subscription=True
)
_KIMI_OAUTH = OAuthSpec(
    "Kimi Code (subscription)",
    load_kimi_coding_o_auth,
    is_subscription=True,
    login_label="Sign in with Kimi Code",
)
_META_OAUTH = OAuthSpec(
    "Meta (Muse subscription)",
    load_meta_o_auth,
    is_subscription=True,
    login_label="Sign in with Meta",
)
_OPENAI_OAUTH = OAuthSpec(
    "OpenAI (ChatGPT subscription)",
    load_open_ai_chat_gpto_auth,
    is_subscription=True,
    login_label="Sign in with ChatGPT",
)
_OPENAI_CODEX_OAUTH = OAuthSpec(
    "OpenAI (ChatGPT Plus/Pro)", load_open_ai_codex_o_auth, is_subscription=True
)
_OPENROUTER_OAUTH = OAuthSpec(
    "OpenRouter OAuth",
    load_open_router_o_auth,
    login_label="Sign in with OpenRouter",
)
_XAI_OAUTH = OAuthSpec(
    "xAI (Grok/X subscription)",
    load_xai_o_auth,
    is_subscription=True,
    login_label="Sign in with SuperGrok or X Premium",
)


def _anthropic_auth() -> ProviderAuth:
    return ProviderAuth(
        api_key=anthropic_api_key_auth(),
        oauth=lazy_o_auth(
            {
                "name": _ANTHROPIC_OAUTH.name,
                "isSubscription": True,
                "load": _ANTHROPIC_OAUTH.load,
            }
        ),
    )


def _github_copilot_auth() -> ProviderAuth:
    return ProviderAuth(
        api_key=env_api_key_auth("GitHub Copilot token", ["COPILOT_GITHUB_TOKEN"]),
        oauth=lazy_o_auth(
            {
                "name": _GITHUB_COPILOT_OAUTH.name,
                "isSubscription": True,
                "load": _GITHUB_COPILOT_OAUTH.load,
            }
        ),
    )


def _cloudflare_ai_gateway_auth() -> ProviderAuth:
    return ProviderAuth(api_key=cloudflare_ai_gateway_auth())


def _cloudflare_workers_ai_auth() -> ProviderAuth:
    return ProviderAuth(api_key=cloudflare_workers_ai_auth())


def _bedrock_auth() -> ProviderAuth:
    return ProviderAuth(api_key=bedrock_auth())


def _vertex_auth() -> ProviderAuth:
    return ProviderAuth(api_key=vertex_auth())


_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec(
        id="amazon-bedrock",
        name="Amazon Bedrock",
        api=_api("bedrock"),
        auth_factory=_bedrock_auth,
    ),
    ProviderSpec(
        id="ant-ling",
        name="Ant Ling",
        base_url="https://api.ant-ling.com/v1",
        api_key=("Ant Ling API key", ("ANT_LING_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="anthropic",
        name="Anthropic",
        base_url="https://api.anthropic.com",
        api=_api("anthropic"),
        auth_factory=_anthropic_auth,
    ),
    ProviderSpec(
        id="azure",
        name="Azure OpenAI",
        api_key=("Azure OpenAI API key", ("AZURE_OPENAI_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="baseten",
        name="Baseten",
        base_url="https://inference.baseten.co/v1",
        api_key=("Baseten API key", ("BASETEN_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="cerebras",
        name="Cerebras",
        base_url="https://api.cerebras.ai/v1",
        api_key=("Cerebras API key", ("CEREBRAS_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="cloudflare-ai-gateway",
        name="Cloudflare AI Gateway",
        model_types=("chat",),
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "openai-completions": "openai",
                "openai-responses": "openai",
            },
            wrap=(".cloudflare_stream", "cloudflare_streams"),
        ),
        auth_factory=_cloudflare_ai_gateway_auth,
    ),
    ProviderSpec(
        id="cloudflare-workers-ai",
        name="Cloudflare Workers AI",
        model_types=("chat", "classifier"),
        api=_api_map(
            {"openai-completions": "openai"},
            wrap=(".cloudflare_stream", "cloudflare_streams"),
        ),
        classifiers=_classifiers(
            {"cloudflare-workers-ai-system-one": "classifier"},
            wrap=(".cloudflare_stream", "cloudflare_classifier"),
        ),
        auth_factory=_cloudflare_workers_ai_auth,
    ),
    ProviderSpec(
        id="deepseek",
        name="DeepSeek",
        base_url="https://api.deepseek.com",
        api_key=("DeepSeek API key", ("DEEPSEEK_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="fireworks",
        name="Fireworks",
        base_url="https://api.fireworks.ai/inference",
        api_key=("Fireworks API key", ("FIREWORKS_API_KEY",)),
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "openai-completions": "openai",
            }
        ),
    ),
    ProviderSpec(
        id="github-copilot",
        name="GitHub Copilot",
        base_url="https://api.individual.githubcopilot.com",
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "openai-completions": "openai",
                "openai-responses": "openai",
            }
        ),
        filter_models=filter_copilot_models,
        auth_factory=_github_copilot_auth,
    ),
    ProviderSpec(
        id="google",
        name="Google",
        base_url="https://generativelanguage.googleapis.com/v1beta",
        api_key=("Gemini API key", ("GEMINI_API_KEY",)),
        api=_api("google"),
    ),
    ProviderSpec(
        id="google-vertex",
        name="Google Vertex AI",
        api=_api("google"),
        auth_factory=_vertex_auth,
    ),
    ProviderSpec(
        id="groq",
        name="Groq",
        base_url="https://api.groq.com/openai/v1",
        api_key=("Groq API key", ("GROQ_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="huggingface",
        name="Hugging Face",
        base_url="https://router.huggingface.co/v1",
        api_key=("Hugging Face token", ("HF_TOKEN",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="kimi-coding",
        name="Kimi For Coding",
        base_url="https://api.kimi.com/coding",
        api_key=("Kimi API key", ("KIMI_API_KEY",)),
        api=_api("anthropic"),
        oauth=_KIMI_OAUTH,
    ),
    ProviderSpec(
        id="meta",
        name="Meta",
        base_url="https://api.meta.ai/v1",
        api_key=("Meta Model API key", ("META_API_KEY",)),
        api=_api("openai"),
        oauth=_META_OAUTH,
    ),
    ProviderSpec(
        id="minimax",
        name="MiniMax",
        base_url="https://api.minimax.io/anthropic",
        api_key=("MiniMax API key", ("MINIMAX_API_KEY",)),
        api=_api("anthropic"),
    ),
    ProviderSpec(
        id="minimax-cn",
        name="MiniMax CN",
        base_url="https://api.minimaxi.com/anthropic",
        api_key=("MiniMax CN API key", ("MINIMAX_CN_API_KEY",)),
        api=_api("anthropic"),
    ),
    ProviderSpec(
        id="mistral",
        name="Mistral",
        base_url="https://api.mistral.ai",
        api_key=("Mistral API key", ("MISTRAL_API_KEY",)),
        api=_api("mistral"),
    ),
    ProviderSpec(
        id="moonshotai",
        name="Moonshot AI",
        base_url="https://api.moonshot.ai/v1",
        api_key=("Moonshot AI API key", ("MOONSHOT_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="moonshotai-cn",
        name="Moonshot AI CN",
        base_url="https://api.moonshot.cn/v1",
        api_key=("Moonshot AI API key", ("MOONSHOT_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="nvidia",
        name="NVIDIA",
        base_url="https://integrate.api.nvidia.com/v1",
        api_key=("NVIDIA API key", ("NVIDIA_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="openai",
        name="OpenAI",
        base_url="https://api.openai.com/v1",
        api_key=("OpenAI API key", ("OPENAI_API_KEY",)),
        api=_api("openai"),
        oauth=_OPENAI_OAUTH,
    ),
    ProviderSpec(
        id="openai-codex",
        name="OpenAI Codex (legacy)",
        base_url="https://chatgpt.com/backend-api",
        api=_api("openai"),
        oauth=_OPENAI_CODEX_OAUTH,
    ),
    ProviderSpec(
        id="opencode",
        name="OpenCode Zen",
        model_types=("chat", "classifier"),
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "google-generative-ai": "google",
                "openai-completions": "openai",
                "openai-responses": "openai",
            },
            wrap=(".opencode_headers", "with_open_code_session_header"),
        ),
        api_key=("OpenCode API key", ("OPENCODE_API_KEY",)),
        classifiers=_classifiers({"typesafe-system-one": "classifier"}),
    ),
    ProviderSpec(
        id="opencode-go",
        name="OpenCode Go",
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "openai-completions": "openai",
                "openai-responses": "openai",
            },
            wrap=(".opencode_headers", "with_open_code_session_header"),
        ),
        api_key=("OpenCode API key", ("OPENCODE_API_KEY",)),
    ),
    ProviderSpec(
        id="openrouter",
        name="OpenRouter",
        base_url="https://openrouter.ai/api/v1",
        model_types=("chat", "image", "classifier"),
        api=_api_map(
            {
                "anthropic-messages": "anthropic",
                "openai-completions": "openai",
            }
        ),
        api_key=("OpenRouter API key", ("OPENROUTER_API_KEY",)),
        images=_images({"openrouter-images": "image"}),
        classifiers=_classifiers({"typesafe-system-one": "classifier"}),
        oauth=_OPENROUTER_OAUTH,
    ),
    ProviderSpec(
        id="qwen-token-plan",
        name="Qwen Token Plan",
        base_url=(
            "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
        ),
        api_key=("Qwen Token Plan API key", ("QWEN_TOKEN_PLAN_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="qwen-token-plan-cn",
        name="Qwen Token Plan CN",
        base_url=("https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"),
        api_key=(
            "Qwen Token Plan CN API key",
            ("QWEN_TOKEN_PLAN_CN_API_KEY",),
        ),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="qwen-token-plan-individual",
        name="Qwen Token Plan Individual",
        base_url=(
            "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
        ),
        api_key=(
            "Qwen Token Plan Individual API key",
            ("QWEN_TOKEN_PLAN_API_KEY",),
        ),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="together",
        name="Together",
        base_url="https://api.together.ai/v1",
        api_key=("Together API key", ("TOGETHER_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="typesafe",
        name="TypeSafe",
        model_types=("classifier",),
        api_key=("TypeSafe API key", ("TYPESAFE_API_KEY",)),
        classifiers=_classifiers({"typesafe-system-one": "classifier"}),
    ),
    ProviderSpec(
        id="vercel-ai-gateway",
        name="Vercel AI Gateway",
        base_url="https://ai-gateway.vercel.sh",
        model_types=("chat", "classifier"),
        api=_api("anthropic"),
        api_key=("Vercel AI Gateway API key", ("AI_GATEWAY_API_KEY",)),
        classifiers=_classifiers({"typesafe-system-one": "classifier"}),
    ),
    ProviderSpec(
        id="xai",
        name="xAI",
        base_url="https://api.x.ai/v1",
        api_key=("xAI API key", ("XAI_API_KEY",)),
        api=_api("openai"),
        oauth=_XAI_OAUTH,
    ),
    ProviderSpec(
        id="xiaomi",
        name="Xiaomi",
        base_url="https://api.xiaomimimo.com/v1",
        api_key=("Xiaomi API key", ("XIAOMI_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="xiaomi-token-plan-ams",
        name="Xiaomi Token Plan AMS",
        base_url="https://token-plan-ams.xiaomimimo.com/v1",
        api_key=(
            "Xiaomi Token Plan AMS API key",
            ("XIAOMI_TOKEN_PLAN_AMS_API_KEY",),
        ),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="xiaomi-token-plan-cn",
        name="Xiaomi Token Plan CN",
        base_url="https://token-plan-cn.xiaomimimo.com/v1",
        api_key=(
            "Xiaomi Token Plan CN API key",
            ("XIAOMI_TOKEN_PLAN_CN_API_KEY",),
        ),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="xiaomi-token-plan-sgp",
        name="Xiaomi Token Plan SGP",
        base_url="https://token-plan-sgp.xiaomimimo.com/v1",
        api_key=(
            "Xiaomi Token Plan SGP API key",
            ("XIAOMI_TOKEN_PLAN_SGP_API_KEY",),
        ),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="zai",
        name="Z.AI",
        base_url="https://api.z.ai/api/coding/paas/v4",
        api_key=("Z.AI API key", ("ZAI_API_KEY",)),
        api=_api("openai"),
    ),
    ProviderSpec(
        id="zai-coding-cn",
        name="Z.AI Coding CN",
        base_url="https://open.bigmodel.cn/api/coding/paas/v4",
        api_key=("Z.AI Coding CN API key", ("ZAI_CODING_CN_API_KEY",)),
        api=_api("openai"),
    ),
)

_SPECS_BY_ID: dict[str, ProviderSpec] = {spec.id: spec for spec in _SPECS}

BUILTIN_PROVIDER_IDS: tuple[str, ...] = (
    *[spec.id for spec in _SPECS[:31]],
    "radius",
    *[spec.id for spec in _SPECS[31:]],
)


def _auth_for(spec: ProviderSpec) -> ProviderAuth:
    if spec.auth_factory is not None:
        return spec.auth_factory()
    api_key = (
        env_api_key_auth(spec.api_key[0], spec.api_key[1])
        if spec.api_key is not None
        else None
    )
    oauth: OAuthAuth | None = None
    if spec.oauth is not None:
        oauth_input: LazyOAuthInput = {
            "name": spec.oauth.name,
            "isSubscription": spec.oauth.is_subscription,
            "load": spec.oauth.load,
        }
        if spec.oauth.login_label is not None:
            oauth_input["loginLabel"] = spec.oauth.login_label
        oauth = lazy_o_auth(oauth_input)
    return ProviderAuth(api_key=api_key, oauth=oauth)


def _models_for(spec: ProviderSpec) -> list[Any]:
    catalog = load_provider_models(spec.id)
    selected = {
        "chat": catalog.chat,
        "image": catalog.image,
        "classifier": catalog.classifier,
    }
    return [
        model
        for model_type in spec.model_types
        for model in selected[model_type].values()
    ]


def build_provider(spec: ProviderSpec) -> Provider:
    """按声明构造 provider；模型目录按需加载."""
    # 延迟到构造时导入，避免 ``import ai.providers.all`` 加载 asyncio 与鉴权栈。
    from ..model.registry import CreateProviderOptions, create_provider

    return create_provider(
        CreateProviderOptions(
            id=spec.id,
            name=spec.name,
            base_url=spec.base_url,
            auth=_auth_for(spec),
            models=_models_for(spec),
            api=spec.api() if spec.api is not None else None,
            images=spec.images() if spec.images is not None else None,
            classifiers=spec.classifiers() if spec.classifiers is not None else None,
            filter_models=spec.filter_models,
        )
    )


def get_builtin_provider(provider_id: str) -> Provider | None:
    """按 ID 构造一个内置 provider；``radius`` 使用其动态工厂."""
    if provider_id == "radius":
        from .radius import radius_provider

        return radius_provider()
    spec = _SPECS_BY_ID.get(provider_id)
    return build_provider(spec) if spec is not None else None


def get_builtin_providers() -> list[str]:
    """按稳定顺序列出内置 provider ID."""
    return list(BUILTIN_PROVIDER_IDS)


def builtin_providers() -> list[Provider]:
    """所有内置 provider，每次重新构造."""
    providers: list[Provider] = []
    for provider_id in BUILTIN_PROVIDER_IDS:
        provider = get_builtin_provider(provider_id)
        assert provider is not None
        providers.append(provider)
    return providers
