from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from contextlib import closing, contextmanager
from pathlib import Path

from building_manager_mini.core.application_contracts import ApplicationRegistration
from building_manager_mini.core.settings_contracts import CommonSettingsError
from building_manager_mini.core.settings_service import SettingsService
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.paths import AppPaths


@contextmanager
def open_settings_service(
    paths: AppPaths,
    legacy_database_path: Path | None,
    registrations: Sequence[ApplicationRegistration],
) -> Generator[SettingsService]:
    for registration in registrations:
        registration.prepare_common_settings(paths, legacy_database_path)

    def has_dependencies() -> bool:
        # 依存ありでも短絡せず、すべての登録アプリを検査する。
        results = [item.has_business_date_dependencies(paths) for item in registrations]
        if any(type(result) is not bool for result in results):
            raise CommonSettingsError("業務日依存データの判定結果が不正です。")
        return any(results)

    with closing(open_database(paths.common_db_path)) as connection:
        yield SettingsService(
            SQLiteSettingsRepository(connection),
            transaction_factory=lambda: transaction(connection),
            has_business_date_dependencies=has_dependencies,
        )


def notify_settings_saved(callbacks: Sequence[Callable[[], None]]) -> None:
    errors: list[Exception] = []
    for callback in callbacks:
        try:
            callback()
        except Exception as error:
            errors.append(error)
    if errors:
        raise ExceptionGroup("設定は保存されましたが、画面の再読込に失敗しました。", errors)
