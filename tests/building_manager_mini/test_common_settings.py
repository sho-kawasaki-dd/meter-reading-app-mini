from __future__ import annotations

import sqlite3
from collections.abc import Generator
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtWidgets import QMessageBox
from pytestqt.qtbot import QtBot

from building_manager_mini.core.settings_contracts import Client, CommonSettingsError, Staff
from building_manager_mini.core.settings_service import SettingsService
from building_manager_mini.db.migrations import open_database
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository, transaction
from building_manager_mini.settings_context import notify_settings_saved
from building_manager_mini.ui.common_settings_dialog import CommonSettingsDialog


@pytest.fixture
def conn(tmp_path: Path) -> Generator[sqlite3.Connection]:
    connection = open_database(tmp_path / "common.db")
    yield connection
    connection.close()


def _service(conn: sqlite3.Connection, *, dependencies: bool = False) -> SettingsService:
    return SettingsService(
        SQLiteSettingsRepository(conn),
        transaction_factory=lambda: transaction(conn),
        has_business_date_dependencies=lambda: dependencies,
    )


def test_staff_lifecycle_preserves_names_and_sender_addresses(conn: sqlite3.Connection) -> None:
    service = _service(conn)
    first = service.create_staff(" 担当者 ", sender_address=" User@Example.com ")
    second = service.create_staff("別人", sender_address="User@Example.com")
    assert first.sender_address == second.sender_address == "User@Example.com"
    assert first.display_name == "担当者"
    edited = service.update_staff(first.staff_id, "改名", is_active=False, sender_address="")
    assert service.get_staff(first.staff_id) == edited
    assert service.list_staff() == [second]
    assert {staff.staff_id for staff in service.list_staff(include_inactive=True)} == {
        first.staff_id,
        second.staff_id,
    }
    assert service.get_staff(str(uuid4())) is None


def test_client_lifecycle_trims_names_and_orders_active_and_inactive_clients(
    conn: sqlite3.Connection,
) -> None:
    service = _service(conn)
    first = service.create_client(" クライアント A ")
    second = service.create_client("クライアント B")
    assert first.display_name == "クライアント A"
    assert first.display_order == 0
    assert second.display_order == 1

    edited = service.update_client(first.client_id, "改名", display_order=3, is_active=False)
    assert service.get_client(first.client_id) == edited
    assert service.list_clients() == [second]
    assert service.list_clients(include_inactive=True) == [second, edited]
    assert service.get_client(str(uuid4())) is None


def test_client_names_are_unique_even_when_inactive_and_missing_clients_are_rejected(
    conn: sqlite3.Connection,
) -> None:
    service = _service(conn)
    inactive = service.create_client("既存")
    service.update_client(inactive.client_id, "既存", display_order=0, is_active=False)
    with pytest.raises(CommonSettingsError, match="重複"):
        service.create_client(" 既存 ")
    other = service.create_client("別名")
    with pytest.raises(CommonSettingsError, match="重複"):
        service.update_client(other.client_id, "既存", display_order=1, is_active=True)
    with pytest.raises(CommonSettingsError, match="見つかりません"):
        service.update_client(str(uuid4()), "未登録", display_order=0, is_active=True)
    assert not conn.in_transaction


@pytest.mark.parametrize(
    ("name", "order"),
    [("", 0), ("   ", 0), ("有効", True), ("有効", 2**63)],
)
def test_invalid_client_name_or_order_is_rejected(
    conn: sqlite3.Connection, name: str, order: int
) -> None:
    service = _service(conn)
    with pytest.raises(CommonSettingsError):
        service.create_client(name, display_order=order)
    assert service.list_clients(include_inactive=True) == []
    assert not conn.in_transaction


def test_client_id_must_be_canonical_uuid(conn: sqlite3.Connection) -> None:
    with pytest.raises(CommonSettingsError, match="クライアント ID"):
        _service(conn).get_client("not-a-uuid")


def test_duplicate_names_and_missing_staff_roll_back(conn: sqlite3.Connection) -> None:
    service = _service(conn)
    first = service.create_staff("担当者")
    second = service.create_staff("別人")
    with pytest.raises(CommonSettingsError, match="重複"):
        service.create_staff("担当者")
    with pytest.raises(CommonSettingsError, match="重複"):
        service.update_staff(second.staff_id, "担当者", is_active=False, sender_address="")
    with pytest.raises(CommonSettingsError, match="見つかりません"):
        service.update_staff(str(uuid4()), "未登録", is_active=True, sender_address="")
    assert service.get_staff(first.staff_id) == first
    assert service.get_staff(second.staff_id) == second
    assert not conn.in_transaction


@pytest.mark.parametrize(
    ("name", "address"),
    [("", ""), ("   ", ""), ("担当者", "not-an-address")],
)
def test_invalid_staff_input_is_rejected(conn: sqlite3.Connection, name: str, address: str) -> None:
    with pytest.raises(CommonSettingsError):
        _service(conn).create_staff(name, sender_address=address)
    assert conn.execute("SELECT COUNT(*) FROM staff").fetchone() == (0,)


@pytest.mark.parametrize("staff_id", ["bad", str(uuid4()).upper(), "0" * 32])
def test_staff_id_must_be_canonical_uuid(conn: sqlite3.Connection, staff_id: str) -> None:
    with pytest.raises(CommonSettingsError, match="担当者 ID"):
        _service(conn).get_staff(staff_id)


def test_timezone_change_requires_no_dependency_and_rejects_bad_values(
    conn: sqlite3.Connection,
) -> None:
    service = _service(conn)
    assert service.get_timezone().key == "Asia/Tokyo"
    assert service.save_timezone(" America/New_York ").key == "America/New_York"
    blocked = _service(conn, dependencies=True)
    assert blocked.save_timezone("America/New_York").key == "America/New_York"
    with pytest.raises(CommonSettingsError, match="変更できません"):
        blocked.save_timezone("Asia/Tokyo")
    with pytest.raises(CommonSettingsError, match="不正"):
        service.save_timezone("Invalid/Zone")
    assert service.get_timezone().key == "America/New_York"
    assert not conn.in_transaction


def test_dependency_check_failure_preserves_timezone(conn: sqlite3.Connection) -> None:
    def fail() -> bool:
        raise RuntimeError("検査不能")

    service = SettingsService(
        SQLiteSettingsRepository(conn),
        transaction_factory=lambda: transaction(conn),
        has_business_date_dependencies=fail,
    )
    with pytest.raises(RuntimeError, match="検査不能"):
        service.save_timezone("America/New_York")
    assert service.get_timezone().key == "Asia/Tokyo"
    assert not conn.in_transaction


def test_missing_settings_are_never_silently_created(conn: sqlite3.Connection) -> None:
    repo = SQLiteSettingsRepository(conn)
    conn.execute("DELETE FROM common_settings")
    with pytest.raises(CommonSettingsError, match="見つかりません"):
        repo.get_timezone()
    with pytest.raises(CommonSettingsError, match="見つかりません"):
        repo.set_timezone("Asia/Tokyo")


def test_nested_transactions_are_rejected(conn: sqlite3.Connection) -> None:
    with transaction(conn), pytest.raises(CommonSettingsError, match="ネスト"), transaction(conn):
        pass


def test_commit_failure_rolls_back_every_change(conn: sqlite3.Connection) -> None:
    def authorize(
        action: int, arg1: str | None, _arg2: str | None, _db: str | None, _source: str | None
    ) -> int:
        if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorize)
    with pytest.raises(CommonSettingsError, match="共通 DB の操作"):
        _service(conn).create_staff("担当者")
    conn.set_authorizer(None)
    assert conn.execute("SELECT COUNT(*) FROM staff").fetchone() == (0,)
    assert not conn.in_transaction


def test_legacy_mappings_are_scoped_by_application_and_database(conn: sqlite3.Connection) -> None:
    repo = SQLiteSettingsRepository(conn)
    service = _service(conn)
    first, second = str(uuid4()), str(uuid4())
    assert not repo.has_staff_migration("meter-reading")
    for application, database, name in (
        ("other", first, "別アプリ"),
        ("meter-reading", first, "旧担当"),
        ("meter-reading", second, "別系統"),
    ):
        staff = Staff(str(uuid4()), name, False, "")
        service.register_legacy_settings(
            source_application=application,
            source_database_id=database,
            staff_by_legacy_id={1: staff},
            timezone="UTC",
        )
        assert repo.list_legacy_staff_id_map(application, database) == {1: staff.staff_id}
        assert repo.has_staff_migration("meter-reading") == (application == "meter-reading")
    assert repo.list_legacy_staff_id_map("other", second) == {}
    assert service.get_timezone().key == "UTC"
    assert not service.list_staff()


@pytest.mark.parametrize("fail_at_commit", [False, True])
def test_legacy_registration_failure_rolls_back_staff_mapping_and_timezone(
    conn: sqlite3.Connection, fail_at_commit: bool
) -> None:
    def authorize(
        action: int, arg1: str | None, _arg2: str | None, _db: str | None, _source: str | None
    ) -> int:
        if action == sqlite3.SQLITE_TRANSACTION and arg1 == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    service = _service(conn)
    repo = SQLiteSettingsRepository(conn)
    database_id = str(uuid4())
    if fail_at_commit:
        conn.set_authorizer(authorize)
    try:
        with pytest.raises(CommonSettingsError, match="共通 DB の操作|対応表を登録できません"):
            service.register_legacy_settings(
                source_application="meter-reading",
                source_database_id=database_id,
                staff_by_legacy_id={
                    1: Staff(str(uuid4()), "先に登録", True, ""),
                    (2 if fail_at_commit else 0): Staff(str(uuid4()), "後で登録", False, ""),
                },
                timezone="America/New_York",
            )
    finally:
        conn.set_authorizer(None)
    assert not conn.in_transaction
    assert service.get_timezone().key == "Asia/Tokyo"
    assert service.list_staff(include_inactive=True) == []
    assert repo.list_legacy_staff_id_map("meter-reading", database_id) == {}
    assert not repo.has_staff_migration("meter-reading")


def test_repository_translates_database_error(conn: sqlite3.Connection) -> None:
    repo = SQLiteSettingsRepository(conn)
    conn.execute("DROP TABLE staff")
    with pytest.raises(CommonSettingsError, match="共通 DB の操作"):
        repo.list_staff(include_inactive=True)


def test_repository_still_translates_unique_constraint_after_precheck(
    conn: sqlite3.Connection,
) -> None:
    _service(conn).create_staff("同名")
    with pytest.raises(CommonSettingsError, match="重複"):
        SQLiteSettingsRepository(conn).insert_staff(Staff(str(uuid4()), "同名", True, ""))


def test_repository_translates_client_unique_constraint_after_precheck(
    conn: sqlite3.Connection,
) -> None:
    _service(conn).create_client("同名")
    with pytest.raises(CommonSettingsError, match="クライアントを保存"):
        SQLiteSettingsRepository(conn).insert_client(Client(str(uuid4()), "同名", 1, True))


def test_common_settings_dialog_staff_lifecycle(conn: sqlite3.Connection, qtbot: QtBot) -> None:
    service = _service(conn)
    notifications: list[str] = []
    dialog = CommonSettingsDialog(service, on_saved=lambda: notifications.append("saved"))
    qtbot.addWidget(dialog)
    dialog.name_edit.setText(" 担当者 ")
    dialog.sender_edit.setText(" user@example.com ")
    dialog.save_staff_button.click()
    staff = service.list_staff()[0]
    dialog.table.selectRow(0)
    assert dialog.staff_id.text() == staff.staff_id
    assert dialog.staff_id.isReadOnly()
    dialog.name_edit.setText("改名")
    dialog.sender_edit.clear()
    dialog.active_check.setChecked(False)
    dialog.save_staff_button.click()
    assert dialog.table.rowCount() == 0
    assert not service.list_staff()
    assert service.get_staff(staff.staff_id) == Staff(staff.staff_id, "改名", False, "")
    dialog.show_inactive.setChecked(True)
    dialog.table.selectRow(0)
    dialog.active_check.setChecked(True)
    dialog.sender_edit.setText("new@example.com")
    dialog.save_staff_button.click()
    assert service.list_staff()[0] == Staff(staff.staff_id, "改名", True, "new@example.com")
    assert notifications == ["saved"] * 3


def test_common_settings_dialog_client_lifecycle(conn: sqlite3.Connection, qtbot: QtBot) -> None:
    service = _service(conn)
    notifications: list[str] = []
    dialog = CommonSettingsDialog(service, on_saved=lambda: notifications.append("saved"))
    qtbot.addWidget(dialog)
    dialog.tabs.setCurrentIndex(1)
    dialog.client_name_edit.setText(" クライアント A ")
    dialog.client_order_edit.setText("4")
    dialog.save_client_button.click()
    client = service.list_clients()[0]
    assert client.display_name == "クライアント A"
    assert client.display_order == 4
    name_cell = dialog.client_table.item(0, 0)
    assert name_cell is not None
    assert name_cell.text() == client.display_name

    dialog.client_table.selectRow(0)
    assert dialog.client_id.text() == client.client_id
    assert dialog.client_id.isReadOnly()
    dialog.client_name_edit.setText("改名")
    dialog.client_order_edit.setText("2")
    dialog.client_active_check.setChecked(False)
    dialog.save_client_button.click()
    assert service.get_client(client.client_id) == Client(client.client_id, "改名", 2, False)
    assert dialog.client_table.rowCount() == 0

    dialog.show_inactive_clients.setChecked(True)
    dialog.client_table.selectRow(0)
    dialog.client_active_check.setChecked(True)
    dialog.client_order_edit.setText("1")
    dialog.save_client_button.click()
    assert service.list_clients() == [Client(client.client_id, "改名", 1, True)]
    assert notifications == ["saved"] * 3


def test_common_settings_dialog_rejects_invalid_client_order_without_notification(
    conn: sqlite3.Connection, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[str] = []
    notifications: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: messages.append(text))
    dialog = CommonSettingsDialog(_service(conn), on_saved=lambda: notifications.append("saved"))
    qtbot.addWidget(dialog)
    dialog.tabs.setCurrentIndex(1)
    dialog.client_name_edit.setText("新規")
    dialog.client_order_edit.setText("順不同")
    dialog.save_client_button.click()
    assert messages == ["クライアントの表示順は整数で指定してください。"]
    assert not notifications
    assert not _service(conn).list_clients(include_inactive=True)


def test_common_settings_dialog_rejects_bad_input_without_notification(
    conn: sqlite3.Connection, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(conn, dependencies=True)
    staff = service.create_staff("既存")
    messages: list[str] = []
    notifications: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: messages.append(text))
    dialog = CommonSettingsDialog(service, on_saved=lambda: notifications.append("saved"))
    qtbot.addWidget(dialog)
    dialog.name_edit.setText(" 既存 ")
    dialog.save_staff_button.click()
    dialog.name_edit.setText("新規")
    dialog.sender_edit.setText("invalid")
    dialog.save_staff_button.click()
    dialog.timezone_edit.setText("UTC")
    dialog.save_timezone_button.click()
    assert len(messages) == 3
    assert "重複" in messages[0]
    assert "メールアドレス" in messages[1]
    assert "変更できません" in messages[2]
    assert service.list_staff() == [staff]
    assert service.get_timezone().key == "Asia/Tokyo"
    assert not notifications
    assert dialog.name_edit.text() == "新規"
    assert dialog.sender_edit.text() == "invalid"


def test_common_settings_dialog_timezone_and_reload_failure_are_explicit(
    conn: sqlite3.Connection, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    messages: list[str] = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, text: messages.append(text))

    def fail() -> None:
        raise RuntimeError("再読込失敗")

    dialog = CommonSettingsDialog(_service(conn), on_saved=fail)
    qtbot.addWidget(dialog)
    dialog.timezone_edit.setText(" UTC ")
    dialog.save_timezone_button.click()
    assert _service(conn).get_timezone().key == "UTC"
    assert dialog.timezone_edit.text() == "UTC"
    assert len(messages) == 1 and "設定は保存されました" in messages[0]


def test_reload_notification_reaches_other_applications_after_one_failure() -> None:
    events: list[str] = []

    def fail() -> None:
        events.append("failed")
        raise RuntimeError("再読込失敗")

    with pytest.raises(ExceptionGroup, match="再読込に失敗"):
        notify_settings_saved((fail, lambda: events.append("reloaded")))
    assert events == ["failed", "reloaded"]
