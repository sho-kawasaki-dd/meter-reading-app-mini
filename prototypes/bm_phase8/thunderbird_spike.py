"""隔離した架空プロファイルで Thunderbird の作成画面を調べる試作。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

MARKER = "bm-phase8-isolated-spike"
ADDRESSES = {
    "to": "to1@example.invalid,to2@example.invalid",
    "cc": "cc1@example.invalid,cc2@example.invalid",
    "bcc": "bcc1@example.invalid,bcc2@example.invalid",
}
RECIPIENT_LENGTHS = {
    "recipients-29999": 29999,
    "recipients-30000": 30000,
    "recipients-32767": 32767,
    "recipients-32768": 32768,
}


def prepare(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=False)
    (root / ".bm-phase8-spike").write_text(MARKER, encoding="utf-8")
    (root / "portable").mkdir()
    for name in ("profile-a", "profile-b"):
        profile = root / name
        profile.mkdir()
        prefs = {
            "mail.accountmanager.accounts": "account1",
            "mail.accountmanager.defaultaccount": "account1",
            "mail.account.account1.server": "server1",
            "mail.account.account1.identities": "id1,id2",
            "mail.identity.id1.useremail": "sender@example.invalid",
            "mail.identity.id1.fullName": "架空担当者1",
            "mail.identity.id1.smtpServer": "smtp1",
            "mail.identity.id2.useremail": "second@example.invalid",
            "mail.identity.id2.fullName": "架空担当者2",
            "mail.identity.id2.smtpServer": "smtp1",
            "mail.server.server1.type": "imap",
            "mail.server.server1.hostname": "127.0.0.1",
            "mail.server.server1.port": 1,
            "mail.server.server1.userName": "dummy",
            "mail.server.server1.name": name,
            "mail.server.server1.login_at_startup": False,
            "mail.server.server1.check_new_mail": False,
            "mail.smtpservers": "smtp1",
            "mail.smtp.defaultserver": "smtp1",
            "mail.smtpserver.smtp1.hostname": "127.0.0.1",
            "mail.smtpserver.smtp1.port": 1,
            "mail.smtpserver.smtp1.username": "dummy",
            "app.update.auto": False,
        }
        lines = [
            f"user_pref({json.dumps(key)}, {json.dumps(value, ensure_ascii=False)});"
            for key, value in prefs.items()
        ]
        (profile / "prefs.js").write_text("\n".join(lines) + "\n", encoding="utf-8")
    samples = root / "空白 日本語,'百分率%#"
    samples.mkdir()
    (samples / "添付 日本語,'百分率%#.txt").write_text(
        "架空の添付ファイルです。\n", encoding="utf-8"
    )
    (samples / "body-utf8.txt").write_text("日本語本文\n2行目です。\n", encoding="utf-8")
    (samples / "body-bom.txt").write_text("日本語本文\n2行目です。\n", encoding="utf-8-sig")
    (samples / "body-long.txt").write_text("あ" * 10000, encoding="utf-8")
    (root / "body-simple.txt").write_text("日本語本文\n2行目です。\n", encoding="utf-8")


def compose_argument(root: Path, case: str) -> str:
    samples = root / "空白 日本語,'百分率%#"
    attachment = (samples / "添付 日本語,'百分率%#.txt").as_uri()
    fields = {
        **ADDRESSES,
        "from": "sender@example.invalid",
        "subject": "【業務日誌】日本語 ’ ” ，",
        "attachment": attachment,
    }
    if case == "from-case":
        fields["from"] = "SENDER@EXAMPLE.INVALID"
    elif case == "from-missing":
        fields["from"] = "missing@example.invalid"
    elif case == "from-second":
        fields["from"] = "second@example.invalid"
    elif case == "subject-250":
        fields["subject"] = "あ" * 250
    elif case == "subject-250-mixed":
        fields["subject"] += "あ" * (250 - len(fields["subject"]))
    elif case == "attachment-pdf":
        pdf = samples / "添付 日本語,'百分率%#.pdf"
        if not pdf.is_file():
            raise FileNotFoundError("試作専用の PDF 添付がありません")
        fields["attachment"] = pdf.as_uri()
    elif case in ("body-utf8", "body-bom", "body-long"):
        fields["message"] = (samples / f"{case}.txt").as_uri()
    elif case in ("body-special-path", "body-special-path-text"):
        fields["message"] = str(samples / "body-utf8.txt")
        if case.endswith("-text"):
            fields["format"] = "2"
    elif case in (
        "body-simple-url",
        "body-simple-path",
        "body-simple-url-text",
        "body-simple-path-text",
    ):
        body = root / "body-simple.txt"
        fields["message"] = str(body) if "path" in case else body.as_uri()
        if case.endswith("-text"):
            fields["format"] = "2"
    elif case == "subject-delimiters":
        fields["subject"] = "先頭' ,cc='extra@example.invalid"
    return ",".join(f"{key}='{value}'" for key, value in fields.items())


def validate_root(root: Path, profile_name: str, executable: Path) -> Path:
    root = root.resolve(strict=True)
    if (root / ".bm-phase8-spike").read_text(encoding="utf-8") != MARKER:
        raise ValueError("試作専用フォルダーではありません")
    if profile_name not in ("profile-a", "profile-b"):
        raise ValueError("試作専用プロファイルではありません")
    profile = (root / profile_name).resolve(strict=True)
    if profile.parent != root or not (profile / "prefs.js").is_file():
        raise ValueError("試作専用プロファイルを確認できません")
    exe = executable.resolve(strict=True)
    if exe.name.lower() != "thunderbird.exe" or not exe.is_file():
        raise ValueError("実体の thunderbird.exe を指定してください")
    portable = (root / "portable").resolve(strict=True)
    if portable.parent != root or not exe.is_relative_to(portable):
        raise ValueError("試作フォルダー内のポータブル版だけを指定してください")
    return profile


def command_line_length(args: list[str]) -> int:
    return len(subprocess.list2cmdline(args).encode("utf-16-le")) // 2 + 1


def with_long_recipients(args: list[str], target: int) -> tuple[list[str], int]:
    args = args.copy()
    original = f"to='{ADDRESSES['to']}'"
    if args[-1].count(original) != 1:
        raise ValueError("試作の To 欄を特定できません")
    args[-1] = args[-1].replace(original, "to=''", 1)
    remaining = target - command_line_length(args)
    recipients: list[str] = []
    while True:
        address = f"t{len(recipients):04d}@example.invalid"
        size = len(address) + bool(recipients)
        if remaining < size:
            break
        recipients.append(address)
        remaining -= size
    if not recipients:
        raise ValueError("コマンドライン長が短すぎます")
    local, domain = recipients[0].split("@", 1)
    recipients[0] = f"{local}{'x' * remaining}@{domain}"
    args[-1] = args[-1].replace("to=''", f"to='{','.join(recipients)}'", 1)
    if command_line_length(args) != target:
        raise ValueError("コマンドライン長を指定値にできません")
    return args, len(recipients)


def launch(
    root: Path,
    executable: Path,
    profile_name: str,
    case: str,
    no_remote: bool,
    wait: float,
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("この試作の起動は Windows 専用です")
    root = root.resolve(strict=True)
    profile = validate_root(root, profile_name, executable)
    args = [str(executable.resolve(strict=True))]
    if no_remote:
        args.append("-no-remote")
    args.extend(["-profile", str(profile), "-compose", compose_argument(root, case)])
    print(f"ケース: {case} / プロファイル: {profile_name} / -no-remote: {no_remote}")
    if case in RECIPIENT_LENGTHS:
        args, count = with_long_recipients(args, RECIPIENT_LENGTHS[case])
        print(f"架空の To 宛先数: {count}")
    length = command_line_length(args)
    print(f"Windows コマンドライン長 (UTF-16、終端込み): {length}")
    start = time.monotonic()
    process = subprocess.Popen(args, shell=False)
    try:
        code = process.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        print(f"{time.monotonic() - start:.3f} 秒経過: ランチャーは実行中")
    else:
        print(f"{time.monotonic() - start:.3f} 秒で終了: 終了コード {code}")
    print("起動要求のみです。作成画面の表示や送信成功は保証しません。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("root", type=Path)
    launch_parser = commands.add_parser("launch")
    launch_parser.add_argument("root", type=Path)
    launch_parser.add_argument("executable", type=Path)
    launch_parser.add_argument("--profile", choices=("profile-a", "profile-b"), default="profile-a")
    launch_parser.add_argument(
        "--case",
        choices=(
            "baseline",
            "from-case",
            "from-missing",
            "from-second",
            "subject-250",
            "subject-250-mixed",
            "attachment-pdf",
            "recipients-29999",
            "recipients-30000",
            "recipients-32767",
            "recipients-32768",
            "body-utf8",
            "body-bom",
            "body-long",
            "body-simple-url",
            "body-simple-path",
            "body-simple-url-text",
            "body-simple-path-text",
            "body-special-path",
            "body-special-path-text",
            "subject-delimiters",
        ),
        default="baseline",
    )
    launch_parser.add_argument("--no-remote", action="store_true")
    launch_parser.add_argument("--wait", type=float, default=5.0)
    launch_parser.add_argument("--confirm-isolated", action="store_true")
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.root)
        print(f"試作フォルダーを作成しました: {args.root}")
    else:
        if not args.confirm_isolated:
            parser.error(
                "隔離・通常の Thunderbird の終了を確認し --confirm-isolated を指定してください"
            )
        if not 0 < args.wait <= 60:
            parser.error("--wait は 0 秒超 60 秒以下にしてください")
        launch(args.root, args.executable, args.profile, args.case, args.no_remote, args.wait)


if __name__ == "__main__":
    main()
