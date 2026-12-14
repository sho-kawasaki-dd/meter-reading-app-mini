"""シフト管理の画面。"""

from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import QDialog, QScrollArea, QVBoxLayout, QWidget


class ScrollableDialog(QDialog):
    def showEvent(self, event: QShowEvent) -> None:  # noqa: N802
        super().showEvent(event)
        screen = self.screen()
        if screen is None:
            raise RuntimeError("ダイアログを表示する画面がありません。")
        available = screen.availableGeometry()
        frame = self.frameGeometry()
        self.resize(
            min(self.width(), max(1, available.width() - (frame.width() - self.width()))),
            min(self.height(), max(1, available.height() - (frame.height() - self.height()))),
        )
        frame = self.frameGeometry()
        self.move(
            max(available.left(), min(frame.left(), available.right() - frame.width() + 1)),
            max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1)),
        )


def scroll_area(content: QWidget) -> QScrollArea:
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(content)
    return area


def scrollable_layout(window: QWidget) -> QVBoxLayout:
    content = QWidget()
    layout = QVBoxLayout(content)
    outer = QVBoxLayout(window)
    outer.addWidget(scroll_area(content))
    return layout


def scroll_page(page: QWidget) -> None:
    layout = page.layout()
    if layout is None:
        raise RuntimeError("スクロール対象のレイアウトがありません。")
    content = QWidget()
    content.setLayout(layout)
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addWidget(scroll_area(content))
