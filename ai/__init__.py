"""ai 包的公共 API。

运行时按需导入各子模块：``import ai`` 只加载本索引，不加载适配器、
provider 目录或 jsonschema。首次访问某个导出名时再导入其定义模块并缓存。
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

from ._exports import _EXPORT_MODULES

# 静态导入只供类型检查器使用；运行时导入见 ``__getattr__``。
if TYPE_CHECKING:
    from .api.anthropic import (  # noqa: F401
        AnthropicEffort,
        AnthropicOptions,
        AnthropicThinkingDisplay,
    )
    from .api.bedrock.converse_stream import (  # noqa: F401
        BedrockOptions,
        BedrockThinkingDisplay,
    )
    from .api.google.generative_ai import (  # noqa: F401
        GoogleOptions,
    )
    from .api.google.shared import (  # noqa: F401
        GoogleApiThinkingLevel,
        ResolvedGoogleThinkingLevel,
    )
    from .api.google.vertex import (  # noqa: F401
        GoogleVertexOptions,
    )
    from .api.mistral.conversations import (  # noqa: F401
        MistralOptions,
    )
    from .api.openai.azure_responses import (  # noqa: F401
        AzureOpenAIResponsesOptions,
    )
    from .api.openai.codex_responses import (  # noqa: F401
        OpenAICodexResponsesOptions,
        OpenAICodexWebSocketDebugStats,
    )
    from .api.openai.completions import (  # noqa: F401
        OpenAICompletionsOptions,
    )
    from .api.openai.responses import (  # noqa: F401
        OpenAIResponsesOptions,
    )
    from .api.pi.messages import (  # noqa: F401
        PiMessagesEvent,
        PiMessagesOptions,
        PiMessagesRewriteImpact,
    )
    from .auth.context import (  # noqa: F401
        default_provider_auth_context,
    )
    from .auth.credential_store import (  # noqa: F401
        InMemoryCredentialStore,
    )
    from .auth.extension_oauth_types import (  # noqa: F401
        OAuthAuthInfo,
        OAuthDeviceCodeInfo,
        OAuthLoginCallbacks,
        OAuthPrompt,
        OAuthSelectOption,
        OAuthSelectPrompt,
    )
    from .auth.helpers import (  # noqa: F401
        env_api_key_auth,
        lazy_o_auth,
    )
    from .auth.types import (  # noqa: F401
        ApiKeyAuth,
        ApiKeyAuthInput,
        ApiKeyCredential,
        AuthCheck,
        AuthCheckInput,
        AuthContext,
        AuthDeviceCodeEvent,
        AuthEvent,
        AuthInfoEvent,
        AuthInteraction,
        AuthManualCodePrompt,
        AuthOperationOptions,
        AuthPrompt,
        AuthPromptOption,
        AuthResult,
        AuthSecretPrompt,
        AuthSelectPrompt,
        AuthTextPrompt,
        AuthType,
        AuthUrlEvent,
        Credential,
        CredentialInfo,
        CredentialModifier,
        CredentialStore,
        LoginOptions,
        ModelAuth,
        OAuthAuth,
        OAuthCredential,
        OAuthCredentials,
        ProviderAuth,
        ProviderAuthInteraction,
    )
    from .model.cost import (  # noqa: F401
        calculate_cost,
    )
    from .model.registry import (  # noqa: F401
        CreateModelsOptions,
        CreateProviderOptions,
        Models,
        ModelsError,
        ModelsPublication,
        ModelsRefreshOptions,
        ModelsRefreshResult,
        ModelsRequestTransforms,
        Provider,
        RefreshModelsContext,
        create_models,
        create_provider,
        get_model_type,
        has_api,
        is_model_type,
        models_are_equal,
    )
    from .model.store import (  # noqa: F401
        InMemoryModelsStore,
        ModelsStore,
        ModelsStoreEntry,
        ModelsStoreOperationOptions,
    )
    from .model.thinking import (  # noqa: F401
        clamp_thinking_level,
        get_supported_thinking_levels,
    )
    from .oauth import (  # noqa: F401
        OAuthProvider,
        OAuthProviderId,
        OAuthProviderInfo,
        OAuthProviderInterface,
    )
    from .providers.faux import (  # noqa: F401
        DEFAULT_API,
        DEFAULT_MODEL_ID,
        DEFAULT_PROVIDER,
        FauxCore,
        FauxModelDefinition,
        FauxProviderHandle,
        FauxProviderState,
        FauxResponseFactory,
        FauxResponseStep,
        RegisterFauxProviderOptions,
        create_error_message,
        faux_assistant_message,
        faux_provider,
        faux_text,
        faux_thinking,
        faux_tool_call,
        with_usage_estimate,
    )
    from .providers.schema.compat import (  # noqa: F401
        AnthropicAllowedFallbackModelSchema,
        AnthropicMessagesCompatSchema,
        BedrockCompatSchema,
        ChatTemplateKwargValueSchema,
        CompatSchemasByApi,
        MistralConversationsCompatSchema,
        OpenAICompletionsCompatSchema,
        OpenAIResponsesCompatSchema,
        OpenRouterRoutingSchema,
        ProviderCompatPropertyOverrides,
        ProviderCompatSchema,
        SessionAffinityFormatSchema,
        SystemOneCompatSchema,
        ThinkingTokenBudgetFieldSchema,
        VercelGatewayRoutingSchema,
        merge_compat_properties,
    )
    from .providers.schema.model import (  # noqa: F401
        CACHE_RETENTIONS,
        MODEL_INPUT_MODALITIES,
        MODEL_PROMPT_CACHE_RETENTIONS,
        MODEL_THINKING_LEVELS,
        THINKING_LEVELS,
        CacheRetentionSchema,
        ModelCostRatesSchema,
        ModelCostSchema,
        ModelCostTierSchema,
        ModelImageInputLimitsSchema,
        ModelImageResizeOptionsSchema,
        ModelInputLimitsSchema,
        ModelInputModalitySchema,
        ModelPromptCacheSchema,
        ModelThinkingLevelSchema,
        ThinkingLevelMapSchema,
        ThinkingLevelSchema,
    )
    from .session_resources import (  # noqa: F401
        SessionResourceCleanup,
        cleanup_session_resources,
        register_session_resource_cleanup,
    )
    from .types import (  # noqa: F401
        AbortSignal,
        AnyModel,
        Api,
        ApiOptionsMap,
        ApiStreamOptions,
        AssistantImages,
        AssistantMessage,
        AssistantMessageDiagnostic,
        AssistantMessageDoneEvent,
        AssistantMessageErrorEvent,
        AssistantMessageEvent,
        AssistantMessageStartEvent,
        BaseModel,
        ClassifierAnswer,
        ClassifierApi,
        ClassifierBoolAnswer,
        ClassifierBoolCriteria,
        ClassifierBoolQuestion,
        ClassifierChoiceAnswer,
        ClassifierChoiceQuestion,
        ClassifierContext,
        ClassifierFunction,
        ClassifierModel,
        ClassifierOptions,
        ClassifierQuestion,
        ClassifierResult,
        ClassifierScoreAnswer,
        ClassifierScoreQuestion,
        ClassifierStopReason,
        ConstrainedSamplingConfig,
        ConstrainedSamplingGrammar,
        ConstrainedSamplingJsonSchema,
        Context,
        Cost,
        DeferredCancelOptions,
        DeferredFetchOptions,
        DeferredHandle,
        DeferredWindow,
        DiagnosticErrorInfo,
        FetchFunction,
        GrammarFormat,
        GrammarVariants,
        ImageApi,
        ImageContent,
        ImageModel,
        ImagesContext,
        ImagesFunction,
        ImagesInputContent,
        ImagesOptions,
        ImagesOutputContent,
        ImagesStopReason,
        JsonObject,
        JsonValue,
        KnownApi,
        KnownClassifierApi,
        KnownImageApi,
        KnownProvider,
        Message,
        Model,
        ModelCompat,
        ModelPromptCacheRetention,
        ModelType,
        ModelTypeMap,
        NestedToolCallRecord,
        NestedToolCalls,
        ProviderClassifier,
        ProviderEnv,
        ProviderHeaders,
        ProviderId,
        ProviderImages,
        ProviderImagesOptions,
        ProviderRequestOptions,
        ProviderResponse,
        ProviderStreamOptions,
        ProviderStreams,
        SamplingParams,
        SamplingParamsByThinkingLevel,
        SimpleStreamOptions,
        StopReason,
        StreamFunction,
        StreamOptions,
        SystemMessage,
        TelemetrySpan,
        TextContent,
        TextDeltaEvent,
        TextEndEvent,
        TextSignatureV1,
        TextStartEvent,
        ThinkingBudgets,
        ThinkingContent,
        ThinkingDeltaEvent,
        ThinkingEndEvent,
        ThinkingStartEvent,
        Tool,
        ToolCall,
        ToolCallDeltaEvent,
        ToolCallEndEvent,
        ToolCallStartEvent,
        ToolChoice,
        ToolReference,
        ToolResultMessage,
        TranscriptContext,
        Transport,
        Usage,
        UserMessage,
        empty_cost,
        empty_usage,
    )
    from .utils.diagnostics import (  # noqa: F401
        append_assistant_message_diagnostic,
        create_assistant_message_diagnostic,
        extract_diagnostic_error,
        format_thrown_value,
    )
    from .utils.identity import (  # noqa: F401
        NVIDIA_NIM_HOST,
        OPENCODE_HOST,
        ClientIdentityTarget,
        format_user_agent,
        get_attribution_headers,
        get_client_version,
        get_identity_headers,
    )
    from .utils.json_parsing import (  # noqa: F401  # noqa: F401
        parse_json_with_repair,
        parse_streaming_json,
        parse_tool_call_arguments,
        repair_json,
    )
    from .utils.model_support import (  # noqa: F401
        CEREBRAS_BODYLESS_OVERFLOW_PATTERN,
        NON_OVERFLOW_PATTERNS,
        OVERFLOW_PATTERNS,
        is_context_overflow,
    )
    from .utils.streaming import (  # noqa: F401  # noqa: F401
        AssistantMessageEventStream,
        EventStream,
        create_assistant_message_event_stream,
        lazy_stream,
    )
    from .utils.text import (  # noqa: F401  # noqa: F401
        TranscriptMessages,
        TranscriptTools,
        TranscriptToolSupport,
        collapse_system_messages,
        content_text,
        create_initial_system_message,
        get_current_system_message,
        get_current_tools,
        get_declared_tools,
        get_initial_system_message,
        get_system_message_text,
        normalize_context,
        render_system_message_update,
        resolve_transcript,
        resolve_transcript_tools,
        without_initial_system_message,
    )
    from .utils.validation import (  # noqa: F401
        format_validation_path,
        get_validator,
        validate_tool_arguments,
    )


def __getattr__(name: str) -> Any:
    """按需导入并缓存公共 API 名称。"""
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module_name, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    """包含全部公共名称，而不只是已经加载的名称。"""
    return sorted({*globals(), *__all__})


# 运行时由导出映射生成，避免维护两份名称列表。
__all__ = sorted(_EXPORT_MODULES)
