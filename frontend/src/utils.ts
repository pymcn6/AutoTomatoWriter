import type {
  Audience,
  Book,
  BookProgress,
  BookStatus,
  BookWritePayload,
  ChapterSummary,
  JobStatus,
  ModelThinkingEffort,
  ModelWritePayload,
  OptionItem,
  Provider,
  PublicationStatus,
  RoleKey,
  RouteThinkingEffort,
  SignPattern,
  ThinkingEffort,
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

/** 已提交取消、但任务尚未进入终态（running 时后端只在步骤之间停止）。 */
export function isCancelPending(
  job: { status?: string | null; cancel_requested?: boolean | null } | null | undefined,
): boolean {
  return Boolean(job && job.cancel_requested && isActiveJob(job.status));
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

export const bookStatusMeta = (
  status: BookStatus | string | null | undefined,
  cancelRequested = false,
): StatusMeta => {
  if (
    cancelRequested &&
    status &&
    ["queued", "planning", "writing", "waiting_approval", "paused"].includes(status)
  ) {
    return { label: "正在停止", tone: "warning" };
  }
  return lookup(BOOK_STATUS, status);
};
export const jobStatusMeta = (
  status: JobStatus | string | null | undefined,
  cancelRequested = false,
): StatusMeta => {
  if (cancelRequested && isActiveJob(status)) {
    return { label: "正在停止", tone: "warning" };
  }
  return lookup(JOB_STATUS, status);
};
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
  polish: "自然叙事审校",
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
  xiaomi: "小米 MiMo（Token Plan）",
  custom: "OpenAI 兼容（自定义）",
  mock: "模拟模型",
};

export const providerLabel = (provider: Provider | string | null | undefined) =>
  (provider && PROVIDER_LABELS[provider as Provider]) || provider || "未知服务";

export function isXiaomiEndpoint(
  provider: Provider | string | null | undefined,
  baseUrl: string | null | undefined,
): boolean {
  if (provider === "xiaomi") return true;
  try {
    const host = new URL(baseUrl ?? "").hostname.toLowerCase();
    return host === "xiaomimimo.com" || host.endsWith(".xiaomimimo.com");
  } catch {
    return false;
  }
}

export const THINKING_EFFORT_LABELS: Record<ModelThinkingEffort | RouteThinkingEffort, string> = {
  phase: "按阶段自动",
  inherit: "跟随模型设置",
  off: "关闭",
  low: "低",
  medium: "中",
  high: "高",
  max: "最大",
};

export const thinkingEffortLabel = (effort: string | null | undefined): string =>
  (effort && THINKING_EFFORT_LABELS[effort as ModelThinkingEffort]) || effort || "按阶段自动";

export const EXPLICIT_THINKING_OPTIONS: ReadonlyArray<{ value: ThinkingEffort; label: string }> = [
  { value: "off", label: "关闭思考" },
  { value: "low", label: "低思考" },
  { value: "medium", label: "中思考" },
  { value: "high", label: "高思考" },
  { value: "max", label: "最大思考" },
];

export const MODEL_THINKING_OPTIONS: ReadonlyArray<{ value: ModelThinkingEffort; label: string }> = [
  { value: "phase", label: "按阶段自动（默认）" },
  ...EXPLICIT_THINKING_OPTIONS,
];

export const ROUTE_THINKING_OPTIONS: ReadonlyArray<{ value: RouteThinkingEffort; label: string }> = [
  { value: "inherit", label: "跟随模型设置" },
  ...EXPLICIT_THINKING_OPTIONS,
];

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
  xiaomi: {
    label: "小米 MiMo（Token Plan）",
    baseUrl: "https://token-plan-cn.xiaomimimo.com/v1",
    baseUrlPlaceholder: "https://token-plan-cn.xiaomimimo.com/v1",
    modelPlaceholder: "例如：mimo-v2.6-flash",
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

export const PROVIDER_ORDER: Provider[] = ["openai", "deepseek", "openrouter", "siliconflow", "xiaomi", "custom", "mock"];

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

/**
 * 与后端发布接口保持一致：只有 status === "completed" 的章节才可以发布。
 * word_count_pass 可能先于 status 单独提交，不能单独作为可发布依据。
 */
export function isChapterReady(chapter: Pick<ChapterSummary, "status">): boolean {
  return chapter.status === "completed";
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
  platform_labels: { id: string; name: string; group_id?: string; group_name?: string }[];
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

/** 后端在 min_words_per_chapter 为 0 或省略时，按目标字数的 80% 向下取整自动推导。 */
export function derivedMinWords(targetWords: number): number {
  return Number.isFinite(targetWords) && targetWords > 0 ? Math.floor(targetWords * 0.8) : 0;
}

/**
 * 后端没有单独的“最低字数自动”标记：存储值等于目标字数 80% 推导值时按自动处理，
 * 这样编辑表单不会把自动推导值当成显式值提交，修改目标字数后仍可自动跟随。
 */
export function isAutoMinWords(targetWords: number, minWords: number): boolean {
  if (!Number.isFinite(minWords) || minWords <= 0) return true;
  return Number.isFinite(targetWords) && minWords === derivedMinWords(targetWords);
}

export function bookToForm(book: Book): BookFormState {
  const targetWords = Number(book.target_words_per_chapter ?? 2000);
  const storedMinWords = Number(book.min_words_per_chapter ?? 0);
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
    min_words_per_chapter: String(isAutoMinWords(targetWords, storedMinWords) ? 0 : storedMinWords),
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

const REQUIRED_STORY_FIELDS: { key: keyof BookFormState; label: string; max: number }[] = [
  { key: "genre", label: "题材类型", max: 120 },
  { key: "tone", label: "作品基调", max: 2000 },
  { key: "core_hook", label: "核心钩子", max: 2000 },
  { key: "setting", label: "世界观与背景", max: 4000 },
  { key: "protagonist", label: "主角设定", max: 4000 },
  { key: "supporting", label: "重要配角", max: 4000 },
  { key: "main_conflict", label: "核心冲突", max: 4000 },
  { key: "innovation", label: "创新点", max: 2000 },
];

export function validateBookForm(
  form: BookFormState,
  labelCatalog: OptionItem[] = [],
  categoryCatalog: OptionItem[] = [],
  platformCatalogReady = false,
): BookFormErrors {
  const errors: BookFormErrors = {};

  const titleCount = countCharacters(form.title);
  if (titleCount === 0) errors.title = "请填写书名。";
  else if (titleCount < 2 || titleCount > 15) errors.title = "书名需为 2–15 个字符。";

  const synopsisCount = countCharacters(form.synopsis);
  if (synopsisCount === 0) errors.synopsis = "请填写作品简介。";
  else if (synopsisCount < 50 || synopsisCount > 500) errors.synopsis = "简介需为 50–500 个字符，请调整长度。";

  for (const field of REQUIRED_STORY_FIELDS) {
    const count = countCharacters(String(form[field.key]));
    if (count < 2) {
      errors[field.key] = `请填写${field.label}（至少 2 个字）。`;
    } else if (count > field.max) {
      errors[field.key] = `${field.label}不能超过 ${field.max} 个字符（当前 ${count} 个）。`;
    }
  }

  const extraNotesCount = countCharacters(form.extra_notes);
  if (extraNotesCount > 8000) {
    errors.extra_notes = `补充说明不能超过 8000 个字符（当前 ${extraNotesCount} 个）。`;
  }

  let total: number | null = null;
  const totalRaw = form.total_chapters.trim();
  if (!totalRaw) errors.total_chapters = "请填写总章节数。";
  else if (!/^\d+$/.test(totalRaw)) errors.total_chapters = "总章节数需为整数。";
  else {
    total = Number(totalRaw);
    if (!Number.isSafeInteger(total) || total < 1) {
      errors.total_chapters = "总章节数需为正整数，且不能超出可保存的数值范围。";
    } else errors.total_chapters = undefined;
  }

  let target: number | null = null;
  const targetRaw = form.target_words_per_chapter.trim();
  if (!targetRaw) errors.target_words_per_chapter = "请填写每章目标字数。";
  else if (!/^\d+$/.test(targetRaw)) errors.target_words_per_chapter = "目标字数需为整数。";
  else {
    target = Number(targetRaw);
    if (!Number.isSafeInteger(target) || target < 1) {
      errors.target_words_per_chapter = "目标字数需为正整数，且不能超出可保存的数值范围。";
    } else errors.target_words_per_chapter = undefined;
  }

  const minRaw = form.min_words_per_chapter.trim();
  if (!minRaw) errors.min_words_per_chapter = "请填写每章最低字数，0 表示自动校验。";
  else if (!/^\d+$/.test(minRaw)) errors.min_words_per_chapter = "最低字数需为整数。";
  else {
    const min = Number(minRaw);
    if (min === 0) errors.min_words_per_chapter = undefined;
    else if (!Number.isSafeInteger(min) || min < 0) {
      errors.min_words_per_chapter = "最低字数需为非负整数，且不能超出可保存的数值范围。";
    } else if (target !== null && min > target) errors.min_words_per_chapter = "最低字数不能高于每章目标字数。";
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
  } else if (countCharacters(categoryId) > 60) {
    errors.category = "分类 ID 不能超过 60 个字符。";
  } else if (countCharacters(categoryName) > 120) {
    errors.category = "分类名称不能超过 120 个字符。";
  } else if (
    categoryId &&
    (platformCatalogReady || categoryCatalog.length > 0) &&
    !categoryCatalog.some((item) => String(item.id) === categoryId)
  ) {
    errors.category = "该分类已失效或不是当前频向的主分类，请重新从平台列表选择。";
  }

  if (form.platform_labels.length > 20) {
    errors.platform_labels = `平台标签最多选择 20 个（当前 ${form.platform_labels.length} 个）。`;
  } else if (
    form.platform_labels.some((label) => {
      const id = String(label.id ?? "").trim();
      return !id || countCharacters(id) > 80;
    })
  ) {
    errors.platform_labels = "平台标签 ID 不能为空，且不能超过 80 个字符。";
  } else if (form.platform_labels.some((label) => countCharacters(String(label.name ?? "")) > 120)) {
    errors.platform_labels = "平台标签名称不能超过 120 个字符。";
  } else if (platformCatalogReady || labelCatalog.length > 0) {
    const catalogById = new Map(labelCatalog.map((item) => [String(item.id), item]));
    const invalidLabel = form.platform_labels.find((label) => {
      const catalogItem = catalogById.get(String(label.id));
      const groupId = String(catalogItem?.group_id ?? "").trim();
      const max = catalogItem?.max_count;
      return !catalogItem || !groupId || typeof max !== "number" || !Number.isInteger(max) || max < 0;
    });
    if (invalidLabel) {
      errors.platform_labels = `平台标签「${invalidLabel.name || invalidLabel.id}」已失效或缺少有效的分组限额，请取消后重新选择。`;
    } else {
      const groups = new Map<string, { name: string; count: number; max: number }>();
      for (const label of form.platform_labels) {
        const catalogItem = catalogById.get(String(label.id))!;
        const groupId = String(catalogItem.group_id).trim();
        const max = catalogItem.max_count!;
        const current = groups.get(groupId) ?? {
          name: catalogItem.group_name || groupId,
          count: 0,
          max,
        };
        current.count += 1;
        groups.set(groupId, current);
      }
      const exceeded = Array.from(groups.values()).filter((group) => group.count > group.max);
      if (exceeded.length > 0) {
        errors.platform_labels = exceeded
          .map((group) => `「${group.name}」最多选 ${group.max} 个，当前已选 ${group.count} 个`)
          .join("；") + "。请取消超出上限的标签。";
      } else {
        const selectedGroups = new Set(
          form.platform_labels.map((label) => String(catalogById.get(String(label.id))!.group_id ?? "")),
        );
        const requiredMissing = labelCatalog.find(
          (item) => item.required && item.group_id && !selectedGroups.has(String(item.group_id)),
        );
        if (requiredMissing) {
          errors.platform_labels = `请选择必选的平台标签分组：${requiredMissing.group_name || requiredMissing.group_id}。`;
        }
      }
    }
  }

  const protagonist1Count = countCharacters(form.platform_protagonist_1);
  if (protagonist1Count > 5) {
    errors.platform_protagonist_1 = `主角姓名 1 不能超过 5 个字符（当前 ${protagonist1Count} 个）。`;
  }
  const protagonist2Count = countCharacters(form.platform_protagonist_2);
  if (protagonist2Count > 5) {
    errors.platform_protagonist_2 = `主角姓名 2 不能超过 5 个字符（当前 ${protagonist2Count} 个）。`;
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
      .map((label) => ({
        id: String(label.id).trim(),
        name: String(label.name).trim(),
        ...(label.group_id ? { group_id: String(label.group_id).trim() } : {}),
        ...(label.group_name ? { group_name: String(label.group_name).trim() } : {}),
      }))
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
  // 后端 ChangeCodeRequest 设置了 str_strip_whitespace=True，长度与“是否相同”的判断都基于 trim 后的值。
  const currentTrimmed = current.trim();
  const nextTrimmed = next.trim();
  const confirmTrimmed = confirm.trim();
  if (!currentTrimmed) errors.current = "请输入当前授权码。";
  else if (countCharacters(currentTrimmed) > 256) errors.current = "当前授权码不能超过 256 个字符。";
  const nextCount = countCharacters(nextTrimmed);
  if (!next) errors.next = "请输入新授权码。";
  else if (!nextTrimmed) errors.next = "新授权码不能全为空格。";
  else if (nextCount < 8 || nextCount > 64) errors.next = "新授权码需为 8–64 位（不包含首尾空格）。";
  else if (nextTrimmed === currentTrimmed) errors.next = "新授权码不能与当前授权码相同。";
  if (!confirm) errors.confirm = "请再次输入新授权码。";
  else if (!confirmTrimmed) errors.confirm = "请再次输入新授权码。";
  else if (confirmTrimmed !== nextTrimmed) errors.confirm = "两次输入的新授权码不一致。";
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
  thinking_effort: ModelThinkingEffort;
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
  thinking_effort: "phase",
  enabled: true,
};

export type ModelFormErrors = Partial<Record<keyof ModelFormState | "form", string>>;

export interface ModelFormContext {
  isEdit: boolean;
  hasKey: boolean;
  /** 编辑前的服务商；切换服务商后，后端不会沿用旧密钥。 */
  initialProvider?: Provider;
  /** 编辑前的接口地址；改变请求目的地后必须重新填写 API Key。 */
  initialBaseUrl?: string;
}

export function validateModelForm(form: ModelFormState, context: ModelFormContext): ModelFormErrors {
  const errors: ModelFormErrors = {};
  const nameCount = countCharacters(form.name);
  if (nameCount === 0) errors.name = "请填写显示名称。";
  else if (nameCount > 80) errors.name = `显示名称不能超过 80 个字符（当前 ${nameCount} 个）。`;
  const modelNameCount = countCharacters(form.model_name);
  if (modelNameCount === 0) errors.model_name = "请填写模型名称。";
  else if (modelNameCount > 200) errors.model_name = `模型名称不能超过 200 个字符（当前 ${modelNameCount} 个）。`;
  if (form.provider !== "mock") {
    const baseUrl = form.base_url.trim();
    if (!baseUrl) errors.base_url = "请填写接口地址（Base URL）。";
    else if (countCharacters(baseUrl) > 500) errors.base_url = "接口地址不能超过 500 个字符。";
    else if (!/^https?:\/\/\S+$/i.test(baseUrl)) {
      errors.base_url = "接口地址需以 http:// 或 https:// 开头。";
    }
  }
  if (form.provider !== "mock") {
    const providerChanged = Boolean(context.initialProvider && context.initialProvider !== form.provider);
    const baseUrlChanged =
      typeof context.initialBaseUrl === "string" &&
      context.initialBaseUrl.trim().replace(/\/+$/, "") !== form.base_url.trim().replace(/\/+$/, "");
    const destinationChanged = providerChanged || baseUrlChanged;
    const keyRequired = !context.isEdit || destinationChanged || !context.hasKey;
    const keyCount = countCharacters(form.api_key);
    if (keyCount > 4000) {
      errors.api_key = `API Key 不能超过 4000 个字符（当前 ${keyCount} 个）。`;
    } else if (keyRequired && keyCount === 0) {
      errors.api_key = providerChanged
        ? "切换服务商后需要重新填写 API Key。"
        : baseUrlChanged
          ? "修改接口地址后需要重新填写 API Key，旧密钥不会发送到新地址。"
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
    thinking_effort: form.thinking_effort,
    enabled: form.enabled,
  };
  const key = form.api_key.trim();
  if (!isMock && key) payload.api_key = key;
  return payload;
}

/**
 * 登录成功后只恢复同源的站内路径（path + search + hash），拒绝外部地址与登录页自身。
 */
export function resolveSafeRedirect(raw: unknown, fallback = "/"): string {
  if (typeof raw !== "string") return fallback;
  const candidate = raw.trim();
  if (!candidate.startsWith("/") || candidate.startsWith("//") || candidate.startsWith("/\\")) return fallback;
  try {
    const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost";
    const resolved = new URL(candidate, origin);
    if (resolved.origin !== origin) return fallback;
    if (resolved.pathname === "/login" || resolved.pathname === "/change-code") return fallback;
    return `${resolved.pathname}${resolved.search}${resolved.hash}`;
  } catch {
    return fallback;
  }
}
