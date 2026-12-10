from __future__ import annotations

import unicodedata
from datetime import datetime

from building_manager_mini.core.sender_address import normalize_sender_address

_PLACEHOLDERS = frozenset({"クライアント名", "業務日", "添付ファイル名"})


def validate_address(address: str) -> None:
    if not address or normalize_sender_address(address) != address:
        raise ValueError("メールアドレスの形式が不正です。")


def validate_display_name(name: str) -> None:
    if len(name) > 100 or any(
        char in "\u2028\u2029" or unicodedata.category(char) == "Cc" for char in name
    ):
        raise ValueError("宛先の表示名が不正です。")


def validate_utc(value: str) -> None:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError as error:
        raise ValueError("日時が UTC 形式ではありません。") from error
    if parsed.strftime("%Y-%m-%d %H:%M:%S") != value:
        raise ValueError("日時が UTC 形式ではありません。")


def validate_message(subject: str, body: str) -> None:
    if (
        len(subject) > 250
        or any(c in "'\",\u2028\u2029" or unicodedata.category(c) == "Cc" for c in subject)
        or any(c in "\u2028\u2029" or (unicodedata.category(c) == "Cc" and c != "\n") for c in body)
    ):
        raise ValueError("件名または本文が不正です。")


def validate_template(value: str, *, subject: bool) -> None:
    limit = 200 if subject else 10000
    if len(value) > limit:
        raise ValueError("メールテンプレートが長すぎます。")
    for char in value:
        if (
            char in "\u2028\u2029"
            or (unicodedata.category(char) == "Cc" and (subject or char != "\n"))
            or (subject and char in "'\",")
        ):
            raise ValueError("メールテンプレートに使用できない文字があります。")
    index = 0
    while index < len(value):
        if value[index] == "}":
            raise ValueError("メールテンプレートの差込項目が不正です。")
        if value[index] == "{":
            end = value.find("}", index + 1)
            if end < 0 or value[index + 1 : end] not in _PLACEHOLDERS:
                raise ValueError("メールテンプレートの差込項目が不正です。")
            index = end
        index += 1
