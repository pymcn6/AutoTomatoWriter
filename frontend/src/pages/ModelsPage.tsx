import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import {
  ArrowClockwise,
  ArrowDown,
  ArrowUp,
  CheckCircle,
  Cpu,
  PencilSimple,
  Plus,
  Play,
  Trash,
  WarningCircle,
  X,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  isUnknownOutcome,
  type LLMModel,
  type ModelWritePayload,
  type Provider,
  type RouteEntry,
  type RouteThinkingEffort,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  ErrorState,
  Field,
  InlineLoader,
  LoadingBlock,
  PageHeader,
  SectionTitle,
  useToast,
} from "../ui";
import {
  DEFAULT_MODEL_FORM,
  MODEL_THINKING_OPTIONS,
  PROVIDER_LABELS,
  PROVIDER_ORDER,
  PROVIDER_PRESETS,
  ROLE_DEFS,
  ROUTE_THINKING_OPTIONS,
  buildModelPayload,
  formatDateTime,
  formatNumber,
  isXiaomiEndpoint,
  providerLabel,
  roleLabel,
  thinkingEffortLabel,
  validateModelForm,
  type ModelFormErrors,
  type ModelFormState,
} from "../utils";

const ALL_ROLE_KEYS: string[] = ROLE_DEFS.map((role) => role.key);

interface TestResult {
  ok: boolean;
  text?: string;
  latency_ms?: number;
  model_name?: string;
  message?: string;
}

interface EditorState {
  mode: "create" | "edit";
  model?: LLMModel | null;
  defaultProvider?: Provider;
}

function modelToForm(model: LLMModel): ModelFormState {
  return {
    name: model.name,
    provider: model.provider,
    base_url: model.base_url,
    model_name: model.model_name,
    api_key: "",
    context_window: String(model.context_window),
    max_output_tokens: String(model.max_output_tokens),
    temperature: String(model.temperature),
    timeout_seconds: String(model.timeout_seconds),
    thinking_effort: model.thinking_effort ?? "phase",
    enabled: model.enabled,
  };
}

function createInitialForm(defaultProvider?: Provider): ModelFormState {
  if (!defaultProvider) return { ...DEFAULT_MODEL_FORM };
  const preset = PROVIDER_PRESETS[defaultProvider];
  return {
    ...DEFAULT_MODEL_FORM,
    provider: defaultProvider,
    base_url: preset.baseUrl,
    model_name: defaultProvider === "mock" ? "mock-writer" : "",
    api_key: "",
  };
}

function routeEntryKey(entry: RouteEntry): string {
  return `${entry.model_id}:${entry.thinking_effort}`;
}

function isRouteThinkingEffort(value: unknown): value is RouteThinkingEffort {
  return ROUTE_THINKING_OPTIONS.some((option) => option.value === value);
}

function routeEffortDisplay(entry: RouteEntry, model: LLMModel): string {
  return entry.thinking_effort === "inherit"
    ? `跟随模型 · ${thinkingEffortLabel(model.thinking_effort)}`
    : `思考：${thinkingEffortLabel(entry.thinking_effort)}`;
}

function normalizeRoutes(
  raw: Record<string, unknown> | null | undefined,
  models: LLMModel[],
  roles: string[],
): Record<string, RouteEntry[]> {
  const enabledIds = new Set(models.filter((model) => model.enabled).map((model) => model.id));
  const result: Record<string, RouteEntry[]> = {};
  for (const role of roles) {
    const rawList = Array.isArray(raw?.[role]) ? (raw?.[role] as unknown[]) : [];
    const seen = new Set<string>();
    const entries: RouteEntry[] = [];
    for (const item of rawList) {
      let modelId: number;
      let effort: RouteThinkingEffort = "inherit";
      if (typeof item === "number") {
        modelId = item;
      } else if (item && typeof item === "object") {
        const candidate = item as { model_id?: unknown; thinking_effort?: unknown };
        modelId = Number(candidate.model_id);
        if (isRouteThinkingEffort(candidate.thinking_effort)) {
          effort = candidate.thinking_effort;
        }
      } else {
        continue;
      }
      if (!Number.isInteger(modelId) || !enabledIds.has(modelId)) continue;
      const entry: RouteEntry = { model_id: modelId, thinking_effort: effort };
      const key = routeEntryKey(entry);
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push(entry);
    }
    result[role] = entries;
  }
  return result;
}

/* -------------------------------------------------------------------------- */
/* 添加 / 编辑模型                                                             */
/* -------------------------------------------------------------------------- */

interface ModelFormDialogProps {
  mode: "create" | "edit";
  model: LLMModel | null;
  defaultProvider?: Provider;
  onClose: () => void;
  onSaved: (model: LLMModel, mode: "create" | "edit") => Promise<void>;
}

function ModelFormDialog({ mode, model, defaultProvider, onClose, onSaved }: ModelFormDialogProps) {
  const isEdit = mode === "edit" && model !== null;
  const [form, setForm] = useState<ModelFormState>(() =>
    isEdit && model ? modelToForm(model) : createInitialForm(defaultProvider),
  );
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitUnknown, setSubmitUnknown] = useState(false);
  const savingRef = useRef(false);

  const context = {
    isEdit,
    hasKey: Boolean(model?.has_key),
    initialProvider: model?.provider,
    initialBaseUrl: model?.base_url,
  };
  const errors: ModelFormErrors = validateModelForm(form, context);
  const preset = PROVIDER_PRESETS[form.provider];
  const isMock = form.provider === "mock";
  const isXiaomi = isXiaomiEndpoint(form.provider, form.base_url);
  const providerChanged = Boolean(isEdit && model && model.provider !== form.provider);
  const baseUrlChanged = Boolean(
    isEdit &&
      model &&
      model.base_url.trim().replace(/\/+$/, "") !== form.base_url.trim().replace(/\/+$/, ""),
  );
  const destinationChanged = providerChanged || baseUrlChanged;
  const keyRequired = !isMock && (!isEdit || destinationChanged || !model?.has_key);

  const requestClose = () => {
    if (savingRef.current) return;
    onClose();
  };

  const update = <K extends keyof ModelFormState>(key: K, value: ModelFormState[K]) => {
    setForm((previous) => ({ ...previous, [key]: value }));
    setSubmitError(null);
  };

  const handleProviderChange = (provider: Provider) => {
    const nextPreset = PROVIDER_PRESETS[provider];
    setForm((previous) => {
      let nextModelName = previous.model_name;
      if (provider === "mock") {
        nextModelName = previous.model_name.trim() || "mock-writer";
      } else if (previous.provider === "mock" && nextModelName === "mock-writer") {
        nextModelName = "";
      }
      return {
        ...previous,
        provider,
        base_url: nextPreset.baseUrl,
        model_name: nextModelName,
        api_key: provider === "mock" ? "" : previous.api_key,
      };
    });
    setSubmitError(null);
  };

  const fieldError = (key: keyof ModelFormState): string | undefined =>
    submitted ? errors[key] : undefined;

  const fieldProps = (key: keyof ModelFormState) => {
    const message = fieldError(key);
    return {
      id: `model-${key}`,
      name: key,
      "aria-invalid": message ? true : undefined,
      "aria-describedby": message ? `model-${key}-error` : undefined,
      className: `input${message ? " input-invalid" : ""}`,
    } as const;
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (savingRef.current) return;
    setSubmitted(true);
    const liveErrors = validateModelForm(form, context);
    const firstKey = (Object.keys(liveErrors) as Array<keyof ModelFormErrors>).find(
      (key) => key !== "form" && liveErrors[key],
    );
    if (firstKey) {
      window.requestAnimationFrame(() => {
        document.getElementById(`model-${firstKey}`)?.focus();
      });
      return;
    }
    savingRef.current = true;
    setSaving(true);
    setSubmitError(null);
    setSubmitUnknown(false);
    try {
      const payload: ModelWritePayload = buildModelPayload(form);
      const saved =
        isEdit && model
          ? await api.updateModel(model.id, payload)
          : await api.createModel(payload);
      await onSaved(saved, mode);
      savingRef.current = false;
      setSaving(false);
    } catch (err) {
      savingRef.current = false;
      setSaving(false);
      setSubmitError(getErrorMessage(err, "保存模型失败，请稍后重试。"));
      setSubmitUnknown(isUnknownOutcome(err));
    }
  };

  const apiKeyHint = isMock
    ? "模拟模型不调用外部接口，不需要填写 API Key。"
    : isEdit && !destinationChanged
      ? model?.has_key
        ? `已保存密钥${model.key_hint ? `（${model.key_hint}）` : ""}。留空表示继续使用；填写新值将替换旧密钥。`
        : "当前模型尚未保存密钥，请填写 API Key。"
      : destinationChanged
        ? "修改服务商或接口地址后不会沿用旧密钥，请重新填写 API Key。"
        : "仅提交到服务端加密保存，页面不会回显已保存的密钥。";

  return (
    <Dialog
      open
      onClose={requestClose}
      title={isEdit ? "编辑模型" : "添加模型"}
      description={
        isEdit
          ? "更新模型配置。未改动服务商与接口地址时，可留空 API Key 继续使用服务端已保存的密钥。"
          : "填写接口信息与生成参数，保存后还需要在「角色路由」中分配角色。"
      }
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={requestClose} disabled={saving}>
            取消
          </Button>
          <Button
            type="submit"
            form="model-editor-form"
            variant="primary"
            loading={saving}
            busyLabel="正在保存…"
          >
            {isEdit ? "保存修改" : "添加模型"}
          </Button>
        </>
      }
    >
      <form id="model-editor-form" className="form-stack dialog-form" onSubmit={handleSubmit} noValidate autoComplete="off">
        {submitError ? (
          <Alert tone="danger" title={submitUnknown ? "模型保存结果未确认" : "未能保存模型"}>
            <p>{submitError}</p>
            {submitUnknown ? (
              <p className="alert-note">请先关闭本窗口并刷新模型列表，核对模型是否已经创建或更新，再决定是否重试；不要重复提交。</p>
            ) : null}
          </Alert>
        ) : null}

        <div className="form-section">
          <h3 className="form-section-title">接口信息</h3>
          <div className="form-grid form-grid-2">
            <Field label="显示名称" htmlFor="model-name" required error={fieldError("name")}>
              <input
                {...fieldProps("name")}
                type="text"
                value={form.name}
                maxLength={80}
                placeholder="例如：主力写作模型"
                onChange={(event) => update("name", event.target.value)}
                data-autofocus
              />
            </Field>
            <Field label="服务商" htmlFor="model-provider" required>
              <select
                {...fieldProps("provider")}
                value={form.provider}
                onChange={(event) => handleProviderChange(event.target.value as Provider)}
              >
                {PROVIDER_ORDER.map((provider) => (
                  <option key={provider} value={provider}>
                    {PROVIDER_LABELS[provider]}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <Field
            label="接口地址（Base URL）"
            htmlFor="model-base_url"
            required={!isMock}
            hint={
              isMock
                ? "模拟模型不调用外部接口，接口地址固定为 mock://local。"
                : form.provider === "custom"
                  ? "填写兼容 OpenAI Chat Completions 协议的接口基础地址，最多 500 个字符。非本机地址必须使用 https://；仅 localhost、127.0.0.1、::1 可使用 http://。"
                  : "已按服务商自动填入，可按实际网关地址调整，最多 500 个字符；非本机地址必须使用 https://。"
            }
            error={fieldError("base_url")}
          >
            <input
              {...fieldProps("base_url")}
              type="url"
              inputMode="url"
              maxLength={500}
              value={form.base_url}
              placeholder={preset.baseUrlPlaceholder}
              disabled={isMock}
              onChange={(event) => update("base_url", event.target.value)}
            />
          </Field>

          <div className="form-grid form-grid-2">
            <Field
              label="模型名称（Model Name）"
              htmlFor="model-model_name"
              required
              hint="填写服务商实际提供的模型标识，不要填写显示名称。"
              error={fieldError("model_name")}
            >
              <input
                {...fieldProps("model_name")}
                type="text"
                value={form.model_name}
                maxLength={200}
                placeholder={preset.modelPlaceholder}
                onChange={(event) => update("model_name", event.target.value)}
              />
            </Field>

            <Field
              label="API Key"
              htmlFor="model-api_key"
              required={keyRequired}
              hint={apiKeyHint}
              error={fieldError("api_key")}
            >
              <input
                {...fieldProps("api_key")}
                type="password"
                value={form.api_key}
                maxLength={4000}
                placeholder={
                  isMock
                    ? "模拟模型无需填写"
                    : isEdit && !model?.has_key
                      ? "请输入 API Key"
                      : destinationChanged
                        ? "请重新填写 API Key"
                        : "留空则保持不变"
                }
                disabled={isMock}
                autoComplete="new-password"
                spellCheck={false}
                onChange={(event) => update("api_key", event.target.value)}
              />
            </Field>
          </div>
        </div>

        <div className="form-section">
          <h3 className="form-section-title">生成参数</h3>
          <div className="form-grid form-grid-2">
            <Field
              label="上下文窗口（tokens）"
              htmlFor="model-context_window"
              required
              hint="用于评估上下文预算，范围 1024–2000000。"
              error={fieldError("context_window")}
            >
              <input
                {...fieldProps("context_window")}
                type="number"
                inputMode="numeric"
                min={1024}
                max={2000000}
                step={1}
                value={form.context_window}
                onChange={(event) => update("context_window", event.target.value)}
              />
            </Field>
            <Field
              label="最大输出（tokens）"
              htmlFor="model-max_output_tokens"
              required
              hint="单次回复的最大长度，范围 64–131072。"
              error={fieldError("max_output_tokens")}
            >
              <input
                {...fieldProps("max_output_tokens")}
                type="number"
                inputMode="numeric"
                min={64}
                max={131072}
                step={1}
                value={form.max_output_tokens}
                onChange={(event) => update("max_output_tokens", event.target.value)}
              />
            </Field>
            <Field
              label="温度"
              htmlFor="model-temperature"
              required
              hint="数值越高输出越发散，范围 0–2；写作常用 0.6–0.9。"
              error={fieldError("temperature")}
            >
              <input
                {...fieldProps("temperature")}
                type="number"
                inputMode="decimal"
                min={0}
                max={2}
                step={0.1}
                value={form.temperature}
                onChange={(event) => update("temperature", event.target.value)}
              />
            </Field>
            <Field
              label="超时时间（秒）"
              htmlFor="model-timeout_seconds"
              required
              hint="等待模型响应或流式输出中断的最长时间，范围 5–1200 秒；正文持续流式输出时可超过该时长以便写完长章节。"
              error={fieldError("timeout_seconds")}
            >
              <input
                {...fieldProps("timeout_seconds")}
                type="number"
                inputMode="numeric"
                min={5}
                max={1200}
                step={1}
                value={form.timeout_seconds}
                onChange={(event) => update("timeout_seconds", event.target.value)}
              />
            </Field>
          </div>

          <Field
            label="思考程度（默认挡位）"
            htmlFor="model-thinking_effort"
              hint={
                isMock
                  ? "模拟模型不调用外部接口，不会发送思考参数。"
                  : isXiaomi
                    ? "小米 MiMo 只支持开启或关闭思考，不区分低/中/高/最大挡位。按阶段自动（默认）：蓝图开启思考，分章提纲、正文初稿、扩写、摘要等关闭，推荐正文使用；选“关闭”即关闭，选其他任一显式挡位则统一开启（无法调节深度）。"
                  : "按阶段自动：蓝图用低思考、分章提纲关闭思考，其余调用跟随接口默认值。显式选择挡位后，规划、写作、扩写、摘要和日历默认都用该挡位；还可在下方角色路由中为每个条目单独覆盖。实际效果取决于模型与网关是否支持思考参数。"
            }
          >
            <select
              {...fieldProps("thinking_effort")}
              value={form.thinking_effort}
              disabled={isMock}
              onChange={(event) =>
                update("thinking_effort", event.target.value as ModelFormState["thinking_effort"])
              }
            >
              {MODEL_THINKING_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {isXiaomi && !["phase", "off"].includes(option.value)
                    ? `${option.label}（MiMo 仅开启思考）`
                    : option.label}
                </option>
              ))}
            </select>
          </Field>

          <Checkbox
            id="model-enabled"
            label="启用这个模型"
            description="停用后不会参与角色路由，也不能被加入路由；已保存的密钥会保留。"
            checked={form.enabled}
            onChange={(checked) => update("enabled", checked)}
          />
        </div>
      </form>
    </Dialog>
  );
}

/* -------------------------------------------------------------------------- */
/* 模型页                                                                      */
/* -------------------------------------------------------------------------- */

export default function ModelsPage() {
  const toast = useToast();
  const [models, setModels] = useState<LLMModel[]>([]);
  const [roles, setRoles] = useState<string[]>(ALL_ROLE_KEYS);
  const [routes, setRoutes] = useState<Record<string, RouteEntry[]>>({});
  const [routesDirty, setRoutesDirty] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [editor, setEditor] = useState<EditorState | null>(null);
  const [deleting, setDeleting] = useState<LLMModel | null>(null);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [testResults, setTestResults] = useState<Record<number, TestResult>>({});
  const [routeMessage, setRouteMessage] = useState<{ tone: "success" | "danger"; message: string } | null>(null);
  const routesDirtyRef = useRef(false);
  const requestSeqRef = useRef(0);

  const applyRoutesDirty = useCallback((dirty: boolean) => {
    routesDirtyRef.current = dirty;
    setRoutesDirty(dirty);
  }, []);

  const loadAll = useCallback(
    async ({
      signal,
      preserveDraft = false,
      silent = false,
    }: {
      signal?: AbortSignal;
      preserveDraft?: boolean;
      silent?: boolean;
    } = {}) => {
      const seq = ++requestSeqRef.current;
      if (!silent) setLoading(true);
      try {
        const [modelList, routeData] = await Promise.all([
          api.getModels(signal),
          api.getRoutes(signal),
        ]);
        if (signal?.aborted || seq !== requestSeqRef.current) return;
        const list = Array.isArray(modelList) ? modelList : [];
        const nextRoles =
          Array.isArray(routeData.roles) && routeData.roles.length > 0
            ? routeData.roles
            : ALL_ROLE_KEYS;
        const serverRoutes =
          routeData.route_entries && typeof routeData.route_entries === "object"
            ? routeData.route_entries
            : routeData.routes && typeof routeData.routes === "object"
              ? routeData.routes
              : {};
        setModels(list);
        setRoles(nextRoles);
        setRoutes((previous) =>
          normalizeRoutes(preserveDraft && routesDirtyRef.current ? previous : serverRoutes, list, nextRoles),
        );
        if (!preserveDraft) applyRoutesDirty(false);
        setError(null);
      } catch (err) {
        if (isAbortError(err) || signal?.aborted || seq !== requestSeqRef.current) return;
        setError(getErrorMessage(err, "未能加载模型与路由配置，请稍后重试。"));
      } finally {
        if (!signal?.aborted && seq === requestSeqRef.current) setLoading(false);
      }
    },
    [applyRoutesDirty],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadAll({ signal: controller.signal });
    return () => {
      controller.abort();
      // 卸载或重新加载后，旧请求（含撤销路由时的读取）不得覆盖新的模型/路由状态。
      requestSeqRef.current += 1;
    };
  }, [loadAll, reloadKey]);

  const roleSet = new Set(roles);
  const orderedRoles = [
    ...ROLE_DEFS.map((role) => role.key).filter((key) => roleSet.has(key)),
    ...roles.filter((role) => !ROLE_DEFS.some((item) => item.key === role)),
  ];
  const enabledModels = models.filter((model) => model.enabled);
  const anyBusy = busyKey !== null;
  const fullError = Boolean(error) && models.length === 0 && !loading;

  const markRoutesChanged = () => {
    applyRoutesDirty(true);
    setRouteMessage(null);
  };

  const addModelToRoute = (
    role: string,
    modelId: number,
    thinkingEffort: RouteThinkingEffort = "inherit",
  ) => {
    if (!Number.isInteger(modelId) || modelId <= 0) return;
    const current = routes[role] ?? [];
    const nextEntry: RouteEntry = { model_id: modelId, thinking_effort: thinkingEffort };
    const nextKey = routeEntryKey(nextEntry);
    if (current.some((entry) => routeEntryKey(entry) === nextKey)) return;
    if (current.length >= 50) {
      setRouteMessage({ tone: "danger", message: "每个角色最多分配 50 个模型调用条目，请先移除不用的条目。" });
      return;
    }
    setRoutes((previous) => {
      const list = previous[role] ?? [];
      if (list.some((entry) => routeEntryKey(entry) === nextKey)) return previous;
      return { ...previous, [role]: [...list, nextEntry] };
    });
    markRoutesChanged();
  };

  const removeModelFromRoute = (role: string, entryKey: string) => {
    setRoutes((previous) => ({
      ...previous,
      [role]: (previous[role] ?? []).filter((entry) => routeEntryKey(entry) !== entryKey),
    }));
    markRoutesChanged();
  };

  const moveModelInRoute = (role: string, index: number, delta: -1 | 1) => {
    setRoutes((previous) => {
      const list = [...(previous[role] ?? [])];
      const target = index + delta;
      if (index < 0 || index >= list.length || target < 0 || target >= list.length) return previous;
      [list[index], list[target]] = [list[target], list[index]];
      return { ...previous, [role]: list };
    });
    markRoutesChanged();
  };

  const handleSaveRoutes = async () => {
    if (anyBusy) return;
    if (orderedRoles.some((role) => (routes[role] ?? []).length > 50)) {
      setRouteMessage({ tone: "danger", message: "每个角色最多分配 50 个模型调用条目，请先移除不用的条目。" });
      return;
    }
    setBusyKey("routes");
    setRouteMessage(null);
    requestSeqRef.current += 1;
    try {
      const payload: Record<string, RouteEntry[]> = {};
      for (const role of orderedRoles) payload[role] = routes[role] ?? [];
      const saved = await api.saveRoutes(payload);
      const nextRoles = Array.isArray(saved.roles) && saved.roles.length > 0 ? saved.roles : orderedRoles;
      const nextRoutes = normalizeRoutes(saved.route_entries ?? saved.routes ?? payload, models, nextRoles);
      setRoles(nextRoles);
      setRoutes(nextRoutes);
      setModels((previous) =>
        previous.map((model) => ({
          ...model,
          roles: nextRoles.filter((role) =>
            (nextRoutes[role] ?? []).some((entry) => entry.model_id === model.id),
          ),
        })),
      );
      applyRoutesDirty(false);
      setRouteMessage({ tone: "success", message: "路由已保存，新的模型顺序已经生效。" });
      toast.success("模型路由已保存。");
      await loadAll({ silent: true });
    } catch (err) {
      const message = getErrorMessage(err, "保存模型路由失败，请稍后重试。");
      setRouteMessage({ tone: "danger", message });
      toast.error(message);
    } finally {
      setBusyKey(null);
    }
  };

  const handleResetRoutes = async () => {
    if (anyBusy) return;
    setBusyKey("route-reset");
    setRouteMessage(null);
    const seq = ++requestSeqRef.current;
    try {
      const data = await api.getRoutes();
      if (seq !== requestSeqRef.current) return;
      const serverRoles = Array.isArray(data.roles) && data.roles.length > 0 ? data.roles : orderedRoles;
      setRoutes(normalizeRoutes(data.route_entries ?? data.routes, models, serverRoles));
      applyRoutesDirty(false);
      toast.info("已撤销未保存的路由更改。");
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      const message = getErrorMessage(err, "未能读取服务端路由，请稍后重试。");
      setRouteMessage({ tone: "danger", message });
      toast.error(message);
    } finally {
      if (seq === requestSeqRef.current) setLoading(false);
      setBusyKey(null);
    }
  };

  const handleTestModel = async (model: LLMModel) => {
    if (anyBusy) return;
    const key = `test-${model.id}`;
    setBusyKey(key);
    setTestResults((previous) => {
      if (!(model.id in previous)) return previous;
      const next = { ...previous };
      delete next[model.id];
      return next;
    });
    try {
      const result = await api.testModel(model.id);
      if (result.ok) {
        setTestResults((previous) => ({
          ...previous,
          [model.id]: {
            ok: true,
            text: result.text,
            latency_ms: result.latency_ms,
            model_name: result.model_name,
          },
        }));
        toast.success(`模型「${model.name}」连接测试通过。`);
      } else {
        setTestResults((previous) => ({
          ...previous,
          [model.id]: { ok: false, message: "模型返回未通过，请检查接口与密钥配置。" },
        }));
        toast.error(`模型「${model.name}」连接测试未通过。`);
      }
    } catch (err) {
      const message = getErrorMessage(err, "模型测试失败，请检查接口地址、模型名称与 API Key。");
      setTestResults((previous) => ({ ...previous, [model.id]: { ok: false, message } }));
      toast.error(message);
    } finally {
      setBusyKey(null);
    }
  };

  const handleModelSaved = async (saved: LLMModel, savedMode: "create" | "edit") => {
    setEditor(null);
    if (savedMode === "edit") {
      setTestResults((previous) => {
        if (!(saved.id in previous)) return previous;
        const next = { ...previous };
        delete next[saved.id];
        return next;
      });
    }
    await loadAll({ preserveDraft: true, silent: true });
    toast.success(savedMode === "create" ? `模型「${saved.name}」已添加。` : `模型「${saved.name}」已更新。`);
  };

  const closeDelete = () => {
    if (busyKey === "delete") return;
    setDeleting(null);
  };

  const handleDelete = async () => {
    if (!deleting || anyBusy) return;
    const target = deleting;
    setBusyKey("delete");
    try {
      await api.deleteModel(target.id);
      setDeleting(null);
      setTestResults((previous) => {
        if (!(target.id in previous)) return previous;
        const next = { ...previous };
        delete next[target.id];
        return next;
      });
      setRouteMessage(null);
      await loadAll({ preserveDraft: true, silent: true });
      toast.success(`模型「${target.name}」已删除。`);
    } catch (err) {
      toast.error(getErrorMessage(err, "删除模型失败，请稍后重试。"));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="page-stack models-page">
      <PageHeader
        eyebrow="模型与路由"
        title="模型"
        description="接入可用的写作模型，再为规划、写作、扩写与修复、摘要、节奏日历分配调用顺序。API Key 仅加密保存在服务端。"
        actions={
          <Button
            variant="primary"
            icon={Plus}
            onClick={() => setEditor({ mode: "create" })}
            disabled={anyBusy}
          >
            添加模型
          </Button>
        }
      />

      {error && models.length > 0 ? (
        <Alert
          tone="warning"
          title="模型与路由刷新失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重新加载
            </Button>
          }
        >
          <p>{error} 当前显示的是上一次成功读取的配置。</p>
        </Alert>
      ) : null}

      <Card className="models-card">
        <SectionTitle
          title="已配置的模型"
          description="可添加多个模型并停用暂不使用的模型。测试连接会向该模型发送一条很短的连通性请求。"
          action={<Badge tone="neutral">{models.length} 个模型</Badge>}
        />

        {loading && models.length === 0 ? (
          <LoadingBlock label="正在读取模型配置" />
        ) : fullError ? (
          <ErrorState
            title="未能加载模型配置"
            message={error ?? "请稍后重试。"}
            onRetry={() => setReloadKey((key) => key + 1)}
          />
        ) : models.length === 0 ? (
          <EmptyState
            icon={Cpu}
            title="还没有配置模型"
            description="添加一个真实模型，或先添加无需密钥的模拟模型熟悉流程。随后到下方「角色路由」为各角色分配模型。"
            action={
              <div className="button-row button-row-center">
                <Button variant="primary" icon={Plus} onClick={() => setEditor({ mode: "create" })}>
                  添加模型
                </Button>
                <Button
                  variant="secondary"
                  icon={Cpu}
                  onClick={() => setEditor({ mode: "create", defaultProvider: "mock" })}
                >
                  添加模拟模型
                </Button>
              </div>
            }
          />
        ) : (
          <div className="model-list">
            {models.map((model) => {
              const result = testResults[model.id];
              const testing = busyKey === `test-${model.id}`;
              const assignedRoles = Array.isArray(model.roles) ? model.roles : [];
              const isMock = model.provider === "mock";
              return (
                <article
                  key={model.id}
                  className={`model-card${model.enabled ? "" : " model-card-disabled"}`}
                  aria-label={`模型 ${model.name}`}
                >
                  <div className="model-card-head">
                    <div className="model-card-identity">
                      <span className="model-card-mark" aria-hidden="true">
                        <Cpu size={22} weight="regular" />
                      </span>
                      <div className="model-card-title">
                        <h3>{model.name}</h3>
                        <div className="badge-row">
                          <Badge tone="accent">{providerLabel(model.provider)}</Badge>
                          <Badge tone={model.enabled ? "success" : "neutral"} dot>
                            {model.enabled ? "已启用" : "已停用"}
                          </Badge>
                          {isMock ? <Badge tone="neutral">无需密钥</Badge> : null}
                        </div>
                      </div>
                    </div>
                    <div className="model-card-actions">
                      <Button
                        variant="secondary"
                        size="sm"
                        icon={Play}
                        loading={testing}
                        busyLabel="测试中…"
                        disabled={anyBusy && !testing}
                        onClick={() => void handleTestModel(model)}
                      >
                        测试连接
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        icon={PencilSimple}
                        disabled={anyBusy}
                        onClick={() => setEditor({ mode: "edit", model })}
                      >
                        编辑
                      </Button>
                      <Button
                        variant="danger-soft"
                        size="sm"
                        icon={Trash}
                        loading={busyKey === "delete"}
                        disabled={anyBusy && busyKey !== "delete"}
                        onClick={() => setDeleting(model)}
                      >
                        删除
                      </Button>
                    </div>
                  </div>

                  <dl className="model-meta-grid">
                    <div className="model-meta-wide">
                      <dt>接口地址</dt>
                      <dd>
                        <code className="inline-code wrap-code">{model.base_url || "—"}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>模型名称</dt>
                      <dd>
                        <code className="inline-code wrap-code">{model.model_name || "—"}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>API Key</dt>
                      <dd>
                        {isMock
                          ? "无需密钥"
                          : model.has_key
                            ? model.key_hint
                              ? `已保存（${model.key_hint}）`
                              : "已保存"
                            : "未设置"}
                      </dd>
                    </div>
                    <div>
                      <dt>上下文窗口</dt>
                      <dd>{formatNumber(model.context_window)} tokens</dd>
                    </div>
                    <div>
                      <dt>最大输出</dt>
                      <dd>{formatNumber(model.max_output_tokens)} tokens</dd>
                    </div>
                    <div>
                      <dt>温度 / 超时</dt>
                      <dd>
                        {model.temperature} / {model.timeout_seconds} 秒
                      </dd>
                    </div>
                    <div>
                      <dt>思考程度</dt>
                      <dd>{isMock ? "不适用（模拟模型）" : thinkingEffortLabel(model.thinking_effort)}</dd>
                    </div>
                    <div>
                      <dt>最近更新</dt>
                      <dd>{formatDateTime(model.updated_at)}</dd>
                    </div>
                  </dl>

                  <div className="model-card-foot">
                    <div className="model-roles">
                      <span className="model-roles-label">已分配角色</span>
                      {assignedRoles.length > 0 ? (
                        <div className="badge-row">
                          {assignedRoles.map((role) => (
                            <Badge key={role} tone="neutral">
                              {roleLabel(role)}
                            </Badge>
                          ))}
                        </div>
                      ) : (
                        <span className="muted-text">尚未分配角色</span>
                      )}
                    </div>
                    {!model.enabled ? (
                      <p className="model-disabled-note">此模型已停用，不会参与任何角色的模型调用。</p>
                    ) : null}
                  </div>

                  {testing ? (
                    <div className="model-test-result model-test-pending">
                      <InlineLoader label="正在向模型发送连通性测试，请稍候…" />
                    </div>
                  ) : result ? (
                    <div
                      className={`model-test-result ${result.ok ? "model-test-success" : "model-test-error"}`}
                      role="status"
                    >
                      <div className="model-test-head">
                        {result.ok ? (
                          <CheckCircle size={19} weight="fill" aria-hidden="true" />
                        ) : (
                          <WarningCircle size={19} weight="fill" aria-hidden="true" />
                        )}
                        <strong>
                          {result.ok
                            ? `连接成功${result.latency_ms !== undefined ? ` · ${result.latency_ms} ms` : ""}${result.model_name ? ` · ${result.model_name}` : ""}`
                            : "连接测试未通过"}
                        </strong>
                      </div>
                      <p>{result.ok ? result.text : result.message}</p>
                    </div>
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </Card>

      <Card className="routes-card">
        <SectionTitle
          title="角色路由"
          description="为每个角色安排模型与思考挡位的调用顺序。排在第一位的可用条目优先；调用失败时按顺序尝试后面的条目。"
          action={
            <Badge tone={routesDirty ? "warning" : "neutral"} dot>
              {routesDirty ? "有未保存的更改" : "已与服务端同步"}
            </Badge>
          }
        />
        <p className="routes-explain">
          只有已启用的模型可以被加入路由。同一模型可加入多个不同思考挡位，并按条目顺序依次尝试；「跟随模型设置」会随模型默认值变化，显式挡位则覆盖默认值。每个角色最多 50 个条目，保存后立即生效；尚未添加模型时请先在上方添加。
        </p>

        {routeMessage ? (
          <Alert tone={routeMessage.tone} title={routeMessage.tone === "success" ? "路由已保存" : "路由操作失败"}>
            <p>{routeMessage.message}</p>
          </Alert>
        ) : null}

        <div className="route-list">
          {orderedRoles.map((role) => {
            const definition = ROLE_DEFS.find((item) => item.key === role);
            const list = routes[role] ?? [];
            const availableByModel = enabledModels
              .map((model) => ({
                model,
                options: ROUTE_THINKING_OPTIONS.filter(
                  (option) =>
                    !list.some(
                      (entry) =>
                        entry.model_id === model.id && entry.thinking_effort === option.value,
                    ),
                ),
              }))
              .filter((group) => group.options.length > 0);
            const availableCount = availableByModel.reduce(
              (total, group) => total + group.options.length,
              0,
            );
            const roleTitleId = `route-role-${role}`;
            return (
              <section key={role} className="route-row" aria-labelledby={roleTitleId}>
                <div className="route-row-info">
                  <h3 id={roleTitleId} className="route-role-name">
                    {roleLabel(role)}
                    <code className="route-key">{role}</code>
                  </h3>
                  <p className="route-role-desc">
                    {definition?.description ?? "由服务端提供的模型角色。"}
                  </p>
                  <span className={`route-count${list.length === 0 ? " route-count-empty" : ""}`}>
                    {list.length > 0 ? `已安排 ${list.length} 个调用条目` : "尚未分配模型"}
                  </span>
                </div>

                <div className="route-row-config">
                  <div className="route-chips" aria-label={`${roleLabel(role)}的模型顺序`}>
                    {list.length === 0 ? (
                      <p className="route-empty">尚未分配模型，此角色暂时无法调用模型。</p>
                    ) : (
                      list.map((entry, index) => {
                        const model = models.find((item) => item.id === entry.model_id);
                        if (!model) return null;
                        const entryKey = routeEntryKey(entry);
                        const effortDisplay = routeEffortDisplay(entry, model);
                        const candidateLabel = `${model.name} · ${effortDisplay}`;
                        return (
                          <div
                            key={entryKey}
                            className="route-chip"
                            title={`${model.name}（${providerLabel(model.provider)} / ${model.model_name}） · ${effortDisplay}`}
                          >
                            <span className="route-chip-order" aria-hidden="true">{index + 1}</span>
                            <span className="route-chip-body">
                              <span className="route-chip-heading">
                                <span className="route-chip-name">{model.name}</span>
                                <span
                                  className={`route-chip-effort${entry.thinking_effort === "inherit" ? " route-chip-effort-inherit" : ""}`}
                                >
                                  {effortDisplay}
                                </span>
                              </span>
                              <span className="route-chip-meta">
                                {providerLabel(model.provider)} · {model.model_name}
                              </span>
                            </span>
                            <span className="route-chip-actions">
                              <button
                                type="button"
                                className="route-icon-btn"
                                aria-label={`上移「${candidateLabel}」`}
                                title="上移"
                                disabled={index === 0 || anyBusy}
                                onClick={() => moveModelInRoute(role, index, -1)}
                              >
                                <ArrowUp size={15} weight="bold" aria-hidden="true" />
                              </button>
                              <button
                                type="button"
                                className="route-icon-btn"
                                aria-label={`下移「${candidateLabel}」`}
                                title="下移"
                                disabled={index === list.length - 1 || anyBusy}
                                onClick={() => moveModelInRoute(role, index, 1)}
                              >
                                <ArrowDown size={15} weight="bold" aria-hidden="true" />
                              </button>
                              <button
                                type="button"
                                className="route-icon-btn route-icon-remove"
                                aria-label={`从${roleLabel(role)}移除「${candidateLabel}」`}
                                title="移除"
                                disabled={anyBusy}
                                onClick={() => removeModelFromRoute(role, entryKey)}
                              >
                                <X size={15} weight="bold" aria-hidden="true" />
                              </button>
                            </span>
                          </div>
                        );
                      })
                    )}
                  </div>

                  <div className="route-add-row">
                    <label htmlFor={`route-add-${role}`} className="sr-only">
                      为{roleLabel(role)}添加模型与思考挡位
                    </label>
                    <select
                      id={`route-add-${role}`}
                      className="input route-add-select"
                      value=""
                      disabled={availableCount === 0 || anyBusy}
                      onChange={(event) => {
                        const raw = event.target.value;
                        const separator = raw.lastIndexOf(":");
                        const modelId = Number(raw.slice(0, separator));
                        const effort = raw.slice(separator + 1);
                        if (
                          separator > 0 &&
                          Number.isInteger(modelId) &&
                          modelId > 0 &&
                          isRouteThinkingEffort(effort)
                        ) {
                          addModelToRoute(role, modelId, effort);
                        }
                      }}
                    >
                      <option value="" disabled>
                        {availableCount > 0
                          ? "添加模型与思考挡位…"
                          : enabledModels.length === 0
                            ? "请先添加并启用模型"
                            : "所有已启用模型的思考挡位都已加入该角色"}
                      </option>
                      {availableByModel.map(({ model, options }) => (
                        <optgroup key={model.id} label={`${model.name} · ${model.model_name}`}>
                          {options.map((option) => (
                            <option key={option.value} value={`${model.id}:${option.value}`}>
                              {option.value === "inherit"
                                ? `${option.label}（当前：${thinkingEffortLabel(model.thinking_effort)}）`
                                : option.label}
                            </option>
                          ))}
                        </optgroup>
                      ))}
                    </select>
                  </div>
                </div>
              </section>
            );
          })}
        </div>

        <div className="routes-actions">
          <p className="routes-actions-note">
            {routesDirty
              ? "路由有未保存的更改。点击「保存路由」后，新顺序才会用于后续任务。"
              : "保存后立即生效；已经开始的单次模型调用不会中断。"}
          </p>
          <div className="routes-actions-buttons">
            <Button
              variant="secondary"
              icon={ArrowClockwise}
              loading={busyKey === "route-reset"}
              busyLabel="正在撤销…"
              disabled={!routesDirty || anyBusy}
              onClick={() => void handleResetRoutes()}
            >
              撤销更改
            </Button>
            <Button
              variant="primary"
              icon={CheckCircle}
              loading={busyKey === "routes"}
              busyLabel="正在保存路由…"
              disabled={anyBusy && busyKey !== "routes"}
              onClick={() => void handleSaveRoutes()}
            >
              保存路由
            </Button>
          </div>
        </div>
      </Card>

      {editor ? (
        <ModelFormDialog
          key={editor.mode === "edit" && editor.model ? `edit-${editor.model.id}` : `create-${editor.defaultProvider ?? "default"}`}
          mode={editor.mode}
          model={editor.model ?? null}
          defaultProvider={editor.defaultProvider}
          onClose={() => setEditor(null)}
          onSaved={handleModelSaved}
        />
      ) : null}

      <Dialog
        open={deleting !== null}
        onClose={closeDelete}
        title={deleting ? `删除模型「${deleting.name}」？` : "删除模型？"}
        description="删除后不可恢复，请确认是否继续。"
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={closeDelete} disabled={busyKey === "delete"}>
              暂不删除
            </Button>
            <Button
              variant="danger"
              icon={Trash}
              loading={busyKey === "delete"}
              busyLabel="正在删除…"
              onClick={() => void handleDelete()}
            >
              确认删除
            </Button>
          </>
        }
      >
        <div className="dialog-stack">
          <Alert tone="warning" title="删除模型会同时移除它的角色路由">
            所有角色路由中引用这个模型的条目都会被一并移除，使用该模型的角色可能因此无法继续工作。已经启动的任务不会回滚，但后续调用会按剩余路由进行。
          </Alert>
          {deleting ? (
            <p className="dialog-explain">
              模型：<strong>{deleting.name}</strong> · {providerLabel(deleting.provider)} · {deleting.model_name}
            </p>
          ) : null}
        </div>
      </Dialog>
    </div>
  );
}
