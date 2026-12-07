from __future__ import annotations

import codecs
import re
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from email.message import Message
from http.client import HTTPMessage
from importlib.metadata import version
from threading import Event
from typing import IO, Protocol
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    Request,
    build_opener,
)

from work_log_mini.core.errors import WeatherFetchError
from work_log_mini.core.jma_daily_parser import (
    JmaDailyPage,
    WeatherField,
    parse_jma_daily_page,
)
from work_log_mini.core.jma_station_url import (
    JMA_HOST,
    JmaStationReference,
    build_jma_daily_url,
)

REQUEST_TIMEOUT_SECONDS = 20
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MIN_REQUEST_INTERVAL_SECONDS = 3.0
RETRY_DELAYS_SECONDS = (5.0, 10.0)
_USER_AGENT_PRODUCT = "building-manager-mini"
_CHARSET_PATTERN = re.compile(
    r"""<meta\b[^>]*\bcharset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""",
    re.IGNORECASE,
)


class JmaFetchError(WeatherFetchError):
    """気象庁の日別値ページを取得できない、または安全に解釈できない。"""


class JmaResponse(Protocol):
    headers: Message

    @property
    def status(self) -> int | None: ...

    def read(self, size: int = -1) -> bytes: ...

    def geturl(self) -> str: ...

    def close(self) -> None: ...


JmaOpener = Callable[[Request, float], JmaResponse]
Clock = Callable[[], float]
Wait = Callable[[float], None]


class JmaRequestGate:
    """アプリ全体の要求を直列化し、開始間隔を保つ。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self._last_started: float | None = None

    @contextmanager
    def acquire(self, cancel_event: Event | None = None) -> Generator[None]:
        if cancel_event is None:
            self.lock.acquire()
        else:
            while True:
                if cancel_event.is_set():
                    raise JmaFetchError("気象庁への取得を取り消しました。")
                if self.lock.acquire(timeout=0.1):
                    break
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise JmaFetchError("気象庁への取得を取り消しました。")
            yield
        finally:
            self.lock.release()

    def wait_for_start(self, clock: Clock, wait: Wait, cancel_event: Event | None = None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise JmaFetchError("気象庁への取得を取り消しました。")
        if self._last_started is not None:
            remaining = MIN_REQUEST_INTERVAL_SECONDS - (clock() - self._last_started)
            if remaining > 0:
                if cancel_event is not None:
                    if cancel_event.wait(remaining):
                        raise JmaFetchError("気象庁への取得を取り消しました。")
                else:
                    wait(remaining)
        if cancel_event is not None and cancel_event.is_set():
            raise JmaFetchError("気象庁への取得を取り消しました。")
        self._last_started = clock()


_DEFAULT_REQUEST_GATE = JmaRequestGate()


class _JmaRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        try:
            parsed = urlsplit(newurl)
            allowed = (
                parsed.scheme == "https"
                and parsed.hostname == JMA_HOST
                and parsed.port in (None, 443)
                and parsed.username is None
                and parsed.password is None
            )
        except ValueError:
            allowed = False
        if not allowed:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_opener() -> OpenerDirector:
    return build_opener(_JmaRedirectHandler())


def _default_user_agent_version() -> str:
    return version("building-manager-mini")


def _validate_response_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == JMA_HOST
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
        )
    except ValueError:
        return False


def _response_encoding(headers: Message, body: bytes) -> str | None:
    encoding = headers.get_content_charset()
    if encoding is None:
        match = _CHARSET_PATTERN.search(body[:4096].decode("ascii", errors="ignore"))
        encoding = match.group(1) if match is not None else None
    if encoding is None:
        return None
    try:
        return codecs.lookup(encoding).name
    except LookupError as error:
        raise JmaFetchError(f"対応していない文字コードです: {encoding}") from error


class JmaDailyClient:
    def __init__(
        self,
        *,
        opener: JmaOpener | None = None,
        app_version: str | None = None,
        clock: Clock = time.monotonic,
        wait: Wait = time.sleep,
        request_gate: JmaRequestGate | None = None,
    ) -> None:
        self._opener = opener if opener is not None else self._make_default_open()
        self._app_version = (
            app_version if app_version is not None else _default_user_agent_version()
        )
        if not self._app_version.strip():
            raise ValueError("アプリ版数を指定してください。")
        self._clock = clock
        self._wait = wait
        self._request_gate = request_gate or _DEFAULT_REQUEST_GATE

    @staticmethod
    def _make_default_open() -> JmaOpener:
        opener = _default_opener()

        def open_request(request: Request, timeout: float) -> JmaResponse:
            return opener.open(request, timeout=timeout)

        return open_request

    def fetch_daily_page(
        self,
        station: JmaStationReference,
        year: int,
        month: int,
        *,
        expected_station_name: str | None = None,
        expected_observed_fields: tuple[WeatherField, ...] = (),
        cancel_event: Event | None = None,
    ) -> JmaDailyPage:
        """指定地点・年月の日別値ページを取得して解析する。"""
        url = build_jma_daily_url(station, year, month)
        request = Request(
            url,
            headers={
                "User-Agent": (f"{_USER_AGENT_PRODUCT}/{self._app_version} (work-log weather)")
            },
            method="GET",
        )
        with self._request_gate.acquire(cancel_event):
            for retry_index in range(len(RETRY_DELAYS_SECONDS) + 1):
                self._request_gate.wait_for_start(self._clock, self._wait, cancel_event)
                try:
                    body, encoding = self._get_response(request)
                    if cancel_event is not None and cancel_event.is_set():
                        raise JmaFetchError("気象庁への取得を取り消しました。")
                    return parse_jma_daily_page(
                        body,
                        station_kind=station.station_kind,
                        year=year,
                        month=month,
                        expected_station_name=expected_station_name,
                        expected_observed_fields=expected_observed_fields,
                        encoding=encoding,
                    )
                except HTTPError as error:
                    error.close()
                    if 500 <= error.code <= 599 and retry_index < len(RETRY_DELAYS_SECONDS):
                        self._wait_before_retry(RETRY_DELAYS_SECONDS[retry_index], cancel_event)
                        continue
                    raise JmaFetchError(f"気象庁から HTTP {error.code} が返されました。") from error
                except OSError as error:
                    if retry_index < len(RETRY_DELAYS_SECONDS):
                        self._wait_before_retry(RETRY_DELAYS_SECONDS[retry_index], cancel_event)
                        continue
                    raise JmaFetchError("気象庁の日別値ページへ接続できませんでした。") from error
        raise AssertionError("再試行ループが不正に終了しました。")

    def _wait_before_retry(self, delay: float, cancel_event: Event | None) -> None:
        if cancel_event is None:
            self._wait(delay)
        elif cancel_event.wait(delay):
            raise JmaFetchError("気象庁への取得を取り消しました。")

    def _get_response(self, request: Request) -> tuple[bytes, str | None]:
        response = self._opener(request, REQUEST_TIMEOUT_SECONDS)

        try:
            if not _validate_response_url(response.geturl()):
                raise JmaFetchError("HTTPS の指定ホスト以外からの応答を拒否しました。")
            status = response.status
            if status is not None and not 200 <= status < 300:
                if 500 <= status <= 599:
                    raise HTTPError(
                        request.full_url,
                        status,
                        "server error",
                        response.headers,
                        None,
                    )
                raise JmaFetchError(f"気象庁から HTTP {status} が返されました。")
            body = response.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise JmaFetchError("気象庁の応答サイズが上限を超えています。")
            encoding = _response_encoding(response.headers, body)
            return body, encoding
        finally:
            response.close()


__all__ = [
    "JmaDailyClient",
    "JmaFetchError",
    "JmaRequestGate",
]
