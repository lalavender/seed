"""会话资源辅助函数。"""

from collections.abc import Callable

type SessionResourceCleanup = Callable[[str | None], None]

_session_resource_cleanups: set[SessionResourceCleanup] = set()


def register_session_resource_cleanup(
    cleanup: SessionResourceCleanup,
) -> Callable[[], None]:
    """Register a cleanup callback; returns the function that unregisters it."""
    _session_resource_cleanups.add(cleanup)

    def unregister() -> None:
        _session_resource_cleanups.discard(cleanup)

    return unregister


def cleanup_session_resources(session_id: str | None = None) -> None:
    errors: list[Exception] = []
    for cleanup in list(_session_resource_cleanups):
        try:
            cleanup(session_id)
        except Exception as error:  # noqa: BLE001 - collected and re-raised below
            errors.append(error)
    if errors:
        raise ExceptionGroup("Failed to cleanup session resources", errors)
