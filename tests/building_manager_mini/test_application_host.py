from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

from building_manager_mini.ui.application_host import (
    ApplicationHostWindow,
    confirm_leave_application,
    initialize_qapplication,
)
from building_manager_mini.ui.application_selection import ApplicationSelectionWidget


def test_initialize_qapplication_reuses_existing_instance(qapp) -> None:
    with ExitStack() as resources:
        assert initialize_qapplication(resources, lambda: pytest.fail("factory was called")) is qapp

    assert QApplication.instance() is qapp


def test_initialize_qapplication_rejects_factory_without_created_instance(
    qapp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(QApplication, "instance", lambda: None)

    with (
        ExitStack() as resources,
        pytest.raises(
            RuntimeError, match="QApplication ファクトリがアプリケーションを作成しませんでした"
        ),
    ):
        initialize_qapplication(resources, lambda: qapp)


def test_host_opens_and_reuses_application_page_in_one_window(qapp) -> None:
    opened: list[str] = []
    selected: list[str] = []
    page = QWidget()
    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("work-log-test", "テスト")),
        opener=lambda application_id: opened.append(application_id) or page,
        on_selected=selected.append,
        on_error=lambda error: pytest.fail(str(error)),
        last_application="work-log-test",
    )

    assert host.selection.selected_application == "work-log-test"
    assert host.open_application("meter-reading")
    assert host.current_application == "meter-reading"
    assert host.current_page is page
    host.return_to_selection()

    assert host.current_application is None
    assert host.open_application("meter-reading")
    assert host.current_page is page
    assert opened == ["meter-reading", "meter-reading"]
    assert selected == ["meter-reading", "meter-reading"]
    host.close()


def test_selection_exposes_common_backup_restore_entry(qapp) -> None:
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: QWidget(),
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    requested: list[bool] = []
    common_settings_requested: list[bool] = []
    host.selection.backup_restore_requested.connect(lambda: requested.append(True))
    host.selection.common_settings_requested.connect(lambda: common_settings_requested.append(True))

    host.selection.backup_restore_button.click()
    host.selection.common_settings_button.click()

    assert requested == [True]
    assert common_settings_requested == [True]
    host.close()


def test_host_preserves_current_page_when_switch_is_cancelled(qapp) -> None:
    pages = {"meter-reading": QWidget(), "work-log-test": QWidget()}
    decisions = iter((False, True, True, True))
    open_calls: list[str] = []
    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("work-log-test", "テスト")),
        opener=lambda application_id: open_calls.append(application_id) or pages[application_id],
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
        can_leave=lambda _application_id, _page: next(decisions),
    )
    assert host.open_application("meter-reading")

    assert not host.open_application("work-log-test")
    assert host.current_application == "meter-reading"
    assert host.current_page is pages["meter-reading"]

    assert host.open_application("work-log-test")
    assert host.current_application == "work-log-test"
    assert host.current_page is pages["work-log-test"]
    assert host.open_application("meter-reading")
    assert host.current_application == "meter-reading"
    assert host.current_page is pages["meter-reading"]
    assert open_calls == ["meter-reading", "work-log-test", "meter-reading"]
    host.close()


def test_selection_opens_application_from_icon_tile(qapp, tmp_path: Path) -> None:
    icon_path = tmp_path / "icon.png"
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.blue)
    assert pixmap.save(str(icon_path))
    selection = ApplicationSelectionWidget(
        (
            ("meter-reading", "検針", icon_path),
            ("work-log-test", "テスト", tmp_path / "missing.png"),
        ),
        last_application="work-log-test",
    )
    requested: list[str] = []
    selection.open_requested.connect(requested.append)
    tiles = selection.application_buttons

    assert selection.selected_application == "work-log-test"
    assert not tiles["meter-reading"].icon().isNull()
    assert tiles["work-log-test"].icon().isNull()
    tiles["meter-reading"].click()

    assert requested == ["meter-reading"]
    assert selection.selected_application == "meter-reading"
    with pytest.raises(LookupError):
        selection.set_selected_application("unknown")


@pytest.mark.parametrize(
    ("show_state", "is_state"),
    [
        (QWidget.showMaximized, QWidget.isMaximized),
        (QWidget.showFullScreen, QWidget.isFullScreen),
    ],
)
def test_selection_window_is_fixed_size_and_application_window_state_is_restored(
    qapp, show_state, is_state
) -> None:
    page = QWidget()
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: page,
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    selection_size = host.selection.sizeHint()
    assert host.minimumSize() == host.maximumSize() == selection_size

    host.show()
    assert host.open_application("meter-reading")
    assert host.minimumSize() != host.maximumSize()
    show_state(host)
    qapp.processEvents()
    assert is_state(host)

    assert host.return_to_selection()
    qapp.processEvents()
    assert not is_state(host)
    assert host.minimumSize() == host.maximumSize() == selection_size
    assert host.size() == selection_size

    assert host.open_application("meter-reading")
    qapp.processEvents()
    assert is_state(host)
    host.close()


def test_host_and_taskbar_use_integrated_application_icon(qapp) -> None:
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: QWidget(),
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )

    assert not host.windowIcon().isNull()
    assert not qapp.windowIcon().isNull()
    host.close()


def test_selection_tile_opens_with_enter_key(qapp, qtbot) -> None:
    selection = ApplicationSelectionWidget((("meter-reading", "検針"),))
    requested: list[str] = []
    selection.open_requested.connect(requested.append)

    qtbot.keyClick(selection.application_buttons["meter-reading"], Qt.Key.Key_Return)

    assert requested == ["meter-reading"]


def test_host_reports_prepare_failure_and_keeps_selection_available(qapp) -> None:
    errors: list[Exception] = []
    second_page = QWidget()

    def open_application(application_id: str) -> QWidget:
        if application_id == "meter-reading":
            raise RuntimeError("準備失敗")
        return second_page

    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("work-log-test", "テスト")),
        opener=open_application,
        on_selected=lambda _application_id: None,
        on_error=errors.append,
    )

    assert not host.open_application("meter-reading")
    assert host.current_application is None
    assert host._stack.currentWidget() is host.selection
    assert len(errors) == 1
    assert str(errors[0]) == "準備失敗"
    assert host.open_application("work-log-test")
    assert host.current_page is second_page
    host.close()


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (QMessageBox.StandardButton.Save, True),
        (QMessageBox.StandardButton.Discard, True),
        (QMessageBox.StandardButton.Cancel, False),
    ],
)
def test_unsaved_application_changes_require_save_discard_or_cancel(
    qapp,
    monkeypatch: pytest.MonkeyPatch,
    answer: QMessageBox.StandardButton,
    expected: bool,
) -> None:
    page = QWidget()
    save_calls: list[bool] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: answer)

    result = confirm_leave_application(
        page,
        has_unsaved_changes=lambda: True,
        save_changes=lambda: save_calls.append(True),
    )

    assert result is expected
    assert save_calls == ([True] if answer == QMessageBox.StandardButton.Save else [])


def test_failed_save_keeps_application_open_and_reports_the_error(
    qapp, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = QWidget()
    errors: list[Exception] = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args: QMessageBox.StandardButton.Save,
    )

    def fail_save() -> None:
        raise OSError("保存に失敗")

    host = ApplicationHostWindow(
        (("meter-reading", "検針"), ("work-log-test", "テスト")),
        opener=lambda _application_id: page,
        on_selected=lambda _application_id: None,
        on_error=errors.append,
        can_leave=lambda _application_id, current_page: confirm_leave_application(
            current_page,
            has_unsaved_changes=lambda: True,
            save_changes=fail_save,
        ),
    )
    assert host.open_application("meter-reading")

    assert not host.open_application("work-log-test")
    assert host.current_application == "meter-reading"
    assert host.current_page is page
    assert [str(error) for error in errors] == ["保存に失敗"]
    host.close()


def test_modal_dialog_blocks_application_switch(qapp) -> None:
    page = QWidget()
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: page,
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    assert host.open_application("meter-reading")
    dialog = QDialog(host)
    dialog.setModal(True)
    dialog.show()
    qapp.processEvents()

    assert QApplication.activeModalWidget() is dialog
    assert not host.return_to_selection()
    assert host.current_application == "meter-reading"

    dialog.close()
    assert host.return_to_selection()
    host.close()


def test_window_close_uses_application_leave_confirmation(qapp) -> None:
    page = QWidget()
    decisions = iter((False, True))
    errors: list[Exception] = []
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: page,
        on_selected=lambda _application_id: None,
        on_error=errors.append,
        can_leave=lambda _application_id, _page: next(decisions),
    )
    host.show()
    assert host.open_application("meter-reading")

    assert not host.close()
    assert host.isVisible()
    assert host.current_page is page
    assert errors == []

    assert host.close()
    assert not host.isVisible()
    assert errors == []


@pytest.mark.parametrize("application_open", [False, True])
def test_window_close_is_rejected_during_modal_dialog(qapp, application_open: bool) -> None:
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: QWidget(),
        on_selected=lambda _application_id: None,
        on_error=lambda error: pytest.fail(str(error)),
    )
    host.show()
    if application_open:
        assert host.open_application("meter-reading")
    dialog = QDialog(host)
    dialog.setModal(True)
    dialog.show()
    qapp.processEvents()

    assert not host.close()
    assert host.isVisible()
    assert host.current_application == ("meter-reading" if application_open else None)

    dialog.close()
    assert host.close()


def test_window_close_is_rejected_during_application_transition(qapp) -> None:
    close_results: list[bool] = []
    errors: list[Exception] = []
    host: ApplicationHostWindow

    def can_leave(_application_id: str, _page: QWidget) -> bool:
        close_results.append(host.close())
        return False

    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: QWidget(),
        on_selected=lambda _application_id: None,
        on_error=errors.append,
        can_leave=can_leave,
    )
    assert host.open_application("meter-reading")

    assert not host.return_to_selection()
    assert close_results == [False]
    assert host.current_application == "meter-reading"
    assert errors == []
    host.close_without_confirmation()


def test_window_close_reports_leave_confirmation_errors_and_stays_open(qapp) -> None:
    errors: list[Exception] = []
    host = ApplicationHostWindow(
        (("meter-reading", "検針"),),
        opener=lambda _application_id: QWidget(),
        on_selected=lambda _application_id: None,
        on_error=errors.append,
        can_leave=lambda _application_id, _page: _raise_leave_error(),
    )
    assert host.open_application("meter-reading")
    host.show()

    assert not host.close()
    assert host.isVisible()
    assert len(errors) == 1
    assert isinstance(errors[0], OSError)
    host.close_without_confirmation()


def _raise_leave_error() -> bool:
    raise OSError("終了確認に失敗")
