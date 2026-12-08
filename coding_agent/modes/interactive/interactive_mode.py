"""InteractiveMode 的最外层：具体命令实现。

四条命令在这里落地：OAuth/Bedrock/API key 登录、``/export`` ``/import`` ``/share``
``/copy`` ``/name`` ``/session`` ``/changelog`` ``/hotkeys`` ``/debug`` 等杂项命令、
``/bash`` ``/compact`` 以及彩蛋屏幕，最后是同步的 ``stop()``。

对象由四个文件按概念拼接（MRO 自上而下）：本文件 → ``interactive_mode_commands``
→ ``interactive_mode_extensions`` → ``interactive_mode_core``。入口 ``run()`` 与
``__init__`` 都在 ``interactive_mode_core.py``。
"""

import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Literal,
    cast,
)

import httpx

from ai.providers.radius_config import DEFAULT_RADIUS_GATEWAY
from ai.utils.async_utils import iso_now
from coding_agent.app_config import (
    get_auth_path,
    get_changelog_path,
    get_debug_log_path,
    get_share_viewer_url,
)
from coding_agent.core.model_resolution import default_model_per_provider
from coding_agent.core.session import (
    SessionImportFileNotFoundError,
)
from coding_agent.core.workspace import (
    AppKeybinding,
    MissingSessionCwdError,
)
from coding_agent.keybinding_hints import (
    format_key_text,
    key_display_text,
)
from coding_agent.theme import (
    set_registered_themes,
    theme,
)
from coding_agent.utils.clipboard import (
    copy_to_clipboard,
)
from coding_agent.utils.version import (
    normalize_changelog_links,
    parse_changelog,
)
from ui.tui import (
    Component,
    Container,
    Markdown,
    Spacer,
    Text,
    visible_width,
)

from .components.layout.bordered_loader import BorderedLoader
from .components.layout.dynamic_border import DynamicBorder
from .components.login_dialog import LoginDialogComponent
from .components.messages.armin import ArminComponent
from .components.messages.daxnuts import DaxnutsComponent
from .components.messages.earendil_announcement import EarendilAnnouncementComponent
from .components.selectors.extension_selector import ExtensionSelectorComponent
from .components.selectors.oauth_selector import (
    OAuthSelectorComponent,
)
from .components.tool_ui.bash_execution import BashExecutionComponent
from .program_status import report_program_status

if TYPE_CHECKING:
    pass


from .interactive_mode_commands import InteractiveModeCommands
from .interactive_mode_shared import (
    has_default_model_provider,
    is_expandable,
    is_unknown_model,
)


class InteractiveMode(InteractiveModeCommands):
    async def show_o_auth_selector(self, mode: Literal["login", "logout"]) -> None:
        if mode == "login":
            self.show_login_auth_type_selector()
            return

        provider_options = self.get_logout_provider_options()
        if not provider_options:
            self.show_status(
                "No stored credentials to remove. /logout only removes credentials saved by /login; "
                "environment variables and models.json config are unchanged."
            )
            return

        def create(done: Callable[[], None]) -> dict[str, Any]:
            async def on_select(provider_id: str) -> None:
                done()

                provider_option = next(
                    (p for p in provider_options if p["id"] == provider_id), None
                )
                if provider_option is None:
                    return

                try:
                    self.session.modelRegistry.auth_storage.logout(
                        provider_option["id"]
                    )
                    self.session.modelRegistry.refresh()
                    await self.update_available_provider_count()
                    message = (
                        f"Logged out of {provider_option['name']}"
                        if provider_option["authType"] == "oauth"
                        else f"Removed stored API key for {provider_option['name']}. "
                        "Environment variables and models.json config are unchanged."
                    )
                    self.show_status(message)
                except Exception as error:  # noqa: BLE001
                    self.show_error(f"Logout failed: {error!s}")

            def on_cancel() -> None:
                done()
                self.ui.request_render()

            selector = OAuthSelectorComponent(
                mode,
                self.session.modelRegistry.auth_storage,
                provider_options,
                lambda provider_id: asyncio.ensure_future(on_select(provider_id)),
                on_cancel,
            )
            return {"component": selector, "focus": selector}

        self.show_selector(create)

    async def complete_provider_authentication(
        self,
        provider_id: str,
        provider_name: str,
        auth_type: Literal["oauth", "api_key"],
        previous_model: Any,
    ) -> None:
        self.session.modelRegistry.refresh()

        action_label = (
            f"Logged in to {provider_name}"
            if auth_type == "oauth"
            else f"Saved API key for {provider_name}"
        )

        selected_model: Any = None
        selection_error: str | None = None
        if is_unknown_model(previous_model):
            available_models = await self.session.modelRegistry.get_available()
            provider_models = [
                model for model in available_models if model["provider"] == provider_id
            ]
            if not has_default_model_provider(provider_id):
                selection_error = (
                    f'{action_label}, but no default model is configured for provider "{provider_id}". '
                    "Use /model to select a model."
                )
            elif not provider_models:
                selection_error = f"{action_label}, but no models are available for that provider. Use /model to select a model."
            else:
                default_model_id = default_model_per_provider[provider_id]
                selected_model = next(
                    (
                        model
                        for model in provider_models
                        if model["id"] == default_model_id
                    ),
                    None,
                )
                if selected_model is None:
                    selection_error = (
                        f'{action_label}, but its default model "{default_model_id}" is not available. '
                        "Use /model to select a model."
                    )
                else:
                    try:
                        await self.session.setModel(cast("Any", selected_model))
                    except Exception as error:  # noqa: BLE001
                        selected_model = None
                        error_message = str(error)
                        selection_error = (
                            f"{action_label}, but selecting its default model failed: {error_message}. "
                            "Use /model to select a model."
                        )

        await self.update_available_provider_count()
        self.footer.invalidate()
        self.update_editor_border_color()
        if selected_model is not None:
            self.show_status(
                f"{action_label}. Selected {selected_model['id']}. Credentials saved to {get_auth_path()}"
            )
            asyncio.ensure_future(
                self.maybe_warn_about_anthropic_subscription_auth(selected_model)
            )
            self.check_daxnuts_easter_egg(selected_model)
        else:
            self.show_status(f"{action_label}. Credentials saved to {get_auth_path()}")
            if selection_error:
                self.show_error(selection_error)
            else:
                asyncio.ensure_future(
                    self.maybe_warn_about_anthropic_subscription_auth()
                )

    def show_bedrock_setup_dialog(self, provider_id: str, provider_name: str) -> None:
        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda *_args: restore_editor(),
            provider_name,
            "Amazon Bedrock setup",
        )
        dialog.show_info(
            [
                theme.fg(
                    "text",
                    "Amazon Bedrock uses AWS credentials instead of a single API key.",
                ),
                theme.fg(
                    "text",
                    "Configure an AWS profile, IAM keys, bearer token, or role-based credentials.",
                ),
            ]
        )

        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

    async def show_api_key_login_dialog(
        self, provider_id: str, provider_name: str
    ) -> None:
        previous_model = self.session.model

        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda _success, _message: None,  # Completion handled below
            provider_name,
        )

        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        try:
            api_key = (await dialog.show_prompt("Enter API key:")).strip()
            if not api_key:
                raise RuntimeError("API key cannot be empty.")

            self.session.modelRegistry.auth_storage.set(
                provider_id, {"type": "api_key", "key": api_key}
            )

            restore_editor()
            await self.complete_provider_authentication(
                provider_id, provider_name, "api_key", previous_model
            )
        except Exception as error:  # noqa: BLE001
            restore_editor()
            error_msg = str(error)
            if error_msg != "Login cancelled":
                self.show_error(
                    f"Failed to save API key for {provider_name}: {error_msg}"
                )

    def show_o_auth_login_select(
        self, dialog: LoginDialogComponent, prompt: Any
    ) -> Awaitable[str | None]:
        return self._show_oauth_login_select_async(dialog, prompt)

    async def _show_oauth_login_select_async(
        self, dialog: LoginDialogComponent, prompt: Any
    ) -> str | None:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()

        def restore_dialog() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(dialog)
            self.ui.set_focus(dialog)
            self.ui.request_render()

        def on_select(option_label: str) -> None:
            restore_dialog()
            option = next(
                (
                    option
                    for option in prompt["options"]
                    if option["label"] == option_label
                ),
                None,
            )
            if not future.done():
                future.set_result(option["id"] if option else None)

        def on_cancel() -> None:
            restore_dialog()
            if not future.done():
                future.set_result(None)

        labels = [option["label"] for option in prompt["options"]]
        selector = ExtensionSelectorComponent(
            prompt["message"], labels, on_select, on_cancel
        )
        self.editor_container.clear()
        self.editor_container.add_child(selector)
        self.ui.set_focus(selector)
        self.ui.request_render()
        return await future

    async def show_login_dialog(self, provider_id: str, provider_name: str) -> None:
        provider_info = next(
            (
                provider
                for provider in self.session.modelRegistry.auth_storage.get_o_auth_providers()
                if provider.id == provider_id
            ),
            None,
        )
        previous_model = self.session.model

        # Providers that use callback servers (can paste redirect URL)
        uses_callback_server = bool(getattr(provider_info, "usesCallbackServer", False))

        # Create login dialog component
        dialog = LoginDialogComponent(
            self.ui,
            provider_id,
            lambda _success, _message: None,  # Completion handled below
            provider_name,
        )

        # Show dialog in editor container
        self.editor_container.clear()
        self.editor_container.add_child(dialog)
        self.ui.set_focus(dialog)
        self.ui.request_render()

        # Future for manual code input (racing with callback server)
        loop = asyncio.get_running_loop()
        manual_code_future: asyncio.Future[str] = loop.create_future()

        # Restore editor helper
        def restore_editor() -> None:
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            self.ui.request_render()

        async def on_manual_code_input() -> str:
            return await manual_code_future

        def on_auth(info: Any) -> None:
            url = info.get("url") if isinstance(info, dict) else info.url
            instructions = (
                info.get("instructions")
                if isinstance(info, dict)
                else getattr(info, "instructions", None)
            )
            dialog.show_auth(cast(str, url), instructions)

            if uses_callback_server:
                # Show input for manual paste, racing with callback
                async def run_manual_input() -> None:
                    try:
                        value = await dialog.show_manual_input(
                            "Paste redirect URL below, or complete login in browser:"
                        )
                        if value and not manual_code_future.done():
                            manual_code_future.set_result(value)
                    except Exception:  # noqa: BLE001
                        if not manual_code_future.done():
                            manual_code_future.set_exception(
                                RuntimeError("Login cancelled")
                            )
                        manual_code_future.exception()

                asyncio.ensure_future(run_manual_input())
            # For Anthropic: onPrompt is called immediately after

        def on_device_code(info: Any) -> None:
            dialog.show_device_code(info)
            dialog.show_waiting("Waiting for authentication...")

        async def on_prompt(prompt: Any) -> str:
            return await dialog.show_prompt(
                prompt["message"], prompt.get("placeholder")
            )

        def on_progress(message: str) -> None:
            dialog.show_progress(message)

        def on_select(prompt: Any) -> Awaitable[str | None]:
            return self.show_o_auth_login_select(dialog, prompt)

        class _LoginCallbacks:
            signal = dialog.signal

            def on_auth(self, info: Any) -> None:
                on_auth(info)

            def on_device_code(self, info: Any) -> None:
                on_device_code(info)

            def on_prompt(self, prompt: Any) -> Awaitable[str]:
                return on_prompt(prompt)

            def on_progress(self, message: str) -> None:
                on_progress(message)

            def on_select(self, prompt: Any) -> Awaitable[str | None]:
                return on_select(prompt)

            def on_manual_code_input(self) -> Awaitable[str]:
                return on_manual_code_input()

        try:
            await self.session.modelRegistry.auth_storage.login(
                provider_id, _LoginCallbacks()
            )

            # Success
            restore_editor()
            await self.complete_provider_authentication(
                provider_id, provider_name, "oauth", previous_model
            )
        except Exception as error:  # noqa: BLE001
            restore_editor()
            error_msg = str(error)
            if error_msg != "Login cancelled":
                self.show_error(f"Failed to login to {provider_name}: {error_msg}")

    # =========================================================================
    # Command handlers
    # =========================================================================

    async def handle_reload_command(self) -> None:
        if self.session.isStreaming:
            self.show_warning(
                "Wait for the current response to finish before reloading."
            )
            return
        if self.session.isCompacting:
            self.show_warning("Wait for compaction to finish before reloading.")
            return

        self.reset_extension_ui()

        reload_box = Container()

        def border_color(text: str) -> str:
            return theme.fg("border", text)

        reload_box.add_child(DynamicBorder(border_color))
        reload_box.add_child(Spacer(1))
        reload_box.add_child(
            Text(
                theme.fg(
                    "muted",
                    "Reloading keybindings, extensions, skills, prompts, themes...",
                ),
                1,
                0,
            )
        )
        reload_box.add_child(Spacer(1))
        reload_box.add_child(DynamicBorder(border_color))

        previous_editor = self.editor
        self.editor_container.clear()
        self.editor_container.add_child(reload_box)
        self.ui.set_focus(reload_box)
        self.ui.request_render(True)
        await asyncio.sleep(0)

        def dismiss_reload_box(editor: Component) -> None:
            self.editor_container.clear()
            self.editor_container.add_child(editor)
            self.ui.set_focus(editor)
            self.ui.request_render()

        state = {"chatRestoredBeforeSessionStart": False, "reloadBoxDismissed": False}

        def restore_chat_before_session_start() -> None:
            if state["chatRestoredBeforeSessionStart"]:
                return
            self.hide_thinking_block = self.settings_manager.get_hide_thinking_block()
            self.rebuild_chat_from_messages()
            state["chatRestoredBeforeSessionStart"] = True

        try:
            await self.session.reload(
                {"beforeSessionStart": restore_chat_before_session_start}
            )
            restore_chat_before_session_start()
            self.keybindings.reload()
            active_header = (
                self.custom_header
                if self.custom_header is not None
                else self.built_in_header
            )
            if is_expandable(active_header):
                active_header.setExpanded(self.tool_output_expanded)  # type: ignore[reportAttributeAccessIssue]
            set_registered_themes(self.session.resourceLoader.get_themes()["themes"])
            await self.theme_controller.apply_from_settings()
            editor_padding_x = self.settings_manager.get_editor_padding_x()
            autocomplete_max_visible = (
                self.settings_manager.get_autocomplete_max_visible()
            )
            self.default_editor.set_padding_x(editor_padding_x)
            self.default_editor.set_autocomplete_max_visible(autocomplete_max_visible)
            if self.editor is not self.default_editor:
                set_padding_x = getattr(self.editor, "set_padding_x", None)
                if set_padding_x is not None:
                    set_padding_x(editor_padding_x)
                set_autocomplete_max_visible = getattr(
                    self.editor, "set_autocomplete_max_visible", None
                )
                if set_autocomplete_max_visible is not None:
                    set_autocomplete_max_visible(autocomplete_max_visible)
            self.ui.set_show_hardware_cursor(
                self.settings_manager.get_show_hardware_cursor()
            )
            self.ui.set_clear_on_shrink(self.settings_manager.get_clear_on_shrink())
            self.setup_autocomplete_provider()
            runner = self.session.extensionRunner
            self.setup_extension_shortcuts(runner)
            self.show_loaded_resources(
                {"force": False, "showDiagnosticsWhenQuiet": True}
            )
            saved_implicit_project_trust = (
                self.maybe_save_implicit_project_trust_after_reload()
            )
            models_json_error = self.session.modelRegistry.get_error()
            if models_json_error:
                self.show_error(f"models.json error: {models_json_error}")
            self.show_status(
                "Reloaded keybindings, extensions, skills, prompts, themes; saved project trust"
                if saved_implicit_project_trust
                else "Reloaded keybindings, extensions, skills, prompts, themes"
            )
            dismiss_reload_box(self.editor)
            state["reloadBoxDismissed"] = True
        except Exception as error:  # noqa: BLE001
            if not state["reloadBoxDismissed"]:
                dismiss_reload_box(previous_editor)
            self.show_error(f"Reload failed: {error!s}")

    async def handle_export_command(self, text: str) -> None:
        output_path = self.get_path_command_argument(text, "/export")

        try:
            if output_path and output_path.endswith(".jsonl"):
                file_path = self.session.exportToJsonl(output_path)
                self.show_status(f"Session exported to: {file_path}")
            else:
                file_path = await self.session.exportToHtml(output_path)
                self.show_status(f"Session exported to: {file_path}")
        except Exception as error:  # noqa: BLE001
            self.show_error(
                f"Failed to export session: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )

    def get_path_command_argument(
        self, text: str, command: Literal["/export", "/import"]
    ) -> str | None:
        if text == command:
            return None
        if not text.startswith(f"{command} "):
            return None

        args_string = text[len(command) + 1 :].lstrip()
        if not args_string:
            return None

        first_char = args_string[0]
        if first_char in ('"', "'"):
            closing_quote_index = args_string.find(first_char, 1)
            if closing_quote_index < 0:
                return None
            return args_string[1:closing_quote_index]

        first_whitespace_index = re.search(r"\s", args_string)
        if first_whitespace_index is None:
            return args_string
        return args_string[: first_whitespace_index.start()]

    async def handle_import_command(self, text: str) -> None:
        input_path = self.get_path_command_argument(text, "/import")
        if not input_path:
            self.show_error("Usage: /import <path.jsonl>")
            return

        confirmed = await self.show_extension_confirm(
            "Import session", f"Replace current session with {input_path}?"
        )
        if not confirmed:
            self.show_status("Import cancelled")
            return

        try:
            if self.loading_animation:
                self.loading_animation.stop()
                self.loading_animation = None
            self.status_container.clear()
            result = await self.runtime_host.import_from_jsonl(input_path)
            if result.get("cancelled"):
                self.show_status("Import cancelled")
                return
            self.show_status(f"Session imported from: {input_path}")
        except MissingSessionCwdError as error:
            selected_cwd = await self.prompt_for_missing_session_cwd(error)
            if not selected_cwd:
                self.show_status("Import cancelled")
                return
            result = await self.runtime_host.import_from_jsonl(input_path, selected_cwd)
            if result.get("cancelled"):
                self.show_status("Import cancelled")
                return
            self.show_status(f"Session imported from: {input_path}")
        except SessionImportFileNotFoundError as error:
            self.show_error(f"Failed to import session: {error}")
            return
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to import session", error)

    async def handle_share_command(self) -> None:
        destination = self.settings_manager.get_session_share_destination()
        if destination != "gist":
            token = await self.session.modelRegistry.auth_storage.get_api_key("radius")
            if token:
                await self._share_via_radius(token)
                return
            if destination == "radius":
                self.show_error(
                    "Radius authentication is not configured. Run '/login radius' first."
                )
                return

        # Check if gh is available and logged in
        try:
            auth_result = await asyncio.to_thread(
                subprocess.run, ["gh", "auth", "status"], capture_output=True, text=True
            )
            if auth_result.returncode != 0:
                self.show_error(
                    "GitHub CLI is not logged in. Run 'gh auth login' first."
                )
                return
        except OSError:
            self.show_error(
                "GitHub CLI (gh) is not installed. Install it from https://cli.github.com/"
            )
            return
        except Exception:  # noqa: BLE001
            self.show_error(
                "GitHub CLI (gh) is not installed. Install it from https://cli.github.com/"
            )
            return

        # Export to a temp file
        tmp_file = os.path.join(tempfile.gettempdir(), "session.html")
        try:
            await self.session.exportToHtml(tmp_file)
        except Exception as error:  # noqa: BLE001
            self.show_error(
                f"Failed to export session: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )
            return

        # Show cancellable loader, replacing the editor
        loader = BorderedLoader(self.ui, theme, "Creating gist...")
        self.editor_container.clear()
        self.editor_container.add_child(loader)
        self.ui.set_focus(loader)
        self.ui.request_render()

        def restore_editor() -> None:
            loader.dispose()
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            with suppress(OSError):
                os.unlink(tmp_file)

        # Create a secret gist asynchronously
        proc_holder: dict[str, Any] = {"proc": None}

        def on_abort() -> None:
            proc = proc_holder.get("proc")
            if proc is not None:
                with suppress(ProcessLookupError):
                    proc.kill()
            restore_editor()
            self.show_status("Share cancelled")

        loader.on_abort = on_abort

        try:
            proc = await asyncio.create_subprocess_exec(
                "gh",
                "gist",
                "create",
                "--public=false",
                tmp_file,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            proc_holder["proc"] = proc
            stdout, stderr = await proc.communicate()
            result = {
                "stdout": stdout.decode("utf-8", "replace"),
                "stderr": stderr.decode("utf-8", "replace"),
                "code": proc.returncode,
            }

            if loader.signal.aborted:
                return

            restore_editor()

            if result["code"] != 0:
                error_msg = result["stderr"].strip() or "Unknown error"
                self.show_error(f"Failed to create gist: {error_msg}")
                return

            # Extract gist ID from the URL returned by gh
            # gh returns something like: https://gist.github.com/username/GIST_ID
            gist_url = result["stdout"].strip()
            gist_id = gist_url.split("/")[-1] if gist_url else None
            if not gist_id:
                self.show_error("Failed to parse gist ID from gh output")
                return

            # Create the preview URL
            preview_url = get_share_viewer_url(gist_id)
            self.show_status(f"Share URL: {preview_url}\nGist: {gist_url}")
        except Exception as error:  # noqa: BLE001
            if not loader.signal.aborted:
                restore_editor()
                self.show_error(
                    f"Failed to create gist: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
                )

    async def _share_via_radius(self, token: str) -> None:
        tmp_file = os.path.join(tempfile.gettempdir(), "seed-session-share.jsonl")
        try:
            self.session.exportToJsonl(tmp_file)
        except Exception as error:  # noqa: BLE001
            self.show_error(f"Failed to export session: {error}")
            return

        loader = BorderedLoader(self.ui, theme, "Uploading to Radius...")
        self.editor_container.clear()
        self.editor_container.add_child(loader)
        self.ui.set_focus(loader)
        self.ui.request_render()

        def restore_editor() -> None:
            loader.dispose()
            self.editor_container.clear()
            self.editor_container.add_child(self.editor)
            self.ui.set_focus(self.editor)
            with suppress(OSError):
                os.unlink(tmp_file)

        task = asyncio.current_task()

        def abort_upload() -> None:
            if task is not None:
                task.cancel()

        loader.on_abort = abort_upload

        try:
            body = await asyncio.to_thread(Path(tmp_file).read_bytes)
            async with httpx.AsyncClient(timeout=120) as client:
                response = await client.post(
                    f"{DEFAULT_RADIUS_GATEWAY}/v1/artifacts",
                    params={
                        "visibility": "organization",
                        "title": "Seed session",
                    },
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/x-ndjson",
                    },
                    content=body,
                )
            data = response.json()
            artifact = data.get("artifact") if isinstance(data, dict) else None
            restore_editor()
            if not response.is_success or not artifact:
                self.show_error(
                    f"Failed to upload Radius artifact: {response.status_code}"
                )
                return
            url = artifact.get("canonical_url") or ""
            self.show_status(f"Share URL: {url}" if url else "Shared to Radius")
        except asyncio.CancelledError:
            restore_editor()
            self.show_status("Share cancelled")
        except Exception as error:  # noqa: BLE001
            restore_editor()
            self.show_error(f"Failed to upload Radius artifact: {error}")

    async def handle_copy_command(self) -> None:
        text = self.session.getLastAssistantText()
        if not text:
            self.show_error("No agent messages to copy yet.")
            return

        try:
            await copy_to_clipboard(text)
            self.show_status("Copied last agent message to clipboard")
        except Exception as error:  # noqa: BLE001
            self.show_error(str(error))

    def handle_name_command(self, text: str) -> None:
        name = re.sub(r"^/name\s*", "", text).strip()
        if not name:
            current_name = self.session_manager.get_session_name()
            if current_name:
                self.chat_container.add_child(Spacer(1))
                self.chat_container.add_child(
                    Text(theme.fg("dim", f"Session name: {current_name}"), 1, 0)
                )
            else:
                self.show_warning("Usage: /name <name>")
            self.ui.request_render()
            return

        self.session.setSessionName(name)
        session_name = self.session_manager.get_session_name()
        if session_name != name:
            self.show_warning(
                f"Session name was normalized from {json.dumps(name)} to {json.dumps(session_name)}"
            )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(
                theme.fg(
                    "dim", f"Session name set: {session_name if session_name else name}"
                ),
                1,
                0,
            )
        )
        self.ui.request_render()

    def handle_session_command(self) -> None:
        stats = self.session.getSessionStats()
        session_name = self.session_manager.get_session_name()

        info = f"{theme.bold('Session Info')}\n\n"
        if session_name:
            info += f"{theme.fg('dim', 'Name:')} {session_name}\n"
        info += (
            f"{theme.fg('dim', 'File:')} {stats.get('sessionFile') or 'In-memory'}\n"
        )
        info += f"{theme.fg('dim', 'ID:')} {stats['sessionId']}\n\n"
        info += f"{theme.bold('Messages')}\n"
        info += f"{theme.fg('dim', 'User:')} {stats['userMessages']}\n"
        info += f"{theme.fg('dim', 'Assistant:')} {stats['assistantMessages']}\n"
        info += f"{theme.fg('dim', 'Tool Calls:')} {stats['toolCalls']}\n"
        info += f"{theme.fg('dim', 'Tool Results:')} {stats['toolResults']}\n"
        info += f"{theme.fg('dim', 'Total:')} {stats['totalMessages']}\n\n"
        info += f"{theme.bold('Tokens')}\n"
        info += f"{theme.fg('dim', 'Input:')} {stats['tokens']['input']:,}\n"
        info += f"{theme.fg('dim', 'Output:')} {stats['tokens']['output']:,}\n"
        if stats["tokens"].get("cacheRead", 0) > 0:
            info += (
                f"{theme.fg('dim', 'Cache Read:')} {stats['tokens']['cacheRead']:,}\n"
            )
        if stats["tokens"].get("cacheWrite", 0) > 0:
            info += (
                f"{theme.fg('dim', 'Cache Write:')} {stats['tokens']['cacheWrite']:,}\n"
            )
        info += f"{theme.fg('dim', 'Total:')} {stats['tokens']['total']:,}\n"

        if stats.get("cost", 0) > 0:
            info += f"\n{theme.bold('Cost')}\n"
            info += f"{theme.fg('dim', 'Total:')} {stats['cost']:.4f}"

        per_model = stats.get("perModel") or {}
        if per_model:
            info += f"\n\n{theme.bold('Per Model')}"
            for key in sorted(per_model):
                item = per_model[key]
                info += (
                    f"\n{theme.fg('dim', key)}: ${item['cost']:.4f}"
                    f" ({item['total']:,} tokens)"
                )

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(Text(info, 1, 0))
        self.ui.request_render()

    def handle_changelog_command(self) -> None:
        changelog_path = get_changelog_path()
        all_entries = parse_changelog(changelog_path)

        changelog_markdown = (
            "\n\n".join(
                normalize_changelog_links(entry.get("content") or "", entry)
                for entry in reversed(all_entries)
            )
            if all_entries
            else "No changelog entries found."
        )

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())
        self.chat_container.add_child(
            Text(theme.bold(theme.fg("accent", "What's New")), 1, 0)
        )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Markdown(changelog_markdown, 1, 1, self.get_markdown_theme_with_settings())
        )
        self.chat_container.add_child(DynamicBorder())
        self.ui.request_render()

    def get_app_key_display(self, action: AppKeybinding) -> str:
        """Get capitalized display string for an app keybinding action."""
        return key_display_text(action)

    def get_editor_key_display(self, action: str) -> str:
        """Get capitalized display string for an editor keybinding action."""
        return key_display_text(action)

    def handle_hotkeys_command(self) -> None:
        # Navigation keybindings
        cursor_up = self.get_editor_key_display("tui.editor.cursorUp")
        cursor_down = self.get_editor_key_display("tui.editor.cursorDown")
        cursor_left = self.get_editor_key_display("tui.editor.cursorLeft")
        cursor_right = self.get_editor_key_display("tui.editor.cursorRight")
        cursor_word_left = self.get_editor_key_display("tui.editor.cursorWordLeft")
        cursor_word_right = self.get_editor_key_display("tui.editor.cursorWordRight")
        cursor_line_start = self.get_editor_key_display("tui.editor.cursorLineStart")
        cursor_line_end = self.get_editor_key_display("tui.editor.cursorLineEnd")
        jump_forward = self.get_editor_key_display("tui.editor.jumpForward")
        jump_backward = self.get_editor_key_display("tui.editor.jumpBackward")
        page_up = self.get_editor_key_display("tui.editor.pageUp")
        page_down = self.get_editor_key_display("tui.editor.pageDown")

        # Editing keybindings
        submit = self.get_editor_key_display("tui.input.submit")
        new_line = self.get_editor_key_display("tui.input.newLine")
        delete_word_backward = self.get_editor_key_display(
            "tui.editor.deleteWordBackward"
        )
        delete_word_forward = self.get_editor_key_display(
            "tui.editor.deleteWordForward"
        )
        delete_to_line_start = self.get_editor_key_display(
            "tui.editor.deleteToLineStart"
        )
        delete_to_line_end = self.get_editor_key_display("tui.editor.deleteToLineEnd")
        yank = self.get_editor_key_display("tui.editor.yank")
        yank_pop = self.get_editor_key_display("tui.editor.yankPop")
        undo = self.get_editor_key_display("tui.editor.undo")
        tab = self.get_editor_key_display("tui.input.tab")

        # App keybindings
        interrupt = self.get_app_key_display("app.interrupt")
        clear = self.get_app_key_display("app.clear")
        exit_ = self.get_app_key_display("app.exit")
        suspend = self.get_app_key_display("app.suspend")
        cycle_thinking_level = self.get_app_key_display("app.thinking.cycle")
        cycle_model_forward = self.get_app_key_display("app.model.cycleForward")
        select_model = self.get_app_key_display("app.model.select")
        expand_tools = self.get_app_key_display("app.tools.expand")
        toggle_thinking = self.get_app_key_display("app.thinking.toggle")
        external_editor = self.get_app_key_display("app.editor.external")
        cycle_model_backward = self.get_app_key_display("app.model.cycleBackward")
        follow_up = self.get_app_key_display("app.message.followUp")
        dequeue = self.get_app_key_display("app.message.dequeue")
        paste_image = self.get_app_key_display("app.clipboard.pasteImage")

        new_line_suffix = (
            " (Ctrl+Enter on Windows Terminal)" if sys.platform == "win32" else ""
        )
        hotkeys = (
            "\n**Navigation**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{cursor_up}` / `{cursor_down}` / `{cursor_left}` / `{cursor_right}` | Move cursor / browse history |\n"
            f"| `{cursor_word_left}` / `{cursor_word_right}` | Move by word |\n"
            f"| `{cursor_line_start}` | Start of line |\n"
            f"| `{cursor_line_end}` | End of line |\n"
            f"| `{jump_forward}` | Jump forward to character |\n"
            f"| `{jump_backward}` | Jump backward to character |\n"
            f"| `{page_up}` / `{page_down}` | Scroll by page |\n"
            "\n**Editing**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{submit}` | Send message |\n"
            f"| `{new_line}` | New line{new_line_suffix} |\n"
            f"| `{delete_word_backward}` | Delete word backwards |\n"
            f"| `{delete_word_forward}` | Delete word forwards |\n"
            f"| `{delete_to_line_start}` | Delete to start of line |\n"
            f"| `{delete_to_line_end}` | Delete to end of line |\n"
            f"| `{yank}` | Paste the most-recently-deleted text |\n"
            f"| `{yank_pop}` | Cycle through the deleted text after pasting |\n"
            f"| `{undo}` | Undo |\n"
            "\n**Other**\n"
            "| Key | Action |\n"
            "|-----|--------|\n"
            f"| `{tab}` | Path completion / accept autocomplete |\n"
            f"| `{interrupt}` | Cancel autocomplete / abort streaming |\n"
            f"| `{clear}` | Clear editor (first) / exit (second) |\n"
            f"| `{exit_}` | Exit (when editor is empty) |\n"
            f"| `{suspend}` | Suspend to background |\n"
            f"| `{cycle_thinking_level}` | Cycle thinking level |\n"
            f"| `{cycle_model_forward}` / `{cycle_model_backward}` | Cycle models |\n"
            f"| `{select_model}` | Open model selector |\n"
            f"| `{expand_tools}` | Toggle tool output expansion |\n"
            f"| `{toggle_thinking}` | Toggle thinking block visibility |\n"
            f"| `{external_editor}` | Edit message in external editor |\n"
            f"| `{follow_up}` | Queue follow-up message |\n"
            f"| `{dequeue}` | Restore queued messages |\n"
            f"| `{paste_image}` | Paste image from clipboard |\n"
            "| `/` | Slash commands |\n"
            "| `!` | Run bash command |\n"
            "| `!!` | Run bash command (excluded from context) |\n"
        )

        # Add extension-registered shortcuts
        extension_runner = self.session.extensionRunner
        shortcuts = extension_runner.get_shortcuts(
            self.keybindings.get_effective_config()
        )
        if shortcuts:
            hotkeys += "\n**Extensions**\n| Key | Action |\n|-----|--------|\n"
            for key, shortcut in shortcuts.items():
                description = shortcut.get("description") or shortcut["extensionPath"]
                key_display = format_key_text(key, {"capitalize": True})
                hotkeys += f"| `{key_display}` | {description} |\n"

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DynamicBorder())
        self.chat_container.add_child(
            Text(theme.bold(theme.fg("accent", "Keyboard Shortcuts")), 1, 0)
        )
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Markdown(hotkeys.strip(), 1, 1, self.get_markdown_theme_with_settings())
        )
        self.chat_container.add_child(DynamicBorder())
        self.ui.request_render()

    async def handle_clear_command(self) -> None:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()
        try:
            result = await self.runtime_host.new_session()
            if result.get("cancelled"):
                return
            self.chat_container.add_child(Spacer(1))
            self.chat_container.add_child(
                Text(theme.fg("accent", "✓ New session started"), 1, 1)
            )
            self.ui.request_render()
        except Exception as error:  # noqa: BLE001
            await self.handle_fatal_runtime_error("Failed to create session", error)

    def handle_debug_command(self) -> None:
        width, height = self.ui.terminal_size()
        all_lines = self.ui.render(width)

        debug_log_path = get_debug_log_path()
        debug_data = "\n".join(
            [
                f"Debug output at {iso_now()}",
                f"Terminal: {width}x{height}",
                f"Total lines: {len(all_lines)}",
                "",
                "=== All rendered lines with visible widths ===",
                *[
                    f"[{idx}] (w={visible_width(line)}) {json.dumps(line)}"
                    for idx, line in enumerate(all_lines)
                ],
                "",
                "=== Agent messages (JSONL) ===",
                *[
                    json.dumps(message, default=str)
                    for message in self.session.messages
                ],
                "",
            ]
        )

        os.makedirs(os.path.dirname(debug_log_path), exist_ok=True)
        with open(debug_log_path, "w", encoding="utf-8") as file:
            file.write(debug_data)

        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(
            Text(
                f"{theme.fg('accent', '✓ Debug log written')}\n{theme.fg('muted', debug_log_path)}",
                1,
                1,
            )
        )
        self.ui.request_render()

    def handle_armin_says_hi(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(ArminComponent(self.ui))
        self.ui.request_render()

    def handle_demented_delves(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(EarendilAnnouncementComponent())
        self.ui.request_render()

    def handle_daxnuts(self) -> None:
        self.chat_container.add_child(Spacer(1))
        self.chat_container.add_child(DaxnutsComponent(self.ui))
        self.ui.request_render()

    def check_daxnuts_easter_egg(self, model: Any) -> None:
        if model["provider"] == "opencode" and "kimi-k2.5" in model["id"].lower():
            self.handle_daxnuts()

    async def handle_bash_command(
        self,
        command: str,
        exclude_from_context: bool = False,
    ) -> None:
        extension_runner = self.session.extensionRunner

        # Emit user_bash event to let extensions intercept
        event_result = await extension_runner.emit_user_bash(
            {
                "type": "user_bash",
                "command": command,
                "excludeFromContext": exclude_from_context,
                "cwd": self.session_manager.get_cwd(),
            }
        )

        # If extension returned a full result, use it directly
        if event_result is not None and event_result.get("result"):
            result = event_result.get("result")

            # Create UI component for display
            self.bash_component = BashExecutionComponent(
                command, self.ui, exclude_from_context
            )
            if self.session.isStreaming:
                self.pending_messages_container.add_child(self.bash_component)
                self.pending_bash_components.append(self.bash_component)
            else:
                self.chat_container.add_child(self.bash_component)

            # Show output and complete
            if result is None:
                return
            output = result.get("output")
            if output:
                self.bash_component.append_output(output)
            self.bash_component.set_complete(
                result.get("exitCode"),
                bool(result.get("cancelled")),
                {"truncated": True, "content": result.get("output")}
                if result.get("truncated")
                else None,
                result.get("fullOutputPath"),
            )

            # Record the result in session
            self.session.recordBashResult(
                command, result, {"excludeFromContext": exclude_from_context}
            )
            self.bash_component = None
            self.ui.request_render()
            return

        # Normal execution path (possibly with custom operations)
        is_deferred = self.session.isStreaming
        self.bash_component = BashExecutionComponent(
            command, self.ui, exclude_from_context
        )

        if is_deferred:
            # Show in pending area when agent is streaming
            self.pending_messages_container.add_child(self.bash_component)
            self.pending_bash_components.append(self.bash_component)
        else:
            # Show in chat immediately when agent is idle
            self.chat_container.add_child(self.bash_component)
        self.ui.request_render()

        try:

            def on_chunk(chunk: str) -> None:
                if self.bash_component:
                    self.bash_component.append_output(chunk)
                    self.ui.request_render()

            result = await self.session.executeBash(
                command,
                on_chunk,
                {
                    "excludeFromContext": exclude_from_context,
                    "operations": event_result.get("operations")
                    if event_result is not None
                    else None,
                },
            )

            if self.bash_component:
                self.bash_component.set_complete(
                    result.get("exitCode"),
                    bool(result.get("cancelled")),
                    {"truncated": True, "content": result.get("output")}
                    if result.get("truncated")
                    else None,
                    result.get("fullOutputPath"),
                )
        except Exception as error:  # noqa: BLE001
            if self.bash_component:
                self.bash_component.set_complete(None, False)
            self.show_error(
                f"Bash command failed: {str(error) if isinstance(error, Exception) else 'Unknown error'}"
            )

        self.bash_component = None
        self.ui.request_render()

    async def handle_compact_command(
        self, custom_instructions: str | None = None
    ) -> None:
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.status_container.clear()

        with suppress(Exception):  # 失败会通过事件上报
            await self.session.compact(custom_instructions)

    def stop(self) -> None:
        report_program_status("clear")
        if self.settings_manager.get_show_terminal_progress():
            self.ui.set_progress(False)
        if self.loading_animation:
            self.loading_animation.stop()
            self.loading_animation = None
        self.theme_controller.disable_auto_sync()
        self.clear_extension_terminal_input_listeners()
        self.footer.dispose()
        self.footer_data_provider.dispose()
        if self.unsubscribe is not None:
            self.unsubscribe()
        if self.is_initialized:
            self.ui.stop()
            self.is_initialized = False
        self.unregister_signal_handlers()
