"""自定义按键 demo: 注册新 keybinding、覆盖默认绑定、按键路由到组件。

运行：``uv run python example/tui/07_keys_demo.py``
操作：Ctrl+P 切换面板，Ctrl+Q 退出（自定义绑定）；输入框里 Enter 提交。
"""

import asyncio

from _tty import require_tty

from ui.tui import (
    TUI,
    TUI_KEYBINDINGS,
    Input,
    KeybindingDefinition,
    KeybindingsManager,
    ProcessTerminal,
    Text,
    get_keybindings,
    set_keybindings,
)


async def main() -> None:
    require_tty()
    # 在默认绑定表上追加自定义条目，再交给全局管理器
    definitions = dict(TUI_KEYBINDINGS)
    definitions["demo.quit"] = KeybindingDefinition("ctrl+q", "退出 demo")
    definitions["demo.palette"] = KeybindingDefinition(["ctrl+p", "alt+p"], "切换面板")
    bindings = KeybindingsManager(definitions)
    set_keybindings(bindings)

    tui = TUI(ProcessTerminal())
    done = asyncio.Event()

    hint = Text("", 1, 0)

    def render_hint() -> None:
        keys = " ".join(bindings.get_keys("demo.palette"))
        quit_keys = " ".join(bindings.get_keys("demo.quit"))
        hint.set_text(f"palette={keys} | quit={quit_keys}")
        tui.request_render()

    panel = Text("面板：关闭", 1, 0)
    tui.add_child(Text("keys demo — Ctrl+P 面板，Ctrl+Q 退出", 1, 0))
    tui.add_child(panel)
    tui.add_child(Text("输入框：Enter 提交一行并清空", 1, 0))

    field = Input()
    submitted = Text("", 1, 0)

    def on_submit(value: str) -> None:
        submitted.set_text(f"提交：{value}")
        field.set_value("")
        tui.request_render()

    field.set_on_submit(on_submit)

    tui.add_child(field)
    tui.add_child(submitted)
    tui.add_child(hint)
    tui.set_focus(field)
    render_hint()

    showing = False  # 面板初始是关闭的

    def onKey(data: str) -> dict[str, bool] | None:
        kb = get_keybindings()
        if kb.matches(data, "demo.quit"):
            done.set()
            return {"consume": True}
        if kb.matches(data, "demo.palette"):
            nonlocal showing
            showing = not showing
            panel.set_text("面板：打开" if showing else "面板：关闭")
            tui.request_render()
            return {"consume": True}
        return None

    tui.add_input_listener(onKey)
    tui.start()
    try:
        await done.wait()
    finally:
        tui.stop()


if __name__ == "__main__":
    asyncio.run(main())
