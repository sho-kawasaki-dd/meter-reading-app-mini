from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class RegisteredDatabase(Protocol):
    @property
    def path(self) -> Path: ...

    @property
    def validate(self) -> Callable[[Path], None]: ...


class ApplicationRuntime(Protocol):
    def open_screen(self) -> object: ...

    def can_leave(self, page: object) -> bool: ...

    def shutdown(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ApplicationRegistration:
    application_id: str
    display_name: str
    recovery_databases: Callable[[Path], Mapping[str, RegisteredDatabase]]
    screen_opener: Callable[[ApplicationRuntime], object]
    leave_confirmation: Callable[[ApplicationRuntime, object], bool]
    shutdown: Callable[[ApplicationRuntime], None]
    legacy_entrypoint: Callable[[], object]

    def __post_init__(self) -> None:
        if not self.application_id or not self.display_name:
            raise ValueError("アプリ識別子と表示名は空にできません。")
        if not all(
            callable(callback)
            for callback in (
                self.recovery_databases,
                self.screen_opener,
                self.leave_confirmation,
                self.shutdown,
                self.legacy_entrypoint,
            )
        ):
            raise TypeError("アプリ登録の処理はすべて呼び出し可能である必要があります。")


def open_registered_screen(runtime: ApplicationRuntime) -> object:
    return runtime.open_screen()


def confirm_registered_leave(runtime: ApplicationRuntime, page: object) -> bool:
    return runtime.can_leave(page)


def shutdown_registered_application(runtime: ApplicationRuntime) -> None:
    runtime.shutdown()
