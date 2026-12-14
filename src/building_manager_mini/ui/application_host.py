from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import ExitStack
from typing import TypeGuard

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QAction, QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QToolBar,
    QWidget,
)
from shiboken6 import delete as delete_qobject

from building_manager_mini.core.application_contracts import bundled_icon_path
from building_manager_mini.ui.application_selection import (
    ApplicationChoice,
    ApplicationSelectionWidget,
)

type ApplicationOpener = Callable[[str], QWidget]
type ApplicationSelectionHandler = Callable[[str], None]
type ApplicationErrorHandler = Callable[[Exception], None]
type ApplicationLeaveHandler = Callable[[str, QWidget], bool]

_QWIDGETSIZE_MAX = 16777215
_DEFAULT_APPLICATION_SIZE = QSize(1100, 720)
_EXPANDED_STATES = Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen


def _is_qapplication(application: object) -> TypeGuard[QApplication]:
    return isinstance(application, QApplication)


def create_qapplication() -> QApplication:
    return QApplication([])


def initialize_qapplication(
    resources: ExitStack,
    application_factory: Callable[[], object],
) -> QApplication:
    application = QApplication.instance()
    if application is None:
        application = application_factory()
        if not isinstance(application, QApplication) or QApplication.instance() is not application:
            raise RuntimeError("QApplication ファクトリがアプリケーションを作成しませんでした")

        application_ref = [application]

        def release_application() -> None:
            created_application = application_ref.pop()
            created_application.quit()
            delete_qobject(created_application)

        resources.callback(release_application)
    elif not _is_qapplication(application):
        raise RuntimeError("QApplication 以外のアプリケーションが既に存在します")
    return application


def _allow_leave(_application_id: str, _page: QWidget) -> bool:
    return True


def confirm_leave_application(
    parent: QWidget,
    *,
    has_unsaved_changes: Callable[[], bool],
    save_changes: Callable[[], None],
) -> bool:
    if not has_unsaved_changes():
        return True
    answer = QMessageBox.question(
        parent,
        "未保存の変更",
        "変更を保存しますか？\n「破棄」を選ぶと編集内容は失われます。",
        QMessageBox.StandardButton.Save
        | QMessageBox.StandardButton.Discard
        | QMessageBox.StandardButton.Cancel,
        QMessageBox.StandardButton.Cancel,
    )
    if answer == QMessageBox.StandardButton.Save:
        save_changes()
        return True
    return answer == QMessageBox.StandardButton.Discard


class ApplicationHostWindow(QMainWindow):
    common_settings_requested = Signal()

    def __init__(
        self,
        applications: Sequence[ApplicationChoice],
        *,
        opener: ApplicationOpener,
        on_selected: ApplicationSelectionHandler,
        on_error: ApplicationErrorHandler,
        can_leave: ApplicationLeaveHandler | None = None,
        last_application: str | None = None,
    ) -> None:
        super().__init__()
        self._opener = opener
        self._on_selected = on_selected
        self._on_error = on_error
        self._can_leave: ApplicationLeaveHandler = can_leave or _allow_leave
        self._pages: dict[str, QWidget] = {}
        self._current_application: str | None = None
        self._transition_in_progress = False
        self._close_without_confirmation = False

        self.setWindowTitle("建物管理 mini")
        application_icon = QIcon(str(bundled_icon_path("building-manager-mini.ico")))
        if application_icon.isNull():
            raise FileNotFoundError("統合アプリのアイコンを読み込めません。")
        self.setWindowIcon(application_icon)
        application = QApplication.instance()
        if not isinstance(application, QApplication):
            raise RuntimeError("アプリケーションのアイコンを設定できません。")
        application.setWindowIcon(application_icon)
        self._stack = QStackedWidget(self)
        self.selection = ApplicationSelectionWidget(
            applications,
            last_application=last_application,
        )
        self._stack.addWidget(self.selection)
        self.setCentralWidget(self._stack)
        self.selection.open_requested.connect(self._open_requested_application)
        self.selection.common_settings_requested.connect(self.common_settings_requested.emit)
        self._selection_size = self.selection.sizeHint()
        self._application_geometry: QRect | None = None
        self._application_state = Qt.WindowState.WindowNoState
        self._apply_selection_window()

        self.switch_action = QAction("アプリ選択に戻る", self)
        self.switch_action.setVisible(False)
        self.switch_action.triggered.connect(self.return_to_selection)
        toolbar = QToolBar("アプリ", self)
        toolbar.setMovable(False)
        toolbar.addAction(self.switch_action)
        self.addToolBar(toolbar)
        toolbar.setVisible(False)
        self._switch_toolbar = toolbar
        self.switch_action.setShortcut("Ctrl+Shift+A")

    @property
    def current_application(self) -> str | None:
        return self._current_application

    @property
    def current_page(self) -> QWidget | None:
        if self._current_application is None:
            return None
        return self._pages[self._current_application]

    def close_without_confirmation(self) -> bool:
        self._close_without_confirmation = True
        try:
            return self.close()
        finally:
            self._close_without_confirmation = False

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._close_without_confirmation:
            event.accept()
            return
        if self._transition_in_progress or QApplication.activeModalWidget() is not None:
            event.ignore()
            return
        if self._current_application is None:
            event.accept()
            return
        try:
            can_leave = self._can_leave(
                self._current_application,
                self._pages[self._current_application],
            )
        except Exception as error:
            event.ignore()
            self._on_error(error)
            return
        if can_leave:
            event.accept()
        else:
            event.ignore()

    def open_application(self, application_id: str) -> bool:
        if (
            self._current_application is not None
            and self._current_application != application_id
            and not self.return_to_selection()
        ):
            return False
        self.selection.set_selected_application(application_id)
        self._open_requested_application(application_id)
        return self._current_application == application_id

    def return_to_selection(self) -> bool:
        application_id = self._current_application
        if application_id is None or self._transition_in_progress:
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        page = self._pages[application_id]
        self._transition_in_progress = True
        try:
            can_leave = self._can_leave(application_id, page)
        except Exception as error:
            self._on_error(error)
            return False
        finally:
            self._transition_in_progress = False
        if not can_leave:
            return False
        self._current_application = None
        self._stack.setCurrentWidget(self.selection)
        self.switch_action.setVisible(False)
        self._switch_toolbar.setVisible(False)
        self._apply_selection_window(remember_application_window=True)
        return True

    def _apply_selection_window(self, *, remember_application_window: bool = False) -> None:
        if remember_application_window:
            self._application_state = self.windowState() & _EXPANDED_STATES
            self._application_geometry = self.normalGeometry()
        self.setWindowState(self.windowState() & ~_EXPANDED_STATES)
        self.setFixedSize(self._selection_size)
        if remember_application_window:
            self._center_on_screen()

    def _apply_application_window(self, page: QWidget) -> None:
        self.setMinimumSize(0, 0)
        self.setMaximumSize(_QWIDGETSIZE_MAX, _QWIDGETSIZE_MAX)
        if self._application_geometry is None:
            size = page.sizeHint().expandedTo(_DEFAULT_APPLICATION_SIZE)
            size = size.boundedTo(self.screen().availableGeometry().size())
            self.resize(size)
            self._center_on_screen()
        else:
            self.setGeometry(self._application_geometry)
        if self._application_state:
            self.setWindowState(self.windowState() | self._application_state)

    def _center_on_screen(self) -> None:
        frame = self.frameGeometry()
        frame.moveCenter(self.screen().availableGeometry().center())
        self.move(frame.topLeft())

    def _open_requested_application(self, application_id: str) -> None:
        if self._transition_in_progress:
            return
        self._transition_in_progress = True
        try:
            self._on_selected(application_id)
            page = self._opener(application_id)
            existing_page = self._pages.get(application_id)
            if existing_page is not None and existing_page is not page:
                raise RuntimeError(f"アプリ画面が再利用されませんでした: {application_id}")
            if existing_page is None:
                self._pages[application_id] = page
                self._stack.addWidget(page)
            self._current_application = application_id
            self._stack.setCurrentWidget(page)
            self._apply_application_window(page)
            page.show()
            self.switch_action.setVisible(True)
            self._switch_toolbar.setVisible(True)
        except Exception as error:
            self._on_error(error)
        finally:
            self._transition_in_progress = False
