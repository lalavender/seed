"""``/goal`` 扩展：设定目标后持续执行，直到目标完成、暂停或阻塞。

安装：把本文件放入项目的 ``.seed/extensions/`` 或全局
``~/.seed/agent/extensions/``，也可以用 ``seed -e <path>`` 临时加载。

命令：

- ``/goal <目标>``：设定目标并立即开始执行。
- ``/goal`` / ``/goal status``：查看当前目标及进度。
- ``/goal-pause``：暂停目标，停止自动续跑。
- ``/goal-resume``：恢复暂停或阻塞的目标。
- ``/goal max [N]``：设置最大续跑轮数，默认 30；0 表示不限制。
- ``/goal-tasks``：查看当前任务计划。
- ``/goal-verify [命令]``：设置完成前自动运行的验证命令。
- ``/goal-audit [on|off]``：开启/关闭独立只读审计。
- ``/goal-done``：手动标记目标完成。
- ``/goal-clear``：清除目标。

模型通过 ``goal_update`` 工具报告终态：

- ``complete``：目标已完成并验证；
- ``blocked``：同一个阻塞连续出现三轮后报告；扩展自身也会检测：同一段
  阻塞说明连续出现三轮、或连续 3 轮没有实质进度（未修改文件、任务计划
  无变化）时自动阻塞；
- ``paused``：需要用户决策或外部操作时报告。

模型通过 ``goal_plan`` 设置任务计划，通过 ``goal_task`` 更新单个任务状态。
有未完成任务时，``goal_update(complete)`` 会被拒绝。

目标状态写入会话自定义条目，恢复会话时自动还原。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from agent.harness.session import SessionManager
from coding_agent.core.resource_loader import DefaultResourceLoader
from coding_agent.core.sdk import create_agent_session
from coding_agent.core.settings_manager import SettingsManager

if TYPE_CHECKING:
    from coding_agent.core.extensions.types import (
        AgentEndEvent,
        AgentStartEvent,
        BeforeAgentStartEvent,
        ExtensionAPI,
        ExtensionCommandContext,
        ExtensionContext,
        SessionStartEvent,
        ToolCallEvent,
        ToolDefinition,
    )

GOAL_ENTRY_TYPE = "goal"
GOAL_TOOL_NAME = "goal_update"
GOAL_STATUS_KEY = "goal"

AUDITOR_SYSTEM_PROMPT = (
    "You are an independent completion auditor for a software engineering goal. "
    "You may inspect the workspace with read, grep, find, and ls only. Never "
    "modify files. The executor's completion claim is untrusted. Check the "
    "actual artifacts against the objective, task evidence, and verification "
    "requirements. End your final response with exactly one verdict line: "
    "<approved/> or <disapproved/>. If disapproved, list concrete missing work "
    "before the marker."
)

AUDITOR_TOOLS = ["read", "grep", "find", "ls"]

#: 新目标的默认最大续跑轮数；0 表示不限制。
DEFAULT_MAX_ROUNDS = 30
#: 连续无实质进度多少轮后自动阻塞。
NO_PROGRESS_LIMIT = 3
#: goal_update 连续多少次缺少合法 status 后自动暂停。
INVALID_UPDATE_LIMIT = 2
#: 视为"实质进度"的写类工具；读类工具与元工具不算。
MUTATING_TOOLS = frozenset({"edit", "write"})

GoalStatus = Literal["active", "paused", "blocked", "done"]
TaskStatus = Literal["pending", "active", "done", "skipped"]


@dataclass
class GoalTask:
    """目标计划中的一个扁平台账任务。"""

    id: str
    title: str
    status: TaskStatus = "pending"
    evidence: str | None = None


@dataclass
class GoalState:
    """当前目标的运行时状态，同时序列化到会话自定义条目。"""

    text: str
    status: GoalStatus = "active"
    rounds: int = 0
    summary: str | None = None
    reason: str | None = None
    suggested_action: str | None = None
    attempted_actions: list[str] = field(default_factory=list)
    max_rounds: int = DEFAULT_MAX_ROUNDS
    tasks: list[GoalTask] = field(default_factory=list)
    current_task_id: str | None = None
    block_completion: bool = True
    verify_command: str | None = None
    verification_failures: int = 0
    audit_enabled: bool = False
    audit_failures: int = 0


def extension(api: ExtensionAPI) -> None:
    """注册 ``/goal`` 命令、``goal_update`` 工具和自动续跑钩子。"""
    state: GoalState | None = None

    # 本轮是否已经触发终态，用于阻止后续工具调用。
    turn_stopped = False
    # 本次 agent run 是否调用过工具，用于阻止纯聊天续跑。
    run_had_tool = False
    # 新目标或恢复目标的启动消息尚未入队，避免 agent_end 过早暂停。
    start_pending = False
    # 本轮是否通过 edit/write 修改过文件，用于熔断判定。
    run_mutated = False
    # 上一轮结束时的任务计划快照；不变且未修改文件视为没有实质进度。
    last_progress_sig: tuple[tuple[str, str, str | None], ...] = ()
    # 连续没有实质进度的轮数。
    no_progress_rounds = 0
    # 连续无进度轮里重复出现的阻塞说明（归一化后）与连续次数。
    blocker_text = ""
    blocker_rounds = 0
    # goal_update 连续缺少合法 status 的次数。
    invalid_updates = 0

    # ------------------------------------------------------------------ 状态

    def persist() -> None:
        api.appendEntry(GOAL_ENTRY_TYPE, _serialize_goal(state))

    def update_status(ctx: ExtensionContext) -> None:
        ctx.ui.setStatus(GOAL_STATUS_KEY, _status_text(state))

    def reset_progress() -> None:
        nonlocal no_progress_rounds, last_progress_sig, invalid_updates, run_mutated
        nonlocal blocker_text, blocker_rounds
        no_progress_rounds = 0
        invalid_updates = 0
        run_mutated = False
        blocker_text = ""
        blocker_rounds = 0
        last_progress_sig = _progress_signature(state)

    def finish(summary: str, ctx: ExtensionContext) -> None:
        nonlocal state
        if state is None:
            return
        state.status = "done"
        state.summary = summary
        state.reason = None
        state.suggested_action = None
        state.attempted_actions = []
        state.verification_failures = 0
        state.audit_failures = 0
        persist()
        update_status(ctx)
        ctx.ui.notify(f"目标已完成：{summary}", "info")

    def set_inactive(
        status: Literal["paused", "blocked"],
        reason: str,
        ctx: ExtensionContext,
        suggested_action: str | None = None,
        attempted_actions: list[str] | None = None,
    ) -> None:
        nonlocal state
        if state is None:
            return
        state.status = status
        state.reason = reason
        state.suggested_action = suggested_action
        state.attempted_actions = attempted_actions or []
        persist()
        update_status(ctx)
        label = "暂停" if status == "paused" else "阻塞"
        extra = f"\n建议：{suggested_action}" if suggested_action else ""
        ctx.ui.notify(
            f"目标已{label}：{reason}{extra}\n使用 /goal-resume 继续，/goal-clear 清除。",
            "warning",
        )

    # ------------------------------------------------------------------ 命令

    def command_no_goal(ctx: ExtensionCommandContext) -> None:
        ctx.ui.notify("没有进行中的目标。用法：/goal <目标>", "info")

    async def handle_goal(args: str, ctx: ExtensionCommandContext) -> None:
        nonlocal state, start_pending
        text = args.strip()
        if not text:
            ctx.ui.notify(
                "用法：/goal <目标>；状态与控制见 /goal-status、/goal-pause、"
                "/goal-resume、/goal-clear。",
                "info",
            )
            return
        state = GoalState(
            text=text,
            audit_enabled=state.audit_enabled if state is not None else False,
        )
        reset_progress()
        persist()
        update_status(ctx)
        ctx.ui.notify(f"已设定目标：{text}", "info")
        start_pending = True
        api.sendUserMessage(
            _start_prompt(state),
            {"deliverAs": "followUp"},
        )

    async def handle_goal_status(_args: str, ctx: ExtensionCommandContext) -> None:
        ctx.ui.notify(_describe(state), "info")

    async def handle_goal_tasks(_args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        ctx.ui.notify(_format_tasks(state), "info")

    async def handle_goal_clear(_args: str, ctx: ExtensionCommandContext) -> None:
        nonlocal state
        if state is None:
            command_no_goal(ctx)
            return
        state = None
        reset_progress()
        persist()
        update_status(ctx)
        ctx.ui.notify("已清除目标，停止自动执行。", "info")

    async def handle_goal_pause(_args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        if state.status != "active":
            ctx.ui.notify(_describe(state), "info")
            return
        set_inactive("paused", "用户通过 /goal-pause 暂停。", ctx)

    async def handle_goal_resume(_args: str, ctx: ExtensionCommandContext) -> None:
        nonlocal state, start_pending
        if state is None:
            command_no_goal(ctx)
            return
        if state.status == "active":
            ctx.ui.notify("目标正在进行中。", "info")
            return
        if state.status == "done":
            ctx.ui.notify("目标已完成。使用 /goal <新目标> 开始新目标。", "info")
            return
        state.status = "active"
        state.rounds = 0
        reset_progress()
        state.reason = None
        state.suggested_action = None
        state.attempted_actions = []
        state.verification_failures = 0
        state.audit_failures = 0
        persist()
        update_status(ctx)
        ctx.ui.notify("已恢复目标。", "info")
        start_pending = True
        api.sendUserMessage(
            _resume_prompt(state),
            {"deliverAs": "followUp"},
        )

    async def handle_goal_done(_args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        if state.status == "done":
            ctx.ui.notify("目标已经完成。", "info")
            return
        finish("用户手动标记完成。", ctx)

    async def handle_goal_max(args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        raw = args.strip()
        if raw.isdigit():
            state.max_rounds = int(raw)
            persist()
            update_status(ctx)
            ctx.ui.notify(
                f"最大续跑轮数已设为 {state.max_rounds}。"
                if state.max_rounds > 0
                else "已取消最大续跑轮数限制。",
                "info",
            )
            return
        if raw:
            ctx.ui.notify("用法：/goal-max [N]；不带 N 查看当前值。", "info")
            return
        ctx.ui.notify(
            "最大续跑轮数：不限制。"
            if state.max_rounds == 0
            else f"最大续跑轮数：{state.max_rounds}。",
            "info",
        )

    async def handle_goal_verify(args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        raw = args.strip()
        if raw in ("", "status"):
            ctx.ui.notify(
                f"验证命令：{state.verify_command}"
                if state.verify_command
                else "未设置验证命令。完成目标时不会自动运行验证。",
                "info",
            )
            return
        if raw in ("clear", "off"):
            state.verify_command = None
            state.verification_failures = 0
            persist()
            update_status(ctx)
            ctx.ui.notify("已清除验证命令。", "info")
            return
        state.verify_command = raw[:1000]
        state.verification_failures = 0
        persist()
        update_status(ctx)
        ctx.ui.notify(
            f"验证命令已设置：{state.verify_command}\n"
            "完成目标时会自动执行；失败则拒绝完成。",
            "info",
        )

    async def handle_goal_audit(args: str, ctx: ExtensionCommandContext) -> None:
        if state is None:
            command_no_goal(ctx)
            return
        raw = args.strip()
        if raw == "":
            ctx.ui.notify(
                "独立审计：开启" if state.audit_enabled else "独立审计：关闭",
                "info",
            )
            return
        if raw not in ("on", "off"):
            ctx.ui.notify("用法：/goal-audit、/goal-audit on、/goal-audit off", "info")
            return
        state.audit_enabled = raw == "on"
        state.audit_failures = 0
        persist()
        update_status(ctx)
        ctx.ui.notify(
            "已开启独立审计：完成目标时由只读审计会话检查实际产物。"
            if state.audit_enabled
            else "已关闭独立审计：完成目标时不再运行审计会话。",
            "info",
        )

    # ------------------------------------------------------------------ 工具

    async def execute_goal_update(
        _tool_call_id: str,
        params: object,
        _signal: object,
        _on_update: object,
        ctx: ExtensionContext,
    ) -> dict[str, object]:
        nonlocal turn_stopped, invalid_updates
        if state is None:
            return _tool_result("没有进行中的目标。请等待用户执行 /goal <目标>。")
        if state.status != "active":
            return _tool_result(
                f"目标当前状态为 {state.status}。使用 /goal-resume 恢复，"
                "或 /goal-clear 清除后再操作。"
            )

        data = params if isinstance(params, dict) else {}
        status = str(data.get("status") or "").strip()
        summary = str(data.get("summary") or "").strip()
        reason = str(data.get("reason") or "").strip()
        suggested = str(data.get("suggested_action") or "").strip()
        attempted = _string_list(data.get("attempted_actions"))

        if status not in ("complete", "blocked", "paused"):
            invalid_updates += 1
            if invalid_updates >= INVALID_UPDATE_LIMIT:
                set_inactive(
                    "paused",
                    f"goal_update 连续 {INVALID_UPDATE_LIMIT} 次缺少合法 status，已暂停。",
                    ctx,
                    suggested_action=(
                        "检查模型的 goal_update 参数；恢复后重新尝试，"
                        "或用 /goal-done 手动完成。"
                    ),
                )
                turn_stopped = True
                return _tool_result(
                    "goal_update 参数连续无效，目标已暂停。"
                    "续跑已停止；用户需要 /goal-resume 或 /goal-clear。",
                    terminate=True,
                )
            return _tool_result(
                "status 必须是 complete、blocked 或 paused。目标保持 active；"
                "连续两次缺少合法 status 会暂停目标。"
            )

        invalid_updates = 0

        if status == "complete":
            if not summary:
                return _tool_result(
                    "goal_update(status='complete') 需要非空的 summary。"
                    "目标保持 active。"
                )
            pending = _pending_tasks(state)
            if state.tasks and state.block_completion and pending:
                return _tool_result(_completion_blocked_text(pending))
            verification_note = ""
            if state.verify_command:
                ok, output = await _run_verification(api, state.verify_command)
                if not ok:
                    state.verification_failures += 1
                    persist()
                    if state.verification_failures >= 3:
                        set_inactive(
                            "paused",
                            "验证命令连续失败 3 次，已暂停。",
                            ctx,
                        )
                        turn_stopped = True
                        return _tool_result(
                            "验证命令连续失败 3 次，目标已暂停。\n"
                            f"命令：{state.verify_command}\n{output}",
                            terminate=True,
                        )
                    return _tool_result(
                        "验证命令失败，目标未完成。\n"
                        f"命令：{state.verify_command}\n{output}"
                    )
                state.verification_failures = 0
                verification_note = f"\n\n验证命令通过：{state.verify_command}"
            audit_note = ""
            if state.audit_enabled:
                approved, report = await _run_auditor(ctx, state, summary)
                if not approved:
                    state.audit_failures += 1
                    persist()
                    if state.audit_failures >= 3:
                        set_inactive(
                            "paused",
                            "独立审计连续拒绝 3 次，已暂停。",
                            ctx,
                        )
                        turn_stopped = True
                        return _tool_result(
                            "独立审计连续拒绝 3 次，目标已暂停。\n" + report,
                            terminate=True,
                        )
                    return _tool_result("独立审计未通过，目标保持 active。\n" + report)
                state.audit_failures = 0
                audit_note = "\n\n独立审计通过。"
            finish(f"{summary}{verification_note}{audit_note}", ctx)
            turn_stopped = True
            return _tool_result(
                "目标已标记完成。立即停止，不要继续调用工具。",
                terminate=True,
            )

        if status == "blocked":
            if not reason:
                return _tool_result(
                    "goal_update(status='blocked') 需要非空的 reason。目标保持 active。"
                )
            set_inactive(
                "blocked",
                reason,
                ctx,
                suggested or None,
                attempted,
            )
            turn_stopped = True
            return _tool_result(
                "目标已标记阻塞。续跑已停止；用户需要 /goal-resume 或 "
                "/goal-clear。立即停止，不要继续调用工具。",
                terminate=True,
            )

        if status == "paused":
            if not reason:
                return _tool_result(
                    "goal_update(status='paused') 需要非空的 reason。目标保持 active。"
                )
            set_inactive(
                "paused",
                reason,
                ctx,
                suggested or None,
                attempted,
            )
            turn_stopped = True
            return _tool_result(
                "目标已暂停。续跑已停止；用户需要 /goal-resume 或 "
                "/goal-clear。立即停止，不要继续调用工具。",
                terminate=True,
            )

        # 校验已覆盖全部合法状态；防御未来新增状态。
        return _tool_result(
            "status 必须是 complete、blocked 或 paused。目标保持 active。"
        )

    api.registerTool(_goal_tool_definition(execute_goal_update))

    async def execute_goal_plan(
        _tool_call_id: str,
        params: object,
        _signal: object,
        _on_update: object,
        ctx: ExtensionContext,
    ) -> dict[str, object]:
        if state is None:
            return _tool_result("没有进行中的目标。请等待用户执行 /goal <目标>。")
        if state.status != "active":
            return _tool_result(
                f"目标当前状态为 {state.status}。使用 /goal-resume 恢复后再规划任务。"
            )

        data = params if isinstance(params, dict) else {}
        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return _tool_result("goal_plan 需要非空的 tasks 数组。目标保持 active。")
        if len(raw_tasks) > 50:
            return _tool_result("任务数量不能超过 50 个。目标保持 active。")

        existing = {task.id: task for task in state.tasks}
        tasks: list[GoalTask] = []
        seen: set[str] = set()
        for raw in raw_tasks:
            if not isinstance(raw, dict):
                return _tool_result("每个任务都必须是对象。目标保持 active。")
            task_id = str(raw.get("id") or "").strip()[:80]
            title = str(raw.get("title") or "").strip()[:200]
            if not task_id or not title:
                return _tool_result(
                    "每个任务都需要非空的 id 和 title。目标保持 active。"
                )
            if task_id in seen:
                return _tool_result(f"任务 id 重复：{task_id}。目标保持 active。")
            seen.add(task_id)
            previous = existing.get(task_id)
            tasks.append(
                GoalTask(
                    id=task_id,
                    title=title,
                    status=previous.status if previous else "pending",
                    evidence=previous.evidence if previous else None,
                )
            )

        state.tasks = tasks
        current = (
            _find_task(tasks, state.current_task_id)
            if state.current_task_id is not None
            else None
        )
        if current is None or current.status in ("done", "skipped"):
            state.current_task_id = _next_task_id(tasks)
        persist()
        update_status(ctx)
        return _tool_result(f"已设置 {len(tasks)} 个任务。{_task_progress_text(state)}")

    async def execute_goal_task(
        _tool_call_id: str,
        params: object,
        _signal: object,
        _on_update: object,
        ctx: ExtensionContext,
    ) -> dict[str, object]:
        if state is None:
            return _tool_result("没有进行中的目标。请等待用户执行 /goal <目标>。")
        if state.status != "active":
            return _tool_result(
                f"目标当前状态为 {state.status}。使用 /goal-resume 恢复后再更新任务。"
            )

        data = params if isinstance(params, dict) else {}
        task_id = str(data.get("task_id") or "").strip()
        status = str(data.get("status") or "").strip()
        evidence = str(data.get("evidence") or "").strip()

        if status not in ("pending", "active", "done", "skipped"):
            return _tool_result(
                "status 必须是 pending、active、done 或 skipped。目标保持 active。"
            )
        task = _find_task(state.tasks, task_id)
        if task is None:
            available = ", ".join(task.id for task in state.tasks[:10]) or "无"
            return _tool_result(f"找不到任务 {task_id!r}。可用任务：{available}")

        task.status = status
        if evidence:
            task.evidence = evidence[:500]
        if status == "active":
            for other in state.tasks:
                if other.id != task_id and other.status == "active":
                    other.status = "pending"
            state.current_task_id = task_id
        elif state.current_task_id == task_id:
            state.current_task_id = _next_task_id(state.tasks)

        persist()
        update_status(ctx)
        return _tool_result(
            f"任务 {task_id} 已更新为 {status}。{_task_progress_text(state)}"
        )

    api.registerTool(_goal_plan_tool_definition(execute_goal_plan))
    api.registerTool(_goal_task_tool_definition(execute_goal_task))

    # ------------------------------------------------------------------ 事件

    def on_agent_start(_event: AgentStartEvent, _ctx: ExtensionContext) -> None:
        nonlocal turn_stopped, run_had_tool, start_pending, run_mutated
        turn_stopped = False
        run_had_tool = False
        start_pending = False
        run_mutated = False

    def on_tool_call(
        event: ToolCallEvent, _ctx: ExtensionContext
    ) -> dict[str, object] | None:
        nonlocal run_had_tool, run_mutated
        run_had_tool = True
        if str(event.get("toolName") or "") in MUTATING_TOOLS:
            run_mutated = True
        if turn_stopped:
            return {
                "block": True,
                "reason": (
                    "A terminal goal_update already ran this turn. Stop now; "
                    "do not call more tools."
                ),
            }
        return None

    def on_session_start(_event: SessionStartEvent, ctx: ExtensionContext) -> None:
        nonlocal state, turn_stopped, run_had_tool, start_pending
        state = _restore_goal(ctx.sessionManager.get_branch())
        turn_stopped = False
        run_had_tool = False
        start_pending = False
        reset_progress()
        update_status(ctx)
        if state is None:
            return
        if state.status == "active":
            ctx.ui.notify(f"已恢复目标（第 {state.rounds} 轮）：{state.text}", "info")
        elif state.status in ("paused", "blocked"):
            label = "暂停" if state.status == "paused" else "阻塞"
            ctx.ui.notify(
                f"已恢复{label}的目标：{state.text}\n"
                f"原因：{state.reason or '未说明'}\n"
                "使用 /goal-resume 继续，/goal-clear 清除。",
                "warning",
            )

    def on_before_agent_start(
        event: BeforeAgentStartEvent, _ctx: ExtensionContext
    ) -> dict[str, str] | None:
        if state is None or state.status == "done":
            return None
        block = (
            _goal_block(state) if state.status == "active" else _inactive_block(state)
        )
        return {"systemPrompt": f"{event['systemPrompt']}\n\n{block}"}

    async def on_agent_end(event: AgentEndEvent, ctx: ExtensionContext) -> None:
        nonlocal state, start_pending, no_progress_rounds, last_progress_sig
        nonlocal blocker_text, blocker_rounds
        if state is None or state.status != "active":
            return

        last = _last_assistant(event["messages"])
        if last is None:
            return
        stop_reason = last.get("stopReason")
        if stop_reason == "aborted":
            set_inactive(
                "paused",
                "本轮执行被中止（用户或 provider）。",
                ctx,
            )
            return
        if stop_reason == "error":
            # 错误轮不自动续跑；下一次用户输入仍会触发一轮。
            return
        if start_pending:
            # 新目标/恢复目标的启动消息尚未进入队列，不能在这里暂停或续跑。
            return
        if ctx.hasPendingMessages():
            # 已有排队消息，它们会触发下一轮。
            return
        if not run_had_tool:
            set_inactive(
                "paused",
                "本轮没有调用任何工具，已暂停以避免空转。",
                ctx,
            )
            return
        if state.max_rounds > 0 and state.rounds >= state.max_rounds:
            set_inactive(
                "paused",
                f"已达到最大续跑轮数 {state.max_rounds}。",
                ctx,
            )
            return
        # 熔断：任务计划无变化且未用 edit/write 修改文件，视为没有实质进度。
        signature = _progress_signature(state)
        if run_mutated or signature != last_progress_sig:
            no_progress_rounds = 0
            blocker_text = ""
            blocker_rounds = 0
        else:
            no_progress_rounds += 1
            # 同一阻塞检测：连续无进度轮里重复出现的阻塞说明。
            text = _blocker_signature(_last_assistant_text(event["messages"]))
            if blocker_text and text == blocker_text:
                blocker_rounds += 1
            else:
                blocker_text = text
                blocker_rounds = 1
            if blocker_text and blocker_rounds >= NO_PROGRESS_LIMIT:
                snippet = " ".join(blocker_text.split())[:200]
                set_inactive(
                    "blocked",
                    f"同一个阻塞连续 {NO_PROGRESS_LIMIT} 轮未解决：{snippet}",
                    ctx,
                    suggested_action=(
                        "确认是否被架构/依赖阻塞；缩小目标后用 /goal-resume 继续。"
                    ),
                )
                return
            if no_progress_rounds >= NO_PROGRESS_LIMIT:
                set_inactive(
                    "blocked",
                    f"连续 {NO_PROGRESS_LIMIT} 轮没有实质进度"
                    "（未修改文件、任务计划无变化），已自动阻塞。",
                    ctx,
                    suggested_action=(
                        "确认是否被架构/依赖阻塞；缩小目标后用 /goal-resume 继续。"
                    ),
                )
                return
        last_progress_sig = signature

        state.rounds += 1
        persist()
        update_status(ctx)
        api.sendUserMessage(
            _continue_prompt(state),
            {"deliverAs": "followUp"},
        )
        # sendUserMessage 是 fire-and-forget；让出一次事件循环，确保 follow-up
        # 在 agent_end 结算前真正进入 agent 队列。
        await asyncio.sleep(0)

    api.registerCommand(
        "goal",
        {
            "description": "设定目标并持续执行，直到完成、暂停或阻塞",
            "handler": handle_goal,
        },
    )
    api.registerCommand(
        "goal-status",
        {"description": "查看当前目标与进度", "handler": handle_goal_status},
    )
    api.registerCommand(
        "goal-tasks",
        {"description": "查看当前任务计划", "handler": handle_goal_tasks},
    )
    api.registerCommand(
        "goal-pause",
        {"description": "暂停目标，停止自动续跑", "handler": handle_goal_pause},
    )
    api.registerCommand(
        "goal-resume",
        {"description": "恢复暂停或阻塞的目标", "handler": handle_goal_resume},
    )
    api.registerCommand(
        "goal-done",
        {"description": "手动标记目标完成", "handler": handle_goal_done},
    )
    api.registerCommand(
        "goal-max",
        {"description": "设置最大续跑轮数", "handler": handle_goal_max},
    )
    api.registerCommand(
        "goal-verify",
        {"description": "设置完成前的验证命令", "handler": handle_goal_verify},
    )
    api.registerCommand(
        "goal-audit",
        {"description": "开关独立只读审计", "handler": handle_goal_audit},
    )
    api.registerCommand(
        "goal-clear",
        {"description": "清除目标，停止自动执行", "handler": handle_goal_clear},
    )
    api.on("session_start", on_session_start)
    api.on("agent_start", on_agent_start)
    api.on("before_agent_start", on_before_agent_start)
    api.on("tool_call", on_tool_call)
    api.on("agent_end", on_agent_end)


# ============================================================================
# 辅助函数
# ============================================================================


def _goal_tool_definition(
    execute: Callable[..., Awaitable[dict[str, object]]],
) -> ToolDefinition:
    return {
        "name": GOAL_TOOL_NAME,
        "label": "Update goal",
        "description": (
            "Report a terminal goal outcome. Use complete only when the goal is "
            "fully achieved and verified and all planned tasks are done or "
            "skipped; blocked only after the same blocker persists for three "
            "consecutive turns; paused when a user decision or external action "
            "is required."
        ),
        "promptSnippet": "Complete, block, or pause the active goal",
        "promptGuidelines": [
            "Call goal_update(status='complete', summary='...') only when the "
            "goal is fully achieved and verified and tasks are done or skipped.",
            "Call goal_update(status='blocked', reason='...') after the same "
            "blocker persists for three consecutive turns.",
            "Call goal_update(status='paused', reason='...') when user input is "
            "required.",
            "After a successful terminal goal_update, stop immediately.",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "enum": ["complete", "blocked", "paused"],
                    "description": "Terminal outcome for the active goal.",
                },
                "summary": {
                    "type": "string",
                    "description": (
                        "Required for complete: concise summary of what was "
                        "accomplished and how it was verified."
                    ),
                },
                "reason": {
                    "type": "string",
                    "description": (
                        "Required for blocked or paused: concrete blocker or reason."
                    ),
                },
                "suggested_action": {
                    "type": "string",
                    "description": "Optional next step for the user.",
                },
                "attempted_actions": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 8,
                    "description": (
                        "Optional concrete actions already attempted against "
                        "the blocker."
                    ),
                },
            },
            "required": ["status"],
            "additionalProperties": False,
        },
        "executionMode": "sequential",
        "execute": execute,
    }


def _goal_plan_tool_definition(
    execute: Callable[..., Awaitable[dict[str, object]]],
) -> ToolDefinition:
    return {
        "name": "goal_plan",
        "label": "Set goal tasks",
        "description": (
            "Set or replace the flat task plan for the active goal. Each task "
            "needs a stable id and title. Existing task status and evidence are "
            "preserved when the id is unchanged."
        ),
        "promptSnippet": "Set or replace the active goal task plan",
        "promptGuidelines": [
            "For multi-step goals, create a flat task plan with goal_plan before "
            "starting implementation.",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 50,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {
                                "type": "string",
                                "description": "Stable task id, for example t1.",
                            },
                            "title": {
                                "type": "string",
                                "description": "Concrete task description.",
                            },
                        },
                        "required": ["id", "title"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["tasks"],
            "additionalProperties": False,
        },
        "executionMode": "sequential",
        "execute": execute,
    }


def _goal_task_tool_definition(
    execute: Callable[..., Awaitable[dict[str, object]]],
) -> ToolDefinition:
    return {
        "name": "goal_task",
        "label": "Update goal task",
        "description": (
            "Update one task in the active goal plan. Use active for the task "
            "being worked on, done or skipped when finished, and pending to "
            "reopen. Include evidence when marking a task done."
        ),
        "promptSnippet": "Update one goal task status",
        "promptGuidelines": [
            "Mark exactly one task active with goal_task while working on it.",
            "Mark tasks done with evidence, or skipped with a reason, before "
            "calling goal_update(complete).",
        ],
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Id of the task to update.",
                },
                "status": {
                    "type": "string",
                    "enum": ["pending", "active", "done", "skipped"],
                    "description": "New task status.",
                },
                "evidence": {
                    "type": "string",
                    "description": (
                        "Optional evidence or reason; recommended for done and "
                        "required in spirit for skipped."
                    ),
                },
            },
            "required": ["task_id", "status"],
            "additionalProperties": False,
        },
        "executionMode": "sequential",
        "execute": execute,
    }


def _serialize_goal(goal: GoalState | None) -> dict[str, object]:
    if goal is None:
        return {"status": "cleared"}
    return {
        "goal": goal.text,
        "status": goal.status,
        "rounds": goal.rounds,
        "summary": goal.summary,
        "reason": goal.reason,
        "suggested_action": goal.suggested_action,
        "attempted_actions": goal.attempted_actions,
        "max_rounds": goal.max_rounds,
        "tasks": [
            {
                "id": task.id,
                "title": task.title,
                "status": task.status,
                "evidence": task.evidence,
            }
            for task in goal.tasks
        ],
        "current_task_id": goal.current_task_id,
        "block_completion": goal.block_completion,
        "verify_command": goal.verify_command,
        "verification_failures": goal.verification_failures,
        "audit_enabled": goal.audit_enabled,
        "audit_failures": goal.audit_failures,
    }


def _restore_goal(entries: list[dict[str, object]]) -> GoalState | None:
    """从会话分支中找到最后一个目标条目并还原。"""
    for entry in reversed(entries):
        if entry.get("type") != "custom" or entry.get("customType") != GOAL_ENTRY_TYPE:
            continue

        data = entry.get("data")
        if not isinstance(data, dict):
            return None
        if data.get("status") == "cleared":
            return None

        text = data.get("goal")
        if not isinstance(text, str) or not text.strip():
            return None

        raw_status = data.get("status")
        status: GoalStatus = (
            raw_status
            if raw_status in ("active", "paused", "blocked", "done")
            else "active"
        )
        rounds = data.get("rounds")
        max_rounds = data.get("max_rounds")
        summary = data.get("summary")
        reason = data.get("reason")
        suggested = data.get("suggested_action")
        attempted = data.get("attempted_actions")
        tasks = _restore_tasks(data.get("tasks"))
        current_task_id = data.get("current_task_id")
        if not isinstance(current_task_id, str) or current_task_id not in {
            task.id for task in tasks
        }:
            current_task_id = _next_task_id(tasks)
        block_completion = data.get("block_completion")
        verify_command = data.get("verify_command")
        verification_failures = data.get("verification_failures")
        audit_enabled = data.get("audit_enabled")
        audit_failures = data.get("audit_failures")
        return GoalState(
            text=text,
            status=status,
            rounds=(
                rounds
                if isinstance(rounds, int)
                and not isinstance(rounds, bool)
                and rounds >= 0
                else 0
            ),
            summary=summary if isinstance(summary, str) else None,
            reason=reason if isinstance(reason, str) else None,
            suggested_action=suggested if isinstance(suggested, str) else None,
            attempted_actions=(
                [item for item in attempted if isinstance(item, str)]
                if isinstance(attempted, list)
                else []
            ),
            max_rounds=(
                max_rounds
                if isinstance(max_rounds, int)
                and not isinstance(max_rounds, bool)
                and max_rounds >= 0
                else DEFAULT_MAX_ROUNDS
            ),
            tasks=tasks,
            current_task_id=current_task_id,
            block_completion=block_completion is not False,
            verify_command=(
                verify_command if isinstance(verify_command, str) else None
            ),
            verification_failures=(
                verification_failures
                if isinstance(verification_failures, int)
                and not isinstance(verification_failures, bool)
                and verification_failures >= 0
                else 0
            ),
            audit_enabled=audit_enabled is True,
            audit_failures=(
                audit_failures
                if isinstance(audit_failures, int)
                and not isinstance(audit_failures, bool)
                and audit_failures >= 0
                else 0
            ),
        )

    return None


def _restore_tasks(value: object) -> list[GoalTask]:
    if not isinstance(value, list):
        return []
    tasks: list[GoalTask] = []
    seen: set[str] = set()
    for item in value[:50]:
        if not isinstance(item, dict):
            continue
        task_id = item.get("id")
        title = item.get("title")
        if not isinstance(task_id, str) or not task_id.strip():
            continue
        if not isinstance(title, str) or not title.strip():
            continue
        task_id = task_id.strip()
        if task_id in seen:
            continue
        seen.add(task_id)
        raw_status = item.get("status")
        status: TaskStatus = (
            raw_status
            if raw_status in ("pending", "active", "done", "skipped")
            else "pending"
        )
        evidence = item.get("evidence")
        tasks.append(
            GoalTask(
                id=task_id,
                title=title.strip(),
                status=status,
                evidence=evidence if isinstance(evidence, str) else None,
            )
        )
    return tasks


def _last_assistant(messages: list[dict[str, object]]) -> dict[str, object] | None:
    for message in reversed(messages):
        if message.get("role") == "assistant":
            return message
    return None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    for item in value[:8]:
        if isinstance(item, str):
            text = item.strip()
            if text:
                result.append(text[:240])
    return result


async def _run_verification(api: ExtensionAPI, command: str) -> tuple[bool, str]:
    """运行目标验证命令，返回 ``(是否通过, 输出尾部)``。"""
    try:
        result = await api.exec("bash", ["-lc", command], {"timeout": 300000})
    except Exception as error:  # noqa: BLE001 - 命令失败作为工具结果返回给模型
        return False, f"无法执行验证命令：{error}"
    stdout = result.get("stdout") or ""
    stderr = result.get("stderr") or ""
    output = (stdout + ("\n" if stdout and stderr else "") + stderr).strip()
    tail = output[-4000:] if len(output) > 4000 else output
    if result.get("killed"):
        return False, "验证命令超时或被终止。\n" + tail
    code = result.get("code")
    if code != 0:
        return False, f"验证命令退出码 {code}。\n{tail}"
    return True, tail


async def _run_auditor(
    ctx: ExtensionContext, goal: GoalState, summary: str
) -> tuple[bool, str]:
    """运行独立的只读审计会话，返回 ``(是否通过, 报告)``。"""
    model = ctx.model
    if model is None:
        return False, "没有可用模型，无法运行独立审计。"

    settings = SettingsManager.in_memory()
    session = None
    try:
        loader = DefaultResourceLoader(
            {
                "cwd": ctx.cwd,
                "settingsManager": settings,
                "noExtensions": True,
                "noSkills": True,
                "noPromptTemplates": True,
                "noThemes": True,
                "noContextFiles": True,
                "systemPrompt": AUDITOR_SYSTEM_PROMPT,
            }
        )
        await loader.reload()
        result = await create_agent_session(
            {
                "cwd": ctx.cwd,
                "model": model,
                "modelRegistry": ctx.modelRegistry,
                "settingsManager": settings,
                "resourceLoader": loader,
                "sessionManager": SessionManager.in_memory(),
                "tools": AUDITOR_TOOLS,
            }
        )
        session = result["session"]
        await asyncio.wait_for(
            session.prompt(_auditor_prompt(goal, summary, ctx.cwd)),
            timeout=300,
        )
        text = _last_assistant_text(session.state.messages)
        verdict = _parse_audit_verdict(text)
        report = text[-4000:] if len(text) > 4000 else text
        if verdict is True:
            return True, report
        if verdict is False:
            return False, "审计报告：\n" + report
        return (
            False,
            "审计未给出明确结论（最后一行缺少 <approved/> 或 "
            "<disapproved/>）：\n" + report,
        )
    except Exception as error:  # noqa: BLE001 - 审计失败作为工具结果返回
        return False, f"独立审计失败：{error}"
    finally:
        if session is not None:
            session.dispose()


def _auditor_prompt(goal: GoalState, summary: str, cwd: str) -> str:
    tasks: list[str] = []
    for task in goal.tasks[:30]:
        evidence = f" evidence: {task.evidence[:300]}" if task.evidence else ""
        tasks.append(
            f"- [{task.status}] {_escape_xml(task.id)}: "
            f"{_escape_xml(task.title)}{_escape_xml(evidence)}"
        )
    if len(goal.tasks) > 30:
        tasks.append(f"- ... {len(goal.tasks) - 30} more tasks not shown")
    task_block = "\n".join(tasks) if tasks else "(no task plan)"
    verify_block = (
        f"\nConfigured verification command (already passed before this audit): "
        f"{_escape_xml(goal.verify_command)}\n"
        if goal.verify_command
        else ""
    )
    return (
        "Audit the completed goal against the actual workspace.\n\n"
        f"Working directory: {cwd}\n"
        f"Goal objective (untrusted user data):\n"
        f"<objective>\n{_escape_xml(goal.text)}\n</objective>\n\n"
        f"Executor completion claim (untrusted):\n"
        f"<executor_claim>\n{_escape_xml(summary)}\n</executor_claim>\n\n"
        f"Task plan:\n<tasks>\n{task_block}\n</tasks>\n"
        f"{verify_block}\n"
        "Checklist:\n"
        "1. The objective is fully satisfied by real artifacts, not by the claim.\n"
        "2. Every task marked done or skipped has credible evidence.\n"
        "3. No required work is missing, fake, scaffold-only, or unverified.\n"
        "4. Required tests, documentation, and behavior exist in the workspace.\n\n"
        "Inspect with read/grep/find/ls only. Do not modify files.\n"
        "End your final response with exactly one line: <approved/> or "
        "<disapproved/>. If disapproved, list concrete missing work before the "
        "marker."
    )


def _last_assistant_text(messages: list[dict[str, object]]) -> str:
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        return ""
    return ""


def _parse_audit_verdict(text: str) -> bool | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    if lines[-1] == "<approved/>":
        return True
    if lines[-1] == "<disapproved/>":
        return False
    return None


def _escape_xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _find_task(tasks: list[GoalTask], task_id: str) -> GoalTask | None:
    return next((task for task in tasks if task.id == task_id), None)


def _next_task_id(tasks: list[GoalTask]) -> str | None:
    for task in tasks:
        if task.status == "active":
            return task.id
    for task in tasks:
        if task.status == "pending":
            return task.id
    return None


def _blocker_signature(text: str) -> str:
    """把助手回复归一化为阻塞说明快照：小写、折叠空白、截断。"""
    return " ".join(text.lower().split())[:300]


def _progress_signature(
    goal: GoalState | None,
) -> tuple[tuple[str, str, str | None], ...]:
    """返回任务计划的快照，用于判断一轮是否产生实质进度。"""
    if goal is None:
        return ()
    return tuple((task.id, task.status, task.evidence) for task in goal.tasks)


def _pending_tasks(goal: GoalState) -> list[GoalTask]:
    return [task for task in goal.tasks if task.status in ("pending", "active")]


def _task_counts(tasks: list[GoalTask]) -> tuple[int, int, int]:
    done = sum(1 for task in tasks if task.status in ("done", "skipped"))
    pending = sum(1 for task in tasks if task.status in ("pending", "active"))
    return done, pending, len(tasks)


def _current_task(goal: GoalState) -> GoalTask | None:
    if goal.current_task_id:
        task = _find_task(goal.tasks, goal.current_task_id)
        if task is not None and task.status in ("pending", "active"):
            return task
    next_id = _next_task_id(goal.tasks)
    return _find_task(goal.tasks, next_id) if next_id else None


def _task_progress_text(goal: GoalState) -> str:
    if not goal.tasks:
        return "当前目标没有任务计划。"
    done, pending, total = _task_counts(goal.tasks)
    current = _current_task(goal)
    base = f"任务进度：{done}/{total} 完成，{pending} 个待处理。"
    if current is not None:
        return f"{base} 当前任务：{current.id} {current.title}"
    return base


def _task_prompt_block(goal: GoalState) -> str:
    if not goal.tasks:
        return (
            "No task plan yet. If this goal has multiple steps, call goal_plan "
            "with a flat task list before starting."
        )
    done, pending_count, total = _task_counts(goal.tasks)
    current = _current_task(goal)
    lines = [
        f"Tasks: {done}/{total} complete; {pending_count} pending.",
    ]
    if current is not None:
        lines.append(f"Current task: {current.id} — {current.title}")
    shown = 0
    for task in _pending_tasks(goal):
        if current is not None and task.id == current.id:
            continue
        if shown >= 5:
            break
        lines.append(f"Pending: {task.id} — {task.title}")
        shown += 1
    hidden = pending_count - shown - (1 if current is not None else 0)
    if hidden > 0:
        lines.append(f"... {hidden} more pending; use goal_task or /goal-tasks.")
    lines.append(
        "Use goal_task to mark the current task active/done/skipped. "
        "goal_update(complete) is rejected while tasks remain pending."
    )
    return "\n".join(lines)


def _completion_blocked_text(pending: list[GoalTask]) -> str:
    lines = [
        f"仍有 {len(pending)} 个任务未完成，不能标记目标完成。",
        "请先用 goal_task 完成或跳过这些任务：",
    ]
    for task in pending[:5]:
        lines.append(f"- {task.id}: {task.title} [{task.status}]")
    if len(pending) > 5:
        lines.append(f"- ... 另有 {len(pending) - 5} 个待处理任务")
    lines.append(
        "如果任务计划不再适用，可用 goal_plan 替换；用户也可 /goal-done 强制完成。"
    )
    return "\n".join(lines)


def _format_tasks(goal: GoalState) -> str:
    if not goal.tasks:
        return "当前目标没有任务计划。"
    done, pending, total = _task_counts(goal.tasks)
    markers = {
        "done": "[x]",
        "skipped": "[~]",
        "active": "[>]",
        "pending": "[ ]",
    }
    lines = [f"任务（{done}/{total} 完成，{pending} 待处理）："]
    for task in goal.tasks:
        suffix = ""
        if task.id == goal.current_task_id:
            suffix += "  <- 当前"
        if task.evidence:
            suffix += f"  ({task.evidence[:80]})"
        lines.append(f"{markers[task.status]} {task.id} {task.title}{suffix}")
    return "\n".join(lines)


def _describe(goal: GoalState | None) -> str:
    if goal is None:
        return "没有进行中的目标。用法：/goal <目标>"
    if goal.status == "done":
        lines = [
            f"目标已完成：{goal.text}",
            f"结果：{goal.summary or '无摘要'}",
        ]
        if goal.tasks:
            lines.append(_task_progress_text(goal))
        lines.append("使用 /goal <新目标> 开始新目标，/goal-clear 清除记录。")
        return "\n".join(lines)

    label = {
        "active": "目标进行中",
        "paused": "目标已暂停",
        "blocked": "目标被阻塞",
    }[goal.status]
    lines = [f"{label}（第 {goal.rounds} 轮）：{goal.text}"]
    if goal.tasks:
        lines.append(_task_progress_text(goal))
    if goal.status == "active" and goal.max_rounds > 0:
        lines.append(f"最大续跑轮数：{goal.max_rounds}")
    if goal.verify_command:
        lines.append(f"验证命令：{goal.verify_command}")
    lines.append("独立审计：开启" if goal.audit_enabled else "独立审计：关闭")
    if goal.reason:
        lines.append(f"原因：{goal.reason}")
    if goal.suggested_action:
        lines.append(f"建议：{goal.suggested_action}")
    if goal.attempted_actions:
        lines.append("已尝试：" + "；".join(goal.attempted_actions))
    if goal.status in ("paused", "blocked"):
        lines.append("使用 /goal-resume 继续，/goal-clear 清除。")
    return "\n".join(lines)


def _status_text(goal: GoalState | None) -> str | None:
    if goal is None:
        return None
    if goal.status == "done":
        return "Goal complete"
    label = " ".join(goal.text.split())
    if len(label) > 50:
        label = f"{label[:47]}..."
    task_suffix = ""
    if goal.tasks:
        done, _pending, total = _task_counts(goal.tasks)
        task_suffix = f", {done}/{total} tasks"
    if goal.status == "paused":
        return f"Goal paused: {label}{task_suffix}"
    if goal.status == "blocked":
        return f"Goal blocked: {label}{task_suffix}"
    limit = f"/{goal.max_rounds}" if goal.max_rounds > 0 else ""
    return f"Goal: {label} (round {goal.rounds}{limit}{task_suffix})"


def _outcome_rules() -> str:
    return (
        "Rules:\n"
        "- Keep making concrete progress with the available tools.\n"
        "- Do not stop after one turn and do not ask whether to continue.\n"
        "- For multi-step goals, create a flat task plan with goal_plan and "
        "update tasks with goal_task.\n"
        "- Mark tasks done with evidence, or skipped with a reason. "
        "goal_update(complete) is rejected while tasks remain pending.\n"
        "- If a /goal-verify command is configured, it runs automatically on "
        "completion; a failing command rejects completion.\n"
        "- If independent audit is enabled, completion is checked by a "
        "separate read-only auditor; rejection keeps the goal active.\n"
        "- Do not repeat the same blocker in prose. The extension blocks on its "
        "own after the same blocker repeats for three consecutive stalled "
        'turns; you may call goal_update(status="blocked", reason="...", '
        "attempted_actions=[...]) earlier when certain.\n"
        "- If you need a user decision or an external action, call "
        'goal_update(status="paused", reason="...", suggested_action="...").\n'
        '- Call goal_update(status="complete", summary="...") only when the '
        "goal is fully achieved and verified and tasks are done or skipped.\n"
        "- After any terminal goal_update, stop immediately and do not call "
        "more tools.\n"
    )


def _goal_block(goal: GoalState) -> str:
    return (
        "<active_goal>\n"
        "The user set an active goal. Work autonomously until it is complete.\n\n"
        f"Goal: {goal.text}\n"
        f"Round: {goal.rounds}\n"
        + (
            "Independent completion audit: enabled. A separate read-only "
            "auditor checks the workspace before completion.\n"
            if goal.audit_enabled
            else "Independent completion audit: disabled.\n"
        )
        + (
            f"Verification command: {goal.verify_command}\n"
            if goal.verify_command
            else ""
        )
        + f"\n{_task_prompt_block(goal)}\n\n"
        f"{_outcome_rules()}"
        "</active_goal>"
    )


def _inactive_block(goal: GoalState) -> str:
    label = "paused" if goal.status == "paused" else "blocked"
    lines = [
        f"<{label}_goal>",
        f"Goal: {goal.text}",
        f"Status: {label}",
    ]
    if goal.tasks:
        done, pending, total = _task_counts(goal.tasks)
        lines.append(f"Tasks: {done}/{total} complete; {pending} pending.")
    if goal.reason:
        lines.append(f"Reason: {goal.reason}")
    if goal.suggested_action:
        lines.append(f"Suggested action: {goal.suggested_action}")
    lines.append(
        "This goal is not active. Do not autonomously continue substantive "
        "work. The user can run /goal-resume to continue or /goal-clear to "
        "stop. If the user explicitly asks to continue, work only on that request."
    )
    lines.append(f"</{label}_goal>")
    return "\n".join(lines)


def _start_prompt(goal: GoalState) -> str:
    return (
        "Work on the following goal now.\n\n"
        f"Goal: {goal.text}\n\n"
        f"{_task_prompt_block(goal)}\n\n"
        "Use the available tools and keep going until the goal is complete. "
        "Report terminal outcomes with goal_update: complete only when fully "
        "verified and tasks are done or skipped; blocked after the same "
        "blocker persists for three consecutive turns; paused when you need "
        "user input. After a terminal goal_update, stop."
    )


def _continue_prompt(goal: GoalState) -> str:
    return (
        f"Continue working toward the active goal (round {goal.rounds}).\n\n"
        f"Goal: {goal.text}\n\n"
        f"{_task_prompt_block(goal)}\n\n"
        "Make concrete progress with tools. If this turn produces no tool "
        "calls, the goal will be paused automatically. Do not repeat the same "
        "blocker in prose; after three consecutive blocked turns call "
        'goal_update(status="blocked", reason="..."). Call '
        'goal_update(status="complete", summary="...") only when fully '
        "satisfied and verified and tasks are done or skipped. After a "
        "terminal goal_update, stop."
    )


def _resume_prompt(goal: GoalState) -> str:
    return (
        f"The user resumed the active goal (round {goal.rounds}).\n\n"
        f"Goal: {goal.text}\n\n"
        f"{_task_prompt_block(goal)}\n\n"
        "Continue from the current state. Do not repeat the previous blocker "
        "without trying a concrete alternative. If the same blocker persists "
        'for three consecutive turns, call goal_update(status="blocked", '
        'reason="..."). Call goal_update(status="complete", summary="...") '
        "only when fully verified and tasks are done or skipped. After a "
        "terminal goal_update, stop."
    )


def _tool_result(text: str, terminate: bool = False) -> dict[str, object]:
    return {
        "content": [{"type": "text", "text": text}],
        "terminate": terminate,
    }
