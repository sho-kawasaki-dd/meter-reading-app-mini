"""シフト管理アプリの公開読取 API。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from shift_mini.public_api.reader import create_reader

__all__ = ["create_reader"]


def __getattr__(name: str) -> Any:
    if name == "create_reader":
        from shift_mini.public_api.reader import create_reader

        return create_reader
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
