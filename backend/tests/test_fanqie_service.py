from __future__ import annotations

from collections.abc import Awaitable, Callable
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.app_settings import get_setting
from app.errors import ServiceError
from app.models import AppSetting
from app.rules import load_rules_text
from app.services.fanqie import (
    FanqieAccountService,
    FanqieCredentials,
    FanqieService,
    chapter_markdown_to_plain_text,
    draft_plain_text,
    normalize_cookie,
    normalize_csrf_token,
    plain_text_to_html,
)

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


def _credentials() -> FanqieCredentials:
    return FanqieCredentials(cookie="sessionid=test-session; foo=bar", csrf_token="test-csrf-token")


def _rules(settings):
    return load_rules_text(settings.bundled_rules_path.read_text(encoding="utf-8"))


def _service(settings, handler: Handler) -> FanqieService:
    return FanqieService(
        settings,
        _rules(settings),
        _credentials(),
        transport=httpx.MockTransport(handler),
    )


class Recorder:
    def __init__(self, responses: list[httpx.Response | Exception]):
        self.responses = responses
        self.requests: list[httpx.Request] = []
        self.forms: list[dict[str, list[str]]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = await request.aread()
        self.forms.append(parse_qs(body.decode("utf-8"), keep_blank_values=True))
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        result.request = request
        return result


async def test_read_routes_send_auth_headers_and_extract_nested_lists(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 1, "name": "都市", "label": "主分类"},
                            {"category_id": 2, "category_name": "悬疑", "label": "主分类"},
                            {"category_id": 3, "name": "系统流", "label": "角色"},
                        ]
                    },
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": "0",
                    "data": {
                        "group_list": [
                            {"label_list": [{"label_id": "11", "label_name": "逆袭", "group_id": "g1", "group_name": "爽文"}]},
                            {"label_list": [{"label_id": "12", "name": "成长", "group_id": "g1", "group_name": "爽文"}]},
                        ]
                    },
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {"name": "爽文", "group_id": "g1", "required": "1", "max_count": "2"}
                        ]
                    },
                },
            ),
        ]
    )
    service = _service(settings, recorder)
    assert await service.list_categories("1") == [
        {"id": "1", "name": "都市"},
        {"id": "2", "name": "悬疑"},
    ]
    assert await service.list_labels("1") == [
        {"id": "11", "name": "逆袭", "group_id": "g1", "group_name": "爽文", "max_count": 2, "required": True},
        {"id": "12", "name": "成长", "group_id": "g1", "group_name": "爽文", "max_count": 2, "required": True},
    ]
    first = recorder.requests[0]
    assert first.method == "GET"
    assert first.url.path == "/app/book/category_list/v0/"
    assert first.url.params["gender"] == "1"
    assert first.url.params["aid"] == "2503"
    assert first.url.params["app_name"] == "muye_novel"
    assert first.headers["Cookie"] == "sessionid=test-session; foo=bar"
    assert first.headers["X-Secsdk-Csrf-Token"] == "test-csrf-token"
    assert first.headers["Origin"] == "https://fanqienovel.com"
    assert first.headers["Referer"].startswith("https://fanqienovel.com/")
    assert recorder.requests[1].url.path == "/app/book/label_list/v0/"
    assert recorder.requests[2].url.path == "/app/node/config/list"
    assert recorder.requests[2].url.params["config_key"] == "serial_book_label_setting"


async def test_list_labels_accepts_flat_catalog_rows_and_returns_every_gender(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {"label_id": "11", "label_name": "逆袭", "gender": 1, "group_id": "g1", "group_name": "爽文"},
                        {"label_id": 12, "name": "成长", "gender": "1", "group_id": "g1", "group_name": "爽文"},
                        {"label_id": "13", "label_name": "悬疑", "gender": 0, "group_id": "g2", "group_name": "悬疑"},
                        {"label_id": "14", "name": "古言", "gender": "0", "group_id": "g2", "group_name": "悬疑"},
                        {"label_id": "99", "name": "停用孤儿标签", "gender": "1", "group_id": "retired-group"},
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {"name": "爽文", "group_id": "g1", "required": "0", "max_count": "4"},
                            {"name": "悬疑", "group_id": "g2", "required": "1", "max_count": 2},
                        ]
                    },
                },
            ),
        ]
    )
    service = _service(settings, recorder)
    assert await service.list_labels("1") == [
        {"id": "11", "name": "逆袭", "group_id": "g1", "group_name": "爽文", "max_count": 4, "required": False},
        {"id": "12", "name": "成长", "group_id": "g1", "group_name": "爽文", "max_count": 4, "required": False},
        {"id": "13", "name": "悬疑", "group_id": "g2", "group_name": "悬疑", "max_count": 2, "required": True},
        {"id": "14", "name": "古言", "group_id": "g2", "group_name": "悬疑", "max_count": 2, "required": True},
    ]
    request = recorder.requests[0]
    assert request.method == "GET"
    assert request.url.path == "/app/book/label_list/v0/"
    assert request.url.path != "/api/author/book/group_category_list/v0/"
    assert request.url.params["gender"] == "1"
    assert request.url.params["aid"] == "2503"
    assert request.url.params["app_name"] == "muye_novel"
    assert request.headers["Cookie"] == "sessionid=test-session; foo=bar"
    assert request.headers["X-Secsdk-Csrf-Token"] == "test-csrf-token"


async def test_create_book_uses_mapped_form_and_never_logs_secret(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 23, "name": "都市", "label": "主分类"}
                        ]
                    },
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {"label_id": 11, "name": "逆袭", "group_id": 91, "group_name": "情节"},
                        {"label_id": 12, "name": "成长", "group_id": 92, "group_name": "世界观"},
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {"name": "情节", "group_id": 91, "required": "0", "max_count": "4"},
                            {"name": "世界观", "group_id": 92, "required": "0", "max_count": "1"},
                        ]
                    },
                },
            ),
            httpx.Response(200, json={"code": 0, "data": {"book_id": 778899}}),
        ]
    )
    service = _service(settings, recorder)
    book_id = await service.create_book(
        book_name="吞星者的账本",
        gender="1",
        abstract="这是一段测试简介。" * 8,
        category_id="23",
        label_ids=["11", "12"],
        protagonist_1="林舟",
        protagonist_2="苏夏",
        sign_pattern="1",
    )
    assert book_id == "778899"
    assert [request.url.path for request in recorder.requests] == [
        "/app/book/category_list/v0/",
        "/app/book/label_list/v0/",
        "/app/node/config/list",
        "/api/author/book/create/v0/",
    ]
    request = recorder.requests[3]
    assert request.method == "POST"
    assert request.url.path == "/api/author/book/create/v0/"
    assert request.headers["Content-Type"].startswith("application/x-www-form-urlencoded")
    form = recorder.forms[3]
    assert form["book_name"] == ["吞星者的账本"]
    assert form["gender"] == ["1"]
    assert form["abstract"] == ["这是一段测试简介。" * 8]
    assert form["category"] == ["23"]
    assert form["roles"] == ['["林舟","苏夏"]']
    assert form["thumb_uri"] == ["novel-static/7107d91219967759d105674fa8393923"]
    assert form["activity_id"] == ["0"]
    assert form["is_self_pic"] == ["0"]
    assert form["label_list"] == ["11,12"]
    assert form["sign_pattern"] == ["1"]
    assert form["aid"] == ["2503"]
    assert form["app_name"] == ["muye_novel"]
    assert not {"original_type", "category_id", "label_id_list", "protagonist_name_1"} & set(form)
    assert request.url.params["aid"] == "2503"


async def test_create_book_rejects_live_label_limit_before_any_write(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 23, "name": "都市", "label": "主分类"}
                        ]
                    },
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {"label_id": "11", "name": "逆袭", "group_id": "91", "group_name": "情节"},
                        {"label_id": "12", "name": "成长", "group_id": "91", "group_name": "情节"},
                    ],
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [{"name": "情节", "group_id": "91", "required": "0", "max_count": "1"}]
                    },
                },
            ),
        ]
    )
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.create_book(
            book_name="标签超限测试",
            gender="1",
            abstract="这是一段测试简介。" * 8,
            category_id="23",
            label_ids=["11", "12"],
            protagonist_1="林舟",
            protagonist_2="",
            sign_pattern="0",
        )
    assert caught.value.code == "FANQIE_LABEL_LIMIT_EXCEEDED"
    assert "情节" in caught.value.message and "1" in caught.value.message and "2" in caught.value.message
    assert [request.method for request in recorder.requests] == ["GET", "GET", "GET"]


@pytest.mark.parametrize("category_id", ["99", "23,99", "23 99"])
async def test_create_book_rejects_non_primary_or_composite_category_before_writes(
    settings, category_id: str
) -> None:
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 23, "name": "都市", "label": "主分类"},
                            {"category_id": 99, "name": "脑洞", "label": "主题"},
                        ]
                    },
                },
            )
        ]
    )
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.create_book(
            book_name="分类校验测试",
            gender="1",
            abstract="这是一段测试简介。" * 8,
            category_id=category_id,
            label_ids=[],
            protagonist_1="林舟",
            protagonist_2="",
            sign_pattern="0",
        )
    assert caught.value.code == "FANQIE_CATEGORY_INVALID"
    assert "主分类" in caught.value.message and "重新选择" in caught.value.message
    assert [request.url.path for request in recorder.requests] == ["/app/book/category_list/v0/"]


@pytest.mark.parametrize(
    "config_data",
    [
        {"list": []},
        {"list": [{"name": "情节", "group_id": "91", "required": "0", "max_count": None}]},
        {"list": [{"name": "情节", "group_id": "91", "required": "0", "max_count": "-1"}]},
        {
            "list": [
                {"name": "情节", "group_id": "91", "required": "0", "max_count": "1"},
                {"name": "另一组", "group_id": "91", "required": "0", "max_count": "2"},
            ]
        },
        {"list": [{"name": "必选但不可选", "group_id": "91", "required": "1", "max_count": 0}]},
    ],
)
async def test_create_book_rejects_incomplete_label_config_without_writing(
    settings, config_data
) -> None:
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 23, "name": "都市", "label": "主分类"}
                        ]
                    },
                },
            ),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": [
                        {"label_id": "11", "name": "逆袭", "group_id": "91", "group_name": "情节"}
                    ],
                },
            ),
            httpx.Response(200, json={"code": 0, "data": config_data}),
        ]
    )
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.create_book(
            book_name="配置异常测试",
            gender="1",
            abstract="这是一段测试简介。" * 8,
            category_id="23",
            label_ids=["11"],
            protagonist_1="林舟",
            protagonist_2="",
            sign_pattern="0",
        )
    assert caught.value.code == "FANQIE_LABEL_CONFIG_INVALID"
    assert "未发出建书请求" in caught.value.message
    assert [request.method for request in recorder.requests] == ["GET", "GET", "GET"]


async def test_create_book_requires_configured_group_even_when_catalog_has_no_labels(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "category_list": [
                            {"category_id": 23, "name": "都市", "label": "主分类"}
                        ]
                    },
                },
            ),
            httpx.Response(200, json={"code": 0, "data": []}),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {"name": "情节", "group_id": "91", "required": "1", "max_count": "2"}
                        ]
                    },
                },
            ),
        ]
    )
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.create_book(
            book_name="必选分组测试",
            gender="1",
            abstract="这是一段测试简介。" * 8,
            category_id="23",
            label_ids=[],
            protagonist_1="林舟",
            protagonist_2="",
            sign_pattern="0",
        )
    assert caught.value.code == "FANQIE_LABEL_REQUIRED"
    assert "情节" in caught.value.message
    assert [request.method for request in recorder.requests] == ["GET", "GET", "GET"]


async def test_create_article_and_publish_article(settings):
    recorder = Recorder(
        [
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "item_id": "9001",
                        "volume_id": "vol-1",
                        "volume_data": '[{"volume_id":"vol-1","volume_name":"第一卷 星火"}]',
                    },
                },
            ),
            httpx.Response(200, json={"code": 0, "data": {}}),
        ]
    )
    service = _service(settings, recorder)
    article = await service.create_article("778899")
    assert article == {"item_id": "9001", "volume_id": "vol-1", "volume_name": "第一卷 星火"}
    sent_id = await service.publish_article(
        book_id="778899",
        item_id="9001",
        title="第1章 星火初现",
        content_html="<p>星火落进海里。</p>",
        volume_id="vol-1",
        volume_name="第一卷 星火",
    )
    assert sent_id == "9001"
    assert recorder.requests[0].url.path == "/api/author/article/new_article/v0/"
    assert recorder.forms[0]["book_id"] == ["778899"]
    assert recorder.forms[0]["need_reuse"] == ["1"]
    publish_form = recorder.forms[1]
    assert recorder.requests[1].url.path == "/api/author/publish_article/v0/"
    assert publish_form["title"] == ["第1章 星火初现"]
    assert publish_form["content"] == ["<p>星火落进海里。</p>"]
    assert publish_form["item_id"] == ["9001"]
    assert publish_form["publish_status"] == ["1"]
    assert publish_form["timer_status"] == ["0"]
    assert publish_form["timer_time"] == [""]
    assert publish_form["has_chapter_ad"] == ["false"]


async def test_create_article_falls_back_to_volume_list(settings):
    recorder = Recorder(
        [
            httpx.Response(200, json={"code": 0, "data": {"item_id": 77}}),
            httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "volume_list": [
                            {"volume_id": "v-9", "volume_name": "正文卷"},
                            {"volume_id": "v-10", "volume_name": "番外"},
                        ]
                    },
                },
            ),
        ]
    )
    service = _service(settings, recorder)
    assert await service.create_article("book-3") == {
        "item_id": "77",
        "volume_id": "v-9",
        "volume_name": "正文卷",
    }
    assert recorder.requests[1].url.path == "/api/author/volume/volume_list/v1"
    assert recorder.requests[1].url.params["book_id"] == "book-3"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(403, json={"code": 403}), "FANQIE_AUTH"),
        (httpx.Response(429, json={"code": 429}), "FANQIE_RATE_LIMITED"),
        (httpx.Response(200, json={"code": 1002, "message": "请先登录"}), "FANQIE_AUTH"),
        (httpx.Response(200, json={"code": 1003, "message": "书名重复"}), "FANQIE_API_ERROR"),
        (httpx.Response(200, text="<html>challenge</html>"), "FANQIE_NON_JSON"),
        (httpx.Response(200, json={"message": "missing code"}), "FANQIE_MALFORMED_RESPONSE"),
    ],
)
async def test_read_errors_are_classified(settings, response, code):
    service = _service(settings, Recorder([response]))
    with pytest.raises(ServiceError) as caught:
        await service.list_books()
    assert caught.value.code == code
    assert caught.value.outcome_unknown is False


async def test_publish_ambiguous_failures_need_attention(settings):
    for response in (
        httpx.Response(502, text="bad gateway"),
        httpx.Response(200, text="<html>not json</html>"),
    ):
        service = _service(settings, Recorder([response]))
        with pytest.raises(ServiceError) as caught:
            await service.publish_article(
                book_id="b",
                item_id="i",
                title="第1章 开始",
                content_html="<p>正文。</p>",
                volume_id="v",
                volume_name="正文",
            )
        assert caught.value.code == "FANQIE_OUTCOME_UNKNOWN"
        assert caught.value.outcome_unknown is True
        assert caught.value.needs_attention is True

    async def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("read timed out", request=request)

    service = _service(settings, timeout_handler)
    with pytest.raises(ServiceError) as caught:
        await service.publish_article(
            book_id="b",
            item_id="i",
            title="第1章 开始",
            content_html="<p>正文。</p>",
            volume_id="v",
            volume_name="正文",
        )
    assert caught.value.code == "FANQIE_OUTCOME_UNKNOWN"
    assert caught.value.outcome_unknown is True


async def test_publish_business_rejection_is_not_ambiguous(settings):
    service = _service(
        settings,
        Recorder([httpx.Response(200, json={"code": -1, "message": "章节标题重复"})]),
    )
    with pytest.raises(ServiceError) as caught:
        await service.publish_article(
            book_id="b",
            item_id="i",
            title="第1章 开始",
            content_html="<p>正文。</p>",
            volume_id="v",
            volume_name="正文",
        )
    assert caught.value.code == "FANQIE_API_ERROR"
    assert caught.value.outcome_unknown is False


def test_content_conversion_escapes_html_and_skips_author_only_sections():
    markdown = (
        "# 第1章 开始\n\n## 本章概要\n\n不要发布这个。\n\n## 章首引子\n\n> 引子。\n\n"
        "## 正文\n\n第一段 <危险> & 符号。\n\n---\n\n第二段。\n\n## 章节备注\n\n- 备注不要发布。\n"
    )
    plain = chapter_markdown_to_plain_text(markdown)
    assert [line for line in plain.splitlines() if line.strip()] == [
        "第1章 开始",
        "> 引子。",
        "第一段 <危险> & 符号。",
        "第二段。",
    ]
    assert "不要发布这个。" not in plain and "备注不要发布。" not in plain
    rendered = plain_text_to_html(plain)
    assert rendered == (
        "<p>第1章 开始</p>"
        "<p>引子。</p>"
        "<p>第一段 &lt;危险&gt; &amp; 符号。</p>"
        "<p>第二段。</p>"
    )
    assert "<危险>" not in rendered
    assert "<p>---</p>" not in rendered and "<p>##" not in rendered and "备注" not in rendered
    assert plain_text_to_html(draft_plain_text("引子。", "正文。", "钩子。")) == (
        "<p>引子。</p><p>正文。</p><p>钩子。</p>"
    )


def test_credentials_are_encrypted_and_never_returned(settings, db_session: Session):
    accounts = FanqieAccountService(settings)
    assert accounts.load(db_session) is None
    assert accounts.status(db_session)["configured"] is False
    status = accounts.save(
        db_session,
        cookie="Cookie: sessionid=super-secret;\nfoo=bar;",
        csrf_token="X-Secsdk-Csrf-Token: csrf-secret",
    )
    assert status["configured"] is True
    assert "secret" not in str(status)
    assert accounts.load(db_session) == FanqieCredentials(
        cookie="sessionid=super-secret; foo=bar", csrf_token="csrf-secret"
    )
    values = [row.value for row in db_session.scalars(select(AppSetting)).all()]
    assert all("super-secret" not in value and "csrf-secret" not in value for value in values)
    assert get_setting(db_session, "fanqie_cookie_encrypted") not in (None, "")
    accounts.clear(db_session)
    assert accounts.load(db_session) is None
    assert accounts.status(db_session)["configured"] is False


def test_credential_normalization_rejects_malformed_values():
    assert normalize_cookie("Cookie: a=1;\r\nb=2") == "a=1; b=2"
    assert normalize_csrf_token("x-secsdk-csrf-token: abc-123") == "abc-123"
    with pytest.raises(ServiceError):
        normalize_cookie("no-equals-sign")
    for non_ascii in ("sessionid=abc; note=中文", "sessionid=abc; note=\u00a0x"):
        with pytest.raises(ServiceError) as caught:
            normalize_cookie(non_ascii)
        assert caught.value.code == "FANQIE_CREDENTIAL_INVALID"
        assert "ASCII" in caught.value.message
    with pytest.raises(ServiceError):
        normalize_csrf_token("bad token with spaces")


async def test_fetch_csrf_token_uses_protected_author_api_like_the_browser_sdk(settings):
    recorder = Recorder(
        [httpx.Response(200, headers={"x-ware-csrf-token": "0,  sdk-csrf-token-456 ,86370000,success"})]
    )
    service = _service(settings, recorder)
    assert await service.fetch_csrf_token() == "sdk-csrf-token-456"

    request = recorder.requests[0]
    assert request.method == "HEAD"
    assert request.url.path == _rules(settings).require_route("publish_article").path
    assert request.url.path.startswith("/api/author/")
    assert request.url.path != "/main/writer/"
    assert request.url.params["aid"] == "2503"
    assert request.url.params["app_name"] == "muye_novel"
    assert request.headers["Cookie"] == "sessionid=test-session; foo=bar"
    assert request.headers["X-Secsdk-Csrf-Request"] == "1"
    assert request.headers["X-Secsdk-Csrf-Version"] == "1.2.22"
    assert "X-Secsdk-Csrf-Token" not in request.headers
    assert "body" not in request.headers


async def test_fetch_csrf_token_tries_next_route_when_header_is_missing_or_empty(settings):
    recorder = Recorder(
        [
            httpx.Response(200, headers={"x-ware-csrf-token": "0,,0,empty,session"}),
            httpx.Response(403),
            httpx.Response(200, headers={"x-ware-csrf-token": "0,recovered-csrf-token-789,86370000,success"}),
        ]
    )
    service = _service(settings, recorder)
    assert await service.fetch_csrf_token() == "recovered-csrf-token-789"
    rules = _rules(settings)
    assert [request.method for request in recorder.requests] == ["HEAD", "HEAD", "HEAD"]
    assert [request.url.path for request in recorder.requests] == [
        rules.require_route("publish_article").path,
        rules.require_route("create_book").path,
        rules.require_route("new_article").path,
    ]
    assert all(request.headers["Cookie"] == "sessionid=test-session; foo=bar" for request in recorder.requests)


async def test_fetch_csrf_token_reports_failure_without_echoing_credentials(settings):
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, headers={"x-ware-csrf-token": "0,,0,empty,session"})

    service = FanqieService(
        settings,
        _rules(settings),
        _credentials(),
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(ServiceError) as caught:
        await service.fetch_csrf_token()
    assert caught.value.code == "FANQIE_CSRF_FAILED"
    assert caught.value.retryable is True
    assert "X-Secsdk-Csrf-Token" in caught.value.message
    assert "sessionid=test-session" not in caught.value.message
    assert len(requests) > 1
    rules = _rules(settings)
    attempted_paths = {request.url.path for request in requests}
    assert attempted_paths <= {route.path for route in rules.routes.values()}
    assert "/app/book/label_list/v0/" in attempted_paths
    assert any(path.startswith("/api/author/") for path in attempted_paths)


async def test_fetch_csrf_token_stops_on_rate_limit(settings):
    recorder = Recorder([httpx.Response(429)])
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.fetch_csrf_token()
    assert caught.value.code == "FANQIE_RATE_LIMITED"
    assert len(recorder.requests) == 1


async def test_fetch_csrf_token_maps_network_timeout_to_retryable_failure(settings):
    recorder = Recorder([httpx.ReadTimeout("timed out")])
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.fetch_csrf_token()
    assert caught.value.code == "FANQIE_CSRF_FAILED"
    assert caught.value.retryable is True
    assert "超时" in caught.value.message
    assert len(recorder.requests) == 1


async def test_fetch_csrf_token_reports_auth_failure_when_every_route_denies(settings):
    route_count = len(_rules(settings).routes)
    recorder = Recorder(
        [httpx.Response(401 if index % 2 == 0 else 403) for index in range(route_count)]
    )
    service = _service(settings, recorder)
    with pytest.raises(ServiceError) as caught:
        await service.fetch_csrf_token()
    assert caught.value.code == "FANQIE_AUTH"
    assert caught.value.needs_attention is True
    assert len(recorder.requests) == route_count
    assert "sessionid=test-session" not in caught.value.message
