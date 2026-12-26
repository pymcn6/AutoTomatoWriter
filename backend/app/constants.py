from __future__ import annotations

ROLES: dict[str, dict[str, str]] = {
    "planner": {
        "label": "规划",
        "description": "生成分章大纲、人物设定与文风基准。",
    },
    "writer": {
        "label": "正文",
        "description": "按大纲写出章节初稿。",
    },
    "repair": {
        "label": "扩写",
        "description": "在初稿字数不足时定向扩写，不改动已成立的情节。",
    },
    "summary": {
        "label": "摘要",
        "description": "为每章生成 300–500 字摘要，并提炼第一章的文风基准。",
    },
    "calendar": {
        "label": "日历",
        "description": "把统计截止日换算成容易核对的中文日期。",
    },
}

ROLE_ORDER = ["planner", "writer", "repair", "summary", "calendar"]

# phase 是模型默认值的“按阶段自动”策略（沿用仅对 DeepSeek 官方接口附加参数的旧行为）；
# inherit 表示路由条目跟随模型默认值；显式挡位会作为 reasoning_effort 发送。
THINKING_EFFORTS = ("off", "low", "medium", "high", "max")
MODEL_THINKING_EFFORTS = ("phase", *THINKING_EFFORTS)
ROUTE_THINKING_EFFORTS = ("inherit", *THINKING_EFFORTS)
THINKING_PHASE = "phase"
THINKING_INHERIT = "inherit"

PROVIDER_PRESETS: dict[str, dict[str, str]] = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1"},
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com/v1"},
    "openrouter": {"label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1"},
    "siliconflow": {"label": "硅基流动", "base_url": "https://api.siliconflow.cn/v1"},
    "xiaomi": {"label": "小米 MiMo（Token Plan）", "base_url": "https://token-plan-cn.xiaomimimo.com/v1"},
    "custom": {"label": "OpenAI 兼容", "base_url": ""},
    "mock": {"label": "模拟模型", "base_url": "mock://local"},
}

BOOK_STATUS_LABELS = {
    "draft": "待规划",
    "queued": "排队中",
    "planning": "规划中",
    "waiting_approval": "等待确认规划",
    "writing": "写作中",
    "completed": "已完稿",
    "failed": "执行失败",
    "paused": "已暂停",
    "cancelled": "已取消",
}

JOB_STATUS_LABELS = {
    "queued": "排队中",
    "running": "执行中",
    "waiting_approval": "等待确认",
    "paused": "已暂停",
    "failed": "已停止",
    "completed": "已完成",
    "cancelled": "已取消",
}

PUBLICATION_STATUS_LABELS = {
    "queued": "排队中",
    "publishing": "发布中",
    "published": "已发布",
    "failed": "未发布",
    "needs_attention": "需人工核对",
    "cancelled": "已取消",
}

ACTIVE_JOB_STATUSES = ("queued", "running", "waiting_approval", "paused")
