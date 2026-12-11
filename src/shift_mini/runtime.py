"""シフト管理アプリの実行時組み立て。"""

from collections.abc import Callable
from pathlib import Path

from building_manager_mini.paths import AppPaths
from shift_mini.ui.main_window import ShiftMainWindow


class ShiftRuntime:
    def open_screen(self) -> ShiftMainWindow:
        return ShiftMainWindow()

    def can_leave(self, page: object) -> bool:
        del page
        return True

    def shutdown(self) -> None:
        return None


def create_runtime(
    paths: AppPaths,
    legacy_path: Path | None,
    /,
    *,
    open_common_settings: Callable[[], None],
    open_backup_restore: Callable[[], None],
) -> ShiftRuntime:
    del paths, legacy_path, open_common_settings, open_backup_restore
    return ShiftRuntime()
