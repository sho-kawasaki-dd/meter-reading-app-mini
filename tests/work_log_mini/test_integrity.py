from __future__ import annotations

import hashlib
import io
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from PIL import Image

from building_manager_mini.core.settings_contracts import Client, Staff
from building_manager_mini.db.migrations import open_database as open_common_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from work_log_mini.core.content_hash import (
    calculate_content_hash,
    calculate_meter_comparison_hash,
    calculate_weather_comparison_hash,
)
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import MailDispatch, MailRecipient, MailTemplate
from work_log_mini.db.connection import connect
from work_log_mini.db.connection import transaction as work_log_transaction
from work_log_mini.db.integrity import (
    _journal_content,
    _parse_utc,
    _validate_date,
    _validate_export_tables,
    _validate_field_value,
    _validate_shift_tables,
    validate_against_common,
    validate_database,
)
from work_log_mini.db.mail_repository import SQLiteMailRepository
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository

JOURNAL_DATE = "2026-04-01"
CLIENT_ID = "00000000-0000-4000-8000-000000000001"
STAFF_ID = "00000000-0000-4000-8000-000000000002"
SHIFT_TYPE_ID = "00000000-0000-4000-8000-000000000003"
SHIFT_STAFF_ID = "00000000-0000-4000-8000-000000000004"
SHIFT_MONTH_ID = "00000000-0000-4000-8000-000000000005"
EMPTY_CONTENT = {"business_date": JOURNAL_DATE, "fields": [], "incidents": []}


def _insert_incident_and_photo(
    connection: sqlite3.Connection, *, image_data: bytes | None = None
) -> bytes:
    if image_data is None:
        image = Image.new("RGB", (10, 20), "red")
        output = io.BytesIO()
        image.save(output, format="JPEG")
        image_data = output.getvalue()
    connection.execute(
        "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "incident",
            CLIENT_ID,
            "2026-04-01 00:00:00",
            "2026-04-01 01:00:00",
            "内容",
            1,
            STAFF_ID,
            "担当者",
            "2026-04-01 00:00:00",
            "2026-04-01 00:00:00",
        ),
    )
    connection.execute(
        "INSERT INTO incident_staff VALUES (?, ?, ?, ?)",
        ("incident", STAFF_ID, "担当者", 0),
    )
    connection.execute(
        "INSERT INTO incident_photos VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "photo",
            "incident",
            image_data,
            "jpeg",
            10,
            20,
            len(image_data),
            hashlib.sha256(image_data).hexdigest(),
            "photo.jpg",
            None,
            "",
            0,
            0,
        ),
    )
    return image_data


def _create_journal(
    path: Path,
    *,
    client_id: str = CLIENT_ID,
    staff_id: str = STAFF_ID,
    content_hash: str | None = None,
) -> None:
    create_database(path)
    digest = calculate_content_hash(EMPTY_CONTENT) if content_hash is None else content_hash
    with closing(connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO journals VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                client_id,
                JOURNAL_DATE,
                1,
                digest,
                1,
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
                staff_id,
                "担当者",
            ),
        )
        connection.execute(
            "INSERT INTO journal_revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                1,
                "2026-04-01 00:00:00",
                staff_id,
                "担当者",
                digest,
                1,
                "journal_saved",
            ),
        )


def _insert_shift_snapshot(
    connection: sqlite3.Connection,
    *,
    status: str = "confirmed",
    business_date: str = JOURNAL_DATE,
    unconfirmed_reason: str = "no_month",
) -> tuple[str, str]:
    value = {
        "format_version": 1,
        "business_date": business_date,
        "status": status,
        "shift_types": (
            [
                {
                    "shift_type_id": SHIFT_TYPE_ID,
                    "name": "日勤",
                    "display_order": 0,
                    "staff": [{"staff_id": SHIFT_STAFF_ID, "name": "勤務者"}],
                }
            ]
            if status == "confirmed"
            else []
        ),
    }
    value_json = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    content_hash = hashlib.sha256(value_json.encode("utf-8")).hexdigest()
    connection.execute(
        "INSERT INTO journal_shift_snapshots "
        "(journal_id, source_application, source_schema_version, source_api_version, status, "
        "target_month, shift_month_id, version, confirmed_at, unconfirmed_reason, value_json, "
        "daily_content_hash, retrieved_at) VALUES (?, 'shift', 7, 1, ?, '2026-04', ?, ?, ?, "
        "?, ?, ?, '2026-04-02 00:00:00')",
        (
            "journal-1",
            status,
            (SHIFT_MONTH_ID if status == "confirmed" or unconfirmed_reason != "no_month" else None),
            1 if status == "confirmed" else None,
            "2026-04-02T00:00:00Z" if status == "confirmed" else None,
            None if status == "confirmed" else unconfirmed_reason,
            value_json,
            content_hash,
        ),
    )
    return value_json, content_hash


def _create_common(path: Path) -> None:
    with closing(open_common_database(path)) as connection:
        repository = SQLiteSettingsRepository(connection)
        with transaction(connection):
            repository.insert_client(Client(CLIENT_ID, "クライアント", 0, True))
            repository.insert_staff(Staff(STAFF_ID, "担当者", True, "staff@example.com"))


def _insert_export(
    connection: sqlite3.Connection,
    *,
    export_type: str = "daily_pdf",
    start_date: str = JOURNAL_DATE,
    end_date: str = JOURNAL_DATE,
    page_count: int | None = 1,
    client_id: str = CLIENT_ID,
    staff_id: str = STAFF_ID,
    warnings_json: str = "[]",
) -> str:
    export_id = "00000000-0000-4000-8000-000000000010"
    connection.execute(
        "INSERT INTO journal_exports "
        "(export_id, client_id, export_type, period_start_date, period_end_date, exported_at, "
        "exported_by_staff_id, exported_by_name, file_name, byte_count, sha256, page_count, "
        "warnings_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            export_id,
            client_id,
            export_type,
            start_date,
            end_date,
            "2026-04-02 00:00:00",
            staff_id,
            "担当者",
            "日誌.pdf" if export_type != "daily_html" else "日誌.html",
            100,
            "a" * 64,
            page_count,
            warnings_json,
        ),
    )
    if export_type != "monthly_pdf":
        journal = connection.execute(
            "SELECT content_hash FROM journals WHERE journal_id = 'journal-1'"
        ).fetchone()
        assert journal is not None
        connection.execute(
            "INSERT INTO journal_export_entries VALUES (?, ?, ?, 1, ?)",
            (export_id, "journal-1", JOURNAL_DATE, journal[0]),
        )
    return export_id


def _insert_mail(connection: sqlite3.Connection) -> tuple[SQLiteMailRepository, str, str]:
    recipient_id = "00000000-0000-4000-8000-000000000020"
    dispatch_id = "00000000-0000-4000-8000-000000000021"
    timestamp = "2026-04-02 00:00:00"
    repo = SQLiteMailRepository(connection)
    repo.add_recipient(
        MailRecipient(
            recipient_id,
            CLIENT_ID,
            "to",
            "to@example.invalid",
            "宛先",
            0,
            "active",
            timestamp,
            timestamp,
        )
    )
    export_id = _insert_export(connection)
    content_hash = connection.execute(
        "SELECT content_hash FROM journals WHERE journal_id = 'journal-1'"
    ).fetchone()[0]
    dispatch = MailDispatch(
        dispatch_id,
        CLIENT_ID,
        "journal-1",
        1,
        content_hash,
        export_id,
        "a" * 64,
        100,
        "日誌.pdf",
        STAFF_ID,
        "担当者",
        "sender@example.invalid",
        "日誌",
        "本文",
        False,
        "manual_copy",
        timestamp,
    )
    with work_log_transaction(connection):
        repo.record_dispatch_in_transaction(dispatch, (recipient_id,))
    return repo, recipient_id, dispatch_id


def test_mail_repository_transitions_and_logical_deletion(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, recipient_id, dispatch_id = _insert_mail(connection)
        assert len(repo.list_dispatches(unconfirmed_only=True)) == 1
        assert SQLiteJournalRepository(connection).get_latest_pdf_export("journal-1") is not None
        repo.transition(dispatch_id, "launch_requested", "2026-04-02 00:01:00")
        repo.transition(
            dispatch_id,
            "not_sent",
            "2026-04-02 00:02:00",
            staff_id=STAFF_ID,
            staff_name="担当者",
        )
        assert not repo.list_dispatches(unconfirmed_only=True)
        assert SQLiteJournalRepository(connection).get_latest_pdf_export("journal-1") is None
        with pytest.raises(WorkLogError):
            repo.transition(
                dispatch_id,
                "sent_confirmed",
                "2026-04-02 00:03:00",
                staff_id=STAFF_ID,
                staff_name="担当者",
            )
        repo.mark_files_deleted(dispatch_id, "2026-04-02 00:04:00")
        repo.delete_recipient(recipient_id, "2026-04-02 00:05:00")
        assert not repo.list_recipients(CLIENT_ID)
        repo.add_recipient(
            MailRecipient(
                "00000000-0000-4000-8000-000000000022",
                CLIENT_ID,
                "to",
                "TO@example.invalid",
                "",
                0,
                "active",
                "2026-04-02 00:05:00",
                "2026-04-02 00:05:00",
            )
        )
    validate_database(path)


def test_mail_recipients_and_template_validation(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, recipient_id, _ = _insert_mail(connection)
        timestamp = "2026-04-02 00:00:00"
        with pytest.raises(WorkLogError):
            repo.add_recipient(
                MailRecipient(
                    "00000000-0000-4000-8000-000000000023",
                    CLIENT_ID,
                    "cc",
                    "TO@example.invalid",
                    "",
                    1,
                    "active",
                    timestamp,
                    timestamp,
                )
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO client_mail_recipients VALUES (?, ?, 'cc', 'cc@example.invalid', "
                "'', 0, 'active', ?, ?)",
                ("00000000-0000-4000-8000-000000000023", CLIENT_ID, timestamp, timestamp),
            )
        second = MailRecipient(
            "00000000-0000-4000-8000-000000000023",
            CLIENT_ID,
            "cc",
            "cc@example.invalid",
            "",
            1,
            "active",
            timestamp,
            timestamp,
        )
        repo.add_recipient(second)
        connection.execute(
            "UPDATE client_mail_recipients SET display_order = ? WHERE recipient_id = ?",
            (2**63 - 1, second.recipient_id),
        )
        repo.reorder_recipients(CLIENT_ID, (second.recipient_id, recipient_id), timestamp)
        assert [item.recipient_id for item in repo.list_recipients(CLIENT_ID)] == [
            second.recipient_id,
            recipient_id,
        ]
        repo.delete_recipient(second.recipient_id, timestamp)
        assert (
            connection.execute(
                "SELECT 1 FROM client_mail_recipients WHERE recipient_id = ?",
                (second.recipient_id,),
            ).fetchone()
            is None
        )
        repo.update_recipient(
            recipient_id,
            recipient_type="bcc",
            display_name="変更後",
            state="inactive",
            updated_at=timestamp,
        )
        assert connection.execute(
            "SELECT recipient_type, display_name FROM mail_dispatch_recipients "
            "WHERE recipient_id = ?",
            (recipient_id,),
        ).fetchone() == ("to", "宛先")
        template = MailTemplate(
            CLIENT_ID, "{クライアント名}", "本文\n{業務日}", timestamp, STAFF_ID, "担当者"
        )
        repo.save_template(template)
        assert repo.get_template(CLIENT_ID) == template
        with pytest.raises(WorkLogError):
            repo.save_template(
                MailTemplate(CLIENT_ID, "{unknown}", "", timestamp, STAFF_ID, "担当")
            )
    validate_database(path)


@pytest.mark.parametrize(
    "corruption",
    [
        "missing_to",
        "pdf_hash",
        "pdf_size",
        "filename",
        "content_hash",
        "revision",
        "sender",
        "body",
        "template",
        "unnormalized_template",
        "timestamp",
        "recipient_timestamp",
        "snapshot",
    ],
)
def test_mail_candidate_rejects_corruption(tmp_path: Path, corruption: str) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _, recipient_id, dispatch_id = _insert_mail(connection)
        if corruption == "missing_to":
            connection.execute(
                "DELETE FROM mail_dispatch_recipients WHERE dispatch_id = ?", (dispatch_id,)
            )
        elif corruption == "pdf_hash":
            connection.execute("UPDATE mail_dispatches SET pdf_sha256 = ?", ("b" * 64,))
        elif corruption == "pdf_size":
            connection.execute("UPDATE mail_dispatches SET pdf_byte_count = 101")
        elif corruption == "filename":
            connection.execute("UPDATE mail_dispatches SET attachment_name = 'other.pdf'")
        elif corruption == "content_hash":
            connection.execute("UPDATE mail_dispatches SET content_hash = ?", ("b" * 64,))
        elif corruption == "revision":
            connection.execute(
                "INSERT INTO journal_revisions SELECT journal_id, 2, saved_at, saved_by_staff_id, "
                "saved_by_name, content_hash, content_hash_version, reason FROM journal_revisions "
                "WHERE revision = 1"
            )
            connection.execute("UPDATE journals SET revision = 2")
            connection.execute("UPDATE mail_dispatches SET revision = 2")
        elif corruption == "sender":
            connection.execute("UPDATE mail_dispatches SET sender_address = 'bad'")
        elif corruption == "body":
            connection.execute("UPDATE mail_dispatches SET body = ?", ("本文\r改行",))
        elif corruption == "template":
            connection.execute(
                "INSERT INTO client_mail_templates VALUES (?, '{bad}', '', ?, ?, '担当')",
                (CLIENT_ID, "2026-04-02 00:00:00", STAFF_ID),
            )
        elif corruption == "unnormalized_template":
            connection.execute(
                "INSERT INTO client_mail_templates VALUES "
                "(?, '{クライアント名},', '', ?, ?, '担当')",
                (CLIENT_ID, "2026-04-02 00:00:00", STAFF_ID),
            )
        elif corruption == "timestamp":
            connection.execute("UPDATE mail_dispatches SET created_at = 'bad'")
        elif corruption == "recipient_timestamp":
            connection.execute("UPDATE client_mail_recipients SET updated_at = 'bad'")
        else:
            connection.execute(
                "UPDATE mail_dispatch_recipients SET address = 'other@example.invalid' "
                "WHERE recipient_id = ?",
                (recipient_id,),
            )
    with pytest.raises(ValueError):
        validate_database(path)


@pytest.mark.parametrize(
    "unknown_reference",
    ["recipient_client", "template_client", "template_staff", "dispatch_staff", "confirmed_staff"],
)
def test_mail_candidate_checks_common_references(tmp_path: Path, unknown_reference: str) -> None:
    path = tmp_path / "work_log.db"
    common = tmp_path / "common.db"
    _create_journal(path)
    _create_common(common)
    with closing(connect(path)) as connection:
        _insert_mail(connection)
    validate_against_common(path, common)
    with closing(connect(path)) as connection:
        if unknown_reference == "recipient_client":
            connection.execute(
                "INSERT INTO client_mail_recipients VALUES (?, 'unknown', 'to', "
                "'unknown@example.invalid', '', 0, 'active', ?, ?)",
                (
                    "00000000-0000-4000-8000-000000000027",
                    "2026-04-02 00:00:00",
                    "2026-04-02 00:00:00",
                ),
            )
        elif unknown_reference == "template_client":
            connection.execute(
                "INSERT INTO client_mail_templates VALUES ('unknown', '', '', ?, ?, '担当')",
                ("2026-04-02 00:00:00", STAFF_ID),
            )
        elif unknown_reference == "template_staff":
            connection.execute(
                "INSERT INTO client_mail_templates VALUES (?, '', '', ?, 'unknown', '担当')",
                (CLIENT_ID, "2026-04-02 00:00:00"),
            )
        elif unknown_reference == "dispatch_staff":
            connection.execute("UPDATE mail_dispatches SET dispatched_by_staff_id = 'unknown'")
        else:
            connection.execute(
                "UPDATE mail_dispatches SET state = 'sent_confirmed', "
                "confirmed_by_staff_id = 'unknown', confirmed_by_name = '担当', "
                "confirmed_at = '2026-04-02 00:01:00'"
            )
    expected = "クライアント" if unknown_reference.endswith("client") else "担当者"
    with pytest.raises(ValueError, match=expected):
        validate_against_common(path, common)


@pytest.mark.parametrize(
    ("address", "name"),
    [
        ("bad", ""),
        ("x@日本.example", ""),
        ("x,y@example.invalid", ""),
        ("x@example.invalid", "氏名\n改行"),
        ("x@example.invalid", "氏名\x85"),
        ("x@example.invalid", "氏名\u2028改行"),
        ("x@example.invalid", "氏名\u2029改行"),
        ("x@example.invalid\0suffix", ""),
    ],
)
def test_mail_recipient_database_rejects_invalid_values(
    tmp_path: Path, address: str, name: str
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection, pytest.raises(sqlite3.IntegrityError):
        connection.execute(
            "INSERT INTO client_mail_recipients VALUES (?, ?, 'to', ?, ?, 0, 'active', ?, ?)",
            (
                "00000000-0000-4000-8000-000000000022",
                CLIENT_ID,
                address,
                name,
                "2026-04-02 00:00:00",
                "2026-04-02 00:00:00",
            ),
        )


def test_mail_database_rejects_cross_client_and_invalid_state(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _, recipient_id, dispatch_id = _insert_mail(connection)
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET client_id = 'other' WHERE dispatch_id = ?",
                (dispatch_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatch_recipients SET client_id = 'other' WHERE recipient_id = ?",
                (recipient_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET export_type = 'daily_html' WHERE dispatch_id = ?",
                (dispatch_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET state = 'sent_confirmed' WHERE dispatch_id = ?",
                (dispatch_id,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET state = 'launch_failed' WHERE dispatch_id = ?",
                (dispatch_id,),
            )
        connection.execute(
            "INSERT INTO client_mail_recipients VALUES (?, 'other', 'to', "
            "'other@example.invalid', '', 0, 'active', ?, ?)",
            ("00000000-0000-4000-8000-000000000025", "2026-04-02 00:00:00", "2026-04-02 00:00:00"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO mail_dispatch_recipients VALUES (?, ?, ?, 'to', "
                "'other@example.invalid', '', 0)",
                (dispatch_id, "00000000-0000-4000-8000-000000000025", CLIENT_ID),
            )
        other_export = "00000000-0000-4000-8000-000000000026"
        connection.execute(
            "INSERT INTO journal_exports "
            "SELECT ?, client_id, 'daily_html', period_start_date, period_end_date, exported_at, "
            "exported_by_staff_id, exported_by_name, '日誌.html', byte_count, sha256, NULL, "
            "warnings_json FROM journal_exports WHERE export_id = ?",
            (other_export, "00000000-0000-4000-8000-000000000010"),
        )
        connection.execute(
            "INSERT INTO journal_export_entries "
            "SELECT ?, journal_id, business_date, revision, content_hash "
            "FROM journal_export_entries WHERE export_id = ?",
            (other_export, "00000000-0000-4000-8000-000000000010"),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET export_id = ? WHERE dispatch_id = ?",
                (other_export, dispatch_id),
            )
        connection.execute(
            "INSERT INTO journals SELECT 'journal-2', client_id, '2026-04-02', revision, "
            "content_hash, content_hash_version, created_at, updated_at, updated_by_staff_id, "
            "updated_by_name FROM journals WHERE journal_id = 'journal-1'"
        )
        connection.execute(
            "INSERT INTO journal_revisions SELECT 'journal-2', revision, saved_at, "
            "saved_by_staff_id, saved_by_name, content_hash, content_hash_version, reason "
            "FROM journal_revisions WHERE journal_id = 'journal-1'"
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE mail_dispatches SET journal_id = 'journal-2' WHERE dispatch_id = ?",
                (dispatch_id,),
            )


def test_sent_confirmed_revision_and_failed_launch(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, _, dispatch_id = _insert_mail(connection)
        repo.transition(
            dispatch_id,
            "sent_confirmed",
            "2026-04-02 00:01:00",
            staff_id=STAFF_ID,
            staff_name="担当者",
        )
        assert repo.latest_sent_revision("journal-1") == 1
        assert SQLiteJournalRepository(connection).get_latest_pdf_export("journal-1") is not None
    validate_database(path)


def test_failed_launch_is_final_and_excluded_from_export_status(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, _, dispatch_id = _insert_mail(connection)
        repo.transition(
            dispatch_id, "launch_failed", "2026-04-02 00:01:00", failure="process_error"
        )
        assert SQLiteJournalRepository(connection).get_latest_pdf_export("journal-1") is None
        assert repo.latest_sent_revision("journal-1") is None
        with pytest.raises(WorkLogError):
            repo.transition(dispatch_id, "launch_requested", "2026-04-02 00:02:00")
        repo.mark_files_deleted(dispatch_id, "2026-04-02 00:03:00")
    validate_database(path)


def test_dispatch_repository_rejects_mismatched_history_and_missing_to(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    timestamp = "2026-04-02 00:00:00"
    with closing(connect(path)) as connection:
        repo, recipient_id, _ = _insert_mail(connection)
        content_hash = connection.execute("SELECT content_hash FROM journals").fetchone()[0]
        export_id = "00000000-0000-4000-8000-000000000010"
        dispatch = MailDispatch(
            "00000000-0000-4000-8000-000000000024",
            CLIENT_ID,
            "journal-1",
            1,
            content_hash,
            export_id,
            "b" * 64,
            100,
            "日誌.pdf",
            STAFF_ID,
            "担当者",
            "sender@example.invalid",
            "日誌",
            "本文",
            False,
            "manual_copy",
            timestamp,
        )
        with work_log_transaction(connection), pytest.raises(WorkLogError, match="一致"):
            repo.record_dispatch_in_transaction(dispatch, (recipient_id,))
        with work_log_transaction(connection), pytest.raises(WorkLogError, match="送付先"):
            repo.record_dispatch_in_transaction(dispatch, ())
        with work_log_transaction(connection), pytest.raises(WorkLogError, match="宛先"):
            repo.record_dispatch_in_transaction(dispatch, ("00000000-0000-4000-8000-000000000099",))
        repo.update_recipient(
            recipient_id,
            recipient_type="cc",
            display_name="宛先",
            state="active",
            updated_at=timestamp,
        )
        with work_log_transaction(connection), pytest.raises(WorkLogError, match="To"):
            repo.record_dispatch_in_transaction(dispatch, (recipient_id,))
        repo.update_recipient(
            recipient_id,
            recipient_type="to",
            display_name="宛先",
            state="active",
            updated_at=timestamp,
        )
        connection.execute("UPDATE journal_export_entries SET content_hash = ?", ("b" * 64,))
        with work_log_transaction(connection), pytest.raises(WorkLogError, match="一致"):
            repo.record_dispatch_in_transaction(
                replace(dispatch, pdf_sha256="a" * 64, content_hash="b" * 64),
                (recipient_id,),
            )
        assert connection.execute("SELECT count(*) FROM mail_dispatches").fetchone() == (1,)


def test_dispatch_and_export_roll_back_when_snapshot_insert_fails(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, recipient_id, _ = _insert_mail(connection)
        digest = connection.execute("SELECT content_hash FROM journals").fetchone()[0]
        old_export = "00000000-0000-4000-8000-000000000010"
        new_export = "00000000-0000-4000-8000-000000000030"
        dispatch = MailDispatch(
            "00000000-0000-4000-8000-000000000031",
            CLIENT_ID,
            "journal-1",
            1,
            digest,
            new_export,
            "a" * 64,
            100,
            "日誌.pdf",
            STAFF_ID,
            "担当者",
            "sender@example.invalid",
            "日誌",
            "本文",
            False,
            "manual_copy",
            "2026-04-02 00:00:00",
        )

        def authorize(
            action: int,
            first: str | None,
            _second: str | None,
            _db: str | None,
            _source: str | None,
        ) -> int:
            if action == sqlite3.SQLITE_INSERT and first == "mail_dispatch_recipients":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        try:
            with pytest.raises(WorkLogError), work_log_transaction(connection):
                connection.execute(
                    "INSERT INTO journal_exports SELECT ?, client_id, export_type, "
                    "period_start_date, period_end_date, exported_at, exported_by_staff_id, "
                    "exported_by_name, file_name, byte_count, sha256, page_count, warnings_json "
                    "FROM journal_exports WHERE export_id = ?",
                    (new_export, old_export),
                )
                connection.execute(
                    "INSERT INTO journal_export_entries SELECT ?, journal_id, business_date, "
                    "revision, content_hash FROM journal_export_entries WHERE export_id = ?",
                    (new_export, old_export),
                )
                repo.record_dispatch_in_transaction(dispatch, (recipient_id,))
        finally:
            connection.set_authorizer(None)
        assert connection.execute("SELECT count(*) FROM mail_dispatches").fetchone() == (1,)
        assert connection.execute("SELECT count(*) FROM journal_exports").fetchone() == (1,)
    validate_database(path)


def test_mail_repository_rejects_invalid_transitions_and_missing_records(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        repo, recipient_id, dispatch_id = _insert_mail(connection)
        timestamp = "2026-04-02 00:01:00"
        with pytest.raises(WorkLogError):
            repo.mark_files_deleted(dispatch_id, timestamp)
        with pytest.raises(WorkLogError):
            repo.transition(dispatch_id, "launch_requested", "invalid")
        with pytest.raises(WorkLogError):
            repo.transition(dispatch_id, "sent_confirmed", timestamp)
        with pytest.raises(WorkLogError):
            repo.transition(dispatch_id, "launch_failed", timestamp, failure="unknown")
        with pytest.raises(WorkLogError):
            repo.transition("unknown", "launch_requested", timestamp)
        with pytest.raises(WorkLogError):
            repo.reorder_recipients(CLIENT_ID, (), timestamp)
        with pytest.raises(WorkLogError):
            repo.delete_recipient("unknown", timestamp)
        with pytest.raises(WorkLogError):
            repo.update_recipient(
                "unknown",
                recipient_type="to",
                display_name="",
                state="active",
                updated_at=timestamp,
            )
        repo.update_recipient(
            recipient_id,
            recipient_type="to",
            display_name="宛先",
            state="inactive",
            updated_at=timestamp,
        )
        assert repo.list_recipients(CLIENT_ID)[0].state == "inactive"
        assert repo.list_dispatches()[0].state == "composing"
        assert repo.latest_sent_revision("journal-1") is None
    validate_database(path)


@pytest.mark.parametrize("operation", ["recipients", "template", "dispatches", "latest"])
def test_mail_repository_converts_database_read_errors(tmp_path: Path, operation: str) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    connection = connect(path)
    repo = SQLiteMailRepository(connection)
    connection.close()
    with pytest.raises(WorkLogError):
        if operation == "recipients":
            repo.list_recipients(CLIENT_ID)
        elif operation == "template":
            repo.get_template(CLIENT_ID)
        elif operation == "dispatches":
            repo.list_dispatches()
        else:
            repo.latest_sent_revision("journal-1")


def test_valid_database_passes_single_and_cross_database_validation(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)

    validate_database(work_log_path)
    validate_against_common(work_log_path, common_path)


def test_shift_sidecar_records_do_not_change_journal_content_hash(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)

    with closing(connect(work_log_path)) as connection:
        _, shift_hash = _insert_shift_snapshot(connection)
        snapshot_content_hash = calculate_content_hash(
            _journal_content(
                connection,
                "journal-1",
                date.fromisoformat(JOURNAL_DATE),
                ZoneInfo("Asia/Tokyo"),
            )
        )
        connection.execute(
            "UPDATE journals SET content_hash = ? WHERE journal_id = 'journal-1'",
            (snapshot_content_hash,),
        )
        connection.execute(
            "UPDATE journal_revisions SET content_hash = ? WHERE journal_id = 'journal-1'",
            (snapshot_content_hash,),
        )
        connection.execute(
            "INSERT INTO client_shift_settings VALUES (?, 1, '2026-04-02 00:00:00')",
            (CLIENT_ID,),
        )
        connection.execute(
            "INSERT INTO journal_shift_reviews VALUES (?, 1, 'kept', 'match', ?, ?, ?, "
            "'担当者', '2026-04-02 00:00:00')",
            ("journal-1", shift_hash, shift_hash, STAFF_ID),
        )
        connection.execute(
            "INSERT INTO journal_shift_auto_import_opt_outs VALUES "
            "('journal-1', '2026-04-02 00:00:00')"
        )
        assert snapshot_content_hash != calculate_content_hash(EMPTY_CONTENT)
        assert connection.execute(
            "SELECT content_hash FROM journals WHERE journal_id = 'journal-1'"
        ).fetchone() == (snapshot_content_hash,)

    validate_database(work_log_path)
    validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    ("reason", "has_month_id"),
    [("no_month", False), ("preparing", True), ("drafting", True)],
)
def test_unconfirmed_shift_snapshot_validates_reason_and_month_id(
    tmp_path: Path, reason: str, has_month_id: bool
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_shift_snapshot(
            connection,
            status="unconfirmed",
            unconfirmed_reason=reason,
        )
        assert (
            connection.execute(
                "SELECT shift_month_id FROM journal_shift_snapshots WHERE journal_id = 'journal-1'"
            ).fetchone()[0]
            is not None
        ) is has_month_id
        _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("column", "value"),
    [("unconfirmed_reason", "preparing"), ("shift_month_id", SHIFT_MONTH_ID), ("version", 1)],
)
def test_unconfirmed_shift_snapshot_rejects_inconsistent_metadata(
    tmp_path: Path, column: str, value: str | int
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_shift_snapshot(connection, status="unconfirmed")
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            f"UPDATE journal_shift_snapshots SET {column} = ? WHERE journal_id = 'journal-1'",
            (value,),
        )
    with closing(connect(path)) as connection, pytest.raises(ValueError, match="属性が不正"):
        _validate_shift_tables(connection)


@pytest.mark.parametrize("unknown_reference", ["client", "reviewer"])
def test_shift_settings_and_reviews_check_common_references(
    tmp_path: Path, unknown_reference: str
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        _, shift_hash = _insert_shift_snapshot(connection)
        if unknown_reference == "client":
            connection.execute(
                "INSERT INTO client_shift_settings VALUES "
                "('00000000-0000-4000-8000-000000000099', 1, '2026-04-02 00:00:00')"
            )
        else:
            connection.execute(
                "INSERT INTO journal_shift_reviews VALUES (?, 1, 'kept', 'match', ?, ?, ?, "
                "'担当者', '2026-04-02 00:00:00')",
                ("journal-1", shift_hash, shift_hash, "00000000-0000-4000-8000-000000000099"),
            )
    expected = "クライアント" if unknown_reference == "client" else "担当者"
    with pytest.raises(ValueError, match=expected):
        validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("noncanonical_json", "正規化できません"),
        ("invalid_structure", "項目が不正"),
        ("wrong_business_date", "内容と属性が一致"),
        ("hash", "日別内容ハッシュ"),
    ],
)
def test_shift_snapshot_candidate_rejects_invalid_data(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        value_json, content_hash = _insert_shift_snapshot(connection)
        connection.execute("PRAGMA ignore_check_constraints = ON")
        if corruption == "noncanonical_json":
            value = json.loads(value_json)
            malformed = json.dumps(value, ensure_ascii=False, indent=2)
            connection.execute(
                "UPDATE journal_shift_snapshots SET value_json = ?, daily_content_hash = ?",
                (malformed, hashlib.sha256(malformed.encode("utf-8")).hexdigest()),
            )
        elif corruption == "invalid_structure":
            malformed = "{}"
            connection.execute(
                "UPDATE journal_shift_snapshots SET value_json = ?, daily_content_hash = ?",
                (malformed, hashlib.sha256(malformed.encode("utf-8")).hexdigest()),
            )
        elif corruption == "wrong_business_date":
            value = json.loads(value_json)
            value["business_date"] = "2026-04-02"
            malformed = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            connection.execute(
                "UPDATE journal_shift_snapshots SET value_json = ?, daily_content_hash = ?",
                (malformed, hashlib.sha256(malformed.encode("utf-8")).hexdigest()),
            )
        else:
            connection.execute("UPDATE journal_shift_snapshots SET daily_content_hash = 'invalid'")
        assert content_hash
    with closing(connect(path)) as connection, pytest.raises(ValueError, match=message):
        _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("source", "取得元情報"),
        ("invalid_month", "対象月が不正"),
        ("wrong_month", "対象月が日誌と一致"),
        ("confirmed_attributes", "確定シフト写しの属性"),
        ("confirmed_month_id", "確定シフト写しの月 ID"),
        ("unconfirmed_month_id", "未確定シフト写しの月 ID"),
        ("unconfirmed_roster", "未確定のシフト写しに勤務者"),
    ],
)
def test_shift_snapshot_candidate_rejects_inconsistent_metadata(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        if corruption == "unconfirmed_month_id":
            _insert_shift_snapshot(connection, status="unconfirmed", unconfirmed_reason="preparing")
        else:
            value_json, _ = _insert_shift_snapshot(connection)
            connection.execute("PRAGMA ignore_check_constraints = ON")
            if corruption == "source":
                connection.execute(
                    "UPDATE journal_shift_snapshots SET source_application = 'other'"
                )
            elif corruption == "invalid_month":
                connection.execute("UPDATE journal_shift_snapshots SET target_month = '2026-13'")
            elif corruption == "wrong_month":
                connection.execute("UPDATE journal_shift_snapshots SET target_month = '2026-05'")
            elif corruption == "confirmed_attributes":
                connection.execute("UPDATE journal_shift_snapshots SET version = 0")
            elif corruption == "confirmed_month_id":
                connection.execute("UPDATE journal_shift_snapshots SET shift_month_id = 'invalid'")
            else:
                value = json.loads(value_json)
                value["status"] = "unconfirmed"
                unconfirmed_json = json.dumps(
                    value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                connection.execute(
                    "UPDATE journal_shift_snapshots SET status = 'unconfirmed', "
                    "shift_month_id = NULL, version = NULL, confirmed_at = NULL, "
                    "unconfirmed_reason = 'no_month', value_json = ?, daily_content_hash = ?",
                    (
                        unconfirmed_json,
                        hashlib.sha256(unconfirmed_json.encode("utf-8")).hexdigest(),
                    ),
                )
        if corruption == "unconfirmed_month_id":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE journal_shift_snapshots SET shift_month_id = 'invalid'")
    with closing(connect(path)) as connection, pytest.raises(ValueError, match=message):
        _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("client_id", "updated_at", "message"),
    [
        (CLIENT_ID, "invalid", "シフト設定が不正"),
        ("00000000-0000-4000-8000-00000000000A", "2026-04-02 00:00:00", "クライアント ID"),
    ],
)
def test_shift_settings_candidate_rejects_invalid_identity_and_timestamp(
    tmp_path: Path, client_id: str, updated_at: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "INSERT INTO client_shift_settings VALUES (?, 1, ?)", (client_id, updated_at)
        )
    with closing(connect(path)) as connection, pytest.raises(ValueError, match=message):
        _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("invalid_shift_type", "勤務種類が不正"),
        ("invalid_shift_type_id", "勤務種類 ID が不正"),
        ("duplicate_shift_type", "勤務種類が重複"),
        ("shift_type_order", "勤務種類順が不正"),
        ("invalid_staff", "勤務者が不正"),
        ("invalid_staff_id", "勤務者 ID が不正"),
    ],
)
def test_shift_snapshot_rejects_invalid_shift_types_and_staff(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        value_json, _ = _insert_shift_snapshot(connection)
        value = json.loads(value_json)
        shift_type = value["shift_types"][0]
        if corruption == "invalid_shift_type":
            shift_type["staff"] = []
        elif corruption == "invalid_shift_type_id":
            shift_type["shift_type_id"] = "invalid"
        elif corruption == "duplicate_shift_type":
            value["shift_types"].append(shift_type.copy())
        elif corruption == "shift_type_order":
            value["shift_types"].append(
                {**shift_type, "shift_type_id": SHIFT_MONTH_ID, "display_order": 0}
            )
            shift_type["display_order"] = 1
        elif corruption == "invalid_staff":
            shift_type["staff"][0]["name"] = " "
        else:
            shift_type["staff"][0]["staff_id"] = "invalid"
        malformed = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        connection.execute(
            "UPDATE journal_shift_snapshots SET value_json = ?, daily_content_hash = ?",
            (malformed, hashlib.sha256(malformed.encode("utf-8")).hexdigest()),
        )
        with pytest.raises(ValueError, match=message):
            _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("status", "column", "value", "message"),
    [
        ("confirmed", "shift_month_id", "invalid", "確定シフト写しの月 ID"),
        ("confirmed", "confirmed_at", "2026-04-02", "確定日時"),
        ("confirmed", "confirmed_at", "invalidZ", "確定日時"),
        ("unconfirmed", "shift_month_id", "invalid", "未確定シフト写しの月 ID"),
    ],
)
def test_shift_snapshot_rejects_invalid_month_id_and_confirmation_time(
    tmp_path: Path, status: str, column: str, value: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_shift_snapshot(connection, status=status, unconfirmed_reason="preparing")
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(f"UPDATE journal_shift_snapshots SET {column} = ?", (value,))
        with pytest.raises(ValueError, match=message):
            _validate_shift_tables(connection)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("kind", None),
        ("period", None),
        ("pages", None),
        ("timestamp", "UTC"),
        ("filename", None),
        ("control_character", "ファイル名"),
        ("byte_count", None),
        ("sha256", None),
        ("warnings", "警告 JSON"),
    ],
)
def test_export_candidate_rejects_invalid_history_fields(
    tmp_path: Path, corruption: str, message: str | None
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        export_id = _insert_export(connection)
        if corruption in {"kind", "period", "pages", "filename", "byte_count", "sha256"}:
            connection.execute("PRAGMA ignore_check_constraints = ON")
        if corruption == "kind":
            connection.execute(
                "UPDATE journal_exports SET export_type = 'unknown' WHERE export_id = ?",
                (export_id,),
            )
        elif corruption == "period":
            connection.execute(
                "UPDATE journal_exports SET period_end_date = '2026-03-31' WHERE export_id = ?",
                (export_id,),
            )
        elif corruption == "pages":
            connection.execute(
                "UPDATE journal_exports SET page_count = NULL WHERE export_id = ?",
                (export_id,),
            )
        elif corruption == "timestamp":
            connection.execute(
                "UPDATE journal_exports SET exported_at = '2026-4-2 00:00:00' WHERE export_id = ?",
                (export_id,),
            )
        elif corruption == "filename":
            connection.execute(
                "UPDATE journal_exports SET file_name = 'dir\\\\report.pdf' WHERE export_id = ?",
                (export_id,),
            )
        elif corruption == "control_character":
            connection.execute(
                "UPDATE journal_exports SET file_name = ? WHERE export_id = ?",
                ("report\n.pdf", export_id),
            )
        elif corruption == "byte_count":
            connection.execute(
                "UPDATE journal_exports SET byte_count = 0 WHERE export_id = ?", (export_id,)
            )
        elif corruption == "sha256":
            connection.execute(
                "UPDATE journal_exports SET sha256 = 'bad' WHERE export_id = ?", (export_id,)
            )
        elif corruption == "warnings":
            connection.execute(
                "UPDATE journal_exports SET warnings_json = '[ ]' WHERE export_id = ?",
                (export_id,),
            )
        with pytest.raises(ValueError) as error:
            _validate_export_tables(connection)
    if message is not None:
        assert message in str(error.value)


def test_export_candidate_rejects_empty_entries_and_revision_hash_mismatch(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_exports")
        export_id = _insert_export(connection)
        connection.execute("DELETE FROM journal_export_entries WHERE export_id = ?", (export_id,))
    with pytest.raises(ValueError, match="日誌がありません"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_exports")
        export_id = _insert_export(connection)
        connection.execute(
            "UPDATE journal_export_entries SET content_hash = ? WHERE export_id = ?",
            ("b" * 64, export_id),
        )
    with pytest.raises(ValueError, match="内容ハッシュ"):
        validate_database(path)


def test_export_candidate_rejects_invalid_photo_order_and_unknown_common_references(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        export_id = _insert_export(connection)
        connection.execute(
            "INSERT INTO journal_export_photos VALUES (?, ?, ?, ?, ?, ?, ?)",
            (export_id, "journal-1", "incident", "photo", 1, "b" * 64, "c" * 64),
        )
    with pytest.raises(ValueError, match="表示順"):
        validate_database(work_log_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("DELETE FROM journal_export_photos")
        connection.execute(
            "UPDATE journals SET client_id = 'missing-client' WHERE journal_id = 'journal-1'"
        )
        connection.execute(
            "UPDATE journal_exports SET client_id = 'missing-client', "
            "exported_by_staff_id = 'missing-staff'"
        )
    with pytest.raises(ValueError, match="存在しないクライアント"):
        validate_against_common(work_log_path, common_path)
    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "UPDATE journals SET client_id = ? WHERE journal_id = 'journal-1'",
            (CLIENT_ID,),
        )
        connection.execute(
            "UPDATE journal_exports SET client_id = ?, exported_by_staff_id = 'missing-staff'",
            (CLIENT_ID,),
        )
    with pytest.raises(ValueError, match="存在しない担当者"):
        validate_against_common(work_log_path, common_path)


def test_export_candidate_rejects_entries_outside_the_month_period(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        export_id = _insert_export(
            connection,
            export_type="monthly_pdf",
            end_date="2026-04-30",
        )
        content = {
            "business_date": "2026-05-01",
            "fields": [],
            "incidents": [],
        }
        digest = calculate_content_hash(content)
        connection.execute(
            "UPDATE journals SET business_date = '2026-05-01', content_hash = ? "
            "WHERE journal_id = 'journal-1'",
            (digest,),
        )
        connection.execute(
            "UPDATE journal_revisions SET content_hash = ? WHERE journal_id = 'journal-1'",
            (digest,),
        )
        connection.execute(
            "INSERT INTO journal_export_entries VALUES (?, ?, ?, 1, ?)",
            (export_id, "journal-1", "2026-05-01", digest),
        )
    with pytest.raises(ValueError, match="対象期間外"):
        validate_database(path)


@pytest.mark.parametrize("orphan_export", [True, False])
def test_export_candidate_rejects_missing_photo_parent_and_bad_photo_hash(
    tmp_path: Path, orphan_export: bool
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        export_id = _insert_export(connection)
        if orphan_export:
            connection.execute("PRAGMA foreign_keys = OFF")
            photo_export_id = "00000000-0000-4000-8000-000000000099"
            journal_id = "missing-journal"
            source_hash = "b" * 64
        else:
            connection.execute("PRAGMA ignore_check_constraints = ON")
            photo_export_id = export_id
            journal_id = "journal-1"
            source_hash = "invalid"
        connection.execute(
            "INSERT INTO journal_export_photos VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                photo_export_id,
                journal_id,
                "incident",
                "photo",
                0,
                source_hash,
                "c" * 64,
            ),
        )
        with pytest.raises(ValueError):
            _validate_export_tables(connection)


def test_single_database_validation_rejects_invalid_date_and_hash_history(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("UPDATE journals SET business_date = '2026-02-30'")
    with pytest.raises(ValueError, match="業務日"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("UPDATE journals SET business_date = ?", (JOURNAL_DATE,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", ("f" * 64,))
    with pytest.raises(ValueError, match="一致しません"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute(
            "UPDATE journal_revisions SET content_hash = (SELECT content_hash FROM journals)"
        )
        _insert_incident_and_photo(connection)
    validate_database(path)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("sha256", "SHA-256"),
        ("byte_count", "バイト数"),
        ("image_format", "形式"),
        ("decode", "JPEG"),
        ("actual_format", "JPEG"),
        ("width", "寸法"),
        ("oversized", "寸法"),
        ("captured_at", "撮影日時"),
        ("display_order", "表示順"),
    ],
)
def test_single_database_validation_rejects_invalid_photo_data(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_incident_and_photo(connection)
        if corruption == "sha256":
            connection.execute("UPDATE incident_photos SET sha256 = ?", ("0" * 64,))
        elif corruption == "byte_count":
            connection.execute("UPDATE incident_photos SET byte_count = byte_count + 1")
        elif corruption == "image_format":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE incident_photos SET image_format = 'png'")
        elif corruption == "decode":
            invalid_data = b"not a JPEG"
            connection.execute(
                "UPDATE incident_photos SET image_data = ?, byte_count = ?, sha256 = ?",
                (invalid_data, len(invalid_data), hashlib.sha256(invalid_data).hexdigest()),
            )
        elif corruption == "actual_format":
            image = Image.new("RGB", (10, 20), "green")
            output = io.BytesIO()
            image.save(output, format="PNG")
            invalid_data = output.getvalue()
            connection.execute(
                "UPDATE incident_photos SET image_data = ?, byte_count = ?, sha256 = ?",
                (invalid_data, len(invalid_data), hashlib.sha256(invalid_data).hexdigest()),
            )
        elif corruption == "width":
            connection.execute("UPDATE incident_photos SET width = 11")
        elif corruption == "oversized":
            connection.execute("UPDATE incident_photos SET width = 1601")
        elif corruption == "captured_at":
            connection.execute("UPDATE incident_photos SET captured_at = '2026-4-1 00:00:00'")
        elif corruption == "display_order":
            connection.execute("UPDATE incident_photos SET display_order = 1")
        else:
            pytest.fail(f"Unknown corruption: {corruption}")

    with pytest.raises(ValueError, match=message):
        validate_database(path)


@pytest.mark.parametrize(
    ("input_type", "value", "message"),
    [
        ("time", "24:00", "時刻欄"),
        ("number", "1e2", "plain decimal"),
        ("number", "-0.00", "負のゼロ"),
        ("number", "NaN", "plain decimal"),
    ],
)
def test_single_database_validation_rejects_invalid_field_values(
    tmp_path: Path, input_type: str, value: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO journal_fields VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("journal-1", "field", "欄", input_type, 0, value, None),
        )
    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_integrity_helpers_reject_non_string_and_unparseable_values() -> None:
    with pytest.raises(ValueError, match="不正"):
        _parse_utc(1, "日時")
    with pytest.raises(ValueError, match="UTC 形式"):
        _parse_utc("2026-02-30 00:00:00", "日時")
    with pytest.raises(ValueError, match="不正"):
        _validate_date(1, "日付")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _validate_date("not-a-date", "日付")
    with pytest.raises(ValueError, match="文字列"):
        _validate_field_value("text", 1, "field")


def test_single_database_validation_rejects_incident_period_without_staff(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 00:00:00",
                "2026-05-03 00:00:00",
                "内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="期間"):
        validate_database(path)


def test_single_database_validation_rejects_missing_journal_revision_and_incident_staff(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_revisions")
    with pytest.raises(ValueError, match="連続していません"):
        validate_database(path)

    path = tmp_path / "incident.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 00:00:00",
                "2026-04-01 01:00:00",
                "内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="担当者がありません"):
        validate_database(path)


def test_single_database_validation_rejects_invalid_handover_history_and_reads(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    create_database(path)
    with closing(connect(path)) as connection:
        connection.execute(
            "INSERT INTO handover_notes "
            "(note_id, content, due_date, state, content_version, created_by_staff_id, "
            "created_by_name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "note",
                "申し送り",
                "2026-2-1",
                "open",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("UPDATE handover_notes SET due_date = NULL")
        connection.execute(
            "INSERT INTO handover_note_reads VALUES (?, ?, ?, ?)",
            ("note", STAFF_ID, 2, "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="既読版"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM handover_note_reads")
        connection.execute(
            "INSERT INTO handover_note_history VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "note",
                2,
                "申し送り",
                "open",
                None,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="変更履歴"):
        validate_database(path)


@pytest.mark.parametrize(
    ("client_id", "staff_id", "message"),
    [
        ("missing-client", STAFF_ID, "クライアント"),
        (CLIENT_ID, "missing-staff", "担当者"),
    ],
)
def test_cross_database_validation_rejects_missing_references(
    tmp_path: Path, client_id: str, staff_id: str, message: str
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path, client_id=client_id, staff_id=staff_id)
    _create_common(common_path)

    with pytest.raises(ValueError, match=message):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_checks_meter_clients_and_review_staff(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "INSERT INTO client_meter_permissions VALUES (?, ?, ?, ?)",
            ("missing-client", "series", "definition", "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="存在しないクライアント"):
        validate_against_common(work_log_path, common_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("DELETE FROM client_meter_permissions")
        _insert_meter_item(connection)
        connection.execute("UPDATE journal_meter_item_reviews SET staff_id = 'missing-staff'")
    with pytest.raises(ValueError, match="存在しない担当者"):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_recalculates_journal_hash(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path, content_hash="b" * 64)
    _create_common(common_path)

    with pytest.raises(ValueError, match="再計算"):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_uses_common_business_timezone(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)

    validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    ("timezone", "delete_timezone", "message"),
    [
        ("Not/A_Zone", False, "業務タイムゾーンが不正"),
        (None, True, "業務タイムゾーンがありません"),
    ],
)
def test_cross_database_validation_rejects_invalid_common_timezone(
    tmp_path: Path, timezone: str | None, delete_timezone: bool, message: str
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(open_common_database(common_path)) as connection:
        if delete_timezone:
            connection.execute("DELETE FROM common_settings")
        else:
            connection.execute(
                "UPDATE common_settings SET timezone = ? WHERE singleton = 1",
                (timezone,),
            )

    with pytest.raises(ValueError, match=message):
        validate_against_common(work_log_path, common_path)


def test_cross_database_validation_hashes_fields_and_incident_snapshots(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(open_common_database(common_path)) as connection, transaction(connection):
        SQLiteSettingsRepository(connection).set_timezone("UTC")

    with closing(connect(work_log_path)) as connection:
        connection.execute(
            "INSERT INTO journal_fields VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("journal-1", "field", "備考欄", "text", 0, "値", "記録"),
        )
        connection.execute(
            "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "incident",
                CLIENT_ID,
                "2026-04-01 01:00:00",
                "2026-04-01 02:00:00",
                "対応内容",
                1,
                STAFF_ID,
                "担当者",
                "2026-04-01 00:00:00",
                "2026-04-01 00:00:00",
            ),
        )
        connection.execute(
            "INSERT INTO incident_staff VALUES (?, ?, ?, ?)",
            ("incident", STAFF_ID, "担当者", 0),
        )
        digest = calculate_content_hash(
            {
                "business_date": JOURNAL_DATE,
                "fields": [
                    {
                        "label": "備考欄",
                        "input_type": "text",
                        "display_order": 0,
                        "value": "値",
                        "note": "記録",
                    }
                ],
                "incidents": [
                    {
                        "starts_at": "2026-04-01 01:00:00",
                        "ends_at": "2026-04-01 02:00:00",
                        "content": "対応内容",
                        "staff_names": ["担当者"],
                    }
                ],
            }
        )
        connection.execute(
            "UPDATE journals SET content_hash = ? WHERE journal_id = 'journal-1'",
            (digest,),
        )
        connection.execute(
            "UPDATE journal_revisions SET content_hash = ? WHERE journal_id = 'journal-1'",
            (digest,),
        )

    validate_against_common(work_log_path, common_path)


def _insert_weather_station(
    connection: sqlite3.Connection,
    *,
    station_id: str = "00000000-0000-4000-8000-000000000003",
    kind: str = "s1",
) -> str:
    connection.execute(
        "INSERT INTO weather_stations (station_id, station_kind, prec_no, block_no, "
        "jma_station_name, display_name, observes_weather_day, observes_weather_night, "
        "observes_temperature_max, observes_temperature_min, observes_humidity_average, "
        "observes_humidity_minimum, confirmed_at, is_active, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            station_id,
            kind,
            "61",
            "47772",
            "京都",
            "京都",
            int(kind == "s1"),
            int(kind == "s1"),
            1,
            1,
            1,
            1,
            "2026-04-01 00:00:00",
            1,
            "2026-04-01 00:00:00",
        ),
    )
    return station_id


def _weather_value_json(
    *,
    status: str = "value",
    value: str | None = "晴",
    quality: str | None = None,
    raw: str = "晴",
) -> str:
    return json.dumps(
        {"status": status, "value": value, "quality": quality, "raw": raw},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _insert_fetched_weather(
    connection: sqlite3.Connection,
    *,
    item_id: str = "weather_day",
    station_id: str = "00000000-0000-4000-8000-000000000003",
    kind: str = "s1",
    prec_no: str = "61",
    block_no: str = "47772",
    value_json: str | None = None,
    comparison_hash: str | None = None,
) -> None:
    normalized = json.loads(value_json or _weather_value_json())
    digest = comparison_hash or calculate_weather_comparison_hash(
        kind, prec_no, block_no, item_id, normalized
    )
    connection.execute(
        "INSERT INTO journal_weather_items VALUES (?, ?, 'fetched', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "journal-1",
            item_id,
            value_json or _weather_value_json(),
            station_id,
            kind,
            prec_no,
            block_no,
            "京都",
            JOURNAL_DATE,
            "2026-04-02 00:00:00",
            digest,
        ),
    )


def test_v3_weather_rows_pass_single_and_cross_database_validation(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        station_id = _insert_weather_station(connection)
        connection.execute(
            "INSERT INTO client_weather_stations VALUES (?, ?, ?, ?)",
            (CLIENT_ID, station_id, station_id, "2026-04-01 00:00:00"),
        )
        _insert_fetched_weather(connection)
        manual_value = _weather_value_json(value="5", raw="手入力表記")
        connection.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json) VALUES (?, ?, 'manual', ?)",
            ("journal-1", "temperature_max", manual_value),
        )
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                "weather_day",
                1,
                "kept",
                "changed",
                "a" * 64,
                "b" * 64,
                STAFF_ID,
                "担当者",
                "2026-04-02 00:00:00",
            ),
        )
        connection.execute(
            "INSERT INTO journal_weather_fetch_attempts VALUES (?, ?, ?, ?, ?)",
            ("journal-1", "measurement", "failed", "network_error", "2026-04-02 00:00:00"),
        )
        content = _journal_content(
            connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
        )
        digest = calculate_content_hash(content)
        connection.execute("UPDATE journals SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))

    validate_database(work_log_path)
    validate_against_common(work_log_path, common_path)


def test_weather_content_hash_excludes_metadata_and_detects_tampering(tmp_path: Path) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        assert (
            _journal_content(
                connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
            )
            == EMPTY_CONTENT
        )
        _insert_weather_station(connection)
        _insert_fetched_weather(connection)
        content = _journal_content(
            connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
        )
        assert content["weather_items"]
        digest = calculate_content_hash(content)
        connection.execute("UPDATE journals SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_weather_items SET retrieved_at = '2026-04-03 00:00:00'")
        assert (
            calculate_content_hash(
                _journal_content(
                    connection,
                    "journal-1",
                    date.fromisoformat(JOURNAL_DATE),
                    ZoneInfo("Asia/Tokyo"),
                )
            )
            == digest
        )
    validate_against_common(work_log_path, common_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("UPDATE journal_weather_items SET jma_station_name = '変更後'")
    with pytest.raises(ValueError, match="内容ハッシュ"):
        validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    ("value_json", "message"),
    [
        (_weather_value_json(status="unknown"), "status"),
        (
            _weather_value_json(status="symbol_only", value=None, quality="unknown", raw="晴"),
            "quality",
        ),
        (
            _weather_value_json(status="not_observed", value=None, quality=None, raw="unexpected"),
            "未観測天気 JSON の raw",
        ),
        (_weather_value_json(value="1e2", raw="100"), "plain decimal"),
        ('{ "quality":null,"raw":"晴","status":"value","value":"晴" }', "正規化形式"),
    ],
)
def test_v3_weather_validation_rejects_noncanonical_values(
    tmp_path: Path, value_json: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_weather_station(connection)
        _insert_fetched_weather(
            connection,
            item_id="temperature_max" if "1e2" in value_json else "weather_day",
            value_json=value_json,
        )

    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_weather_integrity_rejects_negative_precipitation(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        station_id = _insert_weather_station(connection)
        _insert_fetched_weather(
            connection,
            item_id="precipitation_total",
            value_json=_weather_value_json(value="-0.1", raw="-0.1"),
            station_id=station_id,
        )

    with pytest.raises(ValueError, match="降水量が負数"):
        validate_database(path)


def test_v3_weather_validation_rejects_bad_hash_station_and_a1_summary(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_weather_station(connection)
        _insert_fetched_weather(connection, comparison_hash="0" * 64)
    with pytest.raises(ValueError, match="比較用ハッシュ"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_weather_items")
        connection.execute(
            "UPDATE weather_stations SET prec_no = '62' WHERE station_id = ?",
            ("00000000-0000-4000-8000-000000000003",),
        )
        _insert_fetched_weather(connection)
    with pytest.raises(ValueError, match="地点写し"):
        validate_database(path)

    path = tmp_path / "amedas.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        station_id = _insert_weather_station(
            connection,
            station_id="00000000-0000-4000-8000-000000000004",
            kind="a1",
        )
        _insert_fetched_weather(
            connection,
            station_id=station_id,
            kind="a1",
            item_id="weather_day",
        )
    with pytest.raises(ValueError, match="地点写し"):
        validate_database(path)


def test_v3_weather_validation_requires_settings_and_summary_station_kind(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM weather_settings")
    with pytest.raises(ValueError, match="singleton"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("INSERT INTO weather_settings (singleton) VALUES (1)")
        station_id = _insert_weather_station(
            connection,
            station_id="00000000-0000-4000-8000-000000000004",
            kind="a1",
        )
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "INSERT INTO client_weather_stations VALUES (?, ?, NULL, ?)",
            (CLIENT_ID, station_id, "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="天気概況の地点割当"):
        validate_database(path)


def test_v3_weather_validation_rejects_bad_source_columns_and_settings(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json) VALUES (?, ?, 'fetched', ?)",
            ("journal-1", "weather_day", _weather_value_json()),
        )
    with pytest.raises(ValueError, match="地点写し"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_weather_items")
        station_id = _insert_weather_station(connection)
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "INSERT INTO journal_weather_items "
            "(journal_id, item_id, source, value_json, station_id) "
            "VALUES (?, ?, 'manual', ?, ?)",
            ("journal-1", "weather_day", _weather_value_json(), station_id),
        )
    with pytest.raises(ValueError, match="手入力天気"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute("DELETE FROM journal_weather_items")
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute("UPDATE weather_settings SET available_time = '24:00'")
    with pytest.raises(ValueError, match="singleton"):
        validate_database(path)


@pytest.mark.parametrize(
    ("result", "reason"),
    [("unexpected", "network_error"), ("failed", "Invalid Reason")],
)
def test_v3_weather_validation_rejects_invalid_fetch_attempt_values(
    tmp_path: Path, result: str, reason: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "INSERT INTO journal_weather_fetch_attempts VALUES (?, ?, ?, ?, ?)",
            ("journal-1", "measurement", result, reason, "2026-04-02 00:00:00"),
        )

    with pytest.raises(ValueError, match="取得試行結果"):
        validate_database(path)


def test_weather_station_observation_flags_may_change_after_snapshot(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_weather_station(connection)
        _insert_fetched_weather(
            connection,
            item_id="temperature_max",
            value_json=_weather_value_json(value="5", raw="5"),
        )
        connection.execute("UPDATE weather_stations SET observes_temperature_max = 0")

    validate_database(path)


def test_cross_database_validation_checks_weather_client_and_review_staff(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        station_id = _insert_weather_station(connection)
        connection.execute(
            "INSERT INTO client_weather_stations VALUES (?, ?, NULL, ?)",
            ("missing-client", station_id, "2026-04-01 00:00:00"),
        )
    with pytest.raises(ValueError, match="存在しないクライアント"):
        validate_against_common(work_log_path, common_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("DELETE FROM client_weather_stations")
        connection.execute(
            "INSERT INTO client_weather_hidden_items VALUES (?, ?)",
            ("missing-client", "humidity_minimum"),
        )
    with pytest.raises(ValueError, match="存在しないクライアント"):
        validate_against_common(work_log_path, common_path)

    with closing(connect(work_log_path)) as connection:
        connection.execute("DELETE FROM client_weather_hidden_items")
        _insert_fetched_weather(connection)
        connection.execute(
            "INSERT INTO journal_weather_item_reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "journal-1",
                "weather_day",
                1,
                "kept",
                "changed",
                "a" * 64,
                "b" * 64,
                "missing-staff",
                "担当者",
                "2026-04-02 00:00:00",
            ),
        )
    with pytest.raises(ValueError, match="存在しない担当者"):
        validate_against_common(work_log_path, common_path)


def test_integrity_helpers_validate_canonical_values() -> None:
    assert _parse_utc("2026-04-01 00:00:00", "日時").year == 2026
    assert _validate_date("2026-04-01", "日付") == date(2026, 4, 1)
    _validate_field_value("text", "自由記述", "field")
    with pytest.raises(ValueError, match="UTC 形式"):
        _parse_utc("2026-04-01T00:00:00Z", "日時")
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        _validate_date("2026-4-1", "日付")


def _insert_meter_item(connection: sqlite3.Connection) -> None:
    value = {
        "status": "該当なし",
        "value": None,
        "unit": "kWh",
        "decimal_places": 2,
        "missing_reasons": [],
        "warnings": [],
        "occurrence_date": None,
        "occurrence_at": None,
        "excluded_day_count": 0,
        "day_readings": [],
    }
    sources = [
        {
            "measurement_definition_id": "definition-1",
            "formula_effective_from_date": None,
        }
    ]
    value_json = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    connection.execute(
        "INSERT INTO journal_meter_items "
        "(journal_meter_item_id, journal_id, client_meter_item_id, display_order, label, "
        "value_kind, target_type, target_id, purpose, show_on_reading_days_only, "
        "source_application, source_series_id, source_schema_version, source_api_version, "
        "period_start_date, period_end_date, retrieved_at, value_json, comparison_hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "meter-item",
            "journal-1",
            "client-item",
            0,
            "検針値",
            "day_readings",
            "definition",
            "definition-1",
            "operational",
            0,
            "meter-reading",
            "series-1",
            7,
            1,
            "2026-04-01",
            "2026-04-02",
            "2026-04-01 01:00:00",
            value_json,
            calculate_meter_comparison_hash(value, sources),
        ),
    )
    connection.execute(
        "INSERT INTO journal_meter_item_sources VALUES (?, ?, ?, ?)",
        ("source-1", "meter-item", "definition-1", None),
    )
    connection.execute(
        "INSERT INTO journal_meter_item_reviews VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "meter-item",
            1,
            "kept",
            "比較状態は契約側で拡張可能",
            None,
            STAFF_ID,
            "担当者",
            "2026-04-01 01:00:00",
        ),
    )


def test_meter_item_integrity_checks_normalization_hash_and_related_rows(
    tmp_path: Path,
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)

    validate_database(path)


def test_meter_items_participate_in_content_hash_and_tampering_is_rejected(
    tmp_path: Path,
) -> None:
    work_log_path = tmp_path / "work_log.db"
    common_path = tmp_path / "common.db"
    _create_journal(work_log_path)
    _create_common(common_path)
    with closing(connect(work_log_path)) as connection:
        assert (
            _journal_content(
                connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
            )
            == EMPTY_CONTENT
        )
        _insert_meter_item(connection)
        content = _journal_content(
            connection, "journal-1", date.fromisoformat(JOURNAL_DATE), ZoneInfo("Asia/Tokyo")
        )
        assert content["meter_items"]
        digest = calculate_content_hash(content)
        connection.execute("UPDATE journals SET content_hash = ?", (digest,))
        connection.execute("UPDATE journal_revisions SET content_hash = ?", (digest,))

    validate_against_common(work_log_path, common_path)
    with closing(connect(work_log_path)) as connection:
        connection.execute("UPDATE journal_meter_items SET label = '改ざん'")
    with pytest.raises(ValueError, match="内容ハッシュ"):
        validate_against_common(work_log_path, common_path)


@pytest.mark.parametrize(
    "corruption",
    ["status", "missing_code", "warning_code", "missing_field", "extra_field", "reading", "value"],
)
def test_meter_item_integrity_rejects_invalid_public_contract_values(
    tmp_path: Path, corruption: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        raw = connection.execute("SELECT value_json FROM journal_meter_items").fetchone()
        assert raw is not None
        value = json.loads(raw[0])
        if corruption == "status":
            value["status"] = "不明"
        elif corruption == "missing_code":
            value["missing_reasons"] = [{"code": "MISSING_UNKNOWN", "count": 1}]
        elif corruption == "warning_code":
            value["warnings"] = [{"code": "WARN_UNKNOWN", "count": 1}]
        elif corruption == "missing_field":
            del value["day_readings"]
        elif corruption == "extra_field":
            value["extra"] = "unexpected"
        elif corruption == "reading":
            value["status"] = "確定"
            value["day_readings"] = [
                {
                    "reading_session": "08:00",
                    "scheduled_at": "2026-04-01 01:00:00",
                    "status": "measured",
                    "decimal_value": None,
                    "display_value": None,
                    "replacement_role": None,
                }
            ]
        elif corruption == "value":
            value["value"] = "3"
        sources = [
            {"measurement_definition_id": "definition-1", "formula_effective_from_date": None}
        ]
        connection.execute(
            "UPDATE journal_meter_items SET value_json = ?, comparison_hash = ?",
            (
                json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                calculate_meter_comparison_hash(value, sources),
            ),
        )
    with pytest.raises(ValueError, match="検針"):
        validate_database(path)


@pytest.mark.parametrize(
    ("corruption", "message"),
    [
        ("invalid_json", "JSON の形式"),
        ("non_object", "JSON がオブジェクト"),
        ("non_canonical", "正規化形式"),
        ("float", "浮動小数点数"),
        ("nonfinite", "JSON の形式"),
        ("decimal", "Decimal"),
        ("date", "YYYY-MM-DD"),
        ("datetime", "UTC 形式"),
        ("hash", "比較用ハッシュ"),
        ("formula_kind", "写しが不正"),
        ("missing_source", "使用元測定定義がありません"),
        ("review_selection", "確認記録が不正"),
    ],
)
def test_meter_item_integrity_rejects_malformed_values(
    tmp_path: Path, corruption: str, message: str
) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        if corruption == "invalid_json":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ("{invalid",),
            )
        elif corruption == "non_object":
            connection.execute("UPDATE journal_meter_items SET value_json = '[]'")
        elif corruption == "non_canonical":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{ "value": "0" }',),
            )
        elif corruption == "float":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":0.5}',),
            )
        elif corruption == "nonfinite":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":NaN}',),
            )
        elif corruption == "decimal":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"value":"1e2"}',),
            )
        elif corruption == "date":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"date":"2026-4-1"}',),
            )
        elif corruption == "datetime":
            connection.execute(
                "UPDATE journal_meter_items SET value_json = ?",
                ('{"timestamp":"2026-04-01T01:00:00Z"}',),
            )
        elif corruption == "hash":
            connection.execute(
                "UPDATE journal_meter_items SET comparison_hash = ?",
                ("0" * 64,),
            )
        elif corruption == "formula_kind":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE journal_meter_items SET target_type = 'formula'")
        elif corruption == "missing_source":
            connection.execute("DELETE FROM journal_meter_item_sources")
        elif corruption == "review_selection":
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute("UPDATE journal_meter_item_reviews SET selection = 'invalid'")
        else:
            pytest.fail(f"Unknown corruption: {corruption}")

    with pytest.raises(ValueError, match=message):
        validate_database(path)


def test_meter_item_integrity_checks_source_dates_and_review_hashes(tmp_path: Path) -> None:
    path = tmp_path / "work_log.db"
    _create_journal(path)
    with closing(connect(path)) as connection:
        _insert_meter_item(connection)
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE journal_meter_item_sources SET formula_effective_from_date = ?",
            ("2026-2-1",),
        )
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        validate_database(path)

    with closing(connect(path)) as connection:
        connection.execute(
            "UPDATE journal_meter_item_sources SET formula_effective_from_date = NULL"
        )
        connection.execute("PRAGMA ignore_check_constraints = ON")
        connection.execute(
            "UPDATE journal_meter_item_reviews SET reviewed_latest_hash = ?",
            ("z" * 64,),
        )
    with pytest.raises(ValueError, match="確認記録が不正"):
        validate_database(path)
