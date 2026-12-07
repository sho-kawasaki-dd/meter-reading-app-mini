from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import parse_qsl, urlencode, urlsplit

JMA_HOST = "www.data.jma.go.jp"
JMA_VIEW_PATH = "/stats/etrn/view/"
_PAGE_PATTERN = re.compile(r"(?P<kind>[a-z0-9]+)_(?P<station_kind>s1|a1)\.php\Z")
_ALLOWED_QUERY_KEYS = {"prec_no", "block_no", "year", "month", "day", "view"}


class JmaStationUrlError(ValueError):
    """URL が気象庁の観測地点ページとして不正。"""


class JmaStationKind(StrEnum):
    OBSERVATORY = "s1"
    AMEDAS = "a1"


@dataclass(frozen=True, slots=True)
class JmaStationReference:
    station_kind: JmaStationKind
    prec_no: str
    block_no: str

    def __post_init__(self) -> None:
        if re.fullmatch(r"[0-9]{2}", self.prec_no) is None:
            raise ValueError("府県番号 prec_no は 2 桁の数字で指定してください。")
        if re.fullmatch(r"[0-9]{4,5}", self.block_no) is None:
            raise ValueError("地点番号 block_no は 4〜5 桁の数字で指定してください。")


def parse_jma_station_url(url: str) -> JmaStationReference:
    """気象庁の地点ページ URL から地点識別子だけを読み取る。"""
    try:
        parsed = urlsplit(url)
    except ValueError as error:
        raise JmaStationUrlError("URL の形式が不正です。") from error

    if parsed.scheme != "https":
        raise JmaStationUrlError("HTTPS の URL を指定してください。")
    if parsed.netloc != JMA_HOST or parsed.username is not None or parsed.password is not None:
        raise JmaStationUrlError("気象庁の指定ホスト以外は使用できません。")
    if parsed.fragment:
        raise JmaStationUrlError("URL にフラグメントを含めることはできません。")

    path = parsed.path
    if not path.startswith(JMA_VIEW_PATH):
        raise JmaStationUrlError("気象庁の観測データページ URL を指定してください。")
    match = _PAGE_PATTERN.fullmatch(path[len(JMA_VIEW_PATH) :])
    if match is None:
        raise JmaStationUrlError("地点種別が判別できる観測データページ URL を指定してください。")

    query = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=False)
    names = [name for name, _ in query]
    if len(names) != len(set(names)):
        raise JmaStationUrlError("URL のクエリ項目が重複しています。")
    if any(name not in _ALLOWED_QUERY_KEYS for name in names):
        raise JmaStationUrlError("URL に許可されていないクエリ項目が含まれています。")

    parameters = dict(query)
    prec_no = parameters.get("prec_no", "")
    block_no = parameters.get("block_no", "")
    if re.fullmatch(r"[0-9]{2}", prec_no) is None:
        raise JmaStationUrlError("府県番号 prec_no は 2 桁の数字で指定してください。")
    if re.fullmatch(r"[0-9]{4,5}", block_no) is None:
        raise JmaStationUrlError("地点番号 block_no は 4〜5 桁の数字で指定してください。")

    return JmaStationReference(
        station_kind=JmaStationKind(match.group("station_kind")),
        prec_no=prec_no,
        block_no=block_no,
    )


def build_jma_daily_url(station: JmaStationReference, year: int, month: int) -> str:
    """地点情報から気象庁の日別値ページ URL を正規形で組み立てる。"""
    if not 1 <= year <= 9999:
        raise ValueError("年は 1〜9999 の範囲で指定してください。")
    if not 1 <= month <= 12:
        raise ValueError("月は 1〜12 の範囲で指定してください。")

    query = urlencode(
        (
            ("prec_no", station.prec_no),
            ("block_no", station.block_no),
            ("year", year),
            ("month", month),
            ("day", ""),
            ("view", ""),
        )
    )
    return f"https://{JMA_HOST}{JMA_VIEW_PATH}daily_{station.station_kind.value}.php?{query}"
