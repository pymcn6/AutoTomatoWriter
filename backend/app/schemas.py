from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .constants import PROVIDER_PRESETS, ROLE_ORDER


# 前端用 number 输入章节与字数，超过 JS 安全整数范围会在保存时静默失真。
# 这是可精确存储的技术边界，不再对作品篇幅设置业务上限。
MAX_SAFE_INTEGER = 9_007_199_254_740_991

ThinkingEffort = Literal["off", "low", "medium", "high", "max"]
ModelThinkingEffort = Literal["phase", "off", "low", "medium", "high", "max"]
RouteThinkingEffort = Literal["inherit", "off", "low", "medium", "high", "max"]


class LoginRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    access_code: str = Field(min_length=1, max_length=256)


class ChangeCodeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    current_code: str = Field(min_length=1, max_length=256)
    new_code: str = Field(min_length=8, max_length=64)


class PlatformLabelIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    id: str | int
    name: str = Field(default="", max_length=120)
    group_id: str = Field(default="", max_length=80)
    group_name: str = Field(default="", max_length=120)

    @field_validator("id")
    @classmethod
    def _label_id(cls, value: str | int) -> str:
        text = str(value).strip()
        if not text or len(text) > 80:
            raise ValueError("标签 ID 不能为空且不能超过 80 个字符。")
        return text


class BookInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    title: str = Field(min_length=2, max_length=15)
    synopsis: str = Field(min_length=50, max_length=500)
    genre: str = Field(min_length=2, max_length=120)
    audience: Literal["male", "female"] = "male"
    tone: str = Field(min_length=2, max_length=2000)
    core_hook: str = Field(min_length=2, max_length=2000)
    setting: str = Field(min_length=2, max_length=4000)
    protagonist: str = Field(min_length=2, max_length=4000)
    supporting: str = Field(min_length=2, max_length=4000)
    main_conflict: str = Field(min_length=2, max_length=4000)
    innovation: str = Field(min_length=2, max_length=2000)
    extra_notes: str = Field(default="", max_length=8000)
    total_chapters: int = Field(default=30, ge=1, le=MAX_SAFE_INTEGER)
    min_words_per_chapter: int = Field(default=0, ge=0, le=MAX_SAFE_INTEGER)
    target_words_per_chapter: int = Field(default=2000, ge=1, le=MAX_SAFE_INTEGER)
    auto_publish: bool = True
    pause_after_planning: bool = False
    sign_pattern: Literal["1", "0"] = "1"
    platform_category_id: str = Field(default="", max_length=60)
    platform_category_name: str = Field(default="", max_length=120)
    platform_labels: list[PlatformLabelIn] = Field(default_factory=list, max_length=20)
    platform_protagonist_1: str = Field(default="", max_length=5)
    platform_protagonist_2: str = Field(default="", max_length=5)

    @model_validator(mode="after")
    def _check_min_words(self) -> "BookInput":
        value = self.min_words_per_chapter
        if value != 0 and value > self.target_words_per_chapter:
            raise ValueError(
                "每章最低字数必须为 0（按目标字数的 80% 自动计算），"
                "或不能高于每章目标字数。"
            )
        return self


class BookUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    title: str | None = Field(default=None, min_length=2, max_length=15)
    synopsis: str | None = Field(default=None, min_length=50, max_length=500)
    genre: str | None = Field(default=None, min_length=2, max_length=120)
    audience: Literal["male", "female"] | None = None
    tone: str | None = Field(default=None, min_length=2, max_length=2000)
    core_hook: str | None = Field(default=None, min_length=2, max_length=2000)
    setting: str | None = Field(default=None, min_length=2, max_length=4000)
    protagonist: str | None = Field(default=None, min_length=2, max_length=4000)
    supporting: str | None = Field(default=None, min_length=2, max_length=4000)
    main_conflict: str | None = Field(default=None, min_length=2, max_length=4000)
    innovation: str | None = Field(default=None, min_length=2, max_length=2000)
    extra_notes: str | None = Field(default=None, max_length=8000)
    total_chapters: int | None = Field(default=None, ge=1, le=MAX_SAFE_INTEGER)
    min_words_per_chapter: int | None = Field(default=None, ge=0, le=MAX_SAFE_INTEGER)
    target_words_per_chapter: int | None = Field(default=None, ge=1, le=MAX_SAFE_INTEGER)
    auto_publish: bool | None = None
    pause_after_planning: bool | None = None
    sign_pattern: Literal["1", "0"] | None = None
    platform_category_id: str | None = Field(default=None, max_length=60)
    platform_category_name: str | None = Field(default=None, max_length=120)
    platform_labels: list[PlatformLabelIn] | None = Field(default=None, max_length=20)
    platform_protagonist_1: str | None = Field(default=None, max_length=5)
    platform_protagonist_2: str | None = Field(default=None, max_length=5)


class PublishBookRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    chapter_numbers: list[int] | None = None

    @field_validator("chapter_numbers")
    @classmethod
    def _check_numbers(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        seen: set[int] = set()
        result: list[int] = []
        for number in value:
            if number < 1 or number > MAX_SAFE_INTEGER:
                raise ValueError("章节序号必须为正整数。")
            if number not in seen:
                seen.add(number)
                result.append(number)
        return result


class PublicationRetryRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    confirm_unknown: bool = False


class ModelCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    name: str = Field(min_length=1, max_length=80)
    provider: Literal["openai", "deepseek", "openrouter", "siliconflow", "xiaomi", "custom", "mock"] = "custom"
    base_url: str = Field(default="", max_length=500)
    model_name: str = Field(default="", max_length=200)
    api_key: str | None = Field(default=None, max_length=4000)
    context_window: int = Field(default=32768, ge=1024, le=2_000_000)
    max_output_tokens: int = Field(default=4096, ge=64, le=131072)
    temperature: float = Field(default=0.8, ge=0.0, le=2.0)
    timeout_seconds: int = Field(default=120, ge=5, le=1200)
    thinking_effort: ModelThinkingEffort = "phase"
    enabled: bool = True

    @model_validator(mode="after")
    def _check_provider_fields(self) -> "ModelCreate":
        if self.provider != "mock" and not (self.api_key or "").strip():
            raise ValueError("真实模型必须填写 API Key；仅模拟模型可以不填。")
        return self


class ModelUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="ignore")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    provider: Literal["openai", "deepseek", "openrouter", "siliconflow", "xiaomi", "custom", "mock"] | None = None
    base_url: str | None = Field(default=None, max_length=500)
    model_name: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=4000)
    context_window: int | None = Field(default=None, ge=1024, le=2_000_000)
    max_output_tokens: int | None = Field(default=None, ge=64, le=131072)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    timeout_seconds: int | None = Field(default=None, ge=5, le=1200)
    thinking_effort: ModelThinkingEffort | None = None
    enabled: bool | None = None


class ModelTestRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    prompt: str | None = Field(default=None, max_length=2000)


class RouteChoiceIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model_id: int = Field(gt=0)
    thinking_effort: RouteThinkingEffort = "inherit"


class RoutesPut(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # 兼容旧客户端的整数列表；新客户端提交带思考挡位的对象列表。
    routes: dict[str, list[int | RouteChoiceIn]] = Field(default_factory=dict)

    @field_validator("routes")
    @classmethod
    def _check_routes(cls, value: dict[str, list[int]]) -> dict[str, list[int]]:
        # 未知角色由路由层返回 400 INVALID_ROLE，避免在模型校验阶段变成 422。
        for role, model_ids in value.items():
            if len(model_ids) > 50:
                raise ValueError(f"角色 {role} 的模型列表过长。")
        return value


class FanqieCredentialsIn(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    cookie: str = Field(min_length=1, max_length=20000)
    csrf_token: str | None = Field(default=None, max_length=4000)


def normalize_model_input(
    provider: str,
    base_url: str | None,
    model_name: str | None,
    api_key: str | None,
) -> dict[str, Any]:
    """按服务商预设补齐地址与模型名；返回可直接写库的字段。"""
    base = (base_url or "").strip()
    name = (model_name or "").strip()
    if provider == "mock":
        return {
            "provider": "mock",
            "base_url": "mock://local",
            "model_name": name or "mock-writer",
            "api_key_encrypted": None,
            "key_hint": "",
        }
    preset = PROVIDER_PRESETS.get(provider, {})
    if not base:
        base = preset.get("base_url", "")
    if not base:
        raise ValueError("请填写模型接口地址（Base URL）。")
    if not (base.startswith("https://") or base.startswith("http://")):
        raise ValueError("模型接口地址必须以 http:// 或 https:// 开头。")
    if len(base) > 500:
        raise ValueError("模型接口地址过长。")
    if not name:
        raise ValueError("请填写模型名称（Model Name）。")
    key = (api_key or "").strip()
    return {
        "provider": provider,
        "base_url": base.rstrip("/"),
        "model_name": name,
        "api_key_plain": key or None,
    }


def key_hint(api_key: str) -> str:
    text = api_key.strip()
    if not text:
        return ""
    if len(text) <= 8:
        return "已保存"
    return f"{text[:3]}…{text[-4:]}"
