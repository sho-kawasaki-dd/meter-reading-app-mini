from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager

from shift_mini.core.export_contracts import ExportHistoryEntry, ExportRecord
from shift_mini.db.connection import transaction


class SQLiteExportRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def record_export(self, record: ExportRecord) -> None:
        self._connection.execute(
            """
            INSERT INTO shift_exports (
                export_id, shift_month_id, export_kind, version, format, content_sha256,
                file_name, byte_count, file_sha256, page_count, exported_by_staff_id,
                exported_by_name_snapshot, exported_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.export_id,
                record.shift_month_id,
                record.export_kind,
                record.version,
                record.format,
                record.content_sha256,
                record.file_name,
                record.byte_count,
                record.file_sha256,
                record.page_count,
                record.exported_by_staff_id,
                record.exported_by_name_snapshot,
                record.exported_at,
            ),
        )

    def list_exports(self, shift_month_id: str) -> tuple[ExportHistoryEntry, ...]:
        return tuple(
            ExportHistoryEntry(
                str(export_id),
                str(month_id),
                str(kind),  # type: ignore[arg-type]
                None if version is None else int(version),
                str(export_format),  # type: ignore[arg-type]
                str(content_hash),
                str(file_name),
                int(byte_count),
                str(file_hash),
                None if page_count is None else int(page_count),
                str(staff_id),
                str(staff_name),
                str(exported_at),
            )
            for (
                export_id,
                month_id,
                kind,
                version,
                export_format,
                content_hash,
                file_name,
                byte_count,
                file_hash,
                page_count,
                staff_id,
                staff_name,
                exported_at,
            ) in self._connection.execute(
                """
                SELECT export_id, shift_month_id, export_kind, version, format, content_sha256,
                       file_name, byte_count, file_sha256, page_count, exported_by_staff_id,
                       exported_by_name_snapshot, exported_at
                FROM shift_exports
                WHERE shift_month_id = ?
                ORDER BY exported_at DESC, export_id DESC
                """,
                (shift_month_id,),
            )
        )
