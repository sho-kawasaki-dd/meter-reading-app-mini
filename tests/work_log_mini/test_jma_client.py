from __future__ import annotations

import socket
import threading
from collections.abc import Callable
from email.message import Message
from http.client import HTTPMessage
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

import pytest

from work_log_mini.core.jma_daily_parser import JmaDailyPageError, WeatherField
from work_log_mini.core.jma_station_url import JmaStationKind, JmaStationReference
from work_log_mini.weather_fetch.jma_client import (
    MAX_RESPONSE_BYTES,
    MIN_REQUEST_INTERVAL_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    JmaDailyClient,
    JmaFetchError,
    JmaRequestGate,
    _JmaRedirectHandler,
)

FIXTURES = Path(__file__).parent / "fixtures" / "jma"
KYOTO_HTML = (FIXTURES / "kyoto_2026-11.html").read_bytes()
KYOTO = JmaStationReference(JmaStationKind.OBSERVATORY, "26", "47759")


class FakeResponse:
    def __init__(
        self,
        body: bytes = KYOTO_HTML,
        *,
        url: str = "https://www.data.jma.go.jp/stats/etrn/view/daily_s1.php",
        status: int = 200,
        content_type: str = "text/html; charset=utf-8",
    ) -> None:
        self.body = body
        self.url = url
        self.status = status
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.read_sizes: list[int] = []
        self.closed = False

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self.body[:size]

    def geturl(self) -> str:
        return self.url

    def close(self) -> None:
        self.closed = True


class FakeTime:
    def __init__(self) -> None:
        self.value = 0.0
        self.sleeps: list[float] = []
        self.lock = threading.Lock()

    def clock(self) -> float:
        with self.lock:
            return self.value

    def wait(self, duration: float) -> None:
        with self.lock:
            self.sleeps.append(duration)
            self.value += duration


def _client(
    opener: Callable[[Request, float], FakeResponse],
    *,
    fake_time: FakeTime | None = None,
    gate: JmaRequestGate | None = None,
) -> JmaDailyClient:
    time_source = fake_time or FakeTime()
    return JmaDailyClient(
        opener=opener,
        app_version="0.3.0-test",
        clock=time_source.clock,
        wait=time_source.wait,
        request_gate=gate or JmaRequestGate(),
    )


@pytest.fixture
def deny_network_connections(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    attempted: list[object] = []

    def deny_connect(*args: object, **kwargs: object) -> None:
        del kwargs
        attempted.append(args)
        raise AssertionError("テスト中のネットワーク接続は禁止されています。")

    monkeypatch.setattr(socket.socket, "connect", deny_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_connect)
    monkeypatch.setattr(socket, "getaddrinfo", deny_connect)
    return attempted


def test_fetches_jma_daily_page_with_fixed_request_metadata_and_only_station_month() -> None:
    requests: list[Request] = []
    timeouts: list[float] = []
    response = FakeResponse()

    def opener(request: Request, timeout: float) -> FakeResponse:
        requests.append(request)
        timeouts.append(timeout)
        return response

    page = _client(opener).fetch_daily_page(
        KYOTO,
        2026,
        11,
        expected_station_name="京都",
        expected_observed_fields=(WeatherField.WEATHER_DAY,),
    )

    assert page.station_name == "京都"
    assert requests[0].get_method() == "GET"
    assert requests[0].get_header("User-agent") == (
        "building-manager-mini/0.3.0-test (work-log weather)"
    )
    assert timeouts == [REQUEST_TIMEOUT_SECONDS]
    query = parse_qs(urlsplit(requests[0].full_url).query, keep_blank_values=True)
    assert query == {
        "prec_no": ["26"],
        "block_no": ["47759"],
        "year": ["2026"],
        "month": ["11"],
        "day": [""],
        "view": [""],
    }
    assert "client" not in query
    assert response.read_sizes == [MAX_RESPONSE_BYTES + 1]
    assert response.closed


def test_cancelled_fetch_does_not_start_a_request() -> None:
    cancel_event = threading.Event()
    cancel_event.set()
    attempts = 0

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        return FakeResponse()

    with pytest.raises(JmaFetchError, match="取り消しました"):
        _client(opener).fetch_daily_page(KYOTO, 2026, 11, cancel_event=cancel_event)

    assert attempts == 0


def test_cancel_interrupts_wait_for_another_request() -> None:
    gate = JmaRequestGate()
    cancel_event = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    errors: list[Exception] = []

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        raise AssertionError("取消された要求を送ってはいけません。")

    def fetch() -> None:
        started.set()
        try:
            _client(opener, gate=gate).fetch_daily_page(KYOTO, 2026, 11, cancel_event=cancel_event)
        except JmaFetchError as error:
            errors.append(error)
        finally:
            finished.set()

    gate.lock.acquire()
    worker = threading.Thread(target=fetch)
    worker.start()
    try:
        assert started.wait(timeout=2)
        assert not finished.wait(timeout=0.15)
        cancel_event.set()
        assert finished.wait(timeout=2)
        assert len(errors) == 1 and "取り消しました" in str(errors[0])
    finally:
        gate.lock.release()
        worker.join(timeout=2)
    assert not worker.is_alive()


def test_cancel_interrupts_interval_and_retry_waits() -> None:
    class CancelOnWait(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            del timeout
            self.set()
            return True

    gate = JmaRequestGate()
    gate.wait_for_start(lambda: 0.0, lambda _delay: None)
    with pytest.raises(JmaFetchError, match="取り消しました"):
        gate.wait_for_start(lambda: 0.0, lambda _delay: None, CancelOnWait())

    calls = 0

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal calls
        calls += 1
        raise TimeoutError("timeout")

    with pytest.raises(JmaFetchError, match="取り消しました"):
        _client(opener).fetch_daily_page(KYOTO, 2026, 11, cancel_event=CancelOnWait())
    assert calls == 1


@pytest.mark.parametrize(
    ("url", "status"),
    [
        ("http://www.data.jma.go.jp/path", 200),
        ("https://example.com/path", 200),
        ("https://user@www.data.jma.go.jp/path", 200),
        ("https://www.data.jma.go.jp:invalid/path", 200),
        ("not a url", 200),
    ],
)
def test_rejects_non_https_or_non_jma_response_urls(url: str, status: int) -> None:
    response = FakeResponse(url=url, status=status)
    client = _client(lambda _request, _timeout: response)

    with pytest.raises(JmaFetchError, match="指定ホスト以外"):
        client.fetch_daily_page(KYOTO, 2026, 11)

    assert response.closed


@pytest.mark.parametrize(
    "location",
    [
        "http://www.data.jma.go.jp/redirect",
        "https://example.com/redirect",
        "https://www.data.jma.go.jp:444/redirect",
        "https://user@www.data.jma.go.jp/redirect",
        "https://[malformed",
    ],
)
def test_redirect_handler_refuses_downgrade_and_other_authorities(location: str) -> None:
    request = Request("https://www.data.jma.go.jp/original")
    handler = _JmaRedirectHandler()

    assert (
        handler.redirect_request(
            request,
            BytesIO(),
            302,
            "Found",
            HTTPMessage(),
            location,
        )
        is None
    )


def test_redirect_handler_allows_https_redirect_on_fixed_host() -> None:
    request = Request("https://www.data.jma.go.jp/original")
    handler = _JmaRedirectHandler()

    redirected = handler.redirect_request(
        request,
        BytesIO(),
        302,
        "Found",
        HTTPMessage(),
        "https://www.data.jma.go.jp/other",
    )

    assert redirected is not None
    assert redirected.full_url == "https://www.data.jma.go.jp/other"


def test_rejects_response_over_size_limit() -> None:
    response = FakeResponse(b"x" * (MAX_RESPONSE_BYTES + 1))

    with pytest.raises(JmaFetchError, match="サイズが上限"):
        _client(lambda _request, _timeout: response).fetch_daily_page(KYOTO, 2026, 11)

    assert response.closed
    assert response.read_sizes == [MAX_RESPONSE_BYTES + 1]


def test_detects_encoding_from_http_header_and_from_html_meta() -> None:
    for content_type in ("text/html; charset=utf-8", "text/html"):
        response = FakeResponse(content_type=content_type)
        page = _client(lambda _request, _timeout, result=response: result).fetch_daily_page(
            KYOTO, 2026, 11
        )
        assert page.station_name == "京都"


def test_leaves_encoding_detection_to_parser_when_no_charset_is_declared() -> None:
    response = FakeResponse(
        body=b"<html><body>maintenance</body></html>",
        content_type="text/html",
    )

    with pytest.raises(JmaDailyPageError):
        _client(lambda _request, _timeout: response).fetch_daily_page(KYOTO, 2026, 11)

    assert response.closed


def test_rejects_unknown_response_encoding() -> None:
    response = FakeResponse(content_type="text/html; charset=not-a-real-codec")

    with pytest.raises(JmaFetchError, match="対応していない文字コード"):
        _client(lambda _request, _timeout: response).fetch_daily_page(KYOTO, 2026, 11)

    assert response.closed


@pytest.mark.parametrize(
    ("failure", "expected_sleeps"),
    [
        (lambda url: HTTPError(url, 503, "unavailable", Message(), None), [5.0, 10.0]),
        (lambda _url: TimeoutError("timed out"), [5.0, 10.0]),
        (lambda _url: ConnectionError("connection refused"), [5.0, 10.0]),
    ],
)
def test_retries_server_errors_and_timeouts_twice(
    failure: Callable[[str], BaseException], expected_sleeps: list[float]
) -> None:
    fake_time = FakeTime()
    requests: list[Request] = []
    response = FakeResponse()

    def opener(request: Request, _timeout: float) -> FakeResponse:
        requests.append(request)
        if len(requests) < 3:
            raise failure(request.full_url)
        return response

    page = _client(opener, fake_time=fake_time).fetch_daily_page(KYOTO, 2026, 11)

    assert page.station_name == "京都"
    assert len(requests) == 3
    assert fake_time.sleeps == expected_sleeps


def test_retries_server_status_from_response() -> None:
    fake_time = FakeTime()
    attempts = 0

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        return FakeResponse(status=503 if attempts == 1 else 200)

    page = _client(opener, fake_time=fake_time).fetch_daily_page(KYOTO, 2026, 11)

    assert page.station_name == "京都"
    assert attempts == 2
    assert fake_time.sleeps == [5.0]


@pytest.mark.parametrize("status", [302, 404])
def test_does_not_retry_non_success_status_from_response(status: int) -> None:
    fake_time = FakeTime()
    response = FakeResponse(status=status)
    attempts = 0

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        return response

    with pytest.raises(JmaFetchError, match=f"HTTP {status}"):
        _client(opener, fake_time=fake_time).fetch_daily_page(KYOTO, 2026, 11)

    assert attempts == 1
    assert fake_time.sleeps == []
    assert response.closed


@pytest.mark.parametrize(
    "failure",
    [
        lambda url: HTTPError(url, 404, "not found", Message(), None),
        lambda url: HTTPError(url, 302, "redirect refused", Message(), None),
    ],
)
def test_does_not_retry_http_client_errors_or_refused_redirects(
    failure: Callable[[str], BaseException],
) -> None:
    fake_time = FakeTime()
    attempts = 0

    def opener(request: Request, _timeout: float) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        raise failure(request.full_url)

    with pytest.raises(JmaFetchError, match="HTTP"):
        _client(opener, fake_time=fake_time).fetch_daily_page(KYOTO, 2026, 11)

    assert attempts == 1
    assert fake_time.sleeps == []


def test_does_not_retry_page_structure_errors() -> None:
    attempts = 0
    response = FakeResponse(b"<html><body>maintenance</body></html>")

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal attempts
        attempts += 1
        return response

    with pytest.raises(JmaDailyPageError):
        _client(opener).fetch_daily_page(KYOTO, 2026, 11)

    assert attempts == 1
    assert response.closed


def test_shared_gate_serializes_clients_and_spaces_request_starts() -> None:
    fake_time = FakeTime()
    gate = JmaRequestGate()
    requests: list[float] = []
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()
    active = 0
    max_active = 0
    active_lock = threading.Lock()

    def opener(_request: Request, _timeout: float) -> FakeResponse:
        nonlocal active, max_active
        with active_lock:
            active += 1
            max_active = max(max_active, active)
            requests.append(fake_time.clock())
            ordinal = len(requests)
        try:
            if ordinal == 1:
                first_entered.set()
                assert release_first.wait(timeout=2)
            else:
                second_entered.set()
            return FakeResponse()
        finally:
            with active_lock:
                active -= 1

    clients = [
        _client(opener, fake_time=fake_time, gate=gate),
        _client(opener, fake_time=fake_time, gate=gate),
    ]
    first = threading.Thread(target=clients[0].fetch_daily_page, args=(KYOTO, 2026, 11))
    second = threading.Thread(target=clients[1].fetch_daily_page, args=(KYOTO, 2026, 11))
    first.start()
    assert first_entered.wait(timeout=2)
    second.start()
    assert not second_entered.wait(timeout=0.05)
    release_first.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert max_active == 1
    assert len(requests) == 2
    assert requests[1] - requests[0] >= MIN_REQUEST_INTERVAL_SECONDS


def test_socket_connections_are_blocked_when_default_opener_is_used(
    deny_network_connections: list[object],
) -> None:
    fake_time = FakeTime()
    client = JmaDailyClient(
        app_version="0.3.0-test",
        clock=fake_time.clock,
        wait=fake_time.wait,
        request_gate=JmaRequestGate(),
    )

    with pytest.raises(AssertionError, match="ネットワーク接続は禁止"):
        client.fetch_daily_page(KYOTO, 2026, 11)

    assert deny_network_connections


def test_default_user_agent_uses_installed_application_version() -> None:
    request: Request | None = None

    def opener(sent_request: Request, _timeout: float) -> FakeResponse:
        nonlocal request
        request = sent_request
        return FakeResponse()

    JmaDailyClient(opener=opener).fetch_daily_page(KYOTO, 2026, 11)

    assert request is not None
    assert request.get_header("User-agent") == (
        f"building-manager-mini/{version('building-manager-mini')} (work-log weather)"
    )
