from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtWidgets import QMessageBox, QWidget

from building_manager_mini.ui.error_handling import install_excepthook as install_excepthook
from meter_reading_mini.core.errors import DomainError

logger = logging.getLogger(__name__)


def show_domain_error(parent: QWidget | None, error: DomainError) -> None:
    QMessageBox.warning(parent, "入力内容を確認してください", error.message)


def _active_log_path() -> str | None:
    for handler in logging.getLogger().handlers:
        log_path = getattr(handler, "baseFilename", None)
        if log_path is not None:
            return str(log_path)
    return None


def _show_unexpected_error(
    parent: QWidget | None, error: BaseException, log_path: str | None
) -> None:
    logger.error(
        "予期しないエラーが発生しました",
        exc_info=(type(error), error, error.__traceback__),
    )
    message = "予期しないエラーが発生しました。詳細はログを確認してください。"
    if log_path is not None:
        message += f"\nログ: {log_path}"
    QMessageBox.critical(parent, "エラー", message)


def show_unexpected_error(parent: QWidget | None, error: BaseException) -> None:
    _show_unexpected_error(parent, error, _active_log_path())


def run_guarded[T](parent: QWidget | None, func: Callable[[], T]) -> tuple[bool, T | None]:
    try:
        return True, func()
    except DomainError as error:
        show_domain_error(parent, error)
    except Exception as error:
        show_unexpected_error(parent, error)
    return False, None
