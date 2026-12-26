import type {
  Audience,
  Book,
  BookProgress,
  BookStatus,
  BookWritePayload,
  ChapterSummary,
  JobStatus,
  ModelWritePayload,
  Provider,
  PublicationStatus,
  RoleKey,
  SignPattern,
} from "./api";

/* -------------------------------------------------------------------------- */
/* 状态与文案                                                                  */
/* -------------------------------------------------------------------------- */

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

export interface StatusMeta {
  label: string;
  tone: Tone;
}

export const ACTIVE_JOB_STATUSES: string[] = ["queued", "running", "waiting_approval", "paused"];
export const POLLING_BOOK_STATUSES: string[] = ["queued", "planning", "writing", "waiting_approval"];

export function isActiveJob(status: string | null | undefined): boolean {
  return Boolean(status && ACTIVE_JOB_STATUSES.includes(status));
}

const BOOK_STATUS: Record<string, StatusMeta> = {
  draft: { label: "待规划", tone: "neutral" },
  queued: { label: "排队中", tone: "info" },
  planning: { label: "规划中", tone: "accent" },
  waiting_approval: { label: "等待确认规划", tone: "warning" },
  writing: { label: "写作中", tone: "accent" },
  completed: { label: "已完稿", tone: "success" },
  failed: { label: "执行失败", tone: "danger" },
  paused: { label: "已暂停", tone: "warning" },
  cancelled: { label: "已取消", tone: "neutral" },
};

const JOB_STATUS: Record<string, StatusMeta> = {
  queued: { label: "排队中", tone: "info" },
  running: { label: "执行中", tone: "accent" },
  waiting_approval: { label: "等待确认规划", tone: "warning" },
  paused: { label: "已暂停", tone: "warning" },
  failed: { label: "已停止", tone: "danger" },
  completed: { label: "已完成", tone: "success" },
  cancelled: { label: "已取消", tone: "neutral" },
};

const PUBLICATION_STATUS: Record<string, StatusMeta> = {
  queued: { label: "排队中", tone: "info" },
  publishing: { label: "发布中", tone: "accent" },
  published: { label: "已发布", tone: "success" },
  failed: { label: "未发布", tone: "danger" },
  needs_attention: { label: "需人工核对", tone: "warning" },
  cancelled: { label: "已取消", tone: "neutral" },
};

const CHAPTER_STATUS: Record<string, StatusMeta> = {
  pending: { label: "待生成", tone: "neutral" },
  queued: { label: "排队中", tone: "info" },
  planning: { label: "构思中", tone: "info" },
  writing: { label: "生成中", tone: "accent" },
  generating: { label: "生成中", tone: "accent" },
  reviewing: { label: "校验中", tone: "accent" },
  repairing: { label: "修复中", tone: "accent" },
  completed: { label: "已生成", tone: "success" },
  published: { label: "已发布", tone: "success" },
  failed: { label: "生成失败", tone: "danger" },
  cancelled: { label: "已取消", tone: "neutral" },
  needs_revision: { label: "待修复", tone: "warning" },
  skipped: { label: "已跳过", tone: "neutral" },
};

function lookup(map: Record<string, StatusMeta>, status: string | null | undefined): StatusMeta {
  if (!status) return { label: "未知状态", tone: "neutral" };
  return map[status] ?? { label: status, tone: "neutral" };
}

export const bookStatusMeta = (status: BookStatus | string | null | undefined) => lookup(BOOK_STATUS, status);
export const jobStatusMeta = (status: JobStatus | string | null | undefined) => lookup(JOB_STATUS, status);
export const publicationStatusMeta = (status: PublicationStatus | string | null | undefined) => lookup(PUBLICATION_STATUS, status);
export const chapterStatusMeta = (status: string | null | undefined) => lookup(CHAPTER_STATUS, status);

const FANQIE_CHECK: Record<string, StatusMeta> = {
  never: { label: "尚未探测", tone: "neutral" },
  untested: { label: "等待探测", tone: "neutral" },
  ok: { label: "登录有效", tone: "success" },
  error: { label: "探测失败", tone: "danger" },
  auth_error: { label: "登录已失效", tone: "danger" },
  rate_limited: { label: "平台限流", tone: "warning" },
};

export const fanqieCheckMeta = (status: string | null | undefined) => lookup(FANQIE_CHECK, status);

const FANQIE_LOGIN: Record<string, StatusMeta> = {
  waiting_scan: { label: "等待扫码", tone: "info" },
  scanned: { label: "已扫码", tone: "accent" },
  confirming: { label: "待确认", tone: "accent" },
  connecting: { label: "正在验证", tone: "info" },
  connected: { label: "已登录", tone: "success" },
  expired: { label: "二维码过期", tone: "warning" },
  cancelled: { label: "已取消", tone: "neutral" },
};

export const fanqieLoginMeta = (status: string | null | undefined) => lookup(FANQIE_LOGIN, status);

const RULES_CHECK: Record<string, StatusMeta> = {
  never: { label: "尚未检查", tone: "neutral" },
  ok: { label: "检查成功", tone: "success" },
  updated: { label: "规则已更新", tone: "success" },
  error: { label: "检查失败", tone: "danger" },
  failed: { label: "检查失败", tone: "danger" },
  rate_limited: { label: "请求受限", tone: "warning" },
};

export function rulesCheckMeta(status: string | null | undefined): StatusMeta {
  if (!status) return { label: "尚未检查", tone: "neutral" };
  return RULES_CHECK[status] ?? { label: status, tone: "neutral" };
}

const STAGE_LABELS: Record<string, string> = {
  queued: "排队等待",
  planning: "生成规划",
  plan: "生成规划",
  outline: "拟定大纲",
  approval: "等待确认规划",
  waiting_approval: "等待确认规划",
  writing: "写作正文",
  write: "写作正文",
  chapter: "章节写作",
  draft: "章节初稿",
  review: "校验",
  repair: "扩写与修复",
  summary: "生成摘要",
  publish: "发布章节",
  publishing: "发布章节",
  completed: "已完成",
  complete: "已完成",
  done: "已完成",
  failed: "执行失败",
  paused: "已暂停",
  cancelled: "已取消",
};

export function stageLabel(stage: string | null | undefined): string {
  if (!stage) return "尚未开始";
  return STAGE_LABELS[stage] ?? stage;
}

const AUDIENCE_LABELS: Record<Audience, string> = { male: "男频", female: "女频" };
export const audienceLabel = (audience: Audience | string | null | undefined) =>
  audience === "female" ? AUDIENCE_LABELS.female : audience === "male" ? AUDIENCE_LABELS.male : "未设置";

export const signPatternLabel = (pattern: SignPattern | string | null | undefined) =>
  pattern === "1" ? "完结作品（1）" : pattern === "0" ? "连载作品（0）" : "未设置";

export const PROVIDER_LABELS: Record<Provider, string> = {
  openai: "OpenAI",
  deepseek: "DeepSeek",
  openrouter: "OpenRouter",
  siliconflow: "硅基流动",
  custom: "OpenAI 兼容（自定义）",
  mock: "模拟模型",
};

export const providerLabel = (provider: Provider | string | null | undefined) =>
  (provider && PROVIDER_LABELS[provider as Provider]) || provider || "未知服务";

export interface ProviderPreset {
  label: string;
  baseUrl: string;
  baseUrlPlaceholder: string;
  modelPlaceholder: string;
  needsKey: boolean;
}

export const PROVIDER_PRESETS: Record<Provider, ProviderPreset> = {
  openai: {
    label: "OpenAI",
    baseUrl: "https://api.openai.com/v1",
    baseUrlPlaceholder: "https://api.openai.com/v1",
    modelPlaceholder: "例如：gpt-4.1-mini",
    needsKey: true,
  },
  deepseek: {
    label: "DeepSeek",
    baseUrl: "https://api.deepseek.com/v1",
    baseUrlPlaceholder: "https://api.deepseek.com/v1",
    modelPlaceholder: "例如：deepseek-chat",
    needsKey: true,
  },
  openrouter: {
    label: "OpenRouter",
    baseUrl: "https://openrouter.ai/api/v1",
    baseUrlPlaceholder: "https://openrouter.ai/api/v1",
    modelPlaceholder: "例如：openai/gpt-4.1-mini",
    needsKey: true,
  },
  siliconflow: {
    label: "硅基流动",
    baseUrl: "https://api.siliconflow.cn/v1",
    baseUrlPlaceholder: "https://api.siliconflow.cn/v1",
    modelPlaceholder: "例如：deepseek-ai/DeepSeek-V3",
    needsKey: true,
  },
  custom: {
    label: "OpenAI 兼容（自定义）",
    baseUrl: "",
    baseUrlPlaceholder: "https://your-provider.example/v1",
    modelPlaceholder: "填写服务端提供的模型名称",
    needsKey: false,
  },
  mock: {
    label: "模拟模型",
    baseUrl: "mock://local",
    baseUrlPlaceholder: "mock://local（内置模拟，无需联网）",
    modelPlaceholder: "例如：mock-writer",
    needsKey: false,
  },
};

export const PROVIDER_ORDER: Provider[] = ["openai", "deepseek", "openrouter", "siliconflow", "custom", "mock"];

export interface RoleDef {
  key: RoleKey;
  label: string;
  description: string;
}

export const ROLE_DEFS: RoleDef[] = [
  { key: "planner", label: "规划", description: "生成分章大纲、人物设定与文风基准。" },
  { key: "writer", label: "写作", description: "按大纲写出章节初稿。" },
  { key: "repair", label: "扩写与修复", description: "初稿字数不足时定向扩写，不改动已成立的情节。" },
  { key: "summary", label: "摘要", description: "为每章生成 300–500 字摘要，并提炼第一章的文风基准。" },
  { key: "calendar", label: "节奏日历", description: "把统计截止日换算成容易核对的中文日期。" },
];

export function roleLabel(role: string): string {
  return ROLE_DEFS.find((item) => item.key === role)?.label ?? role;
}

/* -------------------------------------------------------------------------- */
/* 格式化                                                                      */
/* -------------------------------------------------------------------------- */

function pad2(value: number): string {
  return String(value).padStart(2, "0");
}

/**
 * 后端时间可能是带时区的 ISO 字符串，也可能是不带时区的 UTC 时间。
 * 后者按 UTC 解析后转换为浏览器本地时间显示。
 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const raw = value.trim();
  if (!raw) return "—";
  const hasZone = /(?:[zZ]|[+-]\d{2}:?\d{2})$/.test(raw);
  const normalized = (hasZone ? raw : `${raw}Z`).replace(" ", "T");
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return raw;
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ${pad2(date.getHours())}:${pad2(date.getMinutes())}`;
}

export function formatShortDate(value: string | null | undefined): string {
  const full = formatDateTime(value);
  return full.length >= 16 ? full.slice(0, 10) : full;
}

const NUMBER_FORMAT = new Intl.NumberFormat("zh-CN");
export function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return NUMBER_FORMAT.format(value);
}

export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 继续尝试兼容方案。
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(area);
    return ok;
  } catch {
    return false;
  }
}

/* -------------------------------------------------------------------------- */
/* 书籍进度与可发布判断                                                        */
/* -------------------------------------------------------------------------- */

export function resolveBookProgress(book: Book, chapters?: ChapterSummary[]): BookProgress {
  if (chapters) {
    const completed = chapters.filter((chapter) => isChapterReady(chapter)).length;
    const published = chapters.filter((chapter) => chapter.publication?.status === "published").length;
    return {
      completed_chapters: completed,
      published_chapters: published,
      total_chapters: book.total_chapters,
    };
  }
  return (
    book.progress ?? {
      completed_chapters: 0,
      published_chapters: 0,
      total_chapters: book.total_chapters,
    }
  );
}

export function isChapterReady(chapter: Pick<ChapterSummary, "status" | "word_count_pass">): boolean {
  if (chapter.word_count_pass) return true;
  return chapter.status === "completed" || chapter.status === "published";
}

export function percent(value: number, total: number): number {
  if (!Number.isFinite(value) || !Number.isFinite(total) || total <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((value / total) * 100)));
}

/* -------------------------------------------------------------------------- */
/* 表单：新建 / 编辑书籍                                                       */
/* -------------------------------------------------------------------------- */

export interface BookFormState {
  title: string;
  synopsis: string;
  genre: string;
  audience: Audience;
  tone: string;
  core_hook: string;
  setting: string;
  protagonist: string;
  supporting: string;
  main_conflict: string;
  innovation: string;
  extra_notes: string;
  total_chapters: string;
  target_words_per_chapter: string;
  min_words_per_chapter: string;
  auto_publish: boolean;
  pause_after_planning: boolean;
  sign_pattern: SignPattern;
  platform_category_id: string;
  platform_category_name: string;
  platform_labels: { id: string; name: string }[];
  platform_protagonist_1: string;
  platform_protagonist_2: string;
}

export const EMPTY_BOOK_FORM: BookFormState = {
  title: "",
  synopsis: "",
  genre: "",
  audience: "male",
  tone: "",
  core_hook: "",
  setting: "",
  protagonist: "",
  supporting: "",
  main_conflict: "",
  innovation: "",
  extra_notes: "",
  total_chapters: "30",
  target_words_per_chapter: "2000",
  min_words_per_chapter: "0",
  auto_publish: true,
  pause_after_planning: false,
  sign_pattern: "1",
  platform_category_id: "",
  platform_category_name: "",
  platform_labels: [],
  platform_protagonist_1: "",
  platform_protagonist_2: "",
};

export function bookToForm(book: Book): BookFormState {
  return {
    title: book.title ?? "",
    synopsis: book.synopsis ?? "",
    genre: book.genre ?? "",
    audience: book.audience === "female" ? "female" : "male",
    tone: book.tone ?? "",
    core_hook: book.core_hook ?? "",
    setting: book.setting ?? "",
    protagonist: book.protagonist ?? "",
    supporting: book.supporting ?? "",
    main_conflict: book.main_conflict ?? "",
    innovation: book.innovation ?? "",
    extra_notes: book.extra_notes ?? "",
    total_chapters: String(book.total_chapters ?? 30),
    target_words_per_chapter: String(book.target_words_per_chapter ?? 2000),
    min_words_per_chapter: String(book.min_words_per_chapter ?? 0),
    auto_publish: Boolean(book.auto_publish),
    pause_after_planning: Boolean(book.pause_after_planning),
    sign_pattern: book.sign_pattern === "0" ? "0" : "1",
    platform_category_id: book.platform_category_id ?? "",
    platform_category_name: book.platform_category_name ?? "",
    platform_labels: Array.isArray(book.platform_labels) ? book.platform_labels : [],
    platform_protagonist_1: book.platform_protagonist_1 ?? "",
    platform_protagonist_2: book.platform_protagonist_2 ?? "",
  };
}

export type BookFormErrors = Partial<Record<keyof BookFormState | "category", string>>;

export function countCharacters(value: string | null | undefined): number {
  return Array.from((value ?? "").trim()).length;
}

const REQUIRED_STORY_FIELDS: { key: keyof BookFormState; label: string }[] = [
  { key: "genre", label: "题材类型" },
  { key: "tone", label: "作品基调" },
  { key: "core_hook", label: "核心钩子" },
  { key: "setting", label: "世界观与背景" },
  { key: "protagonist", label: "主角设定" },
  { key: "supporting", label: "重要配角" },
  { key: "main_conflict", label: "核心冲突" },
  { key: "innovation", label: "创新点" },
];

export function validateBookForm(form: BookFormState): BookFormErrors {
  const errors: BookFormErrors = {};

  const titleCount = countCharacters(form.title);
  if (titleCount === 0) errors.title = "请填写书名。";
  else if (titleCount < 2 || titleCount > 15) errors.title = "书名需为 2–15 个字符。";

  const synopsisCount = countCharacters(form.synopsis);
  if (synopsisCount === 0) errors.synopsis = "请填写作品简介。";
  else if (synopsisCount < 50 || synopsisCount > 500) errors.synopsis = "简介需为 50–500 个字符，请调整长度。";

  for (const field of REQUIRED_STORY_FIELDS) {
    if (countCharacters(String(form[field.key])) < 2) {
      errors[field.key] = `请填写${field.label}（至少 2 个字）。`;
    }
  }

  let total: number | null = null;
  const totalRaw = form.total_chapters.trim();
  if (!totalRaw) errors.total_chapters = "请填写总章节数。";
  else if (!/^\d+$/.test(totalRaw)) errors.total_chapters = "总章节数需为整数。";
  else {
    total = Number(totalRaw);
    if (total < 5 || total > 200) errors.total_chapters = "总章节数需在 5–200 之间。";
    else errors.total_chapters = undefined;
  }

  let target: number | null = null;
  const targetRaw = form.target_words_per_chapter.trim();
  if (!targetRaw) errors.target_words_per_chapter = "请填写每章目标字数。";
  else if (!/^\d+$/.test(targetRaw)) errors.target_words_per_chapter = "目标字数需为整数。";
  else {
    target = Number(targetRaw);
    if (target < 1500 || target > 10000) errors.target_words_per_chapter = "目标字数需在 1500–10000 之间。";
    else errors.target_words_per_chapter = undefined;
  }

  const minRaw = form.min_words_per_chapter.trim();
  if (!minRaw) errors.min_words_per_chapter = "请填写每章最低字数，0 表示自动校验。";
  else if (!/^\d+$/.test(minRaw)) errors.min_words_per_chapter = "最低字数需为整数。";
  else {
    const min = Number(minRaw);
    if (min === 0) errors.min_words_per_chapter = undefined;
    else if (min < 1000) errors.min_words_per_chapter = "最低字数需为 0，或不少于 1000 字。";
    else if (target !== null && min > target) errors.min_words_per_chapter = "最低字数不能高于每章目标字数。";
    else if (min > 10000) errors.min_words_per_chapter = "最低字数不能高于 10000 字。";
    else errors.min_words_per_chapter = undefined;
  }

  if (form.sign_pattern !== "1" && form.sign_pattern !== "0") {
    errors.sign_pattern = "请选择签约方式。";
  }
  if (form.audience !== "male" && form.audience !== "female") {
    errors.audience = "请选择读者频向。";
  }

  const categoryId = form.platform_category_id.trim();
  const categoryName = form.platform_category_name.trim();
  if (Boolean(categoryId) !== Boolean(categoryName)) {
    errors.category = "请同时填写分类 ID 与分类名称，或两项都留空。";
  }

  return errors;
}

export function buildBookPayload(form: BookFormState): BookWritePayload {
  return {
    title: form.title.trim(),
    synopsis: form.synopsis.trim(),
    genre: form.genre.trim(),
    audience: form.audience,
    tone: form.tone.trim(),
    core_hook: form.core_hook.trim(),
    setting: form.setting.trim(),
    protagonist: form.protagonist.trim(),
    supporting: form.supporting.trim(),
    main_conflict: form.main_conflict.trim(),
    innovation: form.innovation.trim(),
    extra_notes: form.extra_notes.trim(),
    total_chapters: Number(form.total_chapters),
    target_words_per_chapter: Number(form.target_words_per_chapter),
    min_words_per_chapter: Number(form.min_words_per_chapter),
    auto_publish: form.auto_publish,
    pause_after_planning: form.pause_after_planning,
    sign_pattern: form.sign_pattern,
    platform_category_id: form.platform_category_id.trim(),
    platform_category_name: form.platform_category_name.trim(),
    platform_labels: form.platform_labels
      .map((label) => ({ id: String(label.id).trim(), name: String(label.name).trim() }))
      .filter((label) => label.id || label.name),
    platform_protagonist_1: form.platform_protagonist_1.trim(),
    platform_protagonist_2: form.platform_protagonist_2.trim(),
  };
}

/* -------------------------------------------------------------------------- */
/* 表单：授权码与模型                                                          */
/* -------------------------------------------------------------------------- */

export interface CodeChangeErrors {
  current?: string;
  next?: string;
  confirm?: string;
}

export function validateCodeChange(current: string, next: string, confirm: string): CodeChangeErrors {
  const errors: CodeChangeErrors = {};
  const currentTrimmed = current.trim();
  if (!currentTrimmed) errors.current = "请输入当前授权码。";
  if (!next) errors.next = "请输入新授权码。";
  else if (!next.trim()) errors.next = "新授权码不能全为空格。";
  else if (next.length < 8 || next.length > 64) errors.next = "新授权码需为 8–64 位。";
  else if (next === currentTrimmed) errors.next = "新授权码不能与当前授权码相同。";
  if (!confirm) errors.confirm = "请再次输入新授权码。";
  else if (confirm !== next) errors.confirm = "两次输入的新授权码不一致。";
  return errors;
}

export interface ModelFormState {
  name: string;
  provider: Provider;
  base_url: string;
  model_name: string;
  api_key: string;
  context_window: string;
  max_output_tokens: string;
  temperature: string;
  timeout_seconds: string;
  enabled: boolean;
}

export const DEFAULT_MODEL_FORM: ModelFormState = {
  name: "",
  provider: "deepseek",
  base_url: PROVIDER_PRESETS.deepseek.baseUrl,
  model_name: "",
  api_key: "",
  context_window: "64000",
  max_output_tokens: "4096",
  temperature: "0.7",
  timeout_seconds: "120",
  enabled: true,
};

export type ModelFormErrors = Partial<Record<keyof ModelFormState | "form", string>>;

export interface ModelFormContext {
  isEdit: boolean;
  hasKey: boolean;
  /** 编辑前的服务商；切换服务商后，后端不会沿用旧密钥。 */
  initialProvider?: Provider;
}

export function validateModelForm(form: ModelFormState, context: ModelFormContext): ModelFormErrors {
  const errors: ModelFormErrors = {};
  if (!form.name.trim()) errors.name = "请填写显示名称。";
  if (!form.model_name.trim()) errors.model_name = "请填写模型名称。";
  if (form.provider !== "mock") {
    if (!form.base_url.trim()) errors.base_url = "请填写接口地址（Base URL）。";
    else if (!/^https?:\/\/\S+$/i.test(form.base_url.trim())) {
      errors.base_url = "接口地址需以 http:// 或 https:// 开头。";
    }
  }
  if (form.provider !== "mock") {
    const providerChanged = Boolean(context.initialProvider && context.initialProvider !== form.provider);
    const keyRequired = !context.isEdit || providerChanged || !context.hasKey;
    if (keyRequired && !form.api_key.trim()) {
      errors.api_key = providerChanged
        ? "切换服务商后需要重新填写 API Key。"
        : !context.isEdit
          ? "真实模型需要填写 API Key；仅模拟模型可以不填。"
          : "当前模型尚未保存 API Key，请填写。";
    }
  }

  const numericRules: Array<{
    key: "context_window" | "max_output_tokens" | "temperature" | "timeout_seconds";
    label: string;
  }> = [
    { key: "context_window", label: "上下文窗口" },
    { key: "max_output_tokens", label: "最大输出" },
    { key: "temperature", label: "温度" },
    { key: "timeout_seconds", label: "超时时间" },
  ];
  for (const rule of numericRules) {
    const raw = form[rule.key].trim();
    if (!raw) {
      errors[rule.key] = `请填写${rule.label}。`;
      continue;
    }
    const value = Number(raw);
    if (!Number.isFinite(value)) {
      errors[rule.key] = `${rule.label}需为数字。`;
      continue;
    }
    if (rule.key === "temperature") {
      if (value < 0 || value > 2) errors[rule.key] = "温度需在 0–2 之间。";
    } else if (rule.key === "context_window") {
      if (!Number.isInteger(value) || value < 1024 || value > 2_000_000) {
        errors[rule.key] = "上下文窗口需为 1024–2000000 之间的整数。";
      }
    } else if (rule.key === "max_output_tokens") {
      if (!Number.isInteger(value) || value < 64 || value > 131072) {
        errors[rule.key] = "最大输出需为 64–131072 之间的整数。";
      }
    } else if (rule.key === "timeout_seconds") {
      if (!Number.isInteger(value) || value < 5 || value > 1200) {
        errors[rule.key] = "超时时间需为 5–1200 之间的整数（秒）。";
      }
    }
  }
  return errors;
}

export function buildModelPayload(form: ModelFormState): ModelWritePayload {
  const isMock = form.provider === "mock";
  const payload: ModelWritePayload = {
    name: form.name.trim(),
    provider: form.provider,
    base_url: isMock ? PROVIDER_PRESETS.mock.baseUrl : form.base_url.trim(),
    model_name: form.model_name.trim(),
    context_window: Number(form.context_window),
    max_output_tokens: Number(form.max_output_tokens),
    temperature: Number(form.temperature),
    timeout_seconds: Number(form.timeout_seconds),
    enabled: form.enabled,
  };
  const key = form.api_key.trim();
  if (!isMock && key) payload.api_key = key;
  return payload;
}
