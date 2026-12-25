import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ArrowClockwise, ArrowUpRight, Trash } from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type FanqieCheckStatus,
  type FanqieStatus,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  ErrorState,
  Field,
  LoadingBlock,
  PageHeader,
  SectionTitle,
  useToast,
} from "../ui";
import { fanqieCheckMeta, formatDateTime } from "../utils";

interface ProbeRecord {
  key: string;
  status: FanqieCheckStatus | string;
  message: string;
  checked_at: string;
}

const FANQIE_HOME = "https://fanqienovel.com";

function recordFromStatus(status: FanqieStatus, key: string): ProbeRecord | null {
  if (!status.last_checked_at) return null;
  return {
    key,
    status: status.last_check_status,
    message: status.last_check_message,
    checked_at: status.last_checked_at,
  };
}

export default function FanqiePage() {
  const toast = useToast();
  const [status, setStatus] = useState<FanqieStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [cookie, setCookie] = useState("");
  const [csrfToken, setCsrfToken] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);

  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState<string | null>(null);
  const [probeHistory, setProbeHistory] = useState<ProbeRecord[]>([]);

  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearError, setClearError] = useState<string | null>(null);

  const loadStatus = useCallback(
    async ({ signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      if (!silent) setLoading(true);
      try {
        const data = await api.getFanqieStatus(signal);
        if (signal?.aborted) return;
        setStatus(data);
        setError(null);
        setProbeHistory((previous) => {
          if (previous.length > 0) return previous;
          const latest = recordFromStatus(data, "server-latest");
          return latest ? [latest] : [];
        });
      } catch (err) {
        if (isAbortError(err) || signal?.aborted) return;
        setError(getErrorMessage(err, "未能读取番茄账号状态，请稍后重试。"));
      } finally {
        if (!signal?.aborted && !silent) setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadStatus({ signal: controller.signal });
    return () => controller.abort();
  }, [loadStatus, reloadKey]);

  const cookieError = submitted && !cookie.trim() ? "请粘贴完整的 Cookie。" : undefined;
  const csrfError = submitted && !csrfToken.trim() ? "请粘贴 csrf_token。" : undefined;
  const anyBusy = saving || probing || clearing;
  const configured = Boolean(status?.configured);
  const checkMeta = fanqieCheckMeta(status?.last_check_status);
  const hasUnsavedSecret = cookie.trim().length > 0 || csrfToken.trim().length > 0;

  const handleSave = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (anyBusy) return;
    setSubmitted(true);
    setSaveError(null);
    const cookieValue = cookie.trim();
    const csrfValue = csrfToken.trim();
    if (!cookieValue || !csrfValue) {
      window.requestAnimationFrame(() => {
        document.getElementById(!cookieValue ? "fanqie-cookie" : "fanqie-csrf")?.focus();
      });
      return;
    }
    setSaving(true);
    try {
      const updated = await api.saveFanqieCredentials({ cookie: cookieValue, csrf_token: csrfValue });
      setStatus(updated);
      setCookie("");
      setCsrfToken("");
      setSubmitted(false);
      setProbeError(null);
      setProbeHistory([]);
      toast.success("番茄账号凭据已保存并加密。");
    } catch (err) {
      const message = getErrorMessage(err, "保存凭据失败，请检查内容后重试。");
      setSaveError(message);
      toast.error(message);
    } finally {
      setSaving(false);
    }
  };

  const handleProbe = async () => {
    if (anyBusy || !configured) return;
    setProbing(true);
    setProbeError(null);
    try {
      const updated = await api.probeFanqie();
      setStatus(updated);
      setError(null);
      const record = recordFromStatus(updated, `probe-${Date.now()}`);
      if (record) setProbeHistory((previous) => [record, ...previous].slice(0, 5));
      if (updated.last_check_status === "ok") {
        toast.success("探测成功，番茄账号登录有效。");
      } else {
        toast.error(updated.last_check_message || "探测未通过，请查看最近探测结果。");
      }
    } catch (err) {
      const message = getErrorMessage(err, "探测请求失败，请稍后重试。");
      setProbeError(message);
      toast.error(message);
      try {
        const refreshed = await api.getFanqieStatus();
        setStatus(refreshed);
        const record = recordFromStatus(refreshed, `probe-refresh-${Date.now()}`);
        if (record) setProbeHistory((previous) => [record, ...previous].slice(0, 5));
      } catch {
        // 保留原状态；页面下方的错误提示已说明探测请求失败。
      }
    } finally {
      setProbing(false);
    }
  };

  const openClear = () => {
    setClearError(null);
    setClearOpen(true);
  };

  const closeClear = () => {
    if (clearing) return;
    setClearOpen(false);
    setClearError(null);
  };

  const handleClear = async () => {
    if (clearing) return;
    setClearing(true);
    setClearError(null);
    try {
      const updated = await api.clearFanqieCredentials();
      setStatus(updated);
      setCookie("");
      setCsrfToken("");
      setSubmitted(false);
      setSaveError(null);
      setProbeError(null);
      setProbeHistory([]);
      setClearOpen(false);
      toast.success("已清除服务端保存的番茄凭据。");
    } catch (err) {
      const message = getErrorMessage(err, "清除凭据失败，请稍后重试。");
      setClearError(message);
      toast.error(message);
    } finally {
      setClearing(false);
    }
  };

  const resetInputs = () => {
    setCookie("");
    setCsrfToken("");
    setSubmitted(false);
    setSaveError(null);
  };

  const describedBy = (field: "cookie" | "csrf") => {
    const errorId = field === "cookie" ? (cookieError ? "fanqie-cookie-error" : undefined) : csrfError ? "fanqie-csrf-error" : undefined;
    return errorId ?? `fanqie-${field}-hint`;
  };

  return (
    <div className="page-stack fanqie-page">
      <PageHeader
        eyebrow="发布渠道"
        title="番茄账号"
        description="保存番茄小说的登录凭据，用于验证登录状态、读取分类与标签，以及在开启自动发布时发布章节。"
        actions={
          <a href={FANQIE_HOME} target="_blank" rel="noopener noreferrer" className="btn btn-secondary btn-md">
            <span>打开番茄小说官网</span>
            <ArrowUpRight size={16} weight="bold" aria-hidden="true" />
          </a>
        }
      />

      <Alert tone="info" title="凭据安全">
        <p>凭据仅保存在服务端并加密，不要在此页面以外分享。页面不会回显已保存的 Cookie 与 csrf_token，也不会把它们写入浏览器存储。</p>
      </Alert>

      {error && status ? (
        <Alert
          tone="warning"
          title="账号状态刷新失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重新加载
            </Button>
          }
        >
          <p>{error} 当前显示的是上一次读取的状态。</p>
        </Alert>
      ) : null}

      {loading && !status ? (
        <Card className="card-pad">
          <LoadingBlock label="正在读取番茄账号状态" />
        </Card>
      ) : !status ? (
        <Card className="card-pad">
          <ErrorState
            title="未能读取番茄账号状态"
            message={error ?? "请稍后重试。"}
            onRetry={() => setReloadKey((key) => key + 1)}
          />
        </Card>
      ) : (
        <div className="fanqie-layout">
          <div className="fanqie-main">
            <Card className="fanqie-status-card">
              <SectionTitle
                title="账号状态"
                description="这里只显示配置状态与探测结果，不显示任何凭据内容。"
                action={
                  <Badge tone={configured ? "success" : "neutral"} dot>
                    {configured ? "已配置" : "未配置"}
                  </Badge>
                }
              />

              <div className={`fanqie-probe-panel fanqie-probe-${checkMeta.tone}`}>
                <div className="fanqie-probe-head">
                  <div className="fanqie-probe-summary">
                    <span className="panel-kicker">最近探测结果</span>
                    <div className="badge-row">
                      <Badge tone={checkMeta.tone} dot>
                        {checkMeta.label}
                      </Badge>
                      <span className="fanqie-check-time">
                        {status.last_checked_at ? `检查于 ${formatDateTime(status.last_checked_at)}` : "还没有探测记录"}
                      </span>
                    </div>
                  </div>
                  <Button
                    variant="primary"
                    icon={ArrowClockwise}
                    loading={probing}
                    busyLabel="正在探测…"
                    disabled={!configured || (anyBusy && !probing)}
                    onClick={() => void handleProbe()}
                  >
                    探测登录状态
                  </Button>
                </div>
                <p className="fanqie-probe-message">
                  {status.last_check_message
                    ? status.last_check_message
                    : configured
                      ? "凭据已保存但尚未探测。点击「探测登录状态」验证登录是否有效。"
                      : "尚未保存凭据。保存 Cookie 与 csrf_token 后即可探测登录状态。"}
                </p>
                {!configured ? (
                  <p className="field-hint">探测按钮会在保存凭据后启用。探测只使用服务端已保存的凭据。</p>
                ) : null}
              </div>

              {probeError ? (
                <Alert tone="danger" title="探测请求失败">
                  <p>{probeError}</p>
                </Alert>
              ) : null}

              <dl className="fanqie-facts">
                <div>
                  <dt>凭据状态</dt>
                  <dd>{configured ? "服务端已加密保存" : "尚未保存"}</dd>
                </div>
                <div>
                  <dt>凭据更新时间</dt>
                  <dd>{formatDateTime(status.updated_at)}</dd>
                </div>
                <div>
                  <dt>最近探测时间</dt>
                  <dd>{formatDateTime(status.last_checked_at)}</dd>
                </div>
                <div>
                  <dt>最近探测结论</dt>
                  <dd>{checkMeta.label}</dd>
                </div>
              </dl>

              <div className="probe-history">
                <div className="probe-history-head">
                  <h3>探测记录</h3>
                  <span>最近 5 条；刷新页面后重新从服务端读取最近一次结果。</span>
                </div>
                {probeHistory.length === 0 ? (
                  <p className="probe-history-empty">尚无探测记录。保存凭据后点击「探测登录状态」查看结果。</p>
                ) : (
                  <ul className="probe-history-list">
                    {probeHistory.map((record, index) => {
                      const meta = fanqieCheckMeta(record.status);
                      return (
                        <li key={record.key} className="probe-history-item">
                          <div className="probe-history-meta">
                            <Badge tone={meta.tone} dot>{meta.label}</Badge>
                            <time dateTime={record.checked_at}>{formatDateTime(record.checked_at)}</time>
                            {index === 0 ? <span className="probe-latest">最新</span> : null}
                          </div>
                          <p>{record.message || "—"}</p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            </Card>

            <Card className="fanqie-form-card">
              <SectionTitle
                title="保存登录凭据"
                description="粘贴来自已登录浏览器的 Cookie 与 csrf_token。保存成功后输入框会立即清空，服务端不会返回已保存的值。"
                action={
                  <Badge tone={configured ? "success" : "neutral"}>
                    {configured ? "服务端已保存" : "尚未保存"}
                  </Badge>
                }
              />

              <form className="form-stack" onSubmit={handleSave} noValidate autoComplete="off">
                {saveError ? (
                  <Alert tone="danger" title="未能保存凭据">
                    <p>{saveError}</p>
                  </Alert>
                ) : null}

                {configured && hasUnsavedSecret ? (
                  <Alert tone="warning" title="输入框中有尚未保存的新凭据">
                    <p>点击「保存凭据」后会替换服务端当前的凭据；直接点击「探测登录状态」只会使用已保存的旧凭据。</p>
                  </Alert>
                ) : null}

                <div className="form-grid form-grid-2">
                  <Field
                    label="Cookie"
                    htmlFor="fanqie-cookie"
                    required
                    hint="复制完整的 Cookie 值，不要包含“Cookie:”这个字段名。"
                    error={cookieError}
                  >
                    <textarea
                      id="fanqie-cookie"
                      name="cookie"
                      className={`input textarea secret-textarea${cookieError ? " input-invalid" : ""}`}
                      rows={6}
                      value={cookie}
                      onChange={(event) => {
                        setCookie(event.target.value);
                        setSaveError(null);
                      }}
                      placeholder={
                        configured
                          ? "已保存凭据，输入框不会回显。粘贴新的 Cookie 可替换旧凭据。"
                          : "在此粘贴完整的 Cookie"
                      }
                      autoComplete="off"
                      autoCapitalize="off"
                      spellCheck={false}
                      aria-required="true"
                      aria-invalid={cookieError ? true : undefined}
                      aria-describedby={describedBy("cookie")}
                    />
                  </Field>

                  <Field
                    label="csrf_token"
                    htmlFor="fanqie-csrf"
                    required
                    hint="只粘贴 csrf_token 的值，不要包含字段名、等号或引号。"
                    error={csrfError}
                  >
                    <textarea
                      id="fanqie-csrf"
                      name="csrf_token"
                      className={`input textarea secret-textarea${csrfError ? " input-invalid" : ""}`}
                      rows={6}
                      value={csrfToken}
                      onChange={(event) => {
                        setCsrfToken(event.target.value);
                        setSaveError(null);
                      }}
                      placeholder={
                        configured
                          ? "已保存凭据，输入框不会回显。粘贴新的 csrf_token 可替换旧凭据。"
                          : "在此粘贴 csrf_token 的值"
                      }
                      autoComplete="off"
                      autoCapitalize="off"
                      spellCheck={false}
                      aria-required="true"
                      aria-invalid={csrfError ? true : undefined}
                      aria-describedby={describedBy("csrf")}
                    />
                  </Field>
                </div>

                <p className="field-hint fanqie-form-note">
                  保存新凭据会同时覆盖 Cookie 与 csrf_token，两者需来自同一个已登录会话。输入内容只随本次请求发送到服务端，不会写入浏览器存储。
                </p>

                <div className="fanqie-form-actions">
                  <Button
                    type="submit"
                    variant="primary"
                    loading={saving}
                    busyLabel="正在保存…"
                    disabled={anyBusy && !saving}
                  >
                    保存凭据
                  </Button>
                  <Button
                    variant="ghost"
                    onClick={resetInputs}
                    disabled={saving || (!cookie && !csrfToken && !submitted && !saveError)}
                  >
                    清空输入
                  </Button>
                  <Button
                    variant="danger-soft"
                    icon={Trash}
                    onClick={openClear}
                    disabled={!configured || anyBusy}
                  >
                    清除已保存凭据
                  </Button>
                </div>
              </form>
            </Card>
          </div>

          <aside className="fanqie-aside" aria-label="获取凭据的步骤与说明">
            <Card className="fanqie-guide-card">
              <SectionTitle
                title="如何获取登录凭据"
                description="全程只在自己的浏览器中操作。以下步骤不会读取或展示真实凭据。"
              />
              <ol className="guide-steps">
                <li>
                  <span className="guide-step-index" aria-hidden="true">01</span>
                  <div>
                    <h3>登录番茄小说</h3>
                    <p>在浏览器打开番茄小说官网并登录作者账号，进入作家专区。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">02</span>
                  <div>
                    <h3>打开开发者工具</h3>
                    <p>按 F12 打开开发者工具，切换到「网络」面板，重新加载或刷新页面，让请求列表出现内容。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">03</span>
                  <div>
                    <h3>复制 Cookie 和 csrf_token</h3>
                    <p>点开任意一个发往番茄小说域名的请求。在「请求标头」中找到 Cookie，复制完整值；在请求标头或表单数据中查找 csrf_token（字段名也可能是 csrf），只复制它的值。不同页面的位置略有差异，不要执行来源不明的脚本。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">04</span>
                  <div>
                    <h3>粘贴、保存并探测</h3>
                    <p>把两个值分别粘贴到左侧输入框，点击「保存凭据」，再点击「探测登录状态」。如果提示登录失效，请重新登录后复制最新值。</p>
                  </div>
                </li>
              </ol>
              <div className="guide-note">
                <p>Cookie 等同于登录状态，请像密码一样保管。不要在截图、聊天或工单中分享完整值。</p>
              </div>
              <div className="guide-links">
                <a href={FANQIE_HOME} target="_blank" rel="noopener noreferrer" className="text-link inline-link">
                  前往番茄小说官网
                  <ArrowUpRight size={15} weight="bold" aria-hidden="true" />
                </a>
                <span className="muted-text">仅打开官网，不会自动登录或读取浏览器数据。</span>
              </div>
            </Card>
          </aside>
        </div>
      )}

      <Dialog
        open={clearOpen}
        onClose={closeClear}
        title="清除已保存的番茄凭据？"
        description="清除后，本机不再保留你的番茄登录凭据。"
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={closeClear} disabled={clearing}>
              暂不操作
            </Button>
            <Button
              variant="danger"
              icon={Trash}
              loading={clearing}
              busyLabel="正在清除…"
              onClick={() => void handleClear()}
            >
              确认清除
            </Button>
          </>
        }
      >
        <div className="dialog-stack">
          <Alert tone="warning" title="依赖番茄账号的功能将暂停">
            清除后，账号状态变为未配置，登录探测、读取分类与标签以及章节发布都将不可用，直到重新保存有效凭据。已经发布成功的章节不受影响。
          </Alert>
          {status?.last_checked_at ? (
            <p className="dialog-explain">
              最近一次探测：{fanqieCheckMeta(status.last_check_status).label} · {formatDateTime(status.last_checked_at)}
            </p>
          ) : null}
          {clearError ? (
            <Alert tone="danger" title="未能清除凭据">
              <p>{clearError}</p>
            </Alert>
          ) : null}
        </div>
      </Dialog>
    </div>
  );
}
