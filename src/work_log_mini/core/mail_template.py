from __future__ import annotations

import unicodedata
from datetime import date

from work_log_mini.core.mail_contracts import MailTemplateResult
from work_log_mini.core.mail_validation import validate_template

DEFAULT_SUBJECT_TEMPLATE = "【業務日誌】{クライアント名} {業務日}"
DEFAULT_BODY_TEMPLATE = "{クライアント名} 御中\n\n{業務日}の業務日誌を添付いたします。"

_SUBJECT_REPLACEMENTS = str.maketrans({"'": "’", '"': "”", ",": "，"})


def normalize_template(value: str, *, subject: bool) -> tuple[str, bool]:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    replaced = False
    if subject and "," in normalized:
        normalized = normalized.replace(",", "，")
        replaced = True
    validate_template(normalized, subject=subject)
    return normalized, replaced


def render_template(
    subject_template: str,
    body_template: str,
    *,
    client_name: str,
    business_date: date,
    attachment_name: str,
) -> MailTemplateResult:
    validate_template(subject_template, subject=True)
    validate_template(body_template, subject=False)
    values = {
        "クライアント名": client_name,
        "業務日": business_date.strftime("%Y年%m月%d日"),
        "添付ファイル名": attachment_name,
    }
    subject, subject_replaced = _substitute(subject_template, values, subject=True)
    body, _ = _substitute(body_template, values, subject=False)
    if len(subject) > 250:
        raise ValueError("差込後の件名が長すぎます。")
    return MailTemplateResult(subject, body, subject_replaced)


def _substitute(template: str, values: dict[str, str], *, subject: bool) -> tuple[str, bool]:
    result: list[str] = []
    replaced = False
    index = 0
    while index < len(template):
        if template[index] != "{":
            result.append(template[index])
            index += 1
            continue
        end = template.find("}", index + 1)
        name = template[index + 1 : end]
        value = values[name]
        if subject:
            sanitized = value.translate(_SUBJECT_REPLACEMENTS)
            replaced = replaced or sanitized != value
            value = sanitized
        safe_value = "".join(
            " " if char in "\u2028\u2029" or unicodedata.category(char) == "Cc" else char
            for char in value
        )
        replaced = replaced or (subject and safe_value != value)
        result.append(safe_value)
        index = end + 1
    return "".join(result), replaced
