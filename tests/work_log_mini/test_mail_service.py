from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from threading import Event
from typing import Literal
from uuid import UUID, uuid4

import pytest
from PySide6.QtCore import QElapsedTimer, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
)

import work_log_mini.core.mail_service as mail_service_module
from building_manager_mini.core.settings_contracts import Staff
from building_manager_mini.db.migrations import (
    create_database as create_common_database,
)
from building_manager_mini.db.migrations import (
    open_database,
    open_database_readonly,
)
from building_manager_mini.db.settings_repository import SQLiteSettingsRepository
from building_manager_mini.paths import AppPaths
from tests.work_log_mini.test_output_service import (
    CLIENT_ID,
    NOW,
    STAFF_ID,
    CommonSettings,
    Renderer,
    _create,
)
from work_log_mini.core.contracts import JournalFieldInput, TemplateFieldRecord
from work_log_mini.core.errors import WorkLogError
from work_log_mini.core.mail_contracts import (
    MailComposeFailure,
    MailComposeRequest,
    MailComposeResult,
    MailComposerVerification,
    MailComposeStartResult,
    MailLaunchPending,
    MailRecipient,
    MailTemplate,
    RecipientType,
)
from work_log_mini.core.mail_service import MailService
from work_log_mini.core.mail_template import (
    DEFAULT_BODY_TEMPLATE,
    DEFAULT_SUBJECT_TEMPLATE,
    normalize_template,
    render_template,
)
from work_log_mini.core.output_service import JournalOutputService, OutputWarning
from work_log_mini.core.service import WorkLogService
from work_log_mini.db.connection import connect
from work_log_mini.db.mail_repository import SQLiteMailRepository
from work_log_mini.db.migrations import create_database
from work_log_mini.db.repositories import SQLiteJournalRepository
from work_log_mini.runtime import (
    WorkLogRuntime,
    WorkLogRuntimeDependencies,
    _CommonSettingsAdapter,
)
from work_log_mini.ui.journal_editor_dialog import JournalEditorDialog
from work_log_mini.ui.mail_history_dialog import MailHistoryDialog
from work_log_mini.ui.mail_output_dialog import (
    MailConfirmationDialog,
    MailLaunchMonitor,
    MailOutputDialog,
    ManualBodyDialog,
)
from work_log_mini.ui.mail_settings_dialog import (
    MailSettingsDialog,
    RecipientDialog,
    TemplatePreviewDialog,
)
from work_log_mini.ui.work_log_page import WorkLogPage

TIMESTAMP = "2026-04-05 01:02:03"


class FakeProcess:
    def poll(self) -> int | None:
        return None


@pytest.fixture
def environment(tmp_path: Path):
    database_path = tmp_path / "work_log.db"
    create_database(database_path)
    with closing(connect(database_path)) as connection:
        repository = SQLiteJournalRepository(connection)
        common = CommonSettings()
        service = WorkLogService(
            common, repository, weather_repository=repository, clock=lambda: NOW
        )
        service.replace_template_fields(
            CLIENT_ID, [TemplateFieldRecord("field", "内容", "text", 0)]
        )
        output = JournalOutputService(service, repository, Renderer(), clock=lambda: NOW)
        yield connection, repository, common, service, output


class FakeComposer:
    def __init__(self) -> None:
        self.identity_address = "sender@example.com"
        self.failure: (
            Literal["executable_missing", "profile_unavailable", "identity_mismatch"] | None
        ) = None
        self.result = MailComposeStartResult(FakeProcess())
        self.requests: list[MailComposeRequest] = []

    def verify_sender(self, sender_address: str) -> MailComposerVerification:
        if self.failure is not None:
            return MailComposerVerification(None, self.failure)
        return MailComposerVerification(self.identity_address)

    def request_compose(self, request: MailComposeRequest) -> MailComposeStartResult:
        self.requests.append(request)
        return self.result


def _service(environment, tmp_path: Path, *, outbox_name: str = "outbox"):
    connection, _repository, common, service, output = environment
    common.staff[0] = replace(common.staff[0], sender_address="sender@example.com")
    mail_repository = SQLiteMailRepository(connection)
    paths = AppPaths.from_root(tmp_path / "data")
    composer = FakeComposer()
    mail = MailService(
        service,
        output,
        mail_repository,
        paths.data_dir / "work_log" / outbox_name,
        composer,
        clock=lambda: NOW,
    )
    return connection, common, service, output, mail_repository, composer, mail


def _recipient(client_id: str, kind: RecipientType, address: str, order: int) -> MailRecipient:
    return MailRecipient(
        str(uuid4()),
        client_id,
        kind,
        address,
        "",
        order,
        "active",
        TIMESTAMP,
        TIMESTAMP,
    )


def _ready_mail(mail: MailService, service, output):
    _create(service, 1)
    preparation = mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
    work = output.fetch(preparation.output_plan)
    confirmation = output.complete(work)
    rendered = output.render(confirmation, allow_warnings=True)
    return preparation, rendered


def test_template_validation_normalization_and_safe_substitution() -> None:
    normalized, changed = normalize_template("【報告】{クライアント名}, {業務日}", subject=True)
    assert changed
    assert normalized == "【報告】{クライアント名}， {業務日}"
    body, body_changed = normalize_template("一行目\r\n二行目", subject=False)
    assert body == "一行目\n二行目"
    assert not body_changed
    result = render_template(
        DEFAULT_SUBJECT_TEMPLATE,
        DEFAULT_BODY_TEMPLATE,
        client_name="A',B",
        business_date=date(2026, 4, 1),
        attachment_name="日誌.pdf",
    )
    assert result.subject == "【業務日誌】A’，B 2026年04月01日"
    assert result.subject_replaced
    assert result.body == "A',B 御中\n\n2026年04月01日の業務日誌を添付いたします。"


@pytest.mark.parametrize(
    "template",
    ["{0}", "{client_name.__class__}", "{未知}", "{業務日", "末尾}", "{クライアント名}}"],
)
def test_template_rejects_malformed_and_nonliteral_placeholders(template: str) -> None:
    with pytest.raises(ValueError):
        render_template(
            template,
            "",
            client_name="顧客",
            business_date=date(2026, 4, 1),
            attachment_name="日誌.pdf",
        )


def test_template_limits_and_d38_value_sanitization() -> None:
    with pytest.raises(ValueError, match="長すぎ"):
        normalize_template("件名" * 101, subject=True)
    with pytest.raises(ValueError, match="長すぎ"):
        normalize_template("本文" * 5001, subject=False)
    with pytest.raises(ValueError, match="使用できない"):
        normalize_template("subject'quote", subject=True)
    assert (
        len(
            render_template(
                "{クライアント名}",
                "",
                client_name="a" * 250,
                business_date=date(2026, 4, 1),
                attachment_name="日誌.pdf",
            ).subject
        )
        == 250
    )
    with pytest.raises(ValueError, match="差込後"):
        render_template(
            "{クライアント名}",
            "",
            client_name="a" * 251,
            business_date=date(2026, 4, 1),
            attachment_name="日誌.pdf",
        )
    sanitized = render_template(
        "{クライアント名}",
        "{クライアント名}",
        client_name="A\nB",
        business_date=date(2026, 4, 1),
        attachment_name="日誌.pdf",
    )
    assert sanitized.subject == "A B"
    assert sanitized.body == "A B"
    assert sanitized.subject_replaced


def test_composer_results_reject_conflicting_states() -> None:
    with pytest.raises(ValueError):
        MailComposeStartResult(None)
    with pytest.raises(ValueError):
        MailComposeStartResult(FakeProcess(), "process_error")
    with pytest.raises(ValueError):
        MailComposeResult("launch_requested", "process_error")


def test_default_template_and_dispatch_lifecycle(
    environment, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    connection, _common, service, output, repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    mail.add_recipient(_recipient(CLIENT_ID, "cc", "cc@example.com", 1))
    composer.identity_address = "SENDER@EXAMPLE.COM"
    preparation, rendered = _ready_mail(mail, service, output)

    assert preparation.subject == "【業務日誌】建物 2026年04月01日"
    assert mail.get_template(CLIENT_ID) == (None, True)
    dispatch = mail.save_dispatch(
        preparation,
        rendered,
        (preparation.recipients[0].recipient_id, preparation.recipients[1].recipient_id),
    )

    assert dispatch.body_method == "message_file"
    assert dispatch.attachment_path.is_file()
    assert dispatch.body_path is not None and dispatch.body_path.is_file()
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (1,)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (1,)
    assert connection.execute("SELECT sender_address FROM mail_dispatches").fetchone() == (
        "SENDER@EXAMPLE.COM",
    )

    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("composing",)
    with pytest.raises(WorkLogError, match="未処理記録"):
        mail.request_compose(dispatch)
    outcome = mail.complete_launch(pending, 0)
    assert outcome == MailComposeResult("launch_requested")
    assert composer.requests[0].to == ("to@example.com",)
    assert composer.requests[0].cc == ("cc@example.com",)
    assert composer.requests[0].bcc == ()
    assert composer.requests[0].sender_address == "SENDER@EXAMPLE.COM"
    assert mail.dispatch_status(
        preparation.output_plan.snapshots[0].journal.journal_id, 1
    ).has_unconfirmed_dispatch

    mail.record_result(dispatch.dispatch_id, "sent_confirmed", STAFF_ID)
    assert not dispatch.attachment_path.parent.exists()
    assert connection.execute("SELECT state, files_deleted_at FROM mail_dispatches").fetchone() == (
        "sent_confirmed",
        TIMESTAMP,
    )
    status = mail.dispatch_status(preparation.output_plan.snapshots[0].journal.journal_id, 1)
    assert status.same_revision_sent
    assert not status.newer_than_sent
    assert not status.has_unconfirmed_dispatch
    assert mail.dispatch_status(
        preparation.output_plan.snapshots[0].journal.journal_id, 2
    ).newer_than_sent
    with pytest.raises(WorkLogError):
        mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)
    assert "to@example.com" not in caplog.text
    assert "sender@example.com" not in caplog.text
    assert preparation.subject not in caplog.text
    assert preparation.body not in caplog.text


@pytest.mark.parametrize("outbox_name", ["unsafe;outbox", "unsafe'outbox"])
def test_manual_copy_omits_body_file(environment, tmp_path: Path, outbox_name: str) -> None:
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path, outbox_name=outbox_name
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))

    assert dispatch.body_method == "manual_copy"
    assert dispatch.body_path is None
    assert dispatch.body_for_manual_copy == preparation.body
    assert not (dispatch.attachment_path.parent / "body.txt").exists()


@pytest.mark.parametrize(
    "failure", ["process_error", "thunderbird_running", "process_check_failed"]
)
def test_launch_failure_and_result_cleanup(
    environment, tmp_path: Path, failure: MailComposeFailure
) -> None:
    connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    composer.result = MailComposeStartResult(None, failure)

    assert mail.request_compose(dispatch) == MailComposeResult("launch_failed", failure)
    assert not dispatch.attachment_path.parent.exists()
    assert connection.execute("SELECT state, launch_failure FROM mail_dispatches").fetchone() == (
        "launch_failed",
        "process_error",
    )
    with pytest.raises(WorkLogError):
        mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)


def test_sent_and_output_status_in_list_and_editor(environment, tmp_path: Path, qtbot) -> None:
    _connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    journal = preparation.output_plan.snapshots[0].journal
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.all_period_checkbox.setChecked(True)
    page._apply_journal_search()
    page.set_output_service(output)
    assert page.mail_history_button.isHidden()
    page.set_mail_service(mail)
    assert not page.mail_history_button.isHidden()

    def list_text() -> str:
        page._refresh_journal_list()
        return page.journal_list.item(0).text()

    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    assert "v1 出力済み" in list_text()
    assert "送付済みの記録なし" in list_text()
    composer.result = MailComposeStartResult(None, "process_error")
    mail.request_compose(dispatch)
    assert "未出力" in list_text()
    assert "送付済みの記録なし" in list_text()

    composer.result = MailComposeStartResult(FakeProcess())
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    mail.complete_launch(pending, 0)
    mail.record_result(dispatch.dispatch_id, "sent_confirmed", STAFF_ID)
    assert "v1 出力済み" in list_text()
    assert "v1 送付済み" in list_text()

    journal = service.save_journal(
        journal.journal_id, [JournalFieldInput("field", "変更", None)], STAFF_ID
    )
    assert "送付済み v1 より新しい" in list_text()
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
        mail_service=mail,
    )
    qtbot.addWidget(dialog)
    assert not dialog.mail_output_button.isHidden()
    assert "v1 送付済み" in dialog.header_label.text()
    assert "送付済み v1 より新しい" in dialog.header_label.text()


def test_mail_ui_entries_and_status_are_hidden_without_mail_service(environment, tmp_path, qtbot):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    mail.complete_launch(pending, 0)
    mail.record_result(dispatch.dispatch_id, "sent_confirmed", STAFF_ID)
    journal = preparation.output_plan.snapshots[0].journal

    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.all_period_checkbox.setChecked(True)
    page._apply_journal_search()
    page.set_output_service(output)
    list_text = page.journal_list.item(0).text()
    assert page.mail_history_button.isHidden()
    assert "出力済み" in list_text
    assert "送付済み" not in list_text
    assert mail.list_dispatches()[0].state == "sent_confirmed"

    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
    )
    qtbot.addWidget(dialog)
    assert dialog.mail_output_button.isHidden()
    assert "最後の PDF" in dialog.header_label.text()
    assert "メール:" not in dialog.header_label.text()


def test_history_records_result_and_reconciles_outbox(environment, tmp_path, qtbot, monkeypatch):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    orphan = dispatch.attachment_path.parent.parent / "orphan"
    orphan.mkdir()
    (orphan / "old.pdf").write_bytes(b"old")
    prompts = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda _parent, _title, text: prompts.append(text) or QMessageBox.StandardButton.Yes,
    )
    dialog = MailHistoryDialog(mail, service, STAFF_ID)
    qtbot.addWidget(dialog)
    assert dialog.dispatches.count() == 1
    assert "2026-04-01" in dialog.dispatches.item(0).text()
    assert "建物" in dialog.dispatches.item(0).text()
    assert "2026-04-05 10:02:03" in dialog.dispatches.item(0).text()
    assert "起動結果不明" in dialog.dispatches.item(0).text()
    assert dialog.orphans.count() == 1
    dialog.dispatches.setCurrentRow(0)
    dialog.sent_button.click()
    assert "送信済みフォルダー" in prompts[0]
    assert not dispatch.attachment_path.parent.exists()
    assert "送信済み (利用者確認)" in dialog.dispatches.item(0).text()
    dialog.unconfirmed_only.setChecked(True)
    assert dialog.dispatches.count() == 0
    dialog.orphans.setCurrentRow(0)
    dialog.delete_orphan_button.click()
    assert not orphan.exists()


def test_history_requires_staff_and_retries_failed_cleanup(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    messages = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text: messages.append(text))
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog = MailHistoryDialog(mail, service, None)
    qtbot.addWidget(dialog)
    dialog.dispatches.setCurrentRow(0)
    dialog.sent_button.click()
    assert "記録担当者" in messages[-1]
    assert mail.list_dispatches()[0].state == "composing"

    original_cleanup = mail._remove_dispatch_directory

    def fail_cleanup(_dispatch_id):
        raise WorkLogError("削除に失敗しました。")

    monkeypatch.setattr(mail, "_remove_dispatch_directory", fail_cleanup)
    dialog.staff.setCurrentIndex(dialog.staff.findData(STAFF_ID))
    dialog.not_sent_button.click()
    assert "削除に失敗" in messages[-1]
    assert mail.list_dispatches()[0].state == "not_sent"
    assert dispatch.attachment_path.exists()
    assert "削除未完了" in dialog.dispatches.item(0).text()
    monkeypatch.setattr(mail, "_remove_dispatch_directory", original_cleanup)
    dialog.dispatches.setCurrentRow(0)
    dialog.retry_button.click()
    assert not dispatch.attachment_path.parent.exists()
    assert mail.list_dispatches()[0].files_deleted_at is not None


def test_history_reports_missing_files_and_page_unconfirmed_count(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    shutil.rmtree(dispatch.attachment_path.parent)
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.set_mail_service(mail)
    assert "未確認 1" in page.mail_history_button.text()
    dialog = MailHistoryDialog(mail, service, STAFF_ID)
    qtbot.addWidget(dialog)
    assert "一時ファイルなし (復元等)" in dialog.dispatches.item(0).text()
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.dispatches.setCurrentRow(0)
    dialog.not_sent_button.click()
    page._refresh_mail_history_count()
    assert "未確認 0" in page.mail_history_button.text()


def test_mail_confirmation_requires_to_and_resend_confirmation(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    mail.complete_launch(pending, 0)
    mail.record_result(dispatch.dispatch_id, "sent_confirmed", STAFF_ID)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    dialog = MailConfirmationDialog(mail, preparation, rendered)
    qtbot.addWidget(dialog)
    full_subject = "【】" + "題" * 248
    long_dialog = MailConfirmationDialog(mail, replace(preparation, subject=full_subject), rendered)
    qtbot.addWidget(long_dialog)
    assert any(
        label.text() == f"件名: {full_subject}" for label in long_dialog.findChildren(QLabel)
    )
    dialog.show()
    dialog.recipient_checks[0][1].setChecked(False)
    dialog.launch_button.click()
    assert "To" in warnings[-1]
    dialog.recipient_checks[0][1].setChecked(True)
    dialog.launch_button.click()
    assert "再送" in warnings[-1]
    dialog.resend_check.setChecked(True)
    dialog.launch_button.click()
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_editor_refuses_unsaved_changes_and_missing_recipients(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    journal = _create(service, 1)
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
        mail_service=mail,
    )
    qtbot.addWidget(dialog)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    edit = dialog._value_edits[journal.fields[0].field_id]
    assert isinstance(edit, QPlainTextEdit)
    edit.setPlainText("未保存")
    dialog.mail_output_button.click()
    assert "先に保存" in warnings[-1]
    edit.setPlainText(journal.fields[0].value or "")
    dialog.mail_output_button.click()
    assert "To 宛先" in warnings[-1]


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("executable_missing", "Thunderbird"),
        ("profile_unavailable", "プロファイル"),
        ("identity_mismatch", "一致する ID"),
        ("sender_missing", "差出人アドレス"),
    ],
)
def test_editor_explains_unavailable_sender_or_thunderbird(
    environment, tmp_path, qtbot, monkeypatch, failure, message
):
    _connection, common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    journal = _create(service, 1)
    if failure == "sender_missing":
        common.staff[0] = replace(common.staff[0], sender_address="")
    else:
        composer.failure = failure
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
        mail_service=mail,
    )
    qtbot.addWidget(dialog)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    dialog.mail_output_button.click()
    assert message in warnings[-1]
    assert not composer.requests


def test_editor_requires_selected_staff_and_disables_inactive_client(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    journal = _create(service, 1)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    dialog = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=True,
        staff=service.list_staff(),
        selected_staff_id=None,
        output_service=output,
        mail_service=mail,
    )
    qtbot.addWidget(dialog)
    dialog.staff_combo.setCurrentIndex(-1)
    dialog.mail_output_button.click()
    assert "送付担当者" in warnings[-1]
    readonly = JournalEditorDialog(
        service,
        journal,
        client_name="建物",
        client_is_active=False,
        staff=service.list_staff(),
        selected_staff_id=STAFF_ID,
        output_service=output,
        mail_service=mail,
    )
    qtbot.addWidget(readonly)
    assert not readonly.mail_output_button.isEnabled()


def test_prepare_reports_expanded_subject_limit(environment, tmp_path):
    _connection, common, service, _output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    common.clients[0] = replace(common.clients[0], display_name="長" * 100)
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    mail.save_template(
        MailTemplate(CLIENT_ID, "{クライアント名}" * 3, "", TIMESTAMP, STAFF_ID, "担当")
    )
    _create(service, 1)
    with pytest.raises(WorkLogError, match="差込後の件名が長すぎ"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)


def test_mail_settings_recipients_templates_and_inactive_client(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, _output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    notices = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: notices.append(text))
    monkeypatch.setattr(
        TemplatePreviewDialog, "exec", lambda dialog: notices.append(dialog.text.toPlainText()) or 0
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    entries = iter(("one@example.com", "two@example.com"))

    def accept_recipient(dialog):
        if dialog.address.isReadOnly():
            dialog.state.setCurrentIndex(dialog.state.findData("inactive"))
        else:
            dialog.address.setText(next(entries))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(RecipientDialog, "exec", accept_recipient)
    dialog = MailSettingsDialog(mail, service, CLIENT_ID, STAFF_ID)
    qtbot.addWidget(dialog)
    dialog.show()
    assert "既定" in dialog.template_status.text()
    dialog.subject.clear()
    dialog.subject.setFocus()
    qtbot.waitUntil(dialog.subject.hasFocus)
    next(
        button for button in dialog.findChildren(QPushButton) if button.text() == "クライアント名"
    ).click()
    assert dialog.subject.text() == "{クライアント名}"
    dialog.add_button.click()
    dialog.add_button.click()
    assert len(mail.list_recipients(CLIENT_ID)) == 2
    dialog.recipients.setCurrentRow(1)
    dialog.up_button.click()
    assert mail.list_recipients(CLIENT_ID)[0].address == "two@example.com"
    dialog.edit_button.click()
    assert mail.list_recipients(CLIENT_ID)[0].state == "inactive"
    dialog.recipients.setCurrentRow(0)
    dialog.delete_button.click()
    assert len(mail.list_recipients(CLIENT_ID)) == 1
    dialog.subject.setText("件名,{クライアント名}")
    dialog.body.setPlainText("{業務日} {添付ファイル名}")
    dialog.preview_button.click()
    assert "架空建物" in notices[-1] and "カンマ" in notices[-1]
    dialog.save_button.click()
    assert "置き換え" in notices[-1]
    template, default = mail.get_template(CLIENT_ID)
    assert template is not None and not default
    assert template.subject_template == "件名，{クライアント名}"
    dialog.clients.setCurrentIndex(1)
    assert dialog.subject.isReadOnly()
    assert not dialog.add_button.isEnabled() and not dialog.save_button.isEnabled()


def test_mail_settings_close_preserves_unsaved_template(environment, tmp_path, qtbot, monkeypatch):
    _connection, _common, service, _output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    dialog = MailSettingsDialog(mail, service, CLIENT_ID, STAFF_ID)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.subject.setText("未保存")
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    dialog.close()
    assert dialog.isVisible()
    assert dialog.subject.text() == "未保存"
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    dialog.close()
    assert not dialog.isVisible()
    assert mail.get_template(CLIENT_ID) == (None, True)


def test_mail_settings_keeps_previous_client_when_load_fails(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, _output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    dialog = MailSettingsDialog(mail, service, CLIENT_ID, STAFF_ID)
    qtbot.addWidget(dialog)
    original = mail.get_template

    def get_template(client_id):
        if client_id != CLIENT_ID:
            raise WorkLogError("読込失敗")
        return original(client_id)

    warnings = []
    monkeypatch.setattr(mail, "get_template", get_template)
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    dialog.clients.setCurrentIndex(1)
    assert warnings == ["読込失敗"]
    assert dialog.clients.currentData() == CLIENT_ID
    assert dialog.subject.text() == DEFAULT_SUBJECT_TEMPLATE


@pytest.mark.parametrize("exit_code", [0, 7, None])
def test_launch_monitor_is_modal_and_completes_after_poll(
    environment, tmp_path, qtbot, monkeypatch, exit_code
):
    connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    monitor = MailLaunchMonitor(mail, pending)
    qtbot.addWidget(monitor)
    monitor.show()
    monitor.reject()
    assert monitor.isVisible()
    monitor.close()
    assert monitor.isVisible()
    monitor._poll()
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("composing",)
    monkeypatch.setattr(pending.process, "poll", lambda: exit_code)
    if exit_code is None:

        class Elapsed(QElapsedTimer):
            def elapsed(self):
                return 5000

        monitor._elapsed = Elapsed()
    monitor._poll()
    assert not monitor.isVisible()
    assert monitor.outcome is not None
    expected = "launch_failed" if exit_code == 7 else "launch_requested"
    assert monitor.outcome.state == expected
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == (expected,)


def test_failed_launch_cleanup_does_not_leave_launch_guard_stuck(
    environment, tmp_path, monkeypatch
):
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    assert mail.is_launching()

    def fail(_dispatch_id):
        raise WorkLogError("削除に失敗しました。")

    monkeypatch.setattr(mail, "_remove_dispatch_directory", fail)
    with pytest.raises(WorkLogError, match="削除"):
        mail.complete_launch(pending, 9)
    assert not mail.is_launching()
    assert mail.list_dispatches()[0].state == "launch_failed"


def test_launch_monitor_blocks_other_windows_until_five_second_timeout(
    environment, tmp_path, qtbot, monkeypatch
):
    connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    page = WorkLogPage(service)
    qtbot.addWidget(page)
    page.set_mail_service(mail)
    page.show()
    runtime = WorkLogRuntime(
        AppPaths.from_root(tmp_path),
        dependencies=WorkLogRuntimeDependencies(),
        open_common_settings=lambda: None,
        open_backup_restore=lambda: None,
    )
    runtime.mail_service = mail
    assert not runtime.can_leave(page)
    opened = []
    monkeypatch.setattr(MailHistoryDialog, "exec", lambda _self: opened.append(True) or 0)
    monitor = MailLaunchMonitor(mail, pending, page)
    qtbot.addWidget(monitor)
    monitor.show()
    qtbot.waitUntil(lambda: QApplication.activeModalWidget() is monitor)
    assert monitor.windowModality() == Qt.WindowModality.ApplicationModal
    qtbot.mouseClick(page.mail_history_button, Qt.MouseButton.LeftButton)
    assert not opened
    with pytest.raises(WorkLogError, match="確認中"):
        mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)
    qtbot.wait(4700)
    assert monitor.isVisible()
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("composing",)
    qtbot.waitUntil(lambda: not monitor.isVisible(), timeout=2000)
    assert monitor._elapsed.elapsed() >= 5000
    assert monitor.outcome == MailComposeResult("launch_requested")
    assert runtime.can_leave(page)


def test_monitor_poll_error_leaves_result_unknown_and_unblocks_recovery(
    environment, tmp_path, qtbot, monkeypatch
):
    connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)

    def fail():
        raise OSError("test")

    monkeypatch.setattr(pending.process, "poll", fail)
    messages = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, text: messages.append(text))
    monitor = MailLaunchMonitor(mail, pending)
    qtbot.addWidget(monitor)
    monitor.show()
    monitor._poll()
    assert messages and "送付履歴" in messages[0]
    assert not mail.is_launching()
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("composing",)
    mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)


@pytest.mark.parametrize("accepted", [False, True])
def test_mail_output_confirmation_and_launch(environment, tmp_path, qtbot, monkeypatch, accepted):
    connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, _rendered = _ready_mail(mail, service, output)
    monkeypatch.setattr(
        MailConfirmationDialog,
        "exec",
        lambda _self: QDialog.DialogCode.Accepted if accepted else QDialog.DialogCode.Rejected,
    )
    monkeypatch.setattr(FakeProcess, "poll", lambda _self: 0)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: messages.append(text))
    dialog = MailOutputDialog(mail, output, preparation)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=10000)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (int(accepted),)
    if accepted:
        assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == (
            "launch_requested",
        )
        assert composer.requests[0].subject == preparation.subject
        assert "起動を要求" in messages[0] and "送信後" in messages[0]
    else:
        assert not composer.requests


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("process_error", "プロセスを起動できません"),
        ("abnormal_exit", "異常終了"),
        ("thunderbird_running", "すべて終了"),
        ("process_check_failed", "起動状態を確認できません"),
    ],
)
def test_mail_output_reports_launch_failure_without_claiming_sent(
    environment, tmp_path, qtbot, monkeypatch, failure, message
):
    connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, _rendered = _ready_mail(mail, service, output)
    if failure == "abnormal_exit":
        monkeypatch.setattr(FakeProcess, "poll", lambda _self: 7)
    else:
        composer.result = MailComposeStartResult(None, failure)
    monkeypatch.setattr(MailConfirmationDialog, "exec", lambda _self: QDialog.DialogCode.Accepted)
    warnings = []
    successes = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, text: successes.append(text))
    dialog = MailOutputDialog(mail, output, preparation)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=10000)
    assert warnings and "送付履歴" in warnings[-1] and message in warnings[-1]
    assert not successes
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("launch_failed",)
    assert output.latest_pdf(preparation.output_plan.snapshots[0].journal.journal_id) == (
        None,
        False,
    )


def test_closing_mail_output_during_fetch_records_nothing(
    environment, tmp_path, qtbot, monkeypatch
):
    connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, _rendered = _ready_mail(mail, service, output)
    original_fetch = output.fetch
    started = Event()
    release = Event()
    finished = Event()

    def blocked_fetch(*args, **kwargs):
        started.set()
        try:
            release.wait(5)
            return original_fetch(*args, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(output, "fetch", blocked_fetch)
    dialog = MailOutputDialog(mail, output, preparation)
    qtbot.addWidget(dialog)
    dialog.show()
    try:
        qtbot.waitUntil(started.is_set, timeout=10000)
        dialog.close()
    finally:
        release.set()
    qtbot.waitUntil(finished.is_set, timeout=10000)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (0,)
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
    assert not composer.requests


def test_manual_copy_flow_leaves_body_visible_for_manual_selection(
    environment, tmp_path, qtbot, monkeypatch
):
    _connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path, outbox_name="unsafe;outbox"
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, _rendered = _ready_mail(mail, service, output)
    monkeypatch.setattr(MailConfirmationDialog, "exec", lambda _self: QDialog.DialogCode.Accepted)
    monkeypatch.setattr(FakeProcess, "poll", lambda _self: 0)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args: None)
    displayed = []

    def show_body(dialog):
        displayed.append(dialog.findChild(QPlainTextEdit).toPlainText())
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ManualBodyDialog, "exec", show_body)
    dialog = MailOutputDialog(mail, output, preparation)
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(dialog.output_button.isEnabled, timeout=10000)
    dialog.output_button.click()
    qtbot.waitUntil(lambda: not dialog.isVisible(), timeout=10000)
    assert composer.requests[0].body_path is None
    assert displayed == [preparation.body]


def test_manual_copy_failure_keeps_body_available(qtbot, monkeypatch):
    class Clipboard:
        def setText(self, _body):
            pass

        def text(self):
            return ""

    monkeypatch.setattr(QGuiApplication, "clipboard", lambda: Clipboard())
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _p, _t, text: warnings.append(text))
    dialog = ManualBodyDialog("本文\n二行目")
    qtbot.addWidget(dialog)
    next(
        button for button in dialog.findChildren(QPushButton) if button.text() == "本文をコピー"
    ).click()
    assert "手動でコピー" in warnings[0]
    text = dialog.findChild(QPlainTextEdit)
    assert text is not None
    assert text.toPlainText() == "本文\n二行目"


@pytest.mark.parametrize(
    ("exit_code", "expected"),
    [
        (None, MailComposeResult("launch_requested")),
        (9, MailComposeResult("launch_failed", "abnormal_exit")),
    ],
)
def test_process_monitor_completion_distinguishes_timeout_and_abnormal_exit(
    environment, tmp_path: Path, exit_code: int | None, expected: MailComposeResult
) -> None:
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)

    assert mail.complete_launch(pending, exit_code) == expected
    if exit_code is None:
        assert dispatch.attachment_path.parent.is_dir()
        mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)
    else:
        assert not dispatch.attachment_path.parent.exists()


def test_dispatch_rolls_back_database_and_outbox_on_record_failure(
    environment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, _common, service, output, repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)

    def fail_record(*_args, **_kwargs) -> None:
        raise WorkLogError("record failed")

    monkeypatch.setattr(repository, "record_dispatch_in_transaction", fail_record)
    with pytest.raises(WorkLogError, match="record failed"):
        mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))

    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (0,)
    outbox = tmp_path / "data" / "work_log" / "outbox"
    assert outbox.is_dir() and not tuple(outbox.iterdir())


def test_dispatch_commit_failure_rolls_back_and_removes_outbox(environment, tmp_path: Path) -> None:
    connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)

    def deny_commit(action, first_argument, _second_argument, _database, _trigger):
        if action == sqlite3.SQLITE_TRANSACTION and first_argument == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    connection.set_authorizer(deny_commit)
    with pytest.raises(sqlite3.DatabaseError):
        mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    connection.set_authorizer(None)

    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (0,)
    outbox = tmp_path / "data" / "work_log" / "outbox"
    assert outbox.is_dir() and not tuple(outbox.iterdir())


def test_dispatch_id_collision_preserves_existing_outbox(
    environment, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch_id = str(uuid4())
    existing = tmp_path / "data" / "work_log" / "outbox" / dispatch_id
    existing.mkdir(parents=True)
    sentinel = existing / "keep.txt"
    sentinel.write_text("untouched", encoding="utf-8")
    monkeypatch.setattr(mail_service_module, "uuid4", lambda: UUID(dispatch_id))

    with pytest.raises(WorkLogError, match="既に存在"):
        mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))

    assert sentinel.read_text(encoding="utf-8") == "untouched"
    assert connection.execute("SELECT COUNT(*) FROM journal_exports").fetchone() == (0,)
    assert connection.execute("SELECT COUNT(*) FROM mail_dispatches").fetchone() == (0,)


def test_prepare_requires_matching_sender_and_active_to(environment, tmp_path: Path) -> None:
    _connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    with pytest.raises(WorkLogError, match="To"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)

    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    composer.identity_address = "other@example.com"
    with pytest.raises(WorkLogError, match="一致"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)


def test_sender_address_is_required_and_templates_are_normalized(
    environment, tmp_path: Path
) -> None:
    _connection, common, _service_instance, _output, repository, _composer, mail = _service(
        environment, tmp_path
    )
    common.staff[0] = replace(common.staff[0], sender_address="")
    with pytest.raises(WorkLogError, match="差出人アドレス"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)

    template = MailTemplate(
        CLIENT_ID,
        "【日誌】{クライアント名}, {業務日}",
        "本文\r\n2行目",
        TIMESTAMP,
        STAFF_ID,
        "担当",
    )
    assert mail.save_template(template)
    saved = repository.get_template(CLIENT_ID)
    assert saved is not None
    assert saved.subject_template == "【日誌】{クライアント名}， {業務日}"
    assert saved.body_template == "本文\n2行目"


def test_common_settings_adapter_reads_sender_address_read_only(tmp_path: Path) -> None:
    database_path = tmp_path / "common.db"
    create_common_database(database_path)
    with closing(open_database(database_path)) as writable:
        SQLiteSettingsRepository(writable).insert_staff(
            Staff(STAFF_ID, "担当", True, "sender@example.com")
        )
    with closing(open_database_readonly(database_path)) as readonly:
        assert readonly.execute("PRAGMA query_only").fetchone() == (1,)
        staff = _CommonSettingsAdapter(SQLiteSettingsRepository(readonly)).list_staff()
        assert staff[0].sender_address == "sender@example.com"
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("UPDATE staff SET sender_address = ''")


def test_recipient_change_after_confirmation_is_rejected(environment, tmp_path: Path) -> None:
    _connection, _common, service, output, repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    recipient = preparation.recipients[0]
    repository.update_recipient(
        recipient.recipient_id,
        recipient_type="to",
        display_name="",
        state="inactive",
        updated_at=TIMESTAMP,
    )

    with pytest.raises(WorkLogError, match="変更または無効化"):
        mail.save_dispatch(preparation, rendered, (recipient.recipient_id,))
    assert not (tmp_path / "data" / "work_log" / "outbox").exists()


def test_staff_change_after_confirmation_blocks_dispatch(environment, tmp_path: Path) -> None:
    _connection, common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    original_staff = common.staff[0]
    common.staff[0] = replace(original_staff, sender_address="changed@example.com")
    with pytest.raises(WorkLogError, match="変更されています"):
        mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    common.staff[0] = replace(original_staff, is_active=False)
    with pytest.raises(WorkLogError, match="有効な送付担当者"):
        mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))


def test_outbox_reconciliation_does_not_treat_files_as_resendable(
    environment, tmp_path: Path
) -> None:
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    reconciliation = mail.reconcile_outbox()
    assert reconciliation.missing_dispatch_ids == ()
    assert reconciliation.orphan_directories == ()

    orphan = tmp_path / "data" / "work_log" / "outbox" / str(uuid4())
    orphan.mkdir(parents=True)
    (orphan / "draft.pdf").write_bytes(b"not a resend source")
    reconciliation = mail.reconcile_outbox()
    assert reconciliation.orphan_directories == (orphan,)
    mail.delete_orphan_directory(orphan)
    assert not orphan.exists()


def test_recipient_management_and_inactive_client_is_read_only(environment, tmp_path: Path) -> None:
    _connection, common, _work_log_service, _output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    to_recipient = _recipient(CLIENT_ID, "to", "to@example.com", 0)
    cc_recipient = _recipient(CLIENT_ID, "cc", "cc@example.com", 1)
    mail.add_recipient(to_recipient)
    mail.add_recipient(cc_recipient)
    with pytest.raises(WorkLogError, match="メールアドレス"):
        mail.add_recipient(_recipient(CLIENT_ID, "to", "not-an-address", 2))
    assert len(mail.list_recipients(CLIENT_ID)) == 2

    mail.update_recipient(
        to_recipient.recipient_id,
        recipient_type="cc",
        display_name="表示名",
        state="inactive",
        updated_at=TIMESTAMP,
    )
    mail.reorder_recipients(
        CLIENT_ID, (cc_recipient.recipient_id, to_recipient.recipient_id), TIMESTAMP
    )
    mail.delete_recipient(cc_recipient.recipient_id, TIMESTAMP)
    assert [item.recipient_id for item in mail.list_recipients(CLIENT_ID)] == [
        to_recipient.recipient_id
    ]

    common.clients[0] = replace(common.clients[0], is_active=False)
    assert len(mail.list_recipients(CLIENT_ID)) == 1
    assert mail.get_template(CLIENT_ID) == (None, True)
    with pytest.raises(WorkLogError, match="閲覧のみ"):
        mail.add_recipient(_recipient(CLIENT_ID, "to", "next@example.com", 1))
    with pytest.raises(WorkLogError, match="閲覧のみ"):
        mail.update_recipient(
            to_recipient.recipient_id,
            recipient_type="to",
            display_name="",
            state="active",
            updated_at=TIMESTAMP,
        )
    with pytest.raises(WorkLogError, match="閲覧のみ"):
        mail.save_template(MailTemplate(CLIENT_ID, "", "", TIMESTAMP, STAFF_ID, "担当"))


def test_prepare_rejects_missing_client_staff_address_and_composer(
    environment, tmp_path: Path
) -> None:
    _connection, common, _work_log_service, _output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    with pytest.raises(WorkLogError, match="クライアント"):
        mail.prepare("missing", date(2026, 4, 1), STAFF_ID)
    with pytest.raises(WorkLogError, match="担当者"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), "missing")

    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    common.staff[0] = replace(common.staff[0], sender_address="invalid")
    with pytest.raises(WorkLogError, match="差出人アドレス"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)
    common.staff[0] = replace(common.staff[0], sender_address="sender@example.com")
    composer.failure = "profile_unavailable"
    with pytest.raises(WorkLogError, match="プロファイル"):
        mail.prepare(CLIENT_ID, date(2026, 4, 1), STAFF_ID)


def test_dispatch_requires_selected_to_and_rejects_changed_client(
    environment, tmp_path: Path
) -> None:
    _connection, common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    mail.add_recipient(_recipient(CLIENT_ID, "cc", "cc@example.com", 1))
    preparation, rendered = _ready_mail(mail, service, output)
    to_id, cc_id = (item.recipient_id for item in preparation.recipients)
    with pytest.raises(WorkLogError, match="指定"):
        mail.save_dispatch(preparation, rendered, ())
    with pytest.raises(WorkLogError, match="To"):
        mail.save_dispatch(preparation, rendered, (cc_id,))
    with pytest.raises(WorkLogError, match="登録済み"):
        mail.save_dispatch(preparation, rendered, (str(uuid4()),))

    common.clients[0] = replace(common.clients[0], is_active=False)
    with pytest.raises(WorkLogError, match="無効化済み"):
        mail.save_dispatch(preparation, rendered, (to_id,))


def test_output_warnings_require_explicit_confirmation(environment, tmp_path: Path) -> None:
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    warning_output = replace(
        rendered,
        confirmation=replace(
            rendered.confirmation,
            warnings=(OutputWarning(date(2026, 4, 1), "項目", "差分"),),
        ),
    )
    recipient_id = preparation.recipients[0].recipient_id
    with pytest.raises(WorkLogError, match="警告"):
        mail.save_dispatch(preparation, warning_output, (recipient_id,))

    dispatch = mail.save_dispatch(
        preparation,
        warning_output,
        (recipient_id,),
        warnings_confirmed=True,
    )
    mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)


def test_launch_rechecks_identity_and_never_reuses_existing_dispatch(
    environment, tmp_path: Path
) -> None:
    connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    composer.identity_address = "other@example.com"

    result = mail.request_compose(dispatch)
    assert result == MailComposeResult("launch_failed", "identity_mismatch")
    assert not composer.requests
    assert not dispatch.attachment_path.parent.exists()
    assert connection.execute("SELECT state FROM mail_dispatches").fetchone() == ("launch_failed",)
    with pytest.raises(WorkLogError, match="未処理記録"):
        pending = mail.request_compose(dispatch)
        assert isinstance(pending, MailLaunchPending)
        mail.complete_launch(pending, 0)


def test_cleanup_failure_can_be_retried(environment, tmp_path: Path, monkeypatch) -> None:
    _connection, _common, service, output, _repository, _composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    pending = mail.request_compose(dispatch)
    assert isinstance(pending, MailLaunchPending)
    mail.complete_launch(pending, 0)
    original_rmtree = mail_service_module.shutil.rmtree

    def fail_remove(_path):
        raise PermissionError("test")

    monkeypatch.setattr(mail_service_module.shutil, "rmtree", fail_remove)
    with pytest.raises(WorkLogError, match="削除"):
        mail.record_result(dispatch.dispatch_id, "not_sent", STAFF_ID)
    assert dispatch.attachment_path.parent.exists()

    monkeypatch.setattr(mail_service_module.shutil, "rmtree", original_rmtree)
    mail.retry_file_cleanup(dispatch.dispatch_id)
    mail.retry_file_cleanup(dispatch.dispatch_id)
    assert not dispatch.attachment_path.parent.exists()


def test_missing_pending_outbox_is_reported_and_not_opened(environment, tmp_path: Path) -> None:
    _connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    shutil.rmtree(dispatch.attachment_path.parent)
    assert mail.reconcile_outbox().missing_dispatch_ids == (dispatch.dispatch_id,)
    result = mail.request_compose(dispatch)
    assert result == MailComposeResult("launch_failed", "invalid_arguments")
    assert not composer.requests


@pytest.mark.parametrize("file_kind", ["attachment", "body"])
def test_modified_outbox_file_is_never_passed_to_composer(
    environment, tmp_path: Path, file_kind: str
) -> None:
    _connection, _common, service, output, _repository, composer, mail = _service(
        environment, tmp_path
    )
    mail.add_recipient(_recipient(CLIENT_ID, "to", "to@example.com", 0))
    preparation, rendered = _ready_mail(mail, service, output)
    dispatch = mail.save_dispatch(preparation, rendered, (preparation.recipients[0].recipient_id,))
    path = dispatch.attachment_path if file_kind == "attachment" else dispatch.body_path
    assert path is not None
    path.write_bytes(b"modified")

    assert mail.request_compose(dispatch) == MailComposeResult("launch_failed", "invalid_arguments")
    assert not composer.requests
    assert not dispatch.attachment_path.parent.exists()
