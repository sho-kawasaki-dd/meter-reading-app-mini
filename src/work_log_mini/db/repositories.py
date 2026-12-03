from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date

from work_log_mini.core.content_hash import build_incident_content
from work_log_mini.core.contracts import (
    IncidentPhotoRecord,
    IncidentStaffRecord,
    JournalFieldRecord,
    JournalListRecord,
    JournalRecord,
    ProcessedPhoto,
    StoredIncidentRecord,
    TemplateFieldRecord,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.db.connection import transaction


class SQLiteJournalRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    @contextmanager
    def transaction(self) -> Generator[None]:
        with transaction(self._connection):
            yield

    def list_journals(self, client_id: str) -> list[JournalListRecord]:
        rows = self._connection.execute(
            "SELECT journal_id, business_date, revision, updated_at, updated_by_name "
            "FROM journals WHERE client_id = ? ORDER BY business_date DESC",
            (client_id,),
        )
        return [
            JournalListRecord(
                journal_id=str(row[0]),
                business_date=date.fromisoformat(str(row[1])),
                revision=int(row[2]),
                updated_at=str(row[3]),
                updated_by_name=str(row[4]),
            )
            for row in rows
        ]

    def list_template_fields(self, client_id: str) -> list[TemplateFieldRecord]:
        rows = self._connection.execute(
            "SELECT field_id, label, input_type, display_order FROM client_template_fields "
            "WHERE client_id = ? ORDER BY display_order",
            (client_id,),
        )
        return [
            TemplateFieldRecord(str(row[0]), str(row[1]), str(row[2]), int(row[3])) for row in rows
        ]

    def replace_template_fields(self, client_id: str, fields: list[TemplateFieldRecord]) -> None:
        self._execute_write("DELETE FROM client_template_fields WHERE client_id = ?", (client_id,))
        self._executemany_write(
            "INSERT INTO client_template_fields "
            "(field_id, client_id, label, input_type, display_order) VALUES (?, ?, ?, ?, ?)",
            [
                (field.field_id, client_id, field.label, field.input_type, field.display_order)
                for field in fields
            ],
        )

    def get_journal(self, client_id: str, business_date: date) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE client_id = ? AND business_date = ?",
            (client_id, business_date.isoformat()),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def get_journal_by_id(self, journal_id: str) -> JournalRecord | None:
        row = self._connection.execute(
            "SELECT journal_id, client_id, business_date, revision, content_hash, updated_at, "
            "updated_by_name "
            "FROM journals WHERE journal_id = ?",
            (journal_id,),
        ).fetchone()
        return None if row is None else self._journal_from_row(row)

    def list_content_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[dict[str, object]]:
        incidents: list[dict[str, object]] = []
        rows = self._connection.execute(
            "SELECT incident_id, starts_at, ends_at, content, created_order FROM incidents "
            "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at, created_order",
            (client_id, end_utc, start_utc),
        )
        for row in rows:
            staff_names = [
                str(staff_row[0])
                for staff_row in self._connection.execute(
                    "SELECT staff_name FROM incident_staff WHERE incident_id = ? "
                    "ORDER BY display_order",
                    (row[0],),
                )
            ]
            submitted_photos = [
                {
                    "sha256": str(photo_row[0]),
                    "description": str(photo_row[1]),
                    "display_order": order,
                }
                for order, photo_row in enumerate(
                    self._connection.execute(
                        "SELECT sha256, description FROM incident_photos "
                        "WHERE incident_id = ? AND include_in_submission = 1 "
                        "ORDER BY display_order",
                        (row[0],),
                    )
                )
            ]
            incidents.append(
                build_incident_content(
                    str(row[1]),
                    str(row[2]),
                    str(row[3]),
                    staff_names,
                    submitted_photos,
                )
            )
        return incidents

    def list_incidents(
        self, client_id: str, start_utc: str, end_utc: str
    ) -> list[StoredIncidentRecord]:
        rows = self._connection.execute(
            "SELECT incident_id, client_id, starts_at, ends_at, content FROM incidents "
            "WHERE client_id = ? AND starts_at < ? AND ends_at > ? "
            "ORDER BY starts_at, created_order",
            (client_id, end_utc, start_utc),
        )
        return [self._stored_incident_from_row(row) for row in rows]

    def get_incident_by_id(self, incident_id: str) -> StoredIncidentRecord | None:
        row = self._connection.execute(
            "SELECT incident_id, client_id, starts_at, ends_at, content FROM incidents "
            "WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        return None if row is None else self._stored_incident_from_row(row)

    def list_incident_photos(self, incident_id: str) -> tuple[IncidentPhotoRecord, ...]:
        rows = self._connection.execute(
            "SELECT photo_id, image_data, width, height, sha256, original_filename, captured_at, "
            "description, include_in_submission, display_order FROM incident_photos "
            "WHERE incident_id = ? ORDER BY display_order",
            (incident_id,),
        )
        return tuple(self._incident_photo_from_row(row) for row in rows)

    def get_max_photo_count(self) -> int:
        row = self._connection.execute(
            "SELECT max_photo_count FROM work_log_settings WHERE singleton = 1"
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("写真の上限枚数を取得できません。")
        return row[0]

    def set_max_photo_count(self, count: int) -> None:
        self._execute_write(
            "UPDATE work_log_settings SET max_photo_count = ? WHERE singleton = 1",
            (count,),
        )

    def add_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(display_order), -1) + 1 FROM incident_photos "
            "WHERE incident_id = ?",
            (incident_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("写真の表示順を取得できません。")
        self._execute_write(
            "INSERT INTO incident_photos "
            "(photo_id, incident_id, image_data, image_format, width, height, byte_count, "
            "sha256, original_filename, captured_at, description, include_in_submission, "
            "display_order) VALUES (?, ?, ?, 'jpeg', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                photo.photo_id,
                incident_id,
                photo.processed_photo.image_data,
                photo.processed_photo.width,
                photo.processed_photo.height,
                len(photo.processed_photo.image_data),
                photo.processed_photo.sha256,
                photo.processed_photo.original_filename,
                photo.processed_photo.captured_at,
                photo.description,
                int(photo.include_in_submission),
                row[0],
            ),
        )

    def update_incident_photo(self, incident_id: str, photo: IncidentPhotoRecord) -> None:
        cursor = self._execute_write(
            "UPDATE incident_photos SET image_data = ?, image_format = 'jpeg', width = ?, "
            "height = ?, byte_count = ?, sha256 = ?, original_filename = ?, captured_at = ?, "
            "description = ?, include_in_submission = ? "
            "WHERE incident_id = ? AND photo_id = ?",
            (
                photo.processed_photo.image_data,
                photo.processed_photo.width,
                photo.processed_photo.height,
                len(photo.processed_photo.image_data),
                photo.processed_photo.sha256,
                photo.processed_photo.original_filename,
                photo.processed_photo.captured_at,
                photo.description,
                int(photo.include_in_submission),
                incident_id,
                photo.photo_id,
            ),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("更新する写真が見つかりません。")

    def delete_incident_photo(self, incident_id: str, photo_id: str) -> None:
        cursor = self._execute_write(
            "DELETE FROM incident_photos WHERE incident_id = ? AND photo_id = ?",
            (incident_id, photo_id),
        )
        if cursor.rowcount != 1:
            raise WorkLogError("削除する写真が見つかりません。")

    def reorder_incident_photos(self, incident_id: str, photo_ids: tuple[str, ...]) -> None:
        current_ids = tuple(photo.photo_id for photo in self.list_incident_photos(incident_id))
        if len(set(photo_ids)) != len(photo_ids) or set(photo_ids) != set(current_ids):
            raise WorkLogError("写真の並べ替え対象が一致しません。")
        if not photo_ids:
            return
        max_order = max(photo.display_order for photo in self.list_incident_photos(incident_id))
        temporary_start = max_order + len(photo_ids) + 1
        for offset, photo_id in enumerate(current_ids):
            self._execute_write(
                "UPDATE incident_photos SET display_order = ? "
                "WHERE incident_id = ? AND photo_id = ?",
                (temporary_start + offset, incident_id, photo_id),
            )
        for display_order, photo_id in enumerate(photo_ids):
            self._execute_write(
                "UPDATE incident_photos SET display_order = ? "
                "WHERE incident_id = ? AND photo_id = ?",
                (display_order, incident_id, photo_id),
            )

    def create_incident(
        self,
        *,
        incident_id: str,
        client_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(created_order), 0) + 1 FROM incidents WHERE client_id = ?",
            (client_id,),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise WorkLogError("個別対応事項の登録順を取得できません。")
        self._execute_write(
            "INSERT INTO incidents "
            "(incident_id, client_id, starts_at, ends_at, content, created_order, "
            "saved_by_staff_id, saved_by_name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                incident_id,
                client_id,
                starts_at,
                ends_at,
                content,
                row[0],
                saved_by_staff_id,
                saved_by_name,
                saved_at,
                saved_at,
            ),
        )
        self._replace_incident_staff(incident_id, staff)

    def update_incident(
        self,
        *,
        incident_id: str,
        starts_at: str,
        ends_at: str,
        content: str,
        saved_by_staff_id: str,
        saved_by_name: str,
        saved_at: str,
        staff: tuple[IncidentStaffRecord, ...],
    ) -> None:
        self._execute_write(
            "UPDATE incidents SET starts_at = ?, ends_at = ?, content = ?, "
            "saved_by_staff_id = ?, saved_by_name = ?, updated_at = ? WHERE incident_id = ?",
            (
                starts_at,
                ends_at,
                content,
                saved_by_staff_id,
                saved_by_name,
                saved_at,
                incident_id,
            ),
        )
        self._replace_incident_staff(incident_id, staff)

    def delete_incident(self, incident_id: str) -> None:
        self._execute_write("DELETE FROM incidents WHERE incident_id = ?", (incident_id,))

    def update_journal_for_incident(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
    ) -> None:
        current = self._connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal_id,)
        ).fetchone()
        if current is None:
            raise WorkLogError("日誌が見つかりません。")
        revision = int(current[0]) + 1
        self._execute_write(
            "UPDATE journals SET revision = ?, content_hash = ?, content_hash_version = 1, "
            "updated_at = ?, updated_by_staff_id = ?, updated_by_name = ? "
            "WHERE journal_id = ?",
            (revision, content_hash, saved_at, staff_id, staff_name, journal_id),
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 'incident_changed')",
            (journal_id, revision, saved_at, staff_id, staff_name, content_hash),
        )

    def create_journal(
        self,
        *,
        journal_id: str,
        client_id: str,
        business_date: date,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None:
        self._execute_write(
            "INSERT INTO journals "
            "(journal_id, client_id, business_date, revision, content_hash, "
            "content_hash_version, created_at, updated_at, updated_by_staff_id, updated_by_name) "
            "VALUES (?, ?, ?, 1, ?, 1, ?, ?, ?, ?)",
            (
                journal_id,
                client_id,
                business_date.isoformat(),
                content_hash,
                saved_at,
                saved_at,
                staff_id,
                staff_name,
            ),
        )
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, 1, ?, ?, ?, ?, 1, 'journal_saved')",
            (journal_id, saved_at, staff_id, staff_name, content_hash),
        )

    def update_journal(
        self,
        *,
        journal_id: str,
        saved_at: str,
        staff_id: str,
        staff_name: str,
        content_hash: str,
        fields: list[JournalFieldRecord],
    ) -> None:
        current = self._connection.execute(
            "SELECT revision FROM journals WHERE journal_id = ?", (journal_id,)
        ).fetchone()
        if current is None:
            raise WorkLogError("日誌が見つかりません。")
        revision = int(current[0]) + 1
        self._execute_write("DELETE FROM journal_fields WHERE journal_id = ?", (journal_id,))
        self._executemany_write(
            "INSERT INTO journal_fields "
            "(journal_id, field_id, label, input_type, display_order, value, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    journal_id,
                    field.field_id,
                    field.label,
                    field.input_type,
                    field.display_order,
                    field.value,
                    field.note,
                )
                for field in fields
            ],
        )
        self._execute_write(
            "UPDATE journals SET revision = ?, content_hash = ?, content_hash_version = 1, "
            "updated_at = ?, updated_by_staff_id = ?, updated_by_name = ? "
            "WHERE journal_id = ?",
            (revision, content_hash, saved_at, staff_id, staff_name, journal_id),
        )
        self._execute_write(
            "INSERT INTO journal_revisions "
            "(journal_id, revision, saved_at, saved_by_staff_id, saved_by_name, "
            "content_hash, content_hash_version, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 'journal_saved')",
            (journal_id, revision, saved_at, staff_id, staff_name, content_hash),
        )

    def _journal_from_row(self, row: tuple[object, ...]) -> JournalRecord:
        journal_id = str(row[0])
        fields = tuple(
            JournalFieldRecord(
                str(field_row[0]),
                str(field_row[1]),
                str(field_row[2]),
                self._integer(field_row[3]),
                None if field_row[4] is None else str(field_row[4]),
                None if field_row[5] is None else str(field_row[5]),
            )
            for field_row in self._connection.execute(
                "SELECT field_id, label, input_type, display_order, value, note "
                "FROM journal_fields WHERE journal_id = ? ORDER BY display_order",
                (journal_id,),
            )
        )
        return JournalRecord(
            journal_id=journal_id,
            client_id=str(row[1]),
            business_date=date.fromisoformat(str(row[2])),
            revision=self._integer(row[3]),
            content_hash=str(row[4]),
            updated_at=str(row[5]),
            updated_by_name=str(row[6]),
            fields=fields,
        )

    def _stored_incident_from_row(self, row: tuple[object, ...]) -> StoredIncidentRecord:
        incident_id = str(row[0])
        staff = tuple(
            IncidentStaffRecord(str(staff_row[0]), str(staff_row[1]), False)
            for staff_row in self._connection.execute(
                "SELECT staff_id, staff_name FROM incident_staff "
                "WHERE incident_id = ? ORDER BY display_order",
                (incident_id,),
            )
        )
        return StoredIncidentRecord(
            incident_id,
            str(row[1]),
            str(row[2]),
            str(row[3]),
            str(row[4]),
            staff,
            self.list_incident_photos(incident_id),
        )

    @staticmethod
    def _incident_photo_from_row(row: tuple[object, ...]) -> IncidentPhotoRecord:
        if not isinstance(row[1], bytes) or type(row[8]) is not int:
            raise WorkLogError("業務日誌 DB の写真データが不正です。")
        processed_photo = ProcessedPhoto(
            image_data=row[1],
            width=SQLiteJournalRepository._integer(row[2]),
            height=SQLiteJournalRepository._integer(row[3]),
            sha256=str(row[4]),
            original_filename=str(row[5]),
            captured_at=None if row[6] is None else str(row[6]),
        )
        return IncidentPhotoRecord(
            photo_id=str(row[0]),
            processed_photo=processed_photo,
            description=str(row[7]),
            include_in_submission=bool(row[8]),
            display_order=SQLiteJournalRepository._integer(row[9]),
        )

    def _replace_incident_staff(
        self, incident_id: str, staff: tuple[IncidentStaffRecord, ...]
    ) -> None:
        self._execute_write("DELETE FROM incident_staff WHERE incident_id = ?", (incident_id,))
        self._executemany_write(
            "INSERT INTO incident_staff (incident_id, staff_id, staff_name, display_order) "
            "VALUES (?, ?, ?, ?)",
            [
                (incident_id, item.staff_id, item.staff_name, order)
                for order, item in enumerate(staff)
            ],
        )

    @staticmethod
    def _integer(value: object) -> int:
        if type(value) is not int:
            raise WorkLogError("業務日誌 DB の数値が不正です。")
        return value

    def _execute_write(self, query: str, values: tuple[object, ...]) -> sqlite3.Cursor:
        try:
            return self._connection.execute(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error

    def _executemany_write(self, query: str, values: list[tuple[object, ...]]) -> None:
        try:
            self._connection.executemany(query, values)
        except sqlite3.IntegrityError as error:
            raise WorkLogError(
                "業務日誌を保存できません。入力内容や重複を確認してください。"
            ) from error
        except sqlite3.DatabaseError as error:
            raise WorkLogError("業務日誌 DB の操作に失敗しました。") from error
