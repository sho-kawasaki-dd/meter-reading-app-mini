from __future__ import annotations

import logging
import sys
from contextlib import ExitStack
from pathlib import Path
from types import TracebackType

from PySide6.QtWidgets import QApplication, QMessageBox

logger = logging.getLogger(__name__)


def register_excepthook(resources: ExitStack, log_path: Path) -> None:
    previous_excepthook = sys.excepthook
    install_excepthook(log_path)
    resources.callback(setattr, sys, "excepthook", previous_excepthook)


def install_excepthook(log_path: Path) -> None:
    def handle_uncaught_exception(
        exception_type: type[BaseException],
        error: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logger.error(
            "未捕捉例外",
            exc_info=(exception_type, error, traceback),
        )
        application = QApplication.instance()
        if isinstance(application, QApplication):
            message = "予期しないエラーが発生しました。詳細はログを確認してください。"
            QMessageBox.critical(None, "エラー", f"{message}\nログ: {log_path}")

    sys.excepthook = handle_uncaught_exception
