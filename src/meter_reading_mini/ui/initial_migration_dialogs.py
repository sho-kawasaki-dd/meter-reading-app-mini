from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QMessageBox


def confirm_legacy_copy(source_path: Path) -> bool:
    """旧保存先の DB を複製して移行する前に、利用者の確認を得る。"""
    answer = QMessageBox.question(
        None,
        "旧データの移行",
        "旧保存先の検針 DB を新しい保存先へ複製し、新形式 (検針 DB・共通設定 DB) へ移行します。\n"
        "旧 DB と旧バックアップは変更しません。"
        "移行後に旧版へ入力した内容は、このアプリへ反映されません。\n\n"
        f"旧 DB: {source_path}\n\n移行しますか？",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def notify_migration_completed(
    legacy_source_path: Path | None, automatic_backup_path: Path | None
) -> None:
    """初回移行の完了と、保全先・旧 DB の扱いを通知する。"""
    if legacy_source_path is not None:
        text = (
            "旧保存先の検針 DB を新形式へ移行しました。\n"
            f"旧 DB と旧バックアップは変更していません: {legacy_source_path}\n"
            "以後、旧版へ入力した内容はこのアプリへ反映されません。"
        )
    else:
        text = "検針 DB を新形式へ移行し、共通設定 DB を作成しました。"
        if automatic_backup_path is not None:
            text += f"\n移行前の検針 DB を次の場所へ保全しています:\n{automatic_backup_path}"
        text += "\n以後、移行前の旧版へ入力した内容はこのアプリへ反映されません。"
    QMessageBox.information(None, "初回移行が完了しました", text)
