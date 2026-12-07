"""InteractiveMode 的接口声明，四个 mixin 文件的公共表面。

这个类没有任何实现，61 个方法体全是 ``raise NotImplementedError``。它存在的
唯一理由是类型检查：``InteractiveMode`` 被切成四个文件后，一个 mixin 里调用的
方法常常定义在另一个 mixin 里，把完整签名集中声明一次，``ty`` 才能检查这些
跨文件调用。删除本文件会让 ``ty check`` 报出约 105 处 attribute 错误。

实例化本类没有意义。真实实现分散在 ``interactive_mode_core.py``、
``interactive_mode_extensions.py``、``interactive_mode_commands.py`` 与
``interactive_mode.py``，所以本文件同时也是这个对象的方法目录。
"""

from typing import (
    Any,
    Literal,
)

from ai.types import AssistantMessage
from coding_agent.core.extensions import ExtensionUIContext
from coding_agent.core.workspace import AppKeybinding
from coding_agent.utils.version import LatestRelease


class InteractiveModeSurface:
    def reset_extension_ui(self) -> None:
        raise NotImplementedError

    def render_widgets(self) -> None:
        raise NotImplementedError

    def create_extension_ui_context(self) -> ExtensionUIContext:
        raise NotImplementedError

    def show_extension_error(
        self,
        extension_path: str,
        error: str,
        stack: str | None = None,
    ) -> None:
        raise NotImplementedError

    def setup_key_handlers(self) -> None:
        # Set up handlers on default_editor - they use this.editor for text access
        raise NotImplementedError

    def setup_editor_submit_handler(self) -> None:
        raise NotImplementedError

    def subscribe_to_agent(self) -> None:
        raise NotImplementedError

    def show_status(self, message: str) -> None:
        raise NotImplementedError

    def render_initial_messages(self) -> None:
        raise NotImplementedError

    async def get_user_input(self) -> str | None:
        raise NotImplementedError

    async def shutdown(self, options: dict[str, Any] | None = None) -> None:
        raise NotImplementedError

    def register_signal_handlers(self) -> None:
        raise NotImplementedError

    def update_editor_border_color(self) -> None:
        raise NotImplementedError

    def toggle_tool_output_expansion(self) -> None:
        raise NotImplementedError

    def get_thinking_fold_state(self, message: AssistantMessage) -> dict[int, bool]:
        raise NotImplementedError

    def toggle_thinking_block_visibility(self) -> None:
        raise NotImplementedError

    async def open_external_editor(self) -> None:
        raise NotImplementedError

    def show_error(self, error_message: str) -> None:
        raise NotImplementedError

    def show_warning(self, warning_message: str) -> None:
        raise NotImplementedError

    def show_new_version_notification(self, release: LatestRelease) -> None:
        raise NotImplementedError

    def show_package_update_notification(self, packages: list[str]) -> None:
        raise NotImplementedError

    def update_pending_messages_display(self) -> None:
        raise NotImplementedError

    def restore_queued_messages_to_editor(
        self, options: dict[str, Any] | None = None
    ) -> int:
        raise NotImplementedError

    def queue_compaction_message(
        self, text: str, mode: Literal["steer", "followUp"]
    ) -> None:
        raise NotImplementedError

    def is_extension_command(self, text: str) -> bool:
        raise NotImplementedError

    async def flush_compaction_queue(
        self, options: dict[str, Any] | None = None
    ) -> None:
        raise NotImplementedError

    def flush_pending_bash_components(self) -> None:
        raise NotImplementedError

    def show_settings_selector(self) -> None:
        raise NotImplementedError

    async def handle_model_command(self, search_term: str | None = None) -> None:
        raise NotImplementedError

    async def update_available_provider_count(self) -> None:
        raise NotImplementedError

    async def maybe_warn_about_anthropic_subscription_auth(
        self, model: Any = None
    ) -> None:
        raise NotImplementedError

    def show_trust_selector(self) -> None:
        raise NotImplementedError

    def show_model_selector(self, initial_search_input: str | None = None) -> None:
        raise NotImplementedError

    async def show_models_selector(self) -> None:
        raise NotImplementedError

    def show_user_message_selector(self) -> None:
        raise NotImplementedError

    async def handle_clone_command(self) -> None:
        raise NotImplementedError

    def show_tree_selector(self, initial_selected_id: str | None = None) -> None:
        raise NotImplementedError

    def show_session_selector(self) -> None:
        raise NotImplementedError

    async def handle_resume_session(
        self,
        session_path: str,
        options: Any = None,
    ) -> dict[str, bool]:
        raise NotImplementedError

    async def show_o_auth_selector(self, mode: Literal["login", "logout"]) -> None:
        raise NotImplementedError

    def show_bedrock_setup_dialog(self, provider_id: str, provider_name: str) -> None:
        raise NotImplementedError

    async def show_api_key_login_dialog(
        self, provider_id: str, provider_name: str
    ) -> None:
        raise NotImplementedError

    async def show_login_dialog(self, provider_id: str, provider_name: str) -> None:
        raise NotImplementedError

    async def handle_reload_command(self) -> None:
        raise NotImplementedError

    async def handle_export_command(self, text: str) -> None:
        raise NotImplementedError

    async def handle_import_command(self, text: str) -> None:
        raise NotImplementedError

    async def handle_share_command(self) -> None:
        raise NotImplementedError

    async def handle_copy_command(self) -> None:
        raise NotImplementedError

    def handle_name_command(self, text: str) -> None:
        raise NotImplementedError

    def handle_session_command(self) -> None:
        raise NotImplementedError

    def handle_changelog_command(self) -> None:
        raise NotImplementedError

    def get_app_key_display(self, action: AppKeybinding) -> str:
        raise NotImplementedError

    def handle_hotkeys_command(self) -> None:
        raise NotImplementedError

    async def handle_clear_command(self) -> None:
        raise NotImplementedError

    def handle_debug_command(self) -> None:
        raise NotImplementedError

    def handle_armin_says_hi(self) -> None:
        raise NotImplementedError

    def handle_demented_delves(self) -> None:
        raise NotImplementedError

    def check_daxnuts_easter_egg(self, model: Any) -> None:
        raise NotImplementedError

    async def handle_bash_command(
        self,
        command: str,
        exclude_from_context: bool = False,
    ) -> None:
        raise NotImplementedError

    async def handle_compact_command(
        self, custom_instructions: str | None = None
    ) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError
