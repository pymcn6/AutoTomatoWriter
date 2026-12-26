from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select

from app.errors import ServiceError
from app.models import AppSetting
from app.services.fanqie import FanqieAccountService
from app.services.fanqie_login import FanqieLoginService

ORIGIN = "https://fanqienovel.com"
LOGIN_PAGE = ORIGIN + "/main/writer/login"
QR_PATH = "/passport/web/get_qrcode/"
CHECK_PATH = "/passport/web/check_qrconnect/"
PROGRESS_PATH = "/api/reader/book/progress"
PENDING_KEY = "fanqie_login_pending_encrypted"


class Recorder:
    def __init__(self, responses: list[httpx.Response | Exception]):
        self.responses = responses
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        result.request = request
        return result


def _service(settings, transport, clock):
    account = FanqieAccountService(settings)
    login = FanqieLoginService(
        settings,
        account,
        transport=transport,
        now=lambda: clock[0],
        min_request_gap=0.0,
        poll_interval=3.0,
    )
    return login, account


def _qr_response(token: str = "qr-token-secret") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "message": "success",
            "data": {
                "token": token,
                "qrcode": "iVBORw0KGgoAAAANSUhEUg==",
                "expire_time": "120",
                "copywriting": json.dumps(
                    {"desc": "[color=#ff0000]请使用番茄 App 扫码[/color]<b>并确认</b>"},
                    ensure_ascii=False,
                ),
            },
        },
    )


def _expired_at(clock: float) -> str:
    return (
        datetime.fromtimestamp(clock, timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


async def test_qr_start_keeps_pending_encrypted_and_returns_no_secret(settings, db_session):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                headers=[
                    ("set-cookie", "passport_csrf_token=preflight-secret; Path=/; Domain=.fanqienovel.com"),
                    ("set-cookie", "not_ours=ignored; Domain=example.com"),
                ],
                text="<html>login</html>",
            ),
            _qr_response(),
        ]
    )
    clock = [1000.0]
    login, account = _service(settings, httpx.MockTransport(recorder), clock)

    result = await login.start(db_session)

    assert result["status"] == "waiting_scan"
    assert result["login_id"]
    assert result["qrcode"].startswith("data:image/png;base64,iVBORw0KGgo")
    assert result["instruction"] == "请使用番茄 App 扫码并确认"
    assert result["expires_at"] == _expired_at(1120.0)
    assert result["poll_interval_seconds"] == 3
    serialized = json.dumps(result, ensure_ascii=False)
    assert "qr-token-secret" not in serialized
    assert "preflight-secret" not in serialized

    assert recorder.requests[0].method == "GET"
    assert str(recorder.requests[0].url) == LOGIN_PAGE
    assert "passport_csrf_token" not in recorder.requests[0].headers.get("cookie", "")
    qr_request = recorder.requests[1]
    assert qr_request.url.path == QR_PATH
    query = parse_qs(qr_request.url.query.decode())
    assert query["passport_jssdk_version"] == ["3.0.16"]
    assert query["aid"] == ["2503"]
    assert query["need_logo"] == ["true"]
    assert query["next"] == [LOGIN_PAGE]
    assert "passport_csrf_token=preflight-secret" in qr_request.headers["cookie"]
    assert "not_ours" not in qr_request.headers["cookie"]

    assert account.load(db_session) is None
    stored = db_session.get(AppSetting, PENDING_KEY)
    assert stored is not None and stored.value.startswith("gAAAA")
    assert "qr-token-secret" not in stored.value
    assert "preflight-secret" not in stored.value
    pending = login._load_pending(db_session)
    assert pending is not None
    assert pending["token"] == "qr-token-secret"
    assert pending["cookies"] == {"passport_csrf_token": "preflight-secret"}


async def test_poll_reports_scanned_and_completes_with_csrf_token(settings, db_session):
    recorder = Recorder(
        [
            httpx.Response(200, headers=[("set-cookie", "passport_csrf_token=preflight-secret; Path=/")]),
            _qr_response(),
        ]
    )
    clock = [1000.0]
    login, account = _service(settings, httpx.MockTransport(recorder), clock)
    started = await login.start(db_session)
    login_id = started["login_id"]
    clock[0] = 1004.0
    recorder.responses.append(httpx.Response(200, json={"data": {"status": "scanned"}}))
    scanned = await login.poll(db_session, login_id)
    assert scanned["status"] == "scanned"
    request_count = len(recorder.requests)
    # 3 秒内重复轮询不再请求上游。
    again = await login.poll(db_session, login_id)
    assert again["status"] == "scanned"
    assert len(recorder.requests) == request_count

    clock[0] = 1007.0
    recorder.responses.extend(
        [
            httpx.Response(
                302,
                headers={
                    "location": "/passport/web/confirm?x=1",
                    "set-cookie": "passport_csrf_token=poll-csrf; Path=/",
                },
            ),
            httpx.Response(
                302,
                headers={
                    "location": "https://fanqienovel.com/passport/web/finish",
                    "set-cookie": "sessionid=session-secret; Domain=.fanqienovel.com; Path=/",
                },
            ),
            httpx.Response(200, json={"code": 0, "data": []}),
            httpx.Response(
                200,
                headers={"x-ware-csrf-token": "0,csrf-login-token-456,86400,ok,session-id"},
            ),
        ]
    )
    connected = await login.poll(db_session, login_id)
    assert connected["status"] == "connected"
    assert "session-secret" not in json.dumps(connected)
    assert "csrf-login-token-456" not in json.dumps(connected)
    credentials = account.load(db_session)
    assert credentials is not None
    assert "sessionid=session-secret" in credentials.cookie
    assert "passport_csrf_token=poll-csrf" in credentials.cookie
    assert credentials.csrf_token == "csrf-login-token-456"
    assert db_session.get(AppSetting, PENDING_KEY) is None
    values = "\n".join(row.value for row in db_session.scalars(select(AppSetting)))
    assert "session-secret" not in values and "csrf-login-token-456" not in values

    poll_requests = recorder.requests[3:]
    assert [request.url.path for request in poll_requests] == [
        CHECK_PATH,
        "/passport/web/confirm",
        PROGRESS_PATH,
        "/main/writer/",
    ]
    assert poll_requests[0].url.params["token"] == "qr-token-secret"
    assert poll_requests[0].url.params["next"] == "/"
    assert poll_requests[1].headers["cookie"].find("poll-csrf") >= 0
    progress_request = poll_requests[2]
    assert progress_request.method == "GET"
    assert progress_request.headers["cookie"].find("poll-csrf") >= 0
    assert progress_request.headers["cookie"].find("sessionid=session-secret") >= 0
    head_request = poll_requests[3]
    assert head_request.method == "HEAD"
    assert head_request.headers["x-secsdk-csrf-request"] == "1"
    assert head_request.headers["x-secsdk-csrf-version"] == "1.2.22"
    assert head_request.headers["cookie"].find("sessionid=session-secret") >= 0

    with pytest.raises(ServiceError) as missing:
        await login.poll(db_session, login_id)
    assert missing.value.code == "FANQIE_LOGIN_NOT_FOUND"


async def test_poll_keeps_session_cookie_when_csrf_fetch_fails_and_retries(settings, db_session):
    recorder = Recorder(
        [
            httpx.Response(200),
            _qr_response(),
        ]
    )
    clock = [2000.0]
    login, account = _service(settings, httpx.MockTransport(recorder), clock)
    started = await login.start(db_session)
    login_id = started["login_id"]
    clock[0] = 2004.0
    recorder.responses.extend(
        [
            httpx.Response(
                200,
                headers={"set-cookie": "sessionid=session-secret; Domain=.fanqienovel.com; Path=/"},
                json={"data": {"status": "confirm"}},
            ),
            httpx.Response(200, json={"code": 0, "data": []}),
            httpx.Response(200, headers={"x-ware-csrf-token": "0,,0,empty,session"}),
        ]
    )
    with pytest.raises(ServiceError) as failed:
        await login.poll(db_session, login_id)
    assert failed.value.code == "FANQIE_CSRF_FAILED"
    assert account.load(db_session) is None
    pending = login._load_pending(db_session)
    assert pending is not None and pending["cookies"]["sessionid"] == "session-secret"

    clock[0] = 2008.0
    recorder.responses.extend(
        [
            httpx.Response(200, json={"code": 0, "data": []}),
            httpx.Response(
                200,
                headers={"x-ware-csrf-token": "0,csrf-retry-token,86400,ok,session"},
            ),
        ]
    )
    count_before_retry = len(recorder.requests)
    result = await login.poll(db_session, login_id)
    assert result["status"] == "connected"
    assert [request.url.path for request in recorder.requests[count_before_retry:]] == [
        PROGRESS_PATH,
        "/main/writer/",
    ]
    saved = account.load(db_session)
    assert saved is not None and saved.csrf_token == "csrf-retry-token"
    assert "sessionid=session-secret" in saved.cookie


async def test_poll_expiry_cancel_and_missing_pending(settings, db_session):
    clock = [3000.0]
    recorder = Recorder([httpx.Response(200), _qr_response()])
    login, account = _service(settings, httpx.MockTransport(recorder), clock)
    with pytest.raises(ServiceError) as unknown:
        await login.poll(db_session, "missing")
    assert unknown.value.code == "FANQIE_LOGIN_NOT_FOUND"

    started = await login.start(db_session)
    assert (await login.cancel(db_session))["status"] == "cancelled"
    assert db_session.get(AppSetting, PENDING_KEY) is None
    with pytest.raises(ServiceError) as gone:
        await login.poll(db_session, started["login_id"])
    assert gone.value.code == "FANQIE_LOGIN_NOT_FOUND"

    recorder.responses.extend([httpx.Response(200), _qr_response()])
    started = await login.start(db_session)
    clock[0] += 121.0
    expired = await login.poll(db_session, started["login_id"])
    assert expired["status"] == "expired"
    assert db_session.get(AppSetting, PENDING_KEY) is None
    assert account.load(db_session) is None
    assert len(recorder.requests) == 4


async def test_poll_rejects_offsite_redirect_without_following(settings, db_session):
    recorder = Recorder([httpx.Response(200), _qr_response()])
    clock = [4000.0]
    login, _account = _service(settings, httpx.MockTransport(recorder), clock)
    started = await login.start(db_session)
    login_id = started["login_id"]
    clock[0] = 4004.0
    recorder.responses.append(
        httpx.Response(302, headers={"location": "https://evil.example/steal"})
    )
    with pytest.raises(ServiceError) as denied:
        await login.poll(db_session, login_id)
    assert denied.value.code == "FANQIE_REDIRECT_DENIED"
    assert "evil.example" not in denied.value.message
    assert all(request.url.host == "fanqienovel.com" for request in recorder.requests)
    assert len(recorder.requests) == 3


async def test_start_rejects_invalid_qr_and_keeps_no_partial_pending(settings, db_session):
    recorder = Recorder(
        [
            httpx.Response(200),
            httpx.Response(
                200,
                json={"message": "success", "data": {"token": "only-token", "qrcode": "<bad>"}},
            ),
        ]
    )
    login, _account = _service(settings, httpx.MockTransport(recorder), [5000.0])
    with pytest.raises(ServiceError) as unavailable:
        await login.start(db_session)
    assert unavailable.value.code == "FANQIE_LOGIN_UNAVAILABLE"
    assert "only-token" not in unavailable.value.message
    assert db_session.get(AppSetting, PENDING_KEY) is None


async def test_set_cookie_filters_domain_expiry_and_unsafe_values(settings, db_session):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                headers=[
                    ("set-cookie", "passport_csrf_token=one; Domain=.fanqienovel.com; Path=/"),
                    ("set-cookie", "passport_csrf_token=gone; Path=/; Max-Age=0"),
                    ("set-cookie", "foreign=no; Domain=fanqienovel.com.evil.test; Path=/"),
                    ("set-cookie", "__proto__=bad; Path=/"),
                    ("set-cookie", "bad name=value; Path=/"),
                ],
            ),
            _qr_response(),
        ]
    )
    login, _account = _service(settings, httpx.MockTransport(recorder), [6000.0])
    await login.start(db_session)
    pending = login._load_pending(db_session)
    assert pending is not None
    assert pending["cookies"] == {}
    assert "foreign" not in recorder.requests[1].headers.get("cookie", "")
