from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class ShiftMainWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("シフト管理")
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("シフト管理は準備中です。"))
