"""工具调用与结果的 TUI 组件。"""

import json
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from ai.utils.json_parse import parse_streaming_json
from coding_agent.core.extensions.types import ToolDefinition, ToolRenderContext
from coding_agent.core.tools import create_all_tool_definitions
from coding_agent.core.tools.render_utils import get_field
from coding_agent.core.tools.render_utils import (
    get_text_output as get_rendered_text_output,
)
from coding_agent.modes.interactive.theme.theme import theme
from coding_agent.utils.async_utils import start_background
from coding_agent.utils.image_convert import convert_to_png
from ui.tui import (
    Box,
    Component,
    Container,
    Image,
    ImageOptions,
    ImageTheme,
    Spacer,
    Text,
    get_capabilities,
)

if TYPE_CHECKING:
    from ui.tui import TUI


def get_tool_call_display_args(tool_call: Any) -> Any:
    """返回用于渲染的工具参数；参数 JSON 损坏时从 ``argumentsError`` 恢复部分参数。"""
    if not isinstance(tool_call, dict):
        return tool_call
    args = tool_call.get("arguments")
    if not isinstance(args, dict):
        args = {}
    error = tool_call.get("argumentsError")
    marker = "Received arguments:\n"
    if not isinstance(error, str) or marker not in error:
        return args
    recovered = parse_streaming_json(error.split(marker, 1)[1])
    if not isinstance(recovered, dict):
        return args
    return {**recovered, **args}


class ToolExecutionOptions(TypedDict):
    show_images: NotRequired[bool]
    image_width_cells: NotRequired[int]


class ToolExecutionContentBlock(TypedDict, total=False):
    type: str
    text: str
    data: str
    mimeType: str


class ToolExecutionResult(TypedDict, total=False):
    content: list[ToolExecutionContentBlock]
    isError: bool
    details: Any


class ToolExecutionComponent(Container):
    """Renders a tool call and its (possibly streaming) result."""

    def __init__(
        self,
        tool_name: str,
        tool_call_id: str,
        args: Any,
        options: ToolExecutionOptions | None = None,
        tool_definition: ToolDefinition | None = None,
        ui: TUI | None = None,
        cwd: str = "",
    ) -> None:
        super().__init__()
        options = options or {}
        self.tool_name = tool_name
        self.tool_call_id = tool_call_id
        self.args = args
        self.tool_definition = tool_definition
        self.builtInToolDefinition = create_all_tool_definitions(cwd).get(tool_name)
        show_images = options.get("show_images")
        self.show_images = True if show_images is None else show_images
        image_width_cells = options.get("image_width_cells")
        self.image_width_cells = 60 if image_width_cells is None else image_width_cells
        self.ui = ui
        self.cwd = cwd

        self.callRendererComponent: Component | None = None
        self.resultRendererComponent: Component | None = None
        self.rendererState: Any = {}
        self.imageComponents: list[Image] = []
        self.imageSpacers: list[Spacer] = []
        self.expanded = False
        self.is_partial = True
        self.executionStarted = False
        self.argsComplete = False
        self.result: ToolExecutionResult | None = None
        self.convertedImages: dict[int, dict[str, str]] = {}
        self.hideComponent = False

        self.add_child(Spacer(1))

        # Always create all shell variants. contentBox is used for default
        # renderer-based composition. selfRenderContainer is used when the tool
        # renders its own framing. contentText is reserved for generic fallback
        # rendering when no tool definition exists.
        self.contentBox = Box(1, 1, lambda text: theme.bg("toolPendingBg", text))
        self.content_text = Text("", 1, 1, lambda text: theme.bg("toolPendingBg", text))
        self.selfRenderContainer = Container()

        if self.has_renderer_definition():
            self.add_child(
                self.selfRenderContainer
                if self.get_render_shell() == "self"
                else self.contentBox
            )
        else:
            self.add_child(self.content_text)

        self.update_display()

    def get_call_renderer(self) -> Any:
        if self.builtInToolDefinition is None:
            return get_field(self.tool_definition, "renderCall")
        if self.tool_definition is None:
            return get_field(self.builtInToolDefinition, "renderCall")
        return get_field(self.tool_definition, "renderCall") or get_field(
            self.builtInToolDefinition, "renderCall"
        )

    def get_result_renderer(self) -> Any:
        if self.builtInToolDefinition is None:
            return get_field(self.tool_definition, "renderResult")
        if self.tool_definition is None:
            return get_field(self.builtInToolDefinition, "renderResult")
        return get_field(self.tool_definition, "renderResult") or get_field(
            self.builtInToolDefinition, "renderResult"
        )

    def has_renderer_definition(self) -> bool:
        return (
            self.builtInToolDefinition is not None or self.tool_definition is not None
        )

    def get_render_shell(self) -> str:
        if self.builtInToolDefinition is None:
            return get_field(self.tool_definition, "renderShell") or "default"
        if self.tool_definition is None:
            return get_field(self.builtInToolDefinition, "renderShell") or "default"
        return (
            get_field(self.tool_definition, "renderShell")
            or get_field(self.builtInToolDefinition, "renderShell")
            or "default"
        )

    def _render_invalidate(self) -> None:
        self.invalidate()
        if self.ui is not None:
            self.ui.request_render()

    def get_render_context(self, last_component: Component | None) -> ToolRenderContext:
        return ToolRenderContext(
            args=self.args,
            tool_call_id=self.tool_call_id,
            invalidate=self._render_invalidate,
            last_component=last_component,
            state=self.rendererState,
            cwd=self.cwd,
            executionStarted=self.executionStarted,
            argsComplete=self.argsComplete,
            is_partial=self.is_partial,
            expanded=self.expanded,
            show_images=self.show_images,
            is_error=(self.result.get("isError") if self.result is not None else None)
            or False,
        )

    def create_call_fallback(self) -> Component:
        return Text(theme.fg("toolTitle", theme.bold(self.tool_name)), 0, 0)

    def create_result_fallback(self) -> Component | None:
        output = self.get_text_output()
        if not output:
            return None
        return Text(theme.fg("toolOutput", output), 0, 0)

    def update_args(self, args: Any) -> None:
        self.args = args
        self.update_display()

    def mark_execution_started(self) -> None:
        self.executionStarted = True
        self.update_display()
        if self.ui is not None:
            self.ui.request_render()

    def set_args_complete(self) -> None:
        self.argsComplete = True
        self.update_display()
        if self.ui is not None:
            self.ui.request_render()

    def update_result(
        self, result: ToolExecutionResult, is_partial: bool = False
    ) -> None:
        self.result = result
        self.is_partial = is_partial
        self.update_display()
        self.maybe_convert_images_for_kitty()

    def maybe_convert_images_for_kitty(self) -> None:
        caps = get_capabilities()
        if caps.images != "kitty":
            return
        if self.result is None:
            return

        image_blocks = [
            c for c in self.result.get("content") or [] if c.get("type") == "image"
        ]
        for i in range(len(image_blocks)):
            img = image_blocks[i]
            data = img.get("data")
            mime_type = img.get("mimeType")
            if not data or not mime_type or mime_type == "image/png":
                continue
            if i in self.convertedImages:
                continue

            start_background(self._convert_image(i, data, mime_type))

    async def _convert_image(self, index: int, data: str, mime_type: str) -> None:
        converted = await convert_to_png(data, mime_type)
        if converted:
            self.convertedImages[index] = converted
            self.update_display()
            if self.ui is not None:
                self.ui.request_render()

    def set_expanded(self, expanded: bool) -> None:
        self.expanded = expanded
        self.update_display()

    def handle_click(self, _x: int, _y: int, _width: int) -> bool:
        """Toggle expanded state when the block is double-clicked."""
        self.set_expanded(not self.expanded)
        return True

    def set_show_images(self, show: bool) -> None:
        self.show_images = show
        self.update_display()

    def set_image_width_cells(self, width: int) -> None:
        self.image_width_cells = max(1, int(width))
        self.update_display()

    def invalidate(self) -> None:
        super().invalidate()
        self.update_display()

    def render(self, width: int) -> list[str]:
        if self.hideComponent:
            return []

        if self.has_renderer_definition() and self.get_render_shell() == "self":
            content_lines = self.selfRenderContainer.render(width)
            if len(content_lines) == 0 and len(self.imageComponents) == 0:
                return []

            lines: list[str] = []
            if len(content_lines) > 0:
                lines.append("")
                lines.extend(content_lines)
            for i in range(len(self.imageComponents)):
                spacer = self.imageSpacers[i] if i < len(self.imageSpacers) else None
                if spacer is not None:
                    lines.extend(spacer.render(width))
                image_component = (
                    self.imageComponents[i] if i < len(self.imageComponents) else None
                )
                if image_component is not None:
                    lines.extend(image_component.render(width))
            return lines

        return super().render(width)

    def update_display(self) -> None:
        def bg_fn(text: str) -> str:
            if self.is_partial:
                return theme.bg("toolPendingBg", text)
            if self.result is not None and self.result.get("isError"):
                return theme.bg("toolErrorBg", text)
            return theme.bg("toolSuccessBg", text)

        has_content = False
        self.hideComponent = False
        if self.has_renderer_definition():
            render_container = (
                self.selfRenderContainer
                if self.get_render_shell() == "self"
                else self.contentBox
            )
            if isinstance(render_container, Box):
                render_container.set_bg_fn(bg_fn)
            render_container.clear()

            call_renderer = self.get_call_renderer()
            if call_renderer is None:
                render_container.add_child(self.create_call_fallback())
                has_content = True
            else:
                try:
                    component = call_renderer(
                        self.args,
                        theme,
                        self.get_render_context(self.callRendererComponent),
                    )
                    self.callRendererComponent = component
                    render_container.add_child(component)
                    has_content = True
                except Exception:  # noqa: BLE001 - mirrors the source's catch
                    self.callRendererComponent = None
                    render_container.add_child(self.create_call_fallback())
                    has_content = True

            if self.result is not None:
                result_renderer = self.get_result_renderer()
                if result_renderer is None:
                    component = self.create_result_fallback()
                    if component is not None:
                        render_container.add_child(component)
                        has_content = True
                else:
                    try:
                        component = result_renderer(
                            {
                                "content": self.result.get("content"),
                                "details": self.result.get("details"),
                            },
                            {"expanded": self.expanded, "isPartial": self.is_partial},
                            theme,
                            self.get_render_context(self.resultRendererComponent),
                        )
                        self.resultRendererComponent = component
                        render_container.add_child(component)
                        has_content = True
                    except Exception:  # noqa: BLE001 - mirrors the source's catch
                        self.resultRendererComponent = None
                        component = self.create_result_fallback()
                        if component is not None:
                            render_container.add_child(component)
                            has_content = True
        else:
            self.content_text.set_custom_bg_fn(bg_fn)
            self.content_text.set_text(self.format_tool_execution())
            has_content = True

        for img in self.imageComponents:
            self.remove_child(img)
        self.imageComponents = []
        for spacer in self.imageSpacers:
            self.remove_child(spacer)
        self.imageSpacers = []

        if self.result is not None:
            image_blocks = [
                c for c in self.result.get("content") or [] if c.get("type") == "image"
            ]
            caps = get_capabilities()
            for i in range(len(image_blocks)):
                img = image_blocks[i]
                if (
                    caps.images
                    and self.show_images
                    and img.get("data")
                    and img.get("mimeType")
                ):
                    converted = self.convertedImages.get(i)
                    image_data = (converted or {}).get("data") or img.get("data")
                    image_mime_type = (converted or {}).get("mimeType") or img.get(
                        "mimeType"
                    )
                    if caps.images == "kitty" and image_mime_type != "image/png":
                        continue

                    spacer = Spacer(1)
                    self.add_child(spacer)
                    self.imageSpacers.append(spacer)
                    image_component = Image(
                        image_data or "",
                        image_mime_type or "",
                        ImageTheme(fallback_color=lambda s: theme.fg("toolOutput", s)),
                        ImageOptions(max_width_cells=self.image_width_cells),
                    )
                    self.imageComponents.append(image_component)
                    self.add_child(image_component)

        if (
            self.has_renderer_definition()
            and not has_content
            and len(self.imageComponents) == 0
        ):
            self.hideComponent = True

    def get_text_output(self) -> str:
        if self.result is None:
            return ""
        return get_rendered_text_output(cast(Any, self.result), self.show_images)

    def format_tool_execution(self) -> str:
        text = theme.fg("toolTitle", theme.bold(self.tool_name))
        content = (
            None
            if self.args is None
            else json.dumps(self.args, indent=2, ensure_ascii=False)
        )
        if content:
            text += f"\n\n{content}"
        output = self.get_text_output()
        if output:
            text += f"\n{output}"
        return text
