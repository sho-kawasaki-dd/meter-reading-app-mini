from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FILE_MAX_BYTES = 50 * 1024 * 1024
LOG_FILE_BACKUP_COUNT = 10
_NOISY_LOGGERS = {"alembic": logging.WARNING, "httpcore": logging.WARNING, "httpx": logging.WARNING}


def configure_logging(*, log_dir: str | Path) -> None:
    log_format = "%(asctime)s [%(name)s] %(levelname)s: %(message)s"
    logging.basicConfig(format=log_format, level=logging.INFO)
    resolved_dir = Path(log_dir)
    resolved_dir.mkdir(parents=True, exist_ok=True)
    log_file = resolved_dir / "app.log"
    root_logger = logging.getLogger()
    if any(
        isinstance(handler, RotatingFileHandler)
        and Path(getattr(handler, "baseFilename", "")).resolve() == log_file.resolve()
        for handler in root_logger.handlers
    ):
        return
    file_handler = RotatingFileHandler(
        log_file,
        encoding="utf-8",
        maxBytes=LOG_FILE_MAX_BYTES,
        backupCount=LOG_FILE_BACKUP_COUNT,
    )
    file_handler.setFormatter(logging.Formatter(log_format))
    file_handler.setLevel(logging.INFO)
    root_logger.addHandler(file_handler)
    for handler in tuple(root_logger.handlers):
        if (
            isinstance(handler, RotatingFileHandler)
            and handler is not file_handler
            and Path(getattr(handler, "baseFilename", "")).resolve() != log_file.resolve()
        ):
            root_logger.removeHandler(handler)
            handler.close()
    for logger_name, level in _NOISY_LOGGERS.items():
        logging.getLogger(logger_name).setLevel(level)
