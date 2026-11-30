from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from building_manager_mini.paths import AppPaths


@dataclass(frozen=True, slots=True)
class RegisteredDatabase:
    path: Path
    validate: Callable[[Path], None]


class ApplicationRuntime(Protocol):
    def open_screen(self) -> object: ...

    def can_leave(self, page: object) -> bool: ...

    def shutdown(self, *, allow_restart: bool = True) -> Path | None: ...


class RuntimeFactory(Protocol):
    def __call__(
        self,
        paths: AppPaths,
        legacy_path: Path | None,
        /,
        *,
        open_common_settings: Callable[[], None],
    ) -> ApplicationRuntime: ...


type ApplicationInitializer = Callable[[AppPaths, object], None]


class ApplicationShutdown(Protocol):
    def __call__(
        self,
        runtime: ApplicationRuntime,
        *,
        allow_restart: bool = True,
    ) -> Path | None: ...


class RestoreFailureReporter(Protocol):
    def __call__(self, error: Exception) -> None: ...


class RestartFailureReporter(Protocol):
    def __call__(self, error: Exception, backup_path: Path) -> None: ...


@dataclass(frozen=True, slots=True)
class ApplicationRegistration:
    application_id: str
    display_name: str
    recovery_databases: Callable[[Path], Mapping[str, RegisteredDatabase]]
    create_runtime: RuntimeFactory
    initialize_application: ApplicationInitializer
    screen_opener: Callable[[ApplicationRuntime], object]
    leave_confirmation: Callable[[ApplicationRuntime, object], bool]
    shutdown: ApplicationShutdown
    restore_failure_reporter: RestoreFailureReporter
    restart_failure_reporter: RestartFailureReporter
    restart_target: bool
    has_business_date_dependencies: Callable[[AppPaths], bool]
    reload_common_settings: Callable[[ApplicationRuntime], None]
    prepare_common_settings: Callable[[AppPaths, Path | None], None]

    def __post_init__(self) -> None:
        if not self.application_id or not self.display_name:
            raise ValueError("アプリ識別子と表示名は空にできません。")
        if not all(
            callable(callback)
            for callback in (
                self.recovery_databases,
                self.create_runtime,
                self.initialize_application,
                self.screen_opener,
                self.leave_confirmation,
                self.shutdown,
                self.restore_failure_reporter,
                self.restart_failure_reporter,
                self.has_business_date_dependencies,
                self.reload_common_settings,
                self.prepare_common_settings,
            )
        ):
            raise TypeError("アプリ登録の処理はすべて呼び出し可能である必要があります。")
        if type(self.restart_target) is not bool:
            raise TypeError("再起動対象の設定は真偽値である必要があります。")


def open_registered_screen(runtime: ApplicationRuntime) -> object:
    return runtime.open_screen()


def confirm_registered_leave(runtime: ApplicationRuntime, page: object) -> bool:
    return runtime.can_leave(page)


def shutdown_registered_application(
    runtime: ApplicationRuntime, *, allow_restart: bool = True
) -> Path | None:
    return runtime.shutdown(allow_restart=allow_restart)
