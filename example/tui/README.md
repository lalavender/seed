# TUI 示例

每个文件都是独立可运行的场景，用 `uv run python example/tui/<file>` 启动；
序号就是推荐阅读顺序，从 `01` 起逐步加深。真实终端场景统一用 **Ctrl+C 退出**
（`07_keys_demo.py` 用自定义的 **Ctrl+Q**）。`_tty.py` 是公共检查，没有序号。

| 文件 | 场景 | 覆盖的 API |
|---|---|---|
| `01_demo_tui.py` | 最小可用：一行提示 + 单行输入框，Enter 提交后退出 | `TUI`、`ProcessTerminal`、`Text`、`Input`、`add_input_listener` |
| `02_editor_demo.py` | 多行编辑器、`@` 自动补全、提交后 Markdown 预览 | `Editor`、`EditorTheme`、`EditorOptions`、`set_autocomplete_provider`、`AutocompleteItem`、`AutocompleteSuggestions`、`CompletionResult`、`Markdown`、`MarkdownTheme` |
| `03_menu_demo.py` | 菜单 → 设置页 → 返回菜单的焦点切换 | `SelectList`、`SelectItem`、`SettingsList`、`SettingItem`、`SettingsListTheme`、`set_focus` |
| `04_loader_demo.py` | 旋转指示器 + 可取消的异步任务（Esc 中止） | `CancellableLoader`、`on_abort`、`AbortSignal`、`set_message` |
| `05_layout_demo.py` | 布局组合：带背景的内边距块、间隔、单行截断、定时局部刷新 | `Box`、`Spacer`、`Text`、`TruncatedText`、`request_render`、`terminal.columns` |
| `06_overlay_demo.py` | 居中浮层确认框，确认后关闭并恢复主界面 | `show_overlay`、`OverlayOptions`、`hide_overlay`、`has_overlay` |
| `07_keys_demo.py` | 自定义 keybinding、覆盖/追加定义、按键路由 | `TUI_KEYBINDINGS`、`KeybindingsManager`、`KeybindingDefinition`、`set_keybindings`、`get_keybindings`、`matches_key` |
| `08_headless_demo.py` | 无 TTY 渲染：内存终端里跑 TUI，读出屏幕文本和光标位置（适合测试/CI） | `VirtualTerminal`、`get_viewport`、`get_cursor_position`、`send_input` |
| `09_input_probe.py` | 输入诊断：把每个按键的原始字节和 matches_key 结果显示在屏幕上，并写入 `/tmp/tui_input_probe.log`（排查“按键无反应”） | `add_input_listener`、`matches_key`、`ProcessTerminal` |
| `_tty.py` | 公共检查：stdin 不是 TTY 时立刻报错，而不是画完界面卡死 | `sys.stdin.isatty` |

## 约定

- 所有示例都在 `async` 里跑：`tui.start()` 后等一个 `asyncio.Event`，退出时 `tui.stop()`；
  这样终端状态（光标、raw mode）一定会恢复。
- 组件文本更新用 `component.set_text(...)`（只赋值 `.text` 也能生效，但不会主动失效缓存）；
  改完调用 `tui.request_render()` 触发重绘，渲染本身有 16 ms 节流。
- 需要焦点的高亮/输入组件（`Input`、`Editor`、`SelectList`、`SettingsList`）要 `tui.set_focus(component)`，
  否则按键只会走全局 `add_input_listener`。
- 主题参数是 Protocol/函数集合，示例里都用 identity 或简单 ANSI 反显，真实应用可以换成项目里的主题对象。

## 故障排查：界面出来了但按键没反应 / Ctrl+C 退不出

这是 **stdin 不是 TTY** 的典型表现：IDE 的 Run/Output 面板、任务运行器、
`cmd | ...` 这类启动方式会把 stdin 变成管道。TUI 往 stdout 渲染所以画面正常，
但按键根本不会送进进程，方向键和 Ctrl+C 都不会响应（Ctrl+C 往往被 IDE 的停止按钮吃掉）。

- 正确做法：在编辑器的 **Terminal** 面板（或系统终端）里 `uv run python example/tui/xxx.py`。
- 示例启动时会检查 stdin：不是 TTY 就直接打印原因并 `exit 2`（见 `_tty.py`）。
- 已经用终端仍无反应时，跑 `uv run python example/tui/09_input_probe.py`：
  按 Ctrl+C / 方向键，屏幕会显示每个按键的原始字节和 `matches_key` 结果，
  同时写入 `/tmp/tui_input_probe.log`，可直接贴出来定位终端编码差异。