"""AgentSession 的后一半：运维子系统与抽象方法实现。

压缩（``compact`` / ``_check_compaction``）、扩展绑定与重载（``bindExtensions`` /
``reload``）、工具注册表构建、重试与退避、bash 执行、树导航、统计与导出都在这里。
文件末尾的九个方法实现 ``AgentSessionCore`` 声明的抽象接口。

会话状态、prompt 管线、事件扇出与模型管理在 ``agent_session_core.py``。
"""

import asyncio
import inspect
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from agent.abort import AbortController
from agent.harness.compaction import (
    CompactionResult,
    CompactionSettings,
    calculate_context_tokens,
    collect_entries_for_branch_summary,
    compact,
    estimate_context_tokens,
    generate_branch_summary,
    prepare_compaction,
    should_compact,
)
from agent.harness.session import (
    CURRENT_SESSION_VERSION,
    get_latest_compaction_entry,
)
from agent.types import (
    AgentTool,
)
from agent.utils import iso_now, maybe_await, now_ms
from ai.types import (
    AssistantMessage,
    Model,
)
from ai.utils.model_support import is_context_overflow

from ..theme import get_theme_by_name, theme
from ..utils.async_utils import sleep
from ..utils.paths import resolve_path
from .export_html import export_session_to_html
from .export_html.tool_renderer import create_tool_html_renderer
from .extensions.runner import (
    ExtensionRunner,
    emit_session_shutdown_event,
)
from .extensions.wrapper import wrap_registered_tools
from .model_access import (
    format_no_model_selected_message,
)
from .runtime import BashExecutionMessage, BashResult, execute_bash_with_operations
from .tool_selection import tool_name_matches
from .tools import ToolsOptions, create_all_tool_definitions
from .tools.bash import BashToolOptions, create_local_bash_operations
from .tools.support.tool_definition_wrapper import (
    create_tool_definition_from_agent_tool,
)
from .workspace import create_synthetic_source_info

if TYPE_CHECKING:
    from agent.harness.session import BranchSummaryEntry, CompactionEntry, SessionHeader

    from .export_html import ToolHtmlRenderer
    from .extensions.types import (
        ContextUsage,
        RegisteredTool,
        ReplacedSessionContext,
        TreePreparation,
    )
    from .resources import ResourceExtensionPaths
    from .workspace import SlashCommandInfo

# ============================================================================
# Skill Block Parsing
# ============================================================================


from .agent_session_core import (
    AgentSessionCore,
    ExtensionBindings,
    SessionStats,
    ToolDefinitionEntry,
    _CompactionModels,
    _fire_and_forget,
    _iso_to_ms,
    _unwrap_compaction,
    _uses_default_stream_fn,
    estimate_messages_tokens,
)
from .agent_session_core import (
    ParsedSkillBlock as ParsedSkillBlock,
)
from .agent_session_core import (
    parse_skill_block as parse_skill_block,
)

_TEST_MODEL_MAX_TOKENS = 16
_TEST_MODEL_TIMEOUT_SECONDS = 15


class AgentSession(AgentSessionCore):
    async def test_model_connection(self, model: Model) -> dict[str, Any]:
        """用一次最小请求验证模型连接，不读写主会话消息或流式状态。"""
        if not self._model_registry.has_configured_auth(model):
            return {
                "ok": False,
                "error": f"No API key found for {model['provider']}.",
            }

        auth = await self._model_registry.get_api_key_and_headers(model)
        if not auth.get("ok"):
            return {
                "ok": False,
                "error": auth.get("error") or "Authentication failed",
            }

        models = _CompactionModels(
            auth.get("apiKey"),
            auth.get("headers"),
            auth.get("env"),
            self.agent.stream_fn,
        )
        try:
            response = await asyncio.wait_for(
                models.complete_simple(
                    model,
                    {
                        "systemPrompt": "You are a connection test. Reply briefly.",
                        "messages": [
                            {
                                "role": "user",
                                "content": [{"type": "text", "text": "ping"}],
                                "timestamp": now_ms(),
                            }
                        ],
                        "tools": [],
                    },
                    {"maxTokens": _TEST_MODEL_MAX_TOKENS},
                ),
                timeout=_TEST_MODEL_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return {
                "ok": False,
                "error": f"Request timed out after {_TEST_MODEL_TIMEOUT_SECONDS} seconds",
            }
        except Exception as error:  # noqa: BLE001 - 连接失败统一转为结果
            return {"ok": False, "error": str(error) or type(error).__name__}

        if response.get("stopReason") in ("error", "aborted"):
            return {
                "ok": False,
                "error": response.get("errorMessage") or "Model request failed",
            }

        text = "".join(
            block.get("text", "")
            for block in response.get("content") or []
            if isinstance(block, dict) and block.get("type") == "text"
        )
        return {"ok": True, "message": "连接成功", "text": text}

    async def compact(self, custom_instructions: str | None = None) -> CompactionResult:
        """手动压缩会话上下文。

        先中止当前 agent 操作。
        """
        self._disconnect_from_agent()
        await self.abort()
        self._compaction_abort_controller = AbortController()
        self._emit({"type": "compaction_start", "reason": "manual"})

        try:
            if not self.model:
                raise RuntimeError(format_no_model_selected_message())

            auth = await self._get_compaction_request_auth(self.model)
            api_key = auth.get("apiKey")
            headers = auth.get("headers")
            env = auth.get("env")

            path_entries = self.sessionManager.get_branch()
            settings = self.settingsManager.get_compaction_settings()

            preparation = _unwrap_compaction(
                prepare_compaction(path_entries, cast(CompactionSettings, settings))
            )
            if not preparation or not (
                preparation["messagesToSummarize"] or preparation["turnPrefixMessages"]
            ):
                # Check why we can't compact
                last_entry = path_entries[-1] if path_entries else None
                if last_entry and last_entry.get("type") == "compaction":
                    raise RuntimeError("Already compacted")
                raise RuntimeError("Nothing to compact (session too small)")

            extension_compaction: CompactionResult | None = None
            from_extension = False

            if self._extension_runner.has_handlers("session_before_compact"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_compact",
                        "preparation": preparation,
                        "branchEntries": path_entries,
                        "customInstructions": custom_instructions,
                        "reason": "manual",
                        "willRetry": False,
                        "signal": self._compaction_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    raise RuntimeError("Compaction cancelled")

                if result and result.get("compaction"):
                    extension_compaction = result["compaction"]
                    from_extension = True

            summary: str
            first_kept_entry_id: str
            tokens_before: int
            details: Any
            usage: Any = None

            if extension_compaction:
                # Extension provided compaction content
                summary = extension_compaction.get("summary") or ""
                first_kept_entry_id = extension_compaction.get("firstKeptEntryId") or ""
                tokens_before = extension_compaction.get("tokensBefore") or 0
                details = extension_compaction.get("details")
                usage = extension_compaction.get("usage")
            else:
                # Generate compaction result
                compact_result = _unwrap_compaction(
                    await compact(
                        preparation,
                        _CompactionModels(api_key, headers, env, self.agent.stream_fn),
                        self.model,
                        custom_instructions,
                        self._compaction_abort_controller.signal,
                        self.thinking_level,
                    )
                )
                summary = compact_result["summary"]
                first_kept_entry_id = compact_result["firstKeptEntryId"]
                tokens_before = compact_result["tokensBefore"]
                details = compact_result.get("details")
                usage = compact_result.get("usage")

            if self._compaction_abort_controller.signal.aborted:
                raise RuntimeError("Compaction cancelled")

            self.sessionManager.append_compaction(
                summary,
                first_kept_entry_id,
                tokens_before,
                details,
                from_extension,
                usage=usage,
            )
            new_entries = self.sessionManager.get_entries()
            session_context = self.sessionManager.build_session_context()
            self.agent.set_messages(session_context["messages"])
            estimated_tokens_after = estimate_messages_tokens(
                session_context["messages"]
            )

            # Get the saved compaction entry for the extension event
            saved_compaction_entry = cast(
                "CompactionEntry | None",
                cast(
                    Any,
                    next(
                        (
                            entry
                            for entry in new_entries
                            if entry.get("type") == "compaction"
                            and entry.get("summary") == summary
                        ),
                        None,
                    ),
                ),
            )

            if self._extension_runner and saved_compaction_entry:
                await self._extension_runner.emit(
                    {
                        "type": "session_compact",
                        "compactionEntry": saved_compaction_entry,
                        "fromExtension": from_extension,
                        "reason": "manual",
                        "willRetry": False,
                    }
                )

            compaction_result: CompactionResult = {
                "summary": summary,
                "firstKeptEntryId": first_kept_entry_id,
                "tokensBefore": tokens_before,
                "estimatedTokensAfter": estimated_tokens_after,
                "details": details,
            }
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": "manual",
                    "result": compaction_result,
                    "aborted": False,
                    "willRetry": False,
                }
            )
            return compaction_result
        except Exception as error:
            message = str(error)
            aborted = (
                message == "Compaction cancelled"
                or getattr(error, "name", None) == "AbortError"
            )
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": "manual",
                    "result": None,
                    "aborted": aborted,
                    "willRetry": False,
                    "errorMessage": None
                    if aborted
                    else f"Compaction failed: {message}",
                }
            )
            raise
        finally:
            self._compaction_abort_controller = None
            self._reconnect_to_agent()

    def abortCompaction(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的压缩（手动或自动）。"""
        if self._compaction_abort_controller:
            self._compaction_abort_controller.abort()
        if self._auto_compaction_abort_controller:
            self._auto_compaction_abort_controller.abort()

    def abortBranchSummary(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的分支摘要。"""
        if self._branch_summary_abort_controller:
            self._branch_summary_abort_controller.abort()

    async def _check_compaction(
        self,
        assistant_message: dict[str, Any],
        skip_aborted_check: bool = True,
        start_generation: int | None = None,
    ) -> bool:
        """检查是否需要压缩并执行。

        在 agent_end 之后、提交提示词之前调用。

        两种情况：

        1. 溢出：LLM 返回上下文溢出错误，从 agent 状态移除错误消息，压缩，自动重试
        2. 阈值：上下文超过阈值，压缩，不自动重试（用户手动继续）
        """
        if start_generation is not None and start_generation != self._abort_generation:
            return False
        settings = self.settingsManager.get_compaction_settings()
        if not settings["enabled"]:
            return False

        # Skip if message was aborted (user cancelled) - unless skipAbortedCheck is false
        if skip_aborted_check and assistant_message.get("stopReason") == "aborted":
            return False

        context_window = self.model.get("contextWindow") or 0 if self.model else 0

        # Skip overflow check if the message came from a different model.
        # This handles the case where user switched from a smaller-context model (e.g. opus)
        # to a larger-context model (e.g. codex) - the overflow error from the old model
        # shouldn't trigger compaction for the new model.
        same_model = bool(
            self.model
            and assistant_message.get("provider") == self.model.get("provider")
            and assistant_message.get("model") == self.model.get("id")
        )

        # Skip compaction checks if this assistant message is older than the latest
        # compaction boundary. This prevents a stale pre-compaction usage/error
        # from retriggering compaction on the first prompt after compaction.
        compaction_entry = get_latest_compaction_entry(self.sessionManager.get_branch())
        assistant_is_from_before_compaction = (
            compaction_entry is not None
            and assistant_message.get("timestamp", 0)
            <= _iso_to_ms(compaction_entry["timestamp"])
        )
        if assistant_is_from_before_compaction:
            return False

        # Case 1: Overflow - LLM returned context overflow error, or reported usage exceeded
        # the configured window. A successful response over the configured window should compact
        # but must not retry: the assistant answer already completed and agent.continue() cannot
        # continue from an assistant message.
        if same_model and is_context_overflow(
            cast("AssistantMessage", assistant_message), context_window
        ):
            will_retry = assistant_message.get("stopReason") != "stop"

            if not will_retry:
                return await self._run_auto_compaction(
                    "overflow", False, start_generation
                )

            if self._overflow_recovery_attempted:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": "overflow",
                        "result": None,
                        "aborted": False,
                        "willRetry": False,
                        "errorMessage": (
                            "Context overflow recovery failed after one compact-and-retry attempt. "
                            "Try reducing context or switching to a larger-context model."
                        ),
                    }
                )
                return False

            self._overflow_recovery_attempted = True
            # Remove the error message from agent state (it IS saved to session for history,
            # but we don't want it in context for the retry)
            messages = self.agent.state.messages
            if len(messages) > 0 and messages[-1].get("role") == "assistant":
                self.agent.set_messages(messages[: len(messages) - 1])
            return await self._run_auto_compaction(
                "overflow", will_retry, start_generation
            )

        # Case 2: Threshold - context is getting large
        # For error messages or all-zero usage messages, estimate from the last valid response.
        # This ensures sessions that hit persistent API errors (e.g. 529) or malformed zero-usage
        # responses can still compact and do not reset context accounting.
        context_tokens: int
        usage = assistant_message.get("usage")
        direct_context_tokens = calculate_context_tokens(usage) if usage else 0
        if assistant_message.get("stopReason") == "error" or direct_context_tokens == 0:
            messages = self.agent.state.messages
            estimate = estimate_context_tokens(messages)
            if estimate.get("lastUsageIndex") is None:
                return False  # No usage data at all
            # Verify the usage source is post-compaction. Kept pre-compaction messages
            # have stale usage reflecting the old (larger) context and would falsely
            # trigger compaction right after one just finished.
            last_usage_index = estimate.get("lastUsageIndex")
            if last_usage_index is None:
                return False
            usage_msg = messages[int(last_usage_index)]
            if (
                compaction_entry
                and usage_msg.get("role") == "assistant"
                and (usage_msg.get("timestamp") or 0)
                <= _iso_to_ms(compaction_entry["timestamp"])
            ):
                return False
            context_tokens = estimate.get("tokens") or 0
        else:
            context_tokens = direct_context_tokens
        if should_compact(
            context_tokens, context_window, cast(CompactionSettings, settings)
        ):
            return await self._run_auto_compaction("threshold", False, start_generation)
        return False

    async def _run_auto_compaction(
        self,
        reason: Literal["manual", "threshold", "overflow"],
        will_retry: bool,
        start_generation: int | None = None,
    ) -> bool:
        """内部：带事件的自动压缩。"""
        if start_generation is not None and start_generation != self._abort_generation:
            return False
        settings = self.settingsManager.get_compaction_settings()
        started = False

        try:
            if not self.model:
                return False

            api_key: str | None = None
            headers: dict[str, str] | None = None
            env: dict[str, str] | None = None
            if _uses_default_stream_fn(self.agent.stream_fn):
                auth_result = await self._model_registry.get_api_key_and_headers(
                    self.model
                )
                if not auth_result.get("ok") or not auth_result.get("apiKey"):
                    return False
                api_key = auth_result.get("apiKey")
                headers = auth_result.get("headers")
                env = auth_result.get("env")
            else:
                auth = await self._get_compaction_request_auth(self.model)
                api_key = auth.get("apiKey")
                headers = auth.get("headers")
                env = auth.get("env")

            path_entries = self.sessionManager.get_branch()

            preparation = _unwrap_compaction(
                prepare_compaction(path_entries, cast(CompactionSettings, settings))
            )
            if not preparation or not (
                preparation["messagesToSummarize"] or preparation["turnPrefixMessages"]
            ):
                return False

            self._emit({"type": "compaction_start", "reason": reason})
            self._auto_compaction_abort_controller = AbortController()
            started = True
            if (
                start_generation is not None
                and start_generation != self._abort_generation
            ):
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": reason,
                        "result": None,
                        "aborted": True,
                        "willRetry": False,
                    }
                )
                return False

            extension_compaction: CompactionResult | None = None
            from_extension = False

            if self._extension_runner.has_handlers("session_before_compact"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_compact",
                        "preparation": preparation,
                        "branchEntries": path_entries,
                        "customInstructions": None,
                        "reason": reason,
                        "willRetry": will_retry,
                        "signal": self._auto_compaction_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    self._emit(
                        {
                            "type": "compaction_end",
                            "reason": reason,
                            "result": None,
                            "aborted": True,
                            "willRetry": False,
                        }
                    )
                    return False

                if result and result.get("compaction"):
                    extension_compaction = result["compaction"]
                    from_extension = True

            summary: str
            first_kept_entry_id: str
            tokens_before: int
            details: Any
            usage: Any = None

            if extension_compaction:
                # Extension provided compaction content
                summary = extension_compaction.get("summary") or ""
                first_kept_entry_id = extension_compaction.get("firstKeptEntryId") or ""
                tokens_before = extension_compaction.get("tokensBefore") or 0
                details = extension_compaction.get("details")
                usage = extension_compaction.get("usage")
            else:
                # Generate compaction result
                compact_result = _unwrap_compaction(
                    await compact(
                        preparation,
                        _CompactionModels(api_key, headers, env, self.agent.stream_fn),
                        self.model,
                        None,
                        self._auto_compaction_abort_controller.signal,
                        self.thinking_level,
                    )
                )
                summary = compact_result["summary"]
                first_kept_entry_id = compact_result["firstKeptEntryId"]
                tokens_before = compact_result["tokensBefore"]
                details = compact_result.get("details")
                usage = compact_result.get("usage")

            if self._auto_compaction_abort_controller.signal.aborted:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": reason,
                        "result": None,
                        "aborted": True,
                        "willRetry": False,
                    }
                )
                return False

            self.sessionManager.append_compaction(
                summary,
                first_kept_entry_id,
                tokens_before,
                details,
                from_extension,
                usage=usage,
            )
            new_entries = self.sessionManager.get_entries()
            session_context = self.sessionManager.build_session_context()
            self.agent.set_messages(session_context["messages"])
            estimated_tokens_after = estimate_messages_tokens(
                session_context["messages"]
            )

            # Get the saved compaction entry for the extension event
            saved_compaction_entry = cast(
                "CompactionEntry | None",
                cast(
                    Any,
                    next(
                        (
                            entry
                            for entry in new_entries
                            if entry.get("type") == "compaction"
                            and entry.get("summary") == summary
                        ),
                        None,
                    ),
                ),
            )

            if self._extension_runner and saved_compaction_entry:
                await self._extension_runner.emit(
                    {
                        "type": "session_compact",
                        "compactionEntry": saved_compaction_entry,
                        "fromExtension": from_extension,
                        "reason": reason,
                        "willRetry": will_retry,
                    }
                )

            result = {
                "summary": summary,
                "firstKeptEntryId": first_kept_entry_id,
                "tokensBefore": tokens_before,
                "estimatedTokensAfter": estimated_tokens_after,
                "details": details,
            }
            self._emit(
                {
                    "type": "compaction_end",
                    "reason": reason,
                    "result": result,
                    "aborted": False,
                    "willRetry": will_retry,
                }
            )

            if will_retry:
                messages = self.agent.state.messages
                last_msg = messages[-1] if messages else None
                if (
                    last_msg
                    and last_msg.get("role") == "assistant"
                    and last_msg.get("stopReason") == "error"
                ):
                    self.agent.set_messages(messages[: len(messages) - 1])
                return True

            # Auto-compaction can complete while follow-up/steering/custom messages are waiting.
            # Continue once so queued messages are delivered.
            return self.agent.has_queued_messages()
        except Exception as error:  # noqa: BLE001 - 压缩失败编码为 compaction_end 事件
            error_message = str(error) or "compaction failed"
            aborted = (
                error_message == "Compaction cancelled"
                or getattr(error, "name", None) == "AbortError"
                or (
                    self._auto_compaction_abort_controller is not None
                    and self._auto_compaction_abort_controller.signal.aborted
                )
            )
            if started:
                self._emit(
                    {
                        "type": "compaction_end",
                        "reason": reason,
                        "result": None,
                        "aborted": aborted,
                        "willRetry": False,
                        "errorMessage": None
                        if aborted
                        else (
                            f"Context overflow recovery failed: {error_message}"
                            if reason == "overflow"
                            else f"Auto-compaction failed: {error_message}"
                        ),
                    }
                )
            return False
        finally:
            self._auto_compaction_abort_controller = None

    def setAutoCompactionEnabled(self, enabled: bool) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """切换自动压缩设置。"""
        self.settingsManager.set_compaction_enabled(enabled)

    @property
    def autoCompactionEnabled(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否启用自动压缩。"""
        return self.settingsManager.get_compaction_enabled()

    # =========================================================================
    # Extension bindings
    # =========================================================================

    async def bindExtensions(self, bindings: ExtensionBindings) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """绑定扩展 UI、模式、命令上下文与生命周期回调。"""
        if bindings.get("uiContext") is not None:
            self._extension_ui_context = bindings["uiContext"]
        if bindings.get("mode") is not None:
            self._extension_mode = bindings["mode"]
        if bindings.get("commandContextActions") is not None:
            self._extension_command_context_actions = bindings["commandContextActions"]
        if bindings.get("abortHandler") is not None:
            self._extension_abort_handler = bindings["abortHandler"]
        if bindings.get("shutdownHandler") is not None:
            self._extension_shutdown_handler = bindings["shutdownHandler"]
        if bindings.get("onError") is not None:
            self._extension_error_listener = bindings["onError"]

        self._apply_extension_bindings(self._extension_runner)
        saved_tools = self.sessionManager.get_active_tools_state()
        if saved_tools is not None:
            self.setActiveToolsByName(saved_tools)
        self._tools_state_bound = True
        await self._extension_runner.emit(self._session_start_event)
        await self.extendResourcesFromExtensions(
            "reload"
            if self._session_start_event.get("reason") == "reload"
            else "startup"
        )

    async def extendResourcesFromExtensions(self, reason: str) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """把扩展发现的技能、提示词和主题路径加入资源加载器。"""
        if not self._extension_runner.has_handlers("resources_discover"):
            return

        result = await self._extension_runner.emit_resources_discover(self._cwd, reason)
        skill_paths = result["skillPaths"]
        prompt_paths = result["promptPaths"]
        theme_paths = result["themePaths"]

        if len(skill_paths) == 0 and len(prompt_paths) == 0 and len(theme_paths) == 0:
            return

        extension_paths: ResourceExtensionPaths = {
            "skillPaths": self.buildExtensionResourcePaths(skill_paths),
            "promptPaths": self.buildExtensionResourcePaths(prompt_paths),
            "themePaths": self.buildExtensionResourcePaths(theme_paths),
        }

        self._resource_loader.extend_resources(extension_paths)
        self._base_system_prompt = self._rebuild_system_prompt(
            self.getActiveToolNames()
        )
        self.agent.set_system_prompt(self._base_system_prompt)

    def buildExtensionResourcePaths(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self, entries: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """构造扩展资源路径及其来源元数据。"""
        result: list[dict[str, Any]] = []
        for entry in entries:
            source = self.getExtensionSourceLabel(entry["extensionPath"])
            base_dir = (
                None
                if entry["extensionPath"].startswith("<")
                else os.path.dirname(entry["extensionPath"])
            )
            result.append(
                {
                    "path": entry["path"],
                    "metadata": {
                        "source": source,
                        "scope": "temporary",
                        "origin": "top-level",
                        "baseDir": base_dir,
                    },
                }
            )
        return result

    def getExtensionSourceLabel(self, extensionPath: str) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """返回扩展路径的展示标签。"""
        if extensionPath.startswith("<"):
            return "extension:" + re.sub(r"[<>]", "", extensionPath)
        base = os.path.basename(extensionPath)
        name = re.sub(r"\.py$", "", base)
        return f"extension:{name}"

    def _apply_extension_bindings(self, runner: ExtensionRunner) -> None:
        runner.set_ui_context(self._extension_ui_context, self._extension_mode)
        runner.bind_command_context(self._extension_command_context_actions)

        if self._extension_error_unsubscriber:
            self._extension_error_unsubscriber()
        self._extension_error_unsubscriber = (
            runner.on_error(self._extension_error_listener)
            if self._extension_error_listener
            else None
        )

    def _refresh_current_model_from_registry(self) -> None:
        current_model = self.model
        if not current_model:
            return

        refreshed_model = self._model_registry.find(
            current_model["provider"], current_model["id"]
        )
        if not refreshed_model or refreshed_model is current_model:
            return

        self.agent.set_model(cast("Model", refreshed_model))

    def _bind_extension_core(self, runner: ExtensionRunner) -> None:
        def get_commands() -> list[SlashCommandInfo]:
            extension_commands = cast(
                "list[SlashCommandInfo]",
                cast(
                    Any,
                    [
                        {
                            "name": command.get("invocationName") or "",
                            "description": command.get("description"),
                            "source": "extension",
                            "sourceInfo": command.get("sourceInfo"),
                        }
                        for command in runner.get_registered_commands()
                    ],
                ),
            )

            templates: list[SlashCommandInfo] = [
                {
                    "name": template.get("name"),
                    "description": template.get("description"),
                    "source": "prompt",
                    "sourceInfo": template.get("sourceInfo"),
                }
                for template in self.promptTemplates
            ]

            skills: list[SlashCommandInfo] = [
                {
                    "name": f"skill:{skill.get('name')}",
                    "description": skill.get("description"),
                    "source": "skill",
                    "sourceInfo": skill.get("sourceInfo"),
                }
                for skill in self._resource_loader.get_skills()["skills"]
            ]

            return [*extension_commands, *templates, *skills]

        def send_message(message: Any, options: Any = None) -> None:
            async def _send() -> None:
                try:
                    await self.sendCustomMessage(message, options)
                except Exception as err:  # noqa: BLE001 - 异步发送失败经 extension runner 上报
                    runner.emit_error(
                        {
                            "extensionPath": "<runtime>",
                            "event": "send_message",
                            "error": str(err),
                        }
                    )

            _fire_and_forget(_send())

        def send_user_message(content: Any, options: Any = None) -> None:
            async def _send() -> None:
                try:
                    await self.sendUserMessage(content, options)
                except Exception as err:  # noqa: BLE001 - 异步发送失败经 extension runner 上报
                    runner.emit_error(
                        {
                            "extensionPath": "<runtime>",
                            "event": "send_user_message",
                            "error": str(err),
                        }
                    )

            _fire_and_forget(_send())

        async def set_model(model: Model) -> bool:
            if not self.modelRegistry.has_configured_auth(model):
                return False
            await self.setModel(model)
            return True

        def abort_handler() -> None:
            if self._extension_abort_handler:
                self._extension_abort_handler()
                return
            _fire_and_forget(self.abort())

        def shutdown_handler() -> None:
            if self._extension_shutdown_handler:
                result = self._extension_shutdown_handler()
                if inspect.isawaitable(result):
                    _fire_and_forget(result)

        def compact_handler(options: Any) -> None:
            async def _compact() -> None:
                try:
                    result = await self.compact(
                        (options or {}).get("customInstructions")
                    )
                    on_complete = (options or {}).get("onComplete")
                    if on_complete:
                        on_complete(result)
                except Exception as error:  # noqa: BLE001 - 失败交给调用方提供的 on_error
                    on_error = (options or {}).get("onError")  # noqa: N806 - AgentSession 公共 API/待全仓同步
                    if on_error:
                        on_error(
                            error
                            if isinstance(error, Exception)
                            else RuntimeError(str(error))
                        )

            _fire_and_forget(_compact())

        def append_entry(customType: str, data: Any = None) -> None:  # noqa: N803 - 扩展 API/协议名
            self.sessionManager.append_custom_entry(customType, data)

        def append_usage(record: Any) -> None:  # noqa: N803 - 扩展 API/协议名
            if not isinstance(record, dict):
                raise TypeError("appendUsage expects an object")
            missing = [
                key
                for key in ("kind", "provider", "model", "usage")
                if key not in record
            ]
            if missing:
                raise ValueError(f"appendUsage missing: {', '.join(missing)}")
            self.sessionManager.append_usage(
                str(record["kind"]),
                str(record["provider"]),
                str(record["model"]),
                record["usage"],
                note=record.get("note"),
            )

        def set_label(entryId: str, label: str | None) -> None:  # noqa: N803 - 扩展 API/协议名
            self.sessionManager.append_label_change(entryId, label)

        def register_provider(name: str, config: Any) -> None:
            self._model_registry.register_provider(name, config)
            self._refresh_current_model_from_registry()

        def unregister_provider(name: str) -> None:
            self._model_registry.unregister_provider(name)
            self._refresh_current_model_from_registry()

        runner.bind_core(
            {
                "sendMessage": send_message,
                "sendUserMessage": send_user_message,
                "appendEntry": append_entry,
                "appendUsage": append_usage,
                "setSessionName": lambda name: self.setSessionName(name),
                "getSessionName": lambda: self.sessionManager.get_session_name(),
                "setLabel": set_label,
                "getActiveTools": lambda: self.getActiveToolNames(),
                "getAllTools": lambda: self.getAllTools(),
                "setActiveTools": lambda toolNames: self.setActiveToolsByName(  # noqa: N803 - AgentSession 公共 API/待全仓同步
                    toolNames
                ),
                "refreshTools": lambda: self._refresh_tool_registry(),
                "getCommands": get_commands,
                "setModel": set_model,
                "getThinkingLevel": lambda: self.thinking_level,
                "setThinkingLevel": lambda level: self.setThinkingLevel(level),
            },
            {
                "getModel": lambda: self.model,
                "isIdle": lambda: not self.isStreaming,
                "isProjectTrusted": lambda: self.settingsManager.is_project_trusted(),
                "getSignal": lambda: self.agent.signal,
                "abort": abort_handler,
                "hasPendingMessages": lambda: self.pendingMessageCount > 0,
                "shutdown": shutdown_handler,
                "getContextUsage": lambda: self.getContextUsage(),
                "compact": compact_handler,
                "getSystemPrompt": lambda: self.system_prompt,
                "getSystemPromptOptions": lambda: self._base_system_prompt_options,
            },
            {
                "registerProvider": register_provider,
                "unregisterProvider": unregister_provider,
            },
        )

    def _refresh_tool_registry(self, options: dict[str, Any] | None = None) -> None:
        options = options or {}
        previous_registry_names = set(self._tool_registry.keys())
        previous_active_tool_names = self.getActiveToolNames()
        allowed_tool_names = self._allowed_tool_names
        excluded_tool_names = self._excluded_tool_names

        def is_allowed_tool(name: str) -> bool:
            allowed = not allowed_tool_names or tool_name_matches(
                name, allowed_tool_names
            )
            excluded = excluded_tool_names is not None and tool_name_matches(
                name, excluded_tool_names
            )
            return allowed and not excluded

        registered_tools = self._extension_runner.get_all_registered_tools()
        sdk_tools: list[RegisteredTool] = [
            {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<sdk:{definition['name']}>", {"source": "sdk"}
                ),
            }
            for definition in self._custom_tools
        ]
        all_custom_tools = [*registered_tools, *sdk_tools]
        all_custom_tools = [
            tool
            for tool in all_custom_tools
            if is_allowed_tool(tool["definition"]["name"])
        ]

        definition_registry: dict[str, ToolDefinitionEntry] = {
            name: {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<builtin:{name}>", {"source": "builtin"}
                ),
            }
            for name, definition in self._base_tool_definitions.items()
            if is_allowed_tool(name)
        }
        for tool in all_custom_tools:
            definition_registry[tool["definition"]["name"]] = {
                "definition": tool["definition"],
                "sourceInfo": tool["sourceInfo"],
            }

        self._tool_definitions = definition_registry
        self._tool_prompt_snippets = {}
        for entry in definition_registry.values():
            definition = entry["definition"]
            snippet = self._normalize_prompt_snippet(definition.get("promptSnippet"))
            if snippet:
                self._tool_prompt_snippets[definition["name"]] = snippet

        self._tool_prompt_guidelines = {}
        for entry in definition_registry.values():
            definition = entry["definition"]
            guidelines = self._normalize_prompt_guidelines(
                definition.get("promptGuidelines")
            )
            if len(guidelines) > 0:
                self._tool_prompt_guidelines[definition["name"]] = guidelines

        runner = self._extension_runner
        wrapped_extension_tools = wrap_registered_tools(all_custom_tools, runner)
        builtin_registered: list[RegisteredTool] = [
            {
                "definition": definition,
                "sourceInfo": create_synthetic_source_info(
                    f"<builtin:{definition['name']}>", {"source": "builtin"}
                ),
            }
            for definition in self._base_tool_definitions.values()
            if is_allowed_tool(definition["name"])
        ]
        wrapped_built_in_tools = wrap_registered_tools(builtin_registered, runner)

        tool_registry: dict[str, AgentTool] = {
            tool.name: tool for tool in wrapped_built_in_tools
        }
        for tool in wrapped_extension_tools:
            tool_registry[tool.name] = tool
        self._tool_registry = tool_registry

        next_active_tool_names = list(
            options["activeToolNames"]
            if options.get("activeToolNames") is not None
            else previous_active_tool_names
        )
        next_active_tool_names = [
            name for name in next_active_tool_names if is_allowed_tool(name)
        ]

        if allowed_tool_names:
            for tool_name in self._tool_registry:
                if is_allowed_tool(tool_name):
                    next_active_tool_names.append(tool_name)
        elif options.get("includeAllExtensionTools"):
            for tool in wrapped_extension_tools:
                next_active_tool_names.append(tool.name)
        elif options.get("activeToolNames") is None:
            for tool_name in self._tool_registry:
                if tool_name not in previous_registry_names:
                    next_active_tool_names.append(tool_name)

        self.setActiveToolsByName(list(dict.fromkeys(next_active_tool_names)))

    def _build_runtime(self, options: dict[str, Any]) -> None:
        auto_resize_images = self.settingsManager.get_image_auto_resize()
        shell_command_prefix = self.settingsManager.get_shell_command_prefix()
        shell_path = self.settingsManager.get_shell_path()
        base_tool_definitions: dict[str, Any]
        if self._base_tools_override:
            base_tool_definitions = {
                name: create_tool_definition_from_agent_tool(tool)
                for name, tool in self._base_tools_override.items()
            }
        else:
            bash_options: BashToolOptions = {}
            if shell_command_prefix is not None:
                bash_options["command_prefix"] = shell_command_prefix
            if shell_path is not None:
                bash_options["shell_path"] = shell_path
            tools_options: ToolsOptions = {
                "read": {"autoResizeImages": auto_resize_images},
                "bash": bash_options,
            }
            # create_all_tool_definitions 返回更精确的 ToolName 键类型；
            # 这里只把它当作通用工具表使用。
            base_tool_definitions = cast(
                "dict[str, Any]", create_all_tool_definitions(self._cwd, tools_options)
            )

        self._base_tool_definitions = dict(base_tool_definitions)

        extensions_result = self._resource_loader.get_extensions()
        flag_values = options.get("flagValues")
        if flag_values:
            for name, value in flag_values.items():
                extensions_result["runtime"].set_flag_value(name, value)

        self._extension_runner = ExtensionRunner(
            extensions_result["extensions"],
            extensions_result["runtime"],
            self._cwd,
            self.sessionManager,
            self._model_registry,
        )
        if self._extension_runner_ref is not None:
            self._extension_runner_ref["current"] = self._extension_runner
        self._bind_extension_core(self._extension_runner)
        self._apply_extension_bindings(self._extension_runner)

        default_active_tool_names = (
            list(self._base_tools_override.keys())
            if self._base_tools_override
            else ["read", "bash", "edit", "write"]
        )
        base_active_tool_names = (
            options["activeToolNames"]
            if options.get("activeToolNames") is not None
            else default_active_tool_names
        )
        self._refresh_tool_registry(
            {
                "activeToolNames": base_active_tool_names,
                "includeAllExtensionTools": options.get("includeAllExtensionTools"),
            }
        )

    async def reload(self, options: dict[str, Any] | None = None) -> None:
        """重新加载设置、资源与扩展运行时。"""
        options = options or {}
        previous_flag_values = self._extension_runner.get_flag_values()
        await emit_session_shutdown_event(
            self._extension_runner, {"type": "session_shutdown", "reason": "reload"}
        )
        await self.settingsManager.reload()
        self.syncQueueModesFromSettings()
        await self._resource_loader.reload()
        self._build_runtime(
            {
                "activeToolNames": self.getActiveToolNames(),
                "flagValues": previous_flag_values,
                "includeAllExtensionTools": True,
            }
        )

        has_bindings = (
            self._extension_ui_context
            or self._extension_command_context_actions
            or self._extension_shutdown_handler
            or self._extension_error_listener
        )
        if has_bindings:
            before_session_start = options.get("beforeSessionStart")
            if before_session_start:
                await maybe_await(before_session_start())
            await self._extension_runner.emit(
                {
                    "type": "session_start",
                    "reason": "reload",
                    "previousSessionFile": None,
                }
            )
            await self.extendResourcesFromExtensions("reload")

    # =========================================================================
    # Auto-Retry
    # =========================================================================

    def _is_non_retryable_provider_limit_error(self, error_message: str) -> bool:
        return bool(
            re.search(
                r"GoUsageLimitError|FreeUsageLimitError|Monthly usage limit reached|available balance|"
                r"insufficient_quota|out of budget|quota exceeded|billing",
                error_message,
                re.IGNORECASE,
            )
        )

    def _is_retryable_error(self, message: dict[str, Any]) -> bool:
        """检查错误是否可重试（过载、限流、服务器错误）。

        上下文溢出错误不可重试（由压缩处理）。
        """
        if message.get("stopReason") != "error" or not message.get("errorMessage"):
            return False

        # Context overflow is handled by compaction, not retry
        context_window = self.model.get("contextWindow") or 0 if self.model else 0
        if is_context_overflow(cast("AssistantMessage", message), context_window):
            return False

        err = message["errorMessage"]
        if self._is_non_retryable_provider_limit_error(err):
            return False
        # Match: overloaded_error, provider returned error, rate limit, 429, 500, 502, 503, 504,
        # service unavailable, network/connection errors (including connection lost), WebSocket
        # transport closes/errors, fetch failed, premature stream endings, HTTP/2 closed before
        # response, terminated, retry delay exceeded
        return bool(
            re.search(
                r"overloaded|provider.?returned.?error|rate.?limit|too many requests|429|500|502|503|504|"
                r"service.?unavailable|server.?error|internal.?error|network.?error|connection.?error|"
                r"connection.?refused|connection.?lost|websocket.?closed|websocket.?error|"
                r"other side closed|fetch failed|upstream.?connect|reset before headers|socket hang up|"
                r"ended without|stream ended before message_stop|http2 request did not get a response|"
                r"timed? out|timeout|terminated|retry delay",
                err,
                re.IGNORECASE,
            )
        )

    async def _prepare_retry(self, message: dict[str, Any]) -> bool:
        """为指数退避的继续重试准备可重试错误。

        调用方应继续 agent 时返回 true，否则 false。
        """
        settings = self.settingsManager.get_retry_settings()
        if not settings["enabled"]:
            return False

        self._retry_attempt += 1

        if self._retry_attempt > settings["maxRetries"]:
            # Preserve the completed attempt count so post-run handling can emit the final failure.
            self._retry_attempt -= 1
            return False

        delay_ms = settings["baseDelayMs"] * 2 ** (self._retry_attempt - 1)

        self._emit(
            {
                "type": "auto_retry_start",
                "attempt": self._retry_attempt,
                "maxAttempts": settings["maxRetries"],
                "delayMs": delay_ms,
                "errorMessage": message.get("errorMessage") or "Unknown error",
            }
        )

        # Remove error message from agent state (keep in session for history)
        messages = self.agent.state.messages
        if len(messages) > 0 and messages[-1].get("role") == "assistant":
            self.agent.set_messages(messages[: len(messages) - 1])

        # Wait with exponential backoff (abortable)
        self._retry_abort_controller = AbortController()
        try:
            await sleep(delay_ms, self._retry_abort_controller.signal)
        except Exception:  # noqa: BLE001 - Aborted during sleep; emit end event so UI can clean up
            attempt = self._retry_attempt
            self._retry_attempt = 0
            self._emit(
                {
                    "type": "auto_retry_end",
                    "success": False,
                    "attempt": attempt,
                    "finalError": "Retry cancelled",
                }
            )
            return False
        finally:
            self._retry_abort_controller = None

        return True

    def abortRetry(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消进行中的重试。"""
        if self._retry_abort_controller:
            self._retry_abort_controller.abort()

    @property
    def isRetrying(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """自动重试是否正在进行。"""
        return self._retry_abort_controller is not None

    @property
    def autoRetryEnabled(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否启用自动重试。"""
        return self.settingsManager.get_retry_enabled()

    def setAutoRetryEnabled(self, enabled: bool) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """切换自动重试设置。"""
        self.settingsManager.set_retry_enabled(enabled)

    # =========================================================================
    # Bash Execution
    # =========================================================================

    async def executeBash(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        command: str,
        onChunk: Callable[[str], Any] | None = None,  # noqa: N803 - AgentSession 公共 API/待全仓同步
        options: dict[str, Any] | None = None,
    ) -> BashResult:
        """执行 bash 命令。

        将结果加入 agent 上下文与会话。

        ``options.excludeFromContext``：为真时命令输出不发送给 LLM（!! 前缀）。
        ``options.operations``：用于远程执行的自定义 BashOperations。
        """
        options = options or {}
        self._bash_abort_controller = AbortController()

        # Apply command prefix if configured (e.g., "shopt -s expand_aliases" for alias support)
        prefix = self.settingsManager.get_shell_command_prefix()
        shell_path = self.settingsManager.get_shell_path()
        resolved_command = f"{prefix}\n{command}" if prefix else command

        try:
            result = await execute_bash_with_operations(
                resolved_command,
                self.sessionManager.get_cwd(),
                options.get("operations")
                or create_local_bash_operations({"shell_path": shell_path}),
                {
                    "onChunk": onChunk,
                    "signal": self._bash_abort_controller.signal,
                },
            )

            self.recordBashResult(command, result, options)
            return result
        finally:
            self._bash_abort_controller = None

    def recordBashResult(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        command: str,
        result: BashResult,
        options: dict[str, Any] | None = None,
    ) -> None:
        """在会话历史中记录 bash 执行结果。

        供 executeBash 以及自行处理 bash 执行的扩展使用。
        """
        options = options or {}
        bash_message: BashExecutionMessage = {
            "role": "bashExecution",
            "command": command,
            "output": result["output"],
            "exitCode": result["exitCode"],
            "cancelled": result["cancelled"],
            "truncated": result["truncated"],
            "timestamp": now_ms(),
        }
        if (full_output_path := result.get("fullOutputPath")) is not None:
            bash_message["fullOutputPath"] = full_output_path
        if (exclude_from_context := options.get("excludeFromContext")) is not None:
            bash_message["excludeFromContext"] = cast("bool", exclude_from_context)

        # If agent is streaming, defer adding to avoid breaking tool_use/tool_result ordering
        if self.isStreaming:
            # Queue for later - will be flushed on agent_end
            self._pending_bash_messages.append(bash_message)
        else:
            # Add to agent state immediately
            self.agent.append_message(cast(Any, bash_message))

            # Save to session
            self.sessionManager.append_message(bash_message)

    def abortBash(self) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """取消正在运行的 bash 命令。"""
        if self._bash_abort_controller:
            self._bash_abort_controller.abort()

    @property
    def isBashRunning(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """bash 命令是否正在运行。"""
        return self._bash_abort_controller is not None

    @property
    def hasPendingBashMessages(self) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """是否有待 flush 的 bash 消息。"""
        return len(self._pending_bash_messages) > 0

    def _flush_pending_bash_messages(self) -> None:
        """将待处理 bash 消息 flush 到 agent 状态与会话。

        agent turn 完成后调用，以维持正确的消息顺序。
        """
        if len(self._pending_bash_messages) == 0:
            return

        for bash_message in self._pending_bash_messages:
            # Add to agent state
            self.agent.append_message(cast(Any, bash_message))

            # Save to session
            self.sessionManager.append_message(bash_message)

        self._pending_bash_messages = []

    # =========================================================================
    # Session Management
    # =========================================================================

    def setSessionName(self, name: str) -> None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """为当前会话设置显示名称。"""
        self.sessionManager.append_session_info(name)
        self._emit(
            {
                "type": "session_info_changed",
                "name": self.sessionManager.get_session_name(),
            }
        )

    # =========================================================================
    # Tree Navigation
    # =========================================================================

    async def navigateTree(  # noqa: N802 - AgentSession 公共 API/待全仓同步
        self,
        targetId: str,  # noqa: N803 - AgentSession 公共 API/待全仓同步
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """导航到会话树中的不同节点。

        与创建新会话文件的 fork() 不同，此操作留在同一文件中。

        ``options.summarize``：用户是否希望摘要被放弃的分支。
        ``options.customInstructions``：摘要器的自定义指令。
        ``options.replaceInstructions``：为真时 customInstructions 替换默认提示词。
        ``options.label``：附加到分支摘要条目的标签。

        返回包含 editorText（若为用户消息）与 cancelled 状态的结果。
        """
        options = options or {}
        old_leaf_id = self.sessionManager.get_leaf_id()

        # No-op if already at target
        if targetId == old_leaf_id:
            return {"cancelled": False}

        # Model required for summarization
        if options.get("summarize") and not self.model:
            raise RuntimeError("No model available for summarization")

        target_entry = self.sessionManager.get_entry(targetId)
        if not target_entry:
            raise RuntimeError(f"Entry {targetId} not found")

        # Collect entries to summarize (from old leaf to common ancestor)
        collected = await collect_entries_for_branch_summary(
            self.sessionManager, old_leaf_id, targetId
        )
        entries_to_summarize = collected.get("entries") or []
        common_ancestor_id = collected.get("commonAncestorId")

        # Prepare event data - mutable so extensions can override
        custom_instructions = options.get("customInstructions")
        replace_instructions = options.get("replaceInstructions")
        label = options.get("label")

        preparation: TreePreparation = {
            "targetId": targetId,
            "oldLeafId": old_leaf_id,
            "commonAncestorId": common_ancestor_id,
            "entriesToSummarize": entries_to_summarize,
            "userWantsSummary": bool(options.get("summarize")),
            "customInstructions": custom_instructions,
            "replaceInstructions": replace_instructions,
            "label": label,
        }

        # Set up abort controller for summarization
        self._branch_summary_abort_controller = AbortController()

        try:
            extension_summary: dict[str, Any] | None = None
            from_extension = False

            # Emit session_before_tree event
            if self._extension_runner.has_handlers("session_before_tree"):
                result = await self._extension_runner.emit(
                    {
                        "type": "session_before_tree",
                        "preparation": preparation,
                        "signal": self._branch_summary_abort_controller.signal,
                    }
                )

                if result and result.get("cancel"):
                    return {"cancelled": True}

                if result and result.get("summary") and options.get("summarize"):
                    extension_summary = result["summary"]
                    from_extension = True

                # Allow extensions to override instructions and label
                if result and result.get("customInstructions") is not None:
                    custom_instructions = result["customInstructions"]
                if result and result.get("replaceInstructions") is not None:
                    replace_instructions = result["replaceInstructions"]
                if result and result.get("label") is not None:
                    label = result["label"]

            # Run default summarizer if needed
            summary_text: str | None = None
            summary_details: Any = None
            summary_usage: Any = None
            if (
                options.get("summarize")
                and len(entries_to_summarize) > 0
                and not extension_summary
            ):
                model = self.model
                if model is None:
                    raise RuntimeError(format_no_model_selected_message())
                auth = await self._get_required_request_auth(model)
                branch_summary_settings = (
                    self.settingsManager.get_branch_summary_settings()
                )
                result = await generate_branch_summary(
                    entries_to_summarize,
                    {
                        "models": _CompactionModels(
                            auth.get("apiKey"),
                            auth.get("headers"),
                            auth.get("env"),
                            self.agent.stream_fn,
                        ),
                        "model": model,
                        "signal": self._branch_summary_abort_controller.signal,
                        "customInstructions": custom_instructions,
                        "replaceInstructions": replace_instructions,
                        "reserveTokens": branch_summary_settings["reserveTokens"],
                    },
                )
                if not result["ok"]:
                    error = result["error"]
                    if getattr(error, "code", None) == "aborted":
                        return {"cancelled": True, "aborted": True}
                    raise RuntimeError(str(error))
                branch_summary = result.get("value") or {}
                summary_usage = branch_summary.get("usage")
                summary_text = branch_summary.get("summary")
                summary_details = {
                    "readFiles": branch_summary.get("readFiles") or [],
                    "modifiedFiles": branch_summary.get("modifiedFiles") or [],
                }
            elif extension_summary:
                summary_text = extension_summary.get("summary")
                summary_details = extension_summary.get("details")
                summary_usage = extension_summary.get("usage")

            # Determine the new leaf position based on target type
            new_leaf_id: str | None
            editor_text: str | None = None

            if (
                target_entry.get("type") == "message"
                and target_entry["message"].get("role") == "user"
            ):
                # User message: leaf = parent (null if root), text goes to editor
                new_leaf_id = target_entry.get("parentId")
                editor_text = self._extract_user_message_text(
                    target_entry["message"].get("content")
                )
            elif target_entry.get("type") == "custom_message":
                # Custom message: leaf = parent (null if root), text goes to editor
                new_leaf_id = target_entry.get("parentId")
                content = target_entry.get("content")
                editor_text = (
                    content
                    if isinstance(content, str)
                    else "".join(
                        block.get("text") or ""
                        for block in (content or [])
                        if block.get("type") == "text"
                    )
                )
            else:
                # Non-user message: leaf = selected node
                new_leaf_id = targetId

            # Switch leaf (with or without summary)
            # Summary is attached at the navigation target position (newLeafId), not the old branch
            summary_entry: BranchSummaryEntry | None = None
            if summary_text:
                # Create summary at target position (can be null for root)
                summary_id = self.sessionManager.branch_with_summary(
                    new_leaf_id,
                    summary_text,
                    summary_details,
                    from_extension,
                    usage=summary_usage,
                )
                summary_entry = cast(
                    "BranchSummaryEntry | None",
                    self.sessionManager.get_entry(summary_id),
                )

                # Attach label to the summary entry
                if label:
                    self.sessionManager.append_label_change(summary_id, label)
            elif new_leaf_id is None:
                # No summary, navigating to root - reset leaf
                self.sessionManager.reset_leaf()
            else:
                # No summary, navigating to non-root
                self.sessionManager.branch(new_leaf_id)

            # Attach label to target entry when not summarizing (no summary entry to label)
            if label and not summary_text:
                self.sessionManager.append_label_change(targetId, label)

            # Update agent state
            session_context = self.sessionManager.build_session_context()
            self.agent.set_messages(session_context["messages"])

            # Emit session_tree event
            await self._extension_runner.emit(
                {
                    "type": "session_tree",
                    "newLeafId": self.sessionManager.get_leaf_id(),
                    "oldLeafId": old_leaf_id,
                    "summaryEntry": summary_entry,
                    "fromExtension": from_extension if summary_text else None,
                }
            )

            # Emit to custom tools

            return {
                "editorText": editor_text,
                "cancelled": False,
                "summaryEntry": summary_entry,
            }
        finally:
            self._branch_summary_abort_controller = None

    def getUserMessagesForForking(self) -> list[dict[str, str]]:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取会话中所有用户消息，供 fork 选择器使用。"""
        entries = self.sessionManager.get_entries()
        result: list[dict[str, str]] = []

        for entry in entries:
            if entry.get("type") != "message":
                continue
            if entry["message"].get("role") != "user":
                continue

            text = self._extract_user_message_text(entry["message"].get("content"))
            if text:
                result.append({"entryId": entry["id"], "text": text})

        return result

    def _extract_user_message_text(self, content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(
                block.get("text") or ""
                for block in content
                if block.get("type") == "text"
            )
        return ""

    def getSessionStats(self) -> SessionStats:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取会话统计。"""
        state = self.state
        user_messages = len([m for m in state.messages if m.get("role") == "user"])
        assistant_messages = len(
            [m for m in state.messages if m.get("role") == "assistant"]
        )
        tool_results = len([m for m in state.messages if m.get("role") == "toolResult"])

        tool_calls = 0
        totals = {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "cost": 0.0,
        }

        def add_usage(usage: Any) -> None:
            if not isinstance(usage, dict):
                return
            for field in ("input", "output", "cacheRead", "cacheWrite"):
                totals[field] += usage.get(field) or 0
            totals["cost"] += (usage.get("cost") or {}).get("total") or 0

        per_model: dict[str, dict[str, Any]] = {}

        def add_model_usage(provider: Any, model: Any, usage: Any) -> None:
            if not isinstance(provider, str) or not isinstance(model, str):
                return
            if not provider or not model or not isinstance(usage, dict):
                return
            key = f"{provider}/{model}"
            item = per_model.setdefault(
                key,
                {
                    "provider": provider,
                    "model": model,
                    "input": 0,
                    "output": 0,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "total": 0,
                    "cost": 0.0,
                },
            )
            for field in ("input", "output", "cacheRead", "cacheWrite"):
                item[field] += usage.get(field) or 0
            item["total"] = (
                item["input"] + item["output"] + item["cacheRead"] + item["cacheWrite"]
            )
            item["cost"] += (usage.get("cost") or {}).get("total") or 0

        for message in state.messages:
            if message.get("role") == "assistant":
                assistant_msg = cast("AssistantMessage", message)
                tool_calls += len(
                    [
                        c
                        for c in (assistant_msg.get("content") or [])
                        if c.get("type") == "toolCall"
                    ]
                )
                add_usage(assistant_msg.get("usage"))
                add_model_usage(
                    assistant_msg.get("provider"),
                    assistant_msg.get("model"),
                    assistant_msg.get("usage"),
                )

        # 用量条目与摘要条目不进入模型上下文，但计入会话成本。
        for entry in self.sessionManager.get_entries():
            if entry.get("type") in ("usage", "compaction", "branch_summary"):
                add_usage(entry.get("usage"))
                if entry.get("type") == "usage":
                    add_model_usage(
                        entry.get("provider"), entry.get("model"), entry.get("usage")
                    )

        return {
            "sessionFile": self.sessionFile,
            "sessionId": self.session_id,
            "userMessages": user_messages,
            "assistantMessages": assistant_messages,
            "toolCalls": tool_calls,
            "toolResults": tool_results,
            "totalMessages": len(state.messages),
            "tokens": {
                "input": totals["input"],
                "output": totals["output"],
                "cacheRead": totals["cacheRead"],
                "cacheWrite": totals["cacheWrite"],
                "total": totals["input"]
                + totals["output"]
                + totals["cacheRead"]
                + totals["cacheWrite"],
            },
            "cost": totals["cost"],
            "perModel": per_model,
            "contextUsage": self.getContextUsage(),
        }

    def getContextUsage(self) -> ContextUsage | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """返回当前上下文用量估算；无法可靠估算时 tokens 为 None。"""
        model = self.model
        if not model:
            return None

        context_window = model.get("contextWindow") or 0
        if context_window <= 0:
            return None

        # After compaction, the last assistant usage reflects pre-compaction context size.
        # We can only trust usage from an assistant that responded after the latest compaction.
        # If no such assistant exists, context token count is unknown until the next LLM response.
        branch_entries = self.sessionManager.get_branch()
        latest_compaction = get_latest_compaction_entry(branch_entries)

        if latest_compaction:
            # Check if there's a valid assistant usage after the compaction boundary
            compaction_index = -1
            for index, entry in enumerate(branch_entries):
                if entry is latest_compaction:
                    compaction_index = index
            has_post_compaction_usage = False
            for index in range(len(branch_entries) - 1, compaction_index, -1):
                entry = branch_entries[index]
                if (
                    entry.get("type") == "message"
                    and entry["message"].get("role") == "assistant"
                ):
                    assistant = entry["message"]
                    if assistant.get("stopReason") not in ("aborted", "error"):
                        context_tokens = calculate_context_tokens(
                            assistant.get("usage")
                        )
                        if context_tokens > 0:
                            has_post_compaction_usage = True
                            break

            if not has_post_compaction_usage:
                return {
                    "tokens": None,
                    "contextWindow": context_window,
                    "percent": None,
                }

        estimate = estimate_context_tokens(self.messages)
        percent = (estimate["tokens"] / context_window) * 100

        return {
            "tokens": estimate["tokens"],
            "contextWindow": context_window,
            "percent": percent,
        }

    async def exportToHtml(self, outputPath: str | None = None) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """将会话导出为 HTML。

        ``outputPath``：可选输出路径（默认会话目录）。

        返回导出文件的路径。
        """
        configured_theme_name = self.settingsManager.get_theme()
        theme_name = (
            configured_theme_name
            if configured_theme_name and get_theme_by_name(configured_theme_name)
            else None
        )

        # Create tool renderer if we have an extension runner (for custom tool HTML rendering)
        tool_renderer: ToolHtmlRenderer = create_tool_html_renderer(
            {
                "getToolDefinition": lambda name: self.getToolDefinition(name),
                "theme": theme,
                "cwd": self.sessionManager.get_cwd(),
            }
        )

        return await export_session_to_html(
            self.sessionManager,
            self.state,
            {
                "outputPath": outputPath,
                "themeName": theme_name,
                "toolRenderer": tool_renderer,
            },
        )

    def exportToJsonl(self, outputPath: str | None = None) -> str:  # noqa: N802, N803 - AgentSession 公共 API/待全仓同步
        """将当前会话分支导出为 JSONL 文件。

        写入会话头，随后是当前分支路径上的所有条目。

        ``outputPath``：目标文件路径；省略时在 cwd 生成带时间戳的文件。

        返回解析后的输出文件路径。
        """
        file_path = resolve_path(
            outputPath
            if outputPath is not None
            else f"session-{re.sub(r'[:.]', '-', iso_now())}.jsonl",
            os.getcwd(),
        )
        directory = os.path.dirname(file_path)
        if directory and not os.path.exists(directory):
            os.makedirs(directory, exist_ok=True)

        header: SessionHeader = {
            "type": "session",
            "version": CURRENT_SESSION_VERSION,
            "id": self.sessionManager.get_session_id(),
            "timestamp": iso_now(),
            "cwd": self.sessionManager.get_cwd(),
        }

        branch_entries = self.sessionManager.get_branch()
        lines = [json.dumps(header, separators=(",", ":"))]

        # Re-chain parentIds to form a linear sequence
        prev_id: str | None = None
        for entry in branch_entries:
            linear = dict(entry)
            linear["parentId"] = prev_id
            lines.append(json.dumps(linear, separators=(",", ":")))
            prev_id = entry["id"]

        Path(file_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
        return file_path

    # =========================================================================
    # Utilities
    # =========================================================================

    def getLastAssistantText(self) -> str | None:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取最后一条 assistant 消息的文本内容。

        供 /copy 命令使用。

        返回文本内容；若无 assistant 消息则返回 None。
        """
        last_assistant = None
        for message in reversed(self.messages):
            if message.get("role") != "assistant":
                continue
            msg = message
            # Skip aborted messages with no content
            if (
                msg.get("stopReason") == "aborted"
                and len(msg.get("content") or []) == 0
            ):
                continue
            last_assistant = cast("AssistantMessage", msg)
            break

        if not last_assistant:
            return None

        text = ""
        for content in last_assistant.get("content") or []:
            if content.get("type") == "text":
                text += content.get("text") or ""

        return text.strip() or None

    # =========================================================================
    # Extension System
    # =========================================================================

    def createReplacedSessionContext(self) -> ReplacedSessionContext:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """创建替换会话后使用的命令上下文。"""
        # 源码克隆命令上下文并覆写两个发送方法；协议没有可变成员，运行时靠实例属性覆盖。
        context = cast("Any", self._extension_runner.create_command_context())
        context.sendMessage = lambda message, options=None: self.sendCustomMessage(
            message, options
        )
        context.sendUserMessage = lambda content, options=None: self.sendUserMessage(
            content, options
        )
        return cast("ReplacedSessionContext", context)

    def hasExtensionHandlers(self, event_type: str) -> bool:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """检查扩展是否对特定事件类型有处理器。"""
        return self._extension_runner.has_handlers(event_type)

    @property
    def extensionRunner(self) -> ExtensionRunner:  # noqa: N802 - AgentSession 公共 API/待全仓同步
        """获取 extension runner（用于设置 UI 上下文与错误处理器）。"""
        return self._extension_runner
