export type BookStatus =
  | "draft"
  | "queued"
  | "planning"
  | "waiting_approval"
  | "writing"
  | "completed"
  | "failed"
  | "paused"
  | "cancelled";

export type JobStatus =
  | "queued"
  | "running"
  | "waiting_approval"
  | "paused"
  | "failed"
  | "completed"
  | "cancelled";

export type PublicationStatus =
  | "queued"
  | "publishing"
  | "published"
  | "failed"
  | "needs_attention"
  | "cancelled";

export type Audience = "male" | "female";
export type SignPattern = "1" | "0";
export type Provider = "openai" | "deepseek" | "openrouter" | "siliconflow" | "xiaomi" | "custom" | "mock";
export type RoleKey = "planner" | "writer" | "repair" | "summary" | "calendar";
export type ThinkingEffort = "off" | "low" | "medium" | "high" | "max";
export type ModelThinkingEffort = "phase" | ThinkingEffort;
export type RouteThinkingEffort = "inherit" | ThinkingEffort;

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  skipAuthEvent?: boolean;
}

export interface PlatformLabel {
  id: string;
  name: string;
  group_id?: string;
  group_name?: string;
}

export interface PublicationSummary {
  id: number;
  status: PublicationStatus;
  error_code: string | null;
  error_message: string | null;
  attempts: number;
  fanqie_item_id: string | null;
  updated_at: string;
}

export interface Publication extends PublicationSummary {
  book_id?: number;
  chapter_id?: number;
  title?: string;
}

export interface ChapterSummary {
  id: number;
  book_id: number;
  chapter_number: number;
  title: string;
  status: string;
  word_count: number | null;
  word_count_pass: boolean;
  retry_count: number;
  last_error: string | null;
  summary: string | null;
  publication: PublicationSummary | null;
}

export interface ChapterDetail extends ChapterSummary {
  content_md: string;
}

export interface JobEvent {
  id: number;
  chapter_number: number | null;
  level: string;
  step: string;
  message: string;
  created_at: string;
}

export interface Job {
  id: number;
  book_id: number;
  status: JobStatus;
  pause_requested?: boolean;
  cancel_requested?: boolean;
  plan_approved?: boolean;
  auto_publish?: boolean;
  current_stage: string;
  current_chapter: number | null;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export interface JobListItem extends Job {
  book_title?: string;
}

export interface JobDetail extends Job {
  book_title?: string;
  events: JobEvent[];
}

export interface Book {
  id: number;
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
  total_chapters: number;
  min_words_per_chapter: number;
  target_words_per_chapter: number;
  auto_publish: boolean;
  pause_after_planning: boolean;
  sign_pattern: SignPattern;
  platform_category_id: string | null;
  platform_category_name: string | null;
  platform_labels: PlatformLabel[];
  platform_protagonist_1: string | null;
  platform_protagonist_2: string | null;
  status: BookStatus;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
  fanqie_book_id: string | null;
  progress?: BookProgress;
  latest_job?: Job | null;
}

export interface BookProgress {
  completed_chapters: number;
  published_chapters: number;
  total_chapters: number;
}

export interface BookPlan {
  outline?: unknown;
  writing_plan?: unknown;
  outline_md?: string | null;
  characters_md?: string | null;
  style_md?: string | null;
}

export interface BookDetail extends Book {
  chapters: ChapterSummary[];
  latest_job: Job | null;
  plan?: BookPlan | null;
}

export interface BookWritePayload {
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
  total_chapters: number;
  target_words_per_chapter: number;
  min_words_per_chapter: number;
  auto_publish: boolean;
  pause_after_planning: boolean;
  sign_pattern: SignPattern;
  platform_category_id: string;
  platform_category_name: string;
  platform_labels: PlatformLabel[];
  platform_protagonist_1: string;
  platform_protagonist_2: string;
}

export interface AuthStatus {
  authenticated: boolean;
  must_change_code: boolean;
}

export interface LLMModel {
  id: number;
  name: string;
  provider: Provider;
  base_url: string;
  model_name: string;
  key_hint: string;
  has_key: boolean;
  context_window: number;
  max_output_tokens: number;
  temperature: number;
  timeout_seconds: number;
  thinking_effort: ModelThinkingEffort;
  enabled: boolean;
  roles?: string[];
  created_at: string;
  updated_at: string;
}

export interface ModelWritePayload {
  name: string;
  provider: Provider;
  base_url: string;
  model_name: string;
  api_key?: string;
  context_window: number;
  max_output_tokens: number;
  temperature: number;
  timeout_seconds: number;
  thinking_effort: ModelThinkingEffort;
  enabled: boolean;
}

export interface RouteEntry {
  model_id: number;
  thinking_effort: RouteThinkingEffort;
}

export interface RoutesResponse {
  roles: RoleKey[] | string[];
  /** 兼容旧客户端的去重模型 ID 列表。 */
  routes: Record<string, number[]>;
  /** 带思考挡位的完整路由；同一模型可出现多次。 */
  route_entries?: Record<string, RouteEntry[]>;
}

export interface ModelTestResult {
  ok: boolean;
  text: string;
  latency_ms: number;
  model_name: string;
}

export type FanqieCheckStatus = "never" | "untested" | "ok" | "error" | "auth_error" | "rate_limited";

export interface FanqieStatus {
  configured: boolean;
  updated_at: string | null;
  last_checked_at: string | null;
  last_check_status: FanqieCheckStatus;
  last_check_message: string;
}

export interface FanqieCookieLoginPayload {
  cookie: string;
  /** 通常留空；仅在服务端自动申请写令牌失败时作为备用项提交。 */
  csrf_token?: string;
}

export interface OptionItem {
  id: string;
  name: string;
  group_id?: string;
  group_name?: string;
  max_count?: number;
  required?: boolean;
}

export interface RulesMeta {
  revision: number;
  updated_at: string;
  installed_at: string;
  source: string;
  sha256: string;
  feed_url: string;
  last_checked_at: string | null;
  last_check_status: string;
  last_check_message: string;
}

export interface RulesContent extends RulesMeta {
  rules: unknown;
}

export interface RulesRefreshResult {
  ok: boolean;
  updated: boolean;
  revision: number;
  message: string;
  checked_at: string;
}

export interface HealthResponse {
  status: string;
}

/* -------------------------------------------------------------------------- */
/* 错误处理                                                                    */
/* -------------------------------------------------------------------------- */

const STATUS_MESSAGES: Record<number, string> = {
  400: "请求内容有误，请检查后重试。",
  401: "登录已失效，请重新输入授权码。",
  403: "没有权限执行此操作。",
  404: "没有找到请求的内容。",
  409: "当前状态不允许执行此操作。",
  413: "提交的内容过大。",
  422: "提交内容有误，请检查填写项。",
  429: "操作过于频繁，请稍后再试。",
  500: "服务暂时不可用，请稍后再试。",
  502: "外部服务暂时不可用，请稍后重试。",
  503: "服务暂时不可用，请稍后再试。",
};

const CONTROL_CHARS = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g;

function cleanText(value: unknown, maxLength = 300): string {
  if (typeof value !== "string") return "";
  return value.replace(CONTROL_CHARS, " ").replace(/\s+/g, " ").trim().slice(0, maxLength);
}

function detailToText(item: unknown): string {
  if (typeof item === "string") return cleanText(item, 160);
  if (!item || typeof item !== "object") return "";
  const record = item as Record<string, unknown>;
  let message = cleanText(record.msg ?? record.message ?? record.detail, 160);
  const location = Array.isArray(record.loc)
    ? record.loc.filter((part) => typeof part === "string" || typeof part === "number").join(".")
    : cleanText(record.loc ?? record.field, 80);
  if (!message) return "";
  // 常见校验器英文提示转为简短中文，其余保留服务端提供的可读文本。
  const lower = message.toLowerCase();
  if (lower === "field required") message = "此项必填";
  else if (lower.includes("string should have at least")) message = "内容过短";
  else if (lower.includes("string should have at most")) message = "内容过长";
  else if (lower.includes("input should be a valid integer")) message = "请填写整数";
  else if (lower.includes("input should be a valid number")) message = "请填写数字";
  else if (lower.includes("value is not a valid")) message = "格式不正确";
  else if (lower.includes("extra inputs are not permitted")) message = "包含不支持的字段";
  return location ? `${location}：${message}` : message;
}

function collectValidationDetails(value: unknown, depth = 0): string[] {
  const results: string[] = [];
  const push = (text: string) => {
    const cleaned = cleanText(text, 200);
    if (cleaned && !results.includes(cleaned) && results.length < 4) results.push(cleaned);
  };

  if (typeof value === "string") {
    push(value);
    return results;
  }
  if (Array.isArray(value)) {
    for (const item of value.slice(0, 8)) {
      if (typeof item === "string") push(item);
      else {
        const text = detailToText(item);
        if (text) push(text);
      }
    }
    return results;
  }
  if (value && typeof value === "object" && depth < 2) {
    for (const [key, item] of Object.entries(value as Record<string, unknown>).slice(0, 8)) {
      if (typeof item === "string") push(`${key}：${item}`);
      else if (Array.isArray(item)) {
        for (const sub of item.slice(0, 3)) {
          if (typeof sub === "string") push(`${key}：${sub}`);
          else {
            const text = detailToText(sub);
            if (text) push(text);
          }
        }
      } else {
        const text = detailToText(item);
        if (text) push(text);
      }
    }
  }
  return results;
}

function extractValidationDetails(extra: unknown): string[] {
  if (!extra || typeof extra !== "object" || Array.isArray(extra)) return collectValidationDetails(extra);
  const record = extra as Record<string, unknown>;
  for (const key of ["errors", "details", "fields", "validation_errors", "violations"]) {
    if (record[key] !== undefined) {
      const details = collectValidationDetails(record[key]);
      if (details.length) return details;
    }
  }
  return [];
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly extra: Record<string, unknown>;

  constructor(status: number, code: string, message: string, extra: Record<string, unknown> = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.extra = extra;
  }
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

/** 请求结果无法确认（网络中断、代理异常页面或成功响应不是 JSON）。 */
export function isUnknownOutcome(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    (error.code === "RESULT_UNKNOWN" || error.code === "NETWORK_ERROR")
  );
}

export function getErrorMessage(error: unknown, fallback = "操作失败，请稍后重试。"): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return fallback;
}

function buildHttpError(status: number, data: unknown): ApiError {
  const fallback = STATUS_MESSAGES[status] ?? "请求失败，请稍后重试。";
  let code = `HTTP_${status}`;
  let message = fallback;
  let extra: Record<string, unknown> = {};

  const record = data && typeof data === "object" && !Array.isArray(data) ? (data as Record<string, unknown>) : null;
  const envelope = record?.error && typeof record.error === "object" ? (record.error as Record<string, unknown>) : null;

  if (envelope) {
    code = cleanText(envelope.code, 80) || code;
    const base = cleanText(envelope.message, 400);
    if (base) message = base;
    if (envelope.extra && typeof envelope.extra === "object" && !Array.isArray(envelope.extra)) {
      extra = envelope.extra as Record<string, unknown>;
    }
    if (status === 422) {
      const details = extractValidationDetails(envelope.extra);
      if (details.length) {
        const suffix = details.join("；");
        message = message.includes(suffix) ? message : `${message}：${suffix}`;
      }
    }
  } else if (status === 422 && record && record.detail !== undefined) {
    // 兼容 FastAPI 默认校验结构；优先使用契约中的 error 信封。
    const details = collectValidationDetails(record.detail);
    if (details.length) message = `${fallback}：${details.join("；")}`;
  }

  message = cleanText(message, 600) || fallback;
  return new ApiError(status, code, message, extra);
}

// 只有真正幂等的请求（读取与整体覆盖路由的 PUT）才可以在代理返回 HTML 404 时安全重放。
const IDEMPOTENT_RETRY_METHODS: ReadonlySet<string> = new Set(["GET", "PUT"]);

function isHtmlContentType(response: Response): boolean {
  return (response.headers.get("content-type")?.toLowerCase() ?? "").includes("text/html");
}

function isJsonContentType(response: Response): boolean {
  return /\bapplication\/(?:[\w.+-]+\+)?json\b/i.test(response.headers.get("content-type") ?? "");
}

function unknownOutcomeError(status: number, reason: "response" | "network" = "response"): ApiError {
  const message =
    reason === "network"
      ? "网络请求失败，未能收到服务端响应，无法确认本次操作是否已在服务端生效。为避免重复操作，系统不会自动重放非幂等写入；请先刷新页面或重新读取相关数据核对结果，再决定是否重试。"
      : "结果未知：服务返回了异常响应，无法确认本次操作是否已在服务端生效。为避免重复操作，系统不会自动重放非幂等写入；请先刷新页面或重新读取相关数据核对结果，再决定是否重试。";
  return new ApiError(status, "RESULT_UNKNOWN", message, { outcome_unknown: true });
}

function invalidResponseError(status: number): ApiError {
  return new ApiError(
    status,
    "INVALID_RESPONSE",
    `服务返回了无法识别的响应（HTTP ${status}），无法读取数据。请稍后重试，或检查反向代理是否正确转发并返回 JSON。`,
  );
}

export async function apiFetch<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, signal, skipAuthEvent = false } = options;
  const upperMethod = method.toUpperCase();
  const isWrite = upperMethod !== "GET" && upperMethod !== "HEAD";
  const headers: Record<string, string> = {
    Accept: "application/json",
    "X-Requested-With": "AutoTomatoWriter",
  };
  let payload: string | undefined;
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  } else if (upperMethod === "POST") {
    // 生产环境的 EdgeOne 会把没有请求体的 POST 直接返回成 HTML 404，请求甚至到不了
    // FastAPI。无参数动作统一发送空 JSON 对象；后端路由不声明请求体参数，会忽略它。
    headers["Content-Type"] = "application/json";
    payload = "{}";
  }

  const send = () =>
    fetch(path, {
      method,
      headers,
      body: payload,
      credentials: "include",
      cache: "no-store",
      signal,
    });

  let response: Response;
  try {
    response = await send();
    // 部分反向代理在空闲或重连后会把请求返回成 HTML 404。仅对幂等请求退避重放；
    // POST/PATCH/DELETE 等写请求绝不自动重放，避免把网络歧义变成重复副作用。
    let proxyRetries = 0;
    while (
      IDEMPOTENT_RETRY_METHODS.has(upperMethod) &&
      response.status === 404 &&
      isHtmlContentType(response) &&
      proxyRetries < 3
    ) {
      proxyRetries += 1;
      await new Promise((resolve) => setTimeout(resolve, 350 * proxyRetries));
      response = await send();
    }
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (isWrite) throw unknownOutcomeError(0, "network");
    throw new ApiError(0, "NETWORK_ERROR", "无法连接服务，请确认服务已启动后重试。");
  }

  let data: unknown = null;
  let parsed = false;
  let raw = "";
  try {
    raw = await response.text();
  } catch (error) {
    if (isAbortError(error)) throw error;
    if (isWrite) throw unknownOutcomeError(response.status, "network");
    throw new ApiError(0, "NETWORK_ERROR", "读取服务响应时网络中断，请确认服务已启动后重试。");
  }
  if (raw) {
    try {
      data = JSON.parse(raw);
      parsed = true;
    } catch {
      data = null;
      parsed = false;
    }
  }

  if (!response.ok) {
    // 非幂等写遇到任何非 JSON 错误响应（例如代理 HTML 404/502）时，服务端都可能已经提交成功，
    // 结果未知，绝不自动重放；只有明确的应用 JSON 错误才算确定被拒绝。
    if (isWrite && upperMethod !== "PUT" && !parsed) {
      throw unknownOutcomeError(response.status);
    }
    const error = buildHttpError(response.status, parsed ? data : null);
    // 番茄上游失效同样返回 401，但它只表示发布渠道未登录，不代表本应用会话失效。
    if (response.status === 401 && error.code === "UNAUTHORIZED" && !skipAuthEvent) {
      window.dispatchEvent(new Event("atw:unauthorized"));
    }
    throw error;
  }

  // 成功响应必须是 JSON 对象/数组；非 JSON、截断或空响应不能当作 null 继续使用。
  if (!isJsonContentType(response) || !parsed || data === null || typeof data !== "object") {
    if (isWrite) throw unknownOutcomeError(response.status);
    throw invalidResponseError(response.status);
  }

  return data as T;
}

/* -------------------------------------------------------------------------- */
/* 接口封装                                                                    */
/* -------------------------------------------------------------------------- */

export const api = {
  // 认证
  getAuthStatus: (signal?: AbortSignal) =>
    apiFetch<AuthStatus>("/api/auth/status", { skipAuthEvent: true, signal }),
  login: (accessCode: string) =>
    apiFetch<AuthStatus>("/api/auth/login", {
      method: "POST",
      body: { access_code: accessCode },
      skipAuthEvent: true,
    }),
  changeCode: (currentCode: string, newCode: string) =>
    apiFetch<{ ok: boolean }>("/api/auth/change-code", {
      method: "POST",
      body: { current_code: currentCode, new_code: newCode },
    }),
  logout: () =>
    apiFetch<{ ok: boolean }>("/api/auth/logout", { method: "POST", skipAuthEvent: true }),
  getHealth: (signal?: AbortSignal) =>
    apiFetch<HealthResponse>("/api/health", { skipAuthEvent: true, signal }),

  // 书籍
  getBooks: (signal?: AbortSignal) => apiFetch<Book[]>("/api/books", { signal }),
  createBook: (payload: BookWritePayload) =>
    apiFetch<BookDetail>("/api/books", { method: "POST", body: payload }),
  getBook: (id: number, signal?: AbortSignal) => apiFetch<BookDetail>(`/api/books/${id}`, { signal }),
  updateBook: (id: number, payload: BookWritePayload) =>
    apiFetch<BookDetail>(`/api/books/${id}`, { method: "PATCH", body: payload }),
  deleteBook: (id: number) => apiFetch<{ ok: boolean }>(`/api/books/${id}`, { method: "DELETE" }),
  getChapter: (bookId: number, chapterNumber: number, signal?: AbortSignal) =>
    apiFetch<ChapterDetail>(`/api/books/${bookId}/chapters/${chapterNumber}`, { signal }),
  startBookJob: (bookId: number) =>
    apiFetch<Job>(`/api/books/${bookId}/jobs`, { method: "POST" }),
  publishChapter: (chapterId: number) =>
    apiFetch<Publication>(`/api/chapters/${chapterId}/publish`, { method: "POST" }),
  publishBook: (bookId: number, chapterNumbers?: number[]) =>
    apiFetch<{ queued: Publication[] }>(`/api/books/${bookId}/publish`, {
      method: "POST",
      body: chapterNumbers ? { chapter_numbers: chapterNumbers } : {},
    }),
  retryPublication: (publicationId: number, confirmUnknown = false) =>
    apiFetch<Publication>(`/api/publications/${publicationId}/retry`, {
      method: "POST",
      body: confirmUnknown ? { confirm_unknown: true } : {},
    }),

  // 任务
  getJobs: (scope: "all" | "active", limit = 80, signal?: AbortSignal) =>
    apiFetch<JobListItem[]>(`/api/jobs?scope=${scope}&limit=${limit}`, { signal }),
  getJob: (id: number, signal?: AbortSignal) => apiFetch<JobDetail>(`/api/jobs/${id}`, { signal }),
  pauseJob: (id: number) => apiFetch<Job>(`/api/jobs/${id}/pause`, { method: "POST" }),
  resumeJob: (id: number) => apiFetch<Job>(`/api/jobs/${id}/resume`, { method: "POST" }),
  approveJobPlan: (id: number) => apiFetch<Job>(`/api/jobs/${id}/approve-plan`, { method: "POST" }),
  cancelJob: (id: number) => apiFetch<Job>(`/api/jobs/${id}/cancel`, { method: "POST" }),

  // 模型与路由
  getModels: (signal?: AbortSignal) => apiFetch<LLMModel[]>("/api/models", { signal }),
  createModel: (payload: ModelWritePayload) =>
    apiFetch<LLMModel>("/api/models", { method: "POST", body: payload }),
  updateModel: (id: number, payload: ModelWritePayload) =>
    apiFetch<LLMModel>(`/api/models/${id}`, { method: "PATCH", body: payload }),
  deleteModel: (id: number) => apiFetch<{ ok: boolean }>(`/api/models/${id}`, { method: "DELETE" }),
  testModel: (id: number) => apiFetch<ModelTestResult>(`/api/models/${id}/test`, { method: "POST", body: {} }),
  getRoutes: (signal?: AbortSignal) => apiFetch<RoutesResponse>("/api/routes", { signal }),
  saveRoutes: (routes: Record<string, RouteEntry[]>) =>
    apiFetch<RoutesResponse>("/api/routes", { method: "PUT", body: { routes } }),

  // 番茄账号
  getFanqieStatus: (signal?: AbortSignal) => apiFetch<FanqieStatus>("/api/fanqie/status", { signal }),
  saveFanqieCredentials: (payload: FanqieCookieLoginPayload) =>
    apiFetch<FanqieStatus>("/api/fanqie/credentials", { method: "POST", body: payload }),
  clearFanqieCredentials: () =>
    apiFetch<FanqieStatus>("/api/fanqie/credentials", { method: "DELETE" }),
  probeFanqie: () => apiFetch<FanqieStatus>("/api/fanqie/probe", { method: "POST" }),
  getFanqieCategories: (gender: Audience, signal?: AbortSignal) =>
    apiFetch<OptionItem[]>(`/api/fanqie/categories?gender=${gender}`, { signal }),
  getFanqieLabels: (gender: Audience, signal?: AbortSignal) =>
    apiFetch<OptionItem[]>(`/api/fanqie/labels?gender=${gender}`, { signal }),

  // 规则
  getRules: (signal?: AbortSignal) => apiFetch<RulesMeta>("/api/rules", { signal }),
  getRulesContent: (signal?: AbortSignal) => apiFetch<RulesContent>("/api/rules/content", { signal }),
  refreshRules: () => apiFetch<RulesRefreshResult>("/api/rules/refresh", { method: "POST" }),
};
