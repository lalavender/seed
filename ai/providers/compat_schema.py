"""provider 兼容性 schema 定义。"""

from typing import Any

from .model_schema import ModelCostSchema
from .schema_builders import (
    OptionalProperty,
    Properties,
    Schema,
    arr,
    bool_,
    nul,
    num,
    open_object,
    opt,
    str_,
    string_literal,
    string_record,
    union,
)


def session_affinity_format(options: dict[str, Any] | None = None) -> Schema:
    return union(
        [
            string_literal("openai"),
            string_literal("openai-nosession"),
            string_literal("openrouter"),
        ],
        options,
    )


SessionAffinityFormatSchema = session_affinity_format(
    {
        "description": "Session-affinity header format used to route related requests consistently."
    }
)


def thinking_token_budget_field(options: dict[str, Any] | None = None) -> Schema:
    return union(
        [
            string_literal("thinking_token_budget"),
            string_literal("thinking_budget"),
            string_literal("thinking_budget_tokens"),
        ],
        options,
    )


ThinkingTokenBudgetFieldSchema = thinking_token_budget_field(
    {
        "description": (
            "Top-level request field name used by OpenAI-compatible endpoints to cap reasoning "
            'tokens. "thinking_token_budget" is used by vLLM, "thinking_budget" by Qwen, '
            'DashScope, or SGLang, and "thinking_budget_tokens" by llama.cpp.'
        )
    }
)

ChatTemplateKwargValueSchema = union(
    [
        str_(),
        num(),
        bool_(),
        nul(),
        open_object(
            {
                "$var": union(
                    [
                        string_literal("thinking.enabled"),
                        string_literal("thinking.effort"),
                        string_literal("thinking.budget"),
                    ]
                ),
                "omitWhenOff": opt(bool_()),
            }
        ),
    ]
)


def percentile_cutoffs(metric: str) -> Schema:
    return open_object(
        {
            "p50": opt(num({"description": f"{metric} at the 50th percentile."})),
            "p75": opt(num({"description": f"{metric} at the 75th percentile."})),
            "p90": opt(num({"description": f"{metric} at the 90th percentile."})),
            "p99": opt(num({"description": f"{metric} at the 99th percentile."})),
        }
    )


OpenRouterRoutingSchema = open_object(
    {
        "allow_fallbacks": opt(
            bool_(
                {
                    "description": "Whether to allow backup providers to serve requests.",
                    "default": True,
                }
            )
        ),
        "require_parameters": opt(
            bool_(
                {
                    "description": (
                        "Whether to filter providers to only those that support all parameters "
                        "in the request."
                    ),
                    "default": False,
                }
            )
        ),
        "data_collection": opt(
            union(
                [string_literal("deny"), string_literal("allow")],
                {
                    "description": (
                        'Data collection setting. "allow": allow providers that may store or train '
                        'on data. "deny": only use providers that do not collect user data.'
                    ),
                    "default": "allow",
                },
            )
        ),
        "zdr": opt(
            bool_(
                {
                    "description": "Whether to restrict routing to only ZDR (Zero Data Retention) endpoints."
                }
            )
        ),
        "enforce_distillable_text": opt(
            bool_(
                {
                    "description": "Whether to restrict routing to only models that allow text distillation."
                }
            )
        ),
        "order": opt(
            arr(
                str_(),
                {
                    "description": (
                        "An ordered list of provider names or slugs to try in sequence, falling "
                        "back to the next if unavailable."
                    )
                },
            )
        ),
        "only": opt(
            arr(
                str_(),
                {
                    "description": "List of provider names or slugs to exclusively allow for this request."
                },
            )
        ),
        "ignore": opt(
            arr(
                str_(),
                {
                    "description": "List of provider names or slugs to skip for this request."
                },
            )
        ),
        "quantizations": opt(
            arr(
                str_(),
                {
                    "description": (
                        "A list of quantization levels to filter providers by, for example "
                        '["fp16", "bf16", "fp8", "fp6", "int8", "int4", "fp4", "fp32"].'
                    )
                },
            )
        ),
        "sort": opt(
            union(
                [
                    str_(),
                    open_object(
                        {
                            "by": opt(
                                str_(
                                    {
                                        "description": (
                                            'The sorting metric, such as "price", "throughput", '
                                            'or "latency".'
                                        )
                                    }
                                )
                            ),
                            "partition": opt(
                                union(
                                    [str_(), nul()],
                                    {
                                        "description": 'Partitioning strategy: "model" or "none".',
                                        "default": "model",
                                    },
                                )
                            ),
                        }
                    ),
                ],
                {
                    "description": (
                        'Sorting strategy. Can be a string such as "price", "throughput", or '
                        '"latency", or an object.'
                    )
                },
            )
        ),
        "max_price": opt(
            open_object(
                {
                    "prompt": opt(
                        union(
                            [num(), str_()],
                            {"description": "Price per million prompt tokens."},
                        )
                    ),
                    "completion": opt(
                        union(
                            [num(), str_()],
                            {"description": "Price per million completion tokens."},
                        )
                    ),
                    "image": opt(
                        union([num(), str_()], {"description": "Price per image."})
                    ),
                    "audio": opt(
                        union([num(), str_()], {"description": "Price per audio unit."})
                    ),
                    "request": opt(
                        union([num(), str_()], {"description": "Price per request."})
                    ),
                },
                {"description": "Maximum price per million tokens in USD."},
            )
        ),
        "preferred_min_throughput": opt(
            union(
                [num(), percentile_cutoffs("Minimum tokens per second")],
                {
                    "description": (
                        "Preferred minimum throughput in tokens per second. A number applies to p50."
                    )
                },
            )
        ),
        "preferred_max_latency": opt(
            union(
                [num(), percentile_cutoffs("Maximum latency in seconds")],
                {
                    "description": (
                        "Preferred maximum latency in seconds. A number applies to p50."
                    )
                },
            )
        ),
    },
    {
        "description": (
            "OpenRouter provider routing preferences. Controls which upstream providers "
            "OpenRouter routes requests to. Sent as the provider field in the OpenRouter API "
            "request body. See https://openrouter.ai/docs/guides/routing/provider-selection."
        )
    },
)

VercelGatewayRoutingSchema = open_object(
    {
        "only": opt(
            arr(
                str_(),
                {
                    "description": (
                        "List of provider slugs to exclusively use for this request, for example "
                        '["bedrock", "anthropic"].'
                    )
                },
            )
        ),
        "order": opt(
            arr(
                str_(),
                {
                    "description": (
                        'List of provider slugs to try in order, for example ["anthropic", "openai"].'
                    )
                },
            )
        ),
    },
    {
        "description": (
            "Vercel AI Gateway routing preferences. Controls which upstream providers the gateway "
            "routes requests to. See "
            "https://vercel.com/docs/ai-gateway/models-and-providers/provider-options."
        )
    },
)

AnthropicAllowedFallbackModelSchema = open_object(
    {
        "provider": str_({"minLength": 1}),
        "model": str_({"minLength": 1}),
        "cost": ModelCostSchema,
    },
    {
        "description": "An Anthropic server-side refusal fallback model with local pricing metadata."
    },
)


def optional_compat_boolean(
    options: dict[str, Any] | None = None,
) -> OptionalProperty[Schema]:
    return opt(bool_(options))


def optional_session_affinity_format(
    options: dict[str, Any] | None = None,
) -> OptionalProperty[Schema]:
    return opt(session_affinity_format(options))


def optional_prompt_cache_key_mode(
    options: dict[str, Any] | None = None,
) -> OptionalProperty[Schema]:
    return opt(
        union(
            [
                string_literal("auto"),
                string_literal("enabled"),
                string_literal("disabled"),
            ],
            options,
        )
    )


OpenAICompletionsCompatProperties: Properties = {
    "supportsStore": opt(
        bool_(
            {
                "description": "Whether the provider supports the store field. Default: auto-detected from URL."
            }
        )
    ),
    "supportsDeveloperRole": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports the developer role instead of system. "
                "Default: auto-detected from URL."
            )
        }
    ),
    "supportsReasoningEffort": opt(
        bool_(
            {
                "description": "Whether the provider supports reasoning_effort. Default: auto-detected from URL."
            }
        )
    ),
    "supportsUsageInStreaming": opt(
        bool_(
            {
                "description": (
                    "Whether the provider supports stream_options.include_usage for token usage "
                    "in streaming responses."
                ),
                "default": True,
            }
        )
    ),
    "supportsFinishReason": opt(
        bool_(
            {
                "description": (
                    "Whether streamed responses include finish_reason. When false, seed infers stop "
                    "or toolUse when the stream ends."
                ),
                "default": True,
            }
        )
    ),
    "maxTokensField": opt(
        union(
            [string_literal("max_completion_tokens"), string_literal("max_tokens")],
            {
                "description": "Which field to use for max tokens. Default: auto-detected from URL."
            },
        )
    ),
    "requiresToolResultName": opt(
        bool_(
            {
                "description": (
                    "Whether tool results require the name field. Default: auto-detected from URL."
                )
            }
        )
    ),
    "requiresAssistantAfterToolResult": opt(
        bool_(
            {
                "description": (
                    "Whether a user message after tool results requires an assistant message in "
                    "between. Default: auto-detected from URL."
                )
            }
        )
    ),
    "requiresNonNullAssistantContent": opt(
        bool_(
            {
                "description": (
                    "Whether replayed assistant messages with no text (e.g. tool-call-only "
                    'messages) must send "" instead of null content. Default: false.'
                )
            }
        )
    ),
    "requiresToolsWithToolHistory": opt(
        bool_(
            {
                "description": (
                    'Whether requests without tools must send "tools": [] when the conversation '
                    "contains tool calls or tool results. Needed by some proxies in front of "
                    "Anthropic, such as older LiteLLM versions. Default: false, the field is omitted."
                )
            }
        )
    ),
    "requiresThinkingAsText": opt(
        bool_(
            {
                "description": (
                    "Whether thinking blocks must be converted to text blocks with <thinking> "
                    "delimiters. Default: auto-detected from URL."
                )
            }
        )
    ),
    "requiresReasoningContentOnAssistantMessages": opt(
        bool_(
            {
                "description": (
                    "Whether all replayed assistant messages must include an empty "
                    "reasoning_content field when reasoning is enabled. Default: auto-detected from URL."
                )
            }
        )
    ),
    "thinkingFormat": opt(
        union(
            [
                string_literal("openai"),
                string_literal("openrouter"),
                string_literal("deepseek"),
                string_literal("together"),
                string_literal("baseten"),
                string_literal("zai"),
                string_literal("qwen"),
                string_literal("chat-template"),
                string_literal("qwen-chat-template"),
                string_literal("string-thinking"),
                string_literal("ant-ling"),
            ],
            {
                "description": (
                    "Format for reasoning or thinking parameters. When omitted, Seed auto-detects "
                    'the format from the provider URL. "openai" uses reasoning_effort, '
                    '"openrouter" uses reasoning.effort, "deepseek" uses thinking.type plus '
                    'reasoning_effort when supported, "together" uses reasoning.enabled plus '
                    'reasoning_effort when supported, "baseten" uses configurable '
                    'chat_template_args plus reasoning_effort when supported, "zai" uses '
                    'thinking.type, "qwen" uses top-level enable_thinking, "qwen-chat-template" '
                    "uses chat_template_kwargs.enable_thinking and preserve_thinking, "
                    '"chat-template" uses configurable chat_template_kwargs, "string-thinking" '
                    'uses top-level thinking, and "ant-ling" uses reasoning.effort only when the '
                    "mapped effort is non-null."
                )
            },
        )
    ),
    "chatTemplateKwargs": opt(
        string_record(
            ChatTemplateKwargValueSchema,
            {
                "description": (
                    'Kwargs sent as chat_template_kwargs when thinkingFormat is "chat-template". '
                    'Use $var with "thinking.enabled", "thinking.effort", or "thinking.budget" '
                    "for seed-controlled values."
                )
            },
        )
    ),
    "chatTemplateArgs": opt(
        string_record(
            ChatTemplateKwargValueSchema,
            {
                "description": (
                    'Arguments sent as chat_template_args when thinkingFormat is "baseten". Use '
                    '$var with "thinking.enabled", "thinking.effort", or "thinking.budget" for '
                    "seed-controlled values."
                )
            },
        )
    ),
    "openRouterRouting": opt(OpenRouterRoutingSchema),
    "vercelGatewayRouting": opt(VercelGatewayRoutingSchema),
    "zaiToolStream": opt(
        bool_(
            {
                "description": (
                    "Whether z.ai supports top-level tool_stream for streaming tool call deltas."
                ),
                "default": False,
            }
        )
    ),
    "thinkingTokenBudgetField": opt(
        thinking_token_budget_field(
            {
                "description": (
                    "Top-level request field used to cap reasoning tokens from thinkingBudgets. "
                    "Reasoning and the answer share max_tokens on these endpoints. "
                    '"thinking_token_budget" is vLLM, "thinking_budget" is Qwen, DashScope, or '
                    'SGLang, and "thinking_budget_tokens" is llama.cpp. Off by default and not set '
                    "on the generated catalog."
                )
            }
        )
    ),
    "supportsThinkingTokenBudget": opt(
        bool_(
            {
                "description": (
                    'Alias for thinkingTokenBudgetField: "thinking_token_budget" (vLLM). Prefer '
                    "thinkingTokenBudgetField."
                ),
                "default": False,
            }
        )
    ),
    "supportsOpenAIGrammarTools": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports OpenAI custom tools with Lark or regex grammar "
                "formats. When false, grammar-constrained tools fall back to normal function "
                "tools. The generated catalog enables this for capable models."
            ),
            "default": False,
        }
    ),
    "supportsMidConvoSystemMessages": optional_compat_boolean(
        {
            "description": (
                "Whether the exact model accepts system or developer messages after the "
                "conversation has started. When false, later system messages are folded into the "
                "leading system message. The generated catalog enables this for verified models."
            ),
            "default": False,
        }
    ),
    "supportsMidConvoToolAdditions": opt(
        bool_(
            {
                "description": (
                    "Whether system messages can introduce additional tools mid-conversation. "
                    "Requires supportsMidConvoSystemMessages. The generated catalog enables this "
                    "for capable models."
                ),
                "default": False,
            }
        )
    ),
    "supportsStrictMode": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports the strict field in tool definitions. Generated "
                "capable models enable it explicitly."
            ),
            "default": False,
        }
    ),
    "cacheControlFormat": opt(
        string_literal(
            "anthropic",
            {
                "description": (
                    "Cache control convention for prompt caching. Anthropic applies "
                    "cache_control markers to the system prompt, last tool definition, and last "
                    "user, assistant, or tool-result text content."
                )
            },
        )
    ),
    "sendSessionAffinityHeaders": optional_compat_boolean(
        {
            "description": (
                "Whether to send session-affinity data from options.sessionId. Default: true for "
                "OpenRouter endpoints, false otherwise."
            )
        }
    ),
    "sessionAffinityFormat": optional_session_affinity_format(
        {
            "description": (
                "Session-affinity header format. openai sends session_id, x-client-request-id, "
                "and x-session-affinity; openai-nosession sends x-client-request-id and "
                "x-session-affinity; openrouter sends x-session-id. Does not affect "
                "prompt_cache_key. Default: auto-detected."
            )
        }
    ),
    "promptCacheKeyMode": optional_prompt_cache_key_mode(
        {
            "description": (
                "Controls the prompt_cache_key request field. auto sends it to api.openai.com, or "
                "with long cache retention when supportsLongCacheRetention is true; enabled sends "
                "it whenever caching is active, for compatible proxies; disabled never sends it. "
                "Default: auto."
            )
        }
    ),
    "supportsLongCacheRetention": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports long prompt cache retention "
                '(prompt_cache_retention: "24h" or Anthropic-style cache_control.ttl: "1h", '
                "depending on format). Default: auto-detected from provider and URL."
            )
        }
    ),
    "vllmPriority": opt(
        num(
            {
                "description": (
                    "vLLM scheduler priority sent as the top-level priority request field. Lower "
                    "values are handled earlier and the server default is 0. Only meaningful with "
                    "--scheduling-policy priority. Off by default and not set on the generated "
                    "catalog."
                )
            }
        )
    ),
}

OpenAICompletionsCompatSchema = open_object(
    OpenAICompletionsCompatProperties,
    {
        "description": (
            "Compatibility settings for OpenAI-compatible completions APIs. Use this to override "
            "URL-based auto-detection for custom providers."
        ),
        "additionalProperties": True,
    },
)

OpenAIResponsesCompatProperties: Properties = {
    "supportsDeveloperRole": optional_compat_boolean(
        {
            "description": "Whether the provider supports the developer role instead of system.",
            "default": True,
        }
    ),
    "supportsMidConvoSystemMessages": optional_compat_boolean(
        {
            "description": (
                "Whether the exact model accepts developer or system messages after the "
                "conversation has started. When false, later system messages are folded into the "
                "leading system message. The generated catalog enables this for verified models."
            ),
            "default": False,
        }
    ),
    "sessionAffinityFormat": optional_session_affinity_format(
        {
            "description": (
                "Session-affinity header format. openai sends session-id and x-client-request-id; "
                "openai-nosession sends x-client-request-id; openrouter sends x-session-id. Does "
                "not affect prompt_cache_key. Default: auto-detected."
            )
        }
    ),
    "promptCacheKeyMode": optional_prompt_cache_key_mode(
        {
            "description": (
                "Controls the prompt_cache_key request field. auto and enabled send it whenever "
                "caching is active; disabled never sends it, for compatible proxies that reject "
                "it. Default: auto."
            )
        }
    ),
    "supportsLongCacheRetention": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports long prompt cache retention. This uses "
                'prompt_cache_options.ttl: "30m" on GPT-5.6+ and prompt_cache_retention: "24h" on '
                "earlier models."
            ),
            "default": True,
        }
    ),
    "supportsStrictMode": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports strict JSON-schema function tools. Defaults are "
                "API-specific; generated OpenAI models enable it explicitly."
            )
        }
    ),
    "supportsOpenAIGrammarTools": optional_compat_boolean(
        {
            "description": (
                "Whether to emit OpenAI custom tools with Lark or regex grammar formats. When "
                "false, grammar-constrained tools fall back to normal function tools. The "
                "generated catalog enables this for capable models."
            ),
            "default": False,
        }
    ),
    "supportsAdditionalTools": opt(
        bool_(
            {
                "description": (
                    "Whether the model supports message-anchored additional_tools input items."
                ),
                "default": False,
            }
        )
    ),
    "supportsToolSearch": opt(
        bool_(
            {
                "description": (
                    "Whether the model supports client-executed tool search for "
                    "transcript-anchored additions."
                ),
                "default": False,
            }
        )
    ),
    "supportsExplicitPromptCacheMode": opt(
        bool_(
            {
                "description": (
                    "Whether the model accepts prompt_cache_options. Older OpenAI models reject "
                    "the parameter."
                ),
                "default": False,
            }
        )
    ),
    "supportsMidConvoEffort": opt(
        bool_(
            {
                "description": (
                    "Whether thinking level changes are sent as configuration_update input items "
                    "instead of changing reasoning.effort, so a change keeps the prompt cache. "
                    "Only used by the openai-responses API, and ignored with Sign in with ChatGPT "
                    "on the openai provider."
                ),
                "default": False,
            }
        )
    ),
    "supportsMaxOutputTokens": opt(
        bool_(
            {
                "description": (
                    "Whether the provider accepts max_output_tokens. Some Codex-protocol "
                    "gateways reject it."
                ),
                "default": True,
            }
        )
    ),
}

OpenAIResponsesCompatSchema = open_object(
    OpenAIResponsesCompatProperties,
    {
        "description": "Compatibility settings for OpenAI Responses APIs.",
        "additionalProperties": True,
    },
)

AnthropicMessagesCompatProperties: Properties = {
    "supportsEagerToolInputStreaming": opt(
        bool_(
            {
                "description": (
                    "Whether the provider accepts per-tool eager_input_streaming. When false, the "
                    "Anthropic provider omits tools[].eager_input_streaming and sends the legacy "
                    "fine-grained-tool-streaming-2025-05-14 beta header for tool-enabled requests."
                ),
                "default": True,
            }
        )
    ),
    "supportsLongCacheRetention": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports Anthropic long cache retention through "
                "cache_control.ttl."
            ),
            "default": True,
        }
    ),
    "sendSessionAffinityHeaders": optional_compat_boolean(
        {
            "description": (
                "Whether to send x-session-affinity from options.sessionId when caching is "
                "enabled. Required for providers like Fireworks that use session affinity for "
                "prompt cache routing; requests to the same replica maximize cache hits. Default: "
                "true for OpenRouter endpoints, false otherwise."
            )
        }
    ),
    "sessionAffinityFormat": opt(
        string_literal(
            "openrouter",
            {
                "description": (
                    "Session-affinity format. openrouter sends x-session-id; when unset, sends "
                    "x-session-affinity."
                )
            },
        )
    ),
    "supportsCacheControlOnTools": opt(
        bool_(
            {
                "description": (
                    "Whether the provider supports Anthropic-style cache_control markers on tool "
                    "definitions. When false, cache_control is omitted from tool parameters. Some "
                    "Anthropic-compatible providers, such as Fireworks, do not support this field "
                    "on tools and may reject or ignore it."
                ),
                "default": True,
            }
        )
    ),
    "supportsTemperature": opt(
        bool_(
            {
                "description": (
                    "Whether the model accepts the Anthropic temperature request field. Claude "
                    "Opus 4.7+ rejects non-default values."
                ),
                "default": True,
            }
        )
    ),
    "forceAdaptiveThinking": opt(
        bool_(
            {
                "description": (
                    "Whether to force adaptive thinking (thinking.type: adaptive plus "
                    "output_config.effort) regardless of model ID. Built-in models that require "
                    "adaptive thinking set this in generated metadata. Custom Anthropic-compatible "
                    "providers can set this to true for any model whose upstream requires the "
                    "adaptive format. Set false to opt out on overridden built-in models."
                ),
                "default": False,
            }
        )
    ),
    "allowEmptySignature": opt(
        bool_(
            {
                "description": (
                    "Whether to replay empty thinking signatures instead of converting thinking "
                    "to text."
                ),
                "default": False,
            }
        )
    ),
    "supportsStrictTools": opt(
        bool_(
            {
                "description": (
                    "Whether the provider supports Anthropic strict tool schemas. Generated "
                    "Anthropic models enable it explicitly."
                ),
                "default": False,
            }
        )
    ),
    "supportsMidConvoEffort": opt(
        bool_(
            {
                "description": (
                    "Whether the exact model transport supports effort-only system messages and "
                    "thinking binding controls."
                ),
                "default": False,
            }
        )
    ),
    "supportsMidConvoSystemMessages": optional_compat_boolean(
        {
            "description": (
                "Whether the exact model accepts system-role messages inside the conversation. "
                "When false, later system messages are folded into the top-level system prompt."
            ),
            "default": False,
        }
    ),
    "supportsMidConvoToolChanges": opt(
        bool_(
            {
                "description": (
                    "Whether the exact model accepts mid-conversation tool_addition and "
                    "tool_removal blocks. Requires supportsMidConvoSystemMessages."
                ),
                "default": False,
            }
        )
    ),
    "supportsMessageThreads": optional_compat_boolean(
        {
            "description": (
                "Whether the endpoint supports Anthropic message threads, which let a request "
                "with a session id send only the new messages and continue from the previous "
                "reply. Default: true for a baseUrl on api.anthropic.com, false otherwise. Set "
                "true for gateways that forward the thread request field."
            )
        }
    ),
    "allowedFallbackModels": opt(
        arr(
            AnthropicAllowedFallbackModelSchema,
            {
                "maxItems": 3,
                "description": (
                    "Models Anthropic accepts for server-side refusal fallback, with local pricing "
                    "metadata for returned fallback responses. When absent or empty, callers must "
                    "omit fallbacks; Anthropic rejects the field for models with no permitted "
                    "fallback targets."
                ),
            },
        )
    ),
}

AnthropicMessagesCompatSchema = open_object(
    AnthropicMessagesCompatProperties,
    {
        "description": "Compatibility settings for Anthropic Messages-compatible APIs.",
        "additionalProperties": True,
    },
)

BedrockCompatProperties: Properties = {
    "supportsStrictMode": optional_compat_boolean(
        {
            "description": "Whether the model supports Bedrock strict tool schemas.",
            "default": False,
        }
    ),
}

BedrockCompatSchema = open_object(
    BedrockCompatProperties,
    {
        "description": "Compatibility settings for Amazon Bedrock models.",
        "additionalProperties": True,
    },
)

MistralConversationsCompatProperties: Properties = {
    "supportsMidConvoSystemMessages": optional_compat_boolean(
        {
            "description": (
                "Whether the exact model accepts system messages after the conversation has "
                "started. When false, later system messages are folded into the leading system "
                "message."
            ),
            "default": False,
        }
    ),
    "supportsStrictMode": optional_compat_boolean(
        {
            "description": "Whether the model supports strict (schema-constrained) function tools.",
            "default": False,
        }
    ),
}

MistralConversationsCompatSchema = open_object(
    MistralConversationsCompatProperties,
    {
        "description": "Compatibility settings for the Mistral chat API.",
        "additionalProperties": True,
    },
)

SystemOneCompatProperties: Properties = {
    "imageInput": opt(
        union(
            [
                string_literal("assets"),
                string_literal("images"),
                string_literal("state-image-urls"),
            ],
            {
                "description": (
                    'How the service takes classifier images. "assets" sends TypeSafe\'s assets '
                    "map (PNG and JPEG) and references the images from the state, as TypeSafe and "
                    'Jev on Workers AI expect. "images" sends Clef\'s images list of data URLs '
                    "(PNG, JPEG, and WebP, at most four), as Clef on Workers AI expects. "
                    '"state-image-urls" places image_url parts before the state, as OpenRouter '
                    "expects; OpenRouter drops assets without an error. Auto-detected from the "
                    "provider, baseUrl, and model ID. Classifier models read it from the "
                    "provider-level compat; models and modelOverrides entries apply to chat models "
                    "only."
                )
            },
        )
    ),
    "sendImageOptInHeader": optional_compat_boolean(
        {
            "description": (
                "Whether requests with images send the TypeSafe-Danger-Zone-Images: true header, "
                "which TypeSafe's own API requires for its experimental image input. Defaults to "
                "true for the typesafe-system-one API unless the model is detected as OpenRouter."
            )
        }
    ),
}

SystemOneCompatSchema = open_object(
    SystemOneCompatProperties,
    {
        "description": "Compatibility settings for System One classifier APIs.",
        "additionalProperties": True,
    },
)

ProviderCompatPropertyOverrides: Properties = {
    "supportsDeveloperRole": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports the developer role instead of system. Defaults are "
                "API-specific."
            )
        }
    ),
    "supportsMidConvoSystemMessages": optional_compat_boolean(
        {
            "description": (
                "Whether the exact model accepts system or developer messages after the "
                "conversation has started. When false, later system messages are folded into the "
                "leading system message."
            ),
            "default": False,
        }
    ),
    "sessionAffinityFormat": optional_session_affinity_format(
        {
            "description": "Session-affinity header format. Defaults are API-specific or auto-detected."
        }
    ),
    "promptCacheKeyMode": optional_prompt_cache_key_mode(
        {
            "description": (
                "Controls the prompt_cache_key request field for openai-completions and "
                "openai-responses: auto keeps each API's default, enabled sends it whenever "
                "caching is active, disabled never sends it. Default: auto."
            )
        }
    ),
    "supportsMidConvoEffort": optional_compat_boolean(
        {
            "description": (
                "Whether thinking level changes are sent inside the conversation instead of "
                "changing the request's effort, so a change keeps the prompt cache. Used by the "
                "anthropic-messages and openai-responses APIs."
            ),
            "default": False,
        }
    ),
    "supportsLongCacheRetention": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports long prompt cache retention. Defaults are "
                "API-specific or auto-detected."
            )
        }
    ),
    "supportsStrictMode": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports strict tool schemas. Defaults are API-specific."
            )
        }
    ),
    "supportsOpenAIGrammarTools": optional_compat_boolean(
        {
            "description": (
                "Whether the provider supports OpenAI custom tools with Lark or regex grammar "
                "formats. When false, grammar-constrained tools fall back to normal function tools."
            ),
            "default": False,
        }
    ),
    "sendSessionAffinityHeaders": optional_compat_boolean(
        {
            "description": (
                "Whether to send session-affinity data from options.sessionId. Defaults are "
                "API-specific."
            )
        }
    ),
}


def merge_compat_properties(
    property_groups: list[Properties], overrides: Properties
) -> Properties:
    """Merge every API's compat properties into one API-agnostic superset.

    Every duplicate property requires explicit generic metadata, while API-specific
    schemas retain their own defaults and descriptions.
    """
    merged: dict[str, Any] = {}
    duplicate_names: set[str] = set()

    for properties in property_groups:
        for name, schema in properties.items():
            if name in merged:
                duplicate_names.add(name)
                if name not in overrides:
                    raise ValueError(
                        f"Duplicate compatibility schema property requires an override: {name}"
                    )
            merged[name] = schema

    for name in overrides:
        if name not in duplicate_names:
            raise ValueError(
                f"Compatibility schema override does not resolve a duplicate property: {name}"
            )

    merged.update(overrides)
    return merged


# Compatibility schema for each API whose models accept compat. Mirrors the compat
# type of Model.
CompatSchemasByApi: dict[str, Schema] = {
    "openai-completions": OpenAICompletionsCompatSchema,
    "openai-responses": OpenAIResponsesCompatSchema,
    "azure-openai-responses": OpenAIResponsesCompatSchema,
    "openai-codex-responses": OpenAIResponsesCompatSchema,
    "anthropic-messages": AnthropicMessagesCompatSchema,
    "bedrock-converse-stream": BedrockCompatSchema,
    "mistral-conversations": MistralConversationsCompatSchema,
    "typesafe-system-one": SystemOneCompatSchema,
    "cloudflare-workers-ai-system-one": SystemOneCompatSchema,
}

ProviderCompatProperties = merge_compat_properties(
    [
        OpenAICompletionsCompatProperties,
        OpenAIResponsesCompatProperties,
        AnthropicMessagesCompatProperties,
        BedrockCompatProperties,
        MistralConversationsCompatProperties,
        SystemOneCompatProperties,
    ],
    ProviderCompatPropertyOverrides,
)

ProviderCompatSchema = open_object(
    ProviderCompatProperties,
    {
        "description": "Provider and model compatibility overrides.",
        "additionalProperties": True,
    },
)

# ---------------------------------------------------------------------------
# Types (TS: Static<typeof ...Schema> or interfaces extending it)
# ---------------------------------------------------------------------------

type ChatTemplateKwargValue = str | int | float | bool | None | dict[str, Any]
# Provider and model compatibility overrides in models.json: every API's compat fields.
type ProviderCompat = dict[str, Any]
# Top-level request field used to cap reasoning tokens on OpenAI-compatible servers.
type ThinkingTokenBudgetField = dict[str, Any]
type SessionAffinityFormat = dict[str, Any]
# OpenRouter provider routing preferences.
type OpenRouterRouting = dict[str, Any]
# Vercel AI Gateway routing preferences.
type VercelGatewayRouting = dict[str, Any]
# An Anthropic server-side refusal fallback model with local pricing metadata.
type AnthropicAllowedFallbackModel = dict[str, Any]
# Compatibility settings for OpenAI-compatible completions APIs.
type OpenAICompletionsCompat = dict[str, Any]
# Compatibility settings for OpenAI Responses APIs.
type OpenAIResponsesCompat = dict[str, Any]
# Compatibility settings for Anthropic Messages-compatible APIs.
type AnthropicMessagesCompat = dict[str, Any]
# Compatibility settings for Amazon Bedrock models.
type BedrockCompat = dict[str, Any]
# Compatibility settings for the Mistral chat API.
type MistralConversationsCompat = dict[str, Any]
# Compatibility settings for System One classifier APIs.
type SystemOneCompat = dict[str, Any]
