import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ArrowClockwise, ArrowUpRight, Key, Trash } from "@phosphor-icons/react";
import {
  ApiError,
  api,
  getErrorMessage,
  isAbortError,
  isUnknownOutcome,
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
import { countCharacters, fanqieCheckMeta, formatDateTime } from "../utils";

interface ProbeRecord {
  key: string;
  status: FanqieCheckStatus | string;
  message: string;
  checked_at: string;
}

const FANQIE_WRITER = "https://fanqienovel.com/main/writer/";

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
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveUnknown, setSaveUnknown] = useState(false);

  const [probing, setProbing] = useState(false);
  const [probeError, setProbeError] = useState<string | null>(null);
  const [probeUnknown, setProbeUnknown] = useState(false);
  const [probeHistory, setProbeHistory] = useState<ProbeRecord[]>([]);

  const [clearOpen, setClearOpen] = useState(false);
  const [clearing, setClearing] = useState(false);
  const [clearError, setClearError] = useState<string | null>(null);
  const [clearUnknown, setClearUnknown] = useState(false);
  const requestSeqRef = useRef(0);

  const loadStatus = useCallback(
    async ({ signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      const seq = ++requestSeqRef.current;
      if (!silent) setLoading(true);
      try {
        const data = await api.getFanqieStatus(signal);
        if (signal?.aborted || seq !== requestSeqRef.current) return;
        setStatus(data);
        setError(null);
        setProbeHistory((previous) => {
          if (previous.length > 0) return previous;
          const latest = recordFromStatus(data, "server-latest");
          return latest ? [latest] : [];
        });
      } catch (err) {
        if (isAbortError(err) || signal?.aborted || seq !== requestSeqRef.current) return;
        setError(getErrorMessage(err, "未能读取番茄账号状态，请稍后重试。"));
      } finally {
        if (!signal?.aborted && seq === requestSeqRef.current) setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadStatus({ signal: controller.signal });
    return () => {
      controller.abort();
      // 卸载/重载后，旧请求（含写后对账中的读取）不得覆盖新状态。
      requestSeqRef.current += 1;
    };
  }, [loadStatus, reloadKey]);

  const cookieError = submitted && !cookie.trim() ? "请粘贴完整的 Cookie。" : undefined;
  const anyBusy = saving || probing || clearing;
  const configured = Boolean(status?.configured);
  const checkMeta = fanqieCheckMeta(status?.last_check_status);
  const hasUnsavedSecret = cookie.trim().length > 0 || csrfToken.trim().length > 0;

  const handleSave = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (anyBusy) return;
    setSubmitted(true);
    setSaveError(null);
    setSaveUnknown(false);
    const cookieValue = cookie.trim();
    const csrfValue = csrfToken.trim();
    if (!cookieValue) {
      window.requestAnimationFrame(() => document.getElementById("fanqie-cookie")?.focus());
      return;
    }
    // 与后端 FanqieCredentialsIn 的 str_strip_whitespace + max_length 对齐（Unicode 码点数）。
    if (countCharacters(cookieValue) > 20000) {
      setSaveError("Cookie 不能超过 20000 个字符，请确认复制的是完整的请求标头 Cookie 值。");
      window.requestAnimationFrame(() => document.getElementById("fanqie-cookie")?.focus());
      return;
    }
    if (csrfValue && countCharacters(csrfValue) > 4000) {
      setSaveError("写令牌（csrf_token）不能超过 4000 个字符，请确认只复制了标头的值。");
      window.requestAnimationFrame(() => document.getElementById("fanqie-csrf")?.focus());
      return;
    }
    requestSeqRef.current += 1;
    setSaving(true);
    try {
      const updated = await api.saveFanqieCredentials(
        csrfValue ? { cookie: cookieValue, csrf_token: csrfValue } : { cookie: cookieValue },
      );
      setStatus(updated);
      setCookie("");
      setCsrfToken("");
      setSubmitted(false);
      setSaveError(null);
      setSaveUnknown(false);
      setProbeError(null);
      setProbeUnknown(false);
      setAdvancedOpen(false);
      const record = recordFromStatus(updated, `login-${Date.now()}`);
      setProbeHistory(record ? [record] : []);
      toast.success("Cookie 已验证并加密保存。");
      await loadStatus({ silent: true });
    } catch (err) {
      const message = getErrorMessage(err, "保存 Cookie 失败，请检查内容后重试。");
      setSaveError(message);
      setSaveUnknown(isUnknownOutcome(err));
      if (err instanceof ApiError && err.code === "FANQIE_CSRF_FAILED") setAdvancedOpen(true);
      toast.error(message);
      // 保存结果不确定时立即 GET 对账，让页面展示服务端当前真实凭据/探测状态。
      if (isUnknownOutcome(err)) await loadStatus({ silent: true });
    } finally {
      setSaving(false);
    }
  };

  const handleProbe = async () => {
    if (anyBusy || !configured) return;
    setProbing(true);
    setProbeError(null);
    setProbeUnknown(false);
    requestSeqRef.current += 1;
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
      await loadStatus({ silent: true });
    } catch (err) {
      const message = getErrorMessage(err, "探测请求失败，请稍后重试。");
      setProbeError(message);
      setProbeUnknown(isUnknownOutcome(err));
      toast.error(message);
      // 对账读取同样走代次校验；失败时 loadStatus 会保留原状态并显示读取错误。
      await loadStatus({ silent: true });
    } finally {
      setProbing(false);
    }
  };

  const openClear = () => {
    setClearError(null);
    setClearUnknown(false);
    setClearOpen(true);
  };

  const closeClear = () => {
    if (clearing) return;
    setClearOpen(false);
    setClearError(null);
    setClearUnknown(false);
  };

  const handleClear = async () => {
    if (clearing) return;
    setClearing(true);
    setClearError(null);
    setClearUnknown(false);
    requestSeqRef.current += 1;
    try {
      const updated = await api.clearFanqieCredentials();
      setStatus(updated);
      setCookie("");
      setCsrfToken("");
      setAdvancedOpen(false);
      setSubmitted(false);
      setSaveError(null);
      setSaveUnknown(false);
      setProbeError(null);
      setProbeUnknown(false);
      setProbeHistory([]);
      setClearOpen(false);
      toast.success("已清除服务端保存的番茄凭据。");
      await loadStatus({ silent: true });
    } catch (err) {
      const message = getErrorMessage(err, "清除凭据失败，请稍后重试。");
      setClearError(message);
      setClearUnknown(isUnknownOutcome(err));
      toast.error(message);
      await loadStatus({ silent: true });
    } finally {
      setClearing(false);
    }
  };

  const resetInputs = () => {
    setCookie("");
    setCsrfToken("");
    setAdvancedOpen(false);
    setSubmitted(false);
    setSaveError(null);
    setSaveUnknown(false);
  };

  const cookieDescribedBy = cookieError ? "fanqie-cookie-error" : "fanqie-cookie-hint";

  return (
    <div className="page-stack fanqie-page">
      <PageHeader
        eyebrow="发布渠道"
        title="番茄账号"
        description="粘贴本人已登录浏览器中的 Cookie。验证通过后会加密保存，用于读取分类与标签、建书和发布章节。"
        actions={
          <a href={FANQIE_WRITER} target="_blank" rel="noopener noreferrer" className="btn btn-secondary btn-md">
            <span>打开番茄作家后台</span>
            <ArrowUpRight size={16} weight="bold" aria-hidden="true" />
          </a>
        }
      />

      <Alert tone="info" title="Cookie 等同登录状态">
        <p>
          Cookie 只随表单提交到本服务并在服务端加密保存，不回显到页面，也不写入浏览器存储。
          请仅在本人的设备上操作，不要通过截图、聊天或 Issue 分享。
        </p>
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
                description="这里只显示登录状态与探测结果，不显示 Cookie 或写令牌内容。"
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
                      ? "已保存凭据但还没有探测结果。点击「探测登录状态」确认 Cookie 是否仍然有效。"
                      : "尚未验证 Cookie。填写完整 Cookie 并保存后，即可探测登录状态。"}
                </p>
                {!configured ? (
                  <p className="field-hint">探测按钮会在 Cookie 验证成功后启用。探测只使用服务端已保存的凭据。</p>
                ) : null}
              </div>

              {probeError ? (
                <Alert tone="danger" title={probeUnknown ? "探测结果未确认" : "探测请求失败"}>
                  <p>{probeError}</p>
                  <p className="alert-note">
                    {probeUnknown
                      ? "请以刷新后的登录状态与最近探测记录为准，再决定是否重新探测。"
                      : "本次探测没有返回可用结论；已保存的凭据以刷新后的状态为准。"}
                  </p>
                </Alert>
              ) : null}

              <dl className="fanqie-facts">
                <div>
                  <dt>登录状态</dt>
                  <dd>{configured ? "服务端已加密保存" : "尚未登录"}</dd>
                </div>
                <div>
                  <dt>登录更新时间</dt>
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
                  <p className="probe-history-empty">尚无探测记录。验证 Cookie 后点击「探测登录状态」查看结果。</p>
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
                title="使用 Cookie 登录"
                description="通常只需粘贴 Cookie。留空写令牌时，服务端会先自动申请，再用 Cookie 与写令牌探测登录；全部成功后才加密保存并替换旧凭据。"
                action={
                  <Badge tone={configured ? "success" : "neutral"}>
                    {configured ? "已保存凭据" : "尚未登录"}
                  </Badge>
                }
              />

              <form className="form-stack" onSubmit={handleSave} noValidate autoComplete="off">
                {saveError ? (
                  <Alert tone="danger" title={saveUnknown ? "Cookie 保存结果未确认" : "Cookie 未保存"}>
                    <p>{saveError}</p>
                    {saveUnknown ? (
                      <p className="alert-note">
                        请先刷新页面核对服务端当前保存的凭据与探测状态，再决定是否重新提交；结果未确认前不要重复提交。
                      </p>
                    ) : configured ? (
                      <p className="alert-note">可刷新页面查看服务端当前保存的凭据与探测状态。</p>
                    ) : null}
                  </Alert>
                ) : null}

                {configured && hasUnsavedSecret && !saveUnknown ? (
                  <Alert tone="warning" title="输入框中有尚未验证的 Cookie">
                    <p>当前仍在使用服务端已保存的旧凭据。只有新 Cookie 验证成功并保存后才会替换它。</p>
                  </Alert>
                ) : null}

                <Field
                  label="Cookie"
                  htmlFor="fanqie-cookie"
                  required
                  hint={
                    <>
                      复制「请求标头」里 <code>Cookie</code> 的完整值，不要包含 <code>Cookie:</code> 前缀。{" "}
                      <a href="#fanqie-cookie-guide" className="text-link inline-link">查看获取步骤</a>
                    </>
                  }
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
                      setSaveUnknown(false);
                    }}
                    placeholder={
                      configured
                        ? "已保存凭据，输入框不会回显。粘贴新的完整 Cookie 可替换旧凭据。"
                        : "在此粘贴浏览器请求标头 Cookie 的完整值"
                    }
                    autoComplete="off"
                    autoCapitalize="off"
                    spellCheck={false}
                    aria-required="true"
                    aria-invalid={cookieError ? true : undefined}
                    aria-describedby={cookieDescribedBy}
                  />
                </Field>

                <details
                  className="fanqie-advanced"
                  open={advancedOpen}
                  onToggle={(event) => setAdvancedOpen(event.currentTarget.open)}
                >
                  <summary>自动申请写令牌失败？手动填写 X-Secsdk-Csrf-Token（可选）</summary>
                  <div className="fanqie-advanced-body">
                    <p>
                      通常留空。只有保存时提示无法自动取得写令牌，才需要手动填写：回到同一登录态的开发者工具，
                      在「网络 / Network」点开一个 <code>/api/author/</code> 请求，从「请求标头」复制{" "}
                      <code>X-Secsdk-Csrf-Token</code> 的值。如果当前请求没有这个标头，换一个 POST 的作者接口请求。
                    </p>
                    <p>
                      手动填写的写令牌只检查格式，保存时无法无损验证它是否有效，也不会显示为已验证。
                      请优先重试自动申请；若首次写操作仍提示写令牌错误，再从浏览器复制最新的值。
                    </p>
                    <Field
                      label="X-Secsdk-Csrf-Token（可选）"
                      htmlFor="fanqie-csrf"
                      hint="只粘贴值，不要包含标头名、冒号或引号。这里只检查格式，不会提前验证写权限。"
                    >
                      <textarea
                        id="fanqie-csrf"
                        name="csrf_token"
                        className="input textarea secret-textarea fanqie-csrf-textarea"
                        rows={3}
                        value={csrfToken}
                        onChange={(event) => {
                          setCsrfToken(event.target.value);
                          setSaveError(null);
                          setSaveUnknown(false);
                        }}
                        placeholder="通常留空；仅自动申请写令牌失败时粘贴"
                        autoComplete="off"
                        autoCapitalize="off"
                        spellCheck={false}
                        aria-describedby="fanqie-csrf-hint"
                      />
                    </Field>
                  </div>
                </details>

                <p className="field-hint fanqie-form-note">
                  写令牌留空时，服务端会先自动申请写令牌，再用 Cookie 与写令牌探测登录；申请或探测失败不会保存。
                  手动填写时跳过自动申请，仍用 Cookie 与填写的写令牌探测登录；写令牌只检查格式，不做无损写权限校验。
                  成功后输入框立即清空，内容不写入浏览器存储；已有凭据只会在新凭据保存成功时替换。
                </p>

                <div className="fanqie-form-actions">
                  <Button
                    type="submit"
                    variant="primary"
                    icon={Key}
                    loading={saving}
                    busyLabel="正在验证并保存…"
                    disabled={anyBusy && !saving}
                  >
                    保存并验证 Cookie
                  </Button>
                  <Button
                    variant="ghost"
                    onClick={resetInputs}
                    disabled={saving || (!cookie && !csrfToken && !submitted && !saveError)}
                  >
                    清空输入
                  </Button>
                  {configured ? (
                    <Button
                      variant="danger-soft"
                      icon={Trash}
                      onClick={openClear}
                      disabled={anyBusy}
                    >
                      清除已保存凭据
                    </Button>
                  ) : null}
                </div>
              </form>
            </Card>
          </div>

          <aside
            className="fanqie-aside"
            id="fanqie-cookie-guide"
            aria-label="Cookie 获取步骤与说明"
          >
            <Card className="fanqie-guide-card">
              <SectionTitle
                title="Cookie 在哪里找？"
                description="不需要装插件或运行脚本。以下以 Chrome / Edge 中文界面为例，全程只在自己的浏览器中操作。"
              />
              <ol className="guide-steps">
                <li>
                  <span className="guide-step-index" aria-hidden="true">01</span>
                  <div>
                    <h3>登录番茄作家后台</h3>
                    <p>用本人账号登录番茄作家后台，确认能看到自己的作品列表。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">02</span>
                  <div>
                    <h3>打开「网络」面板</h3>
                    <p>
                      按 <code>F12</code> 打开开发者工具，切换到「网络 / Network」，勾选「保留日志 / Preserve log」，
                      再按 <code>F5</code> 刷新当前页。
                    </p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">03</span>
                  <div>
                    <h3>找到作者接口请求</h3>
                    <p>
                      在筛选框输入 <code>api/author</code>，点开列表里的任意一条请求，例如{" "}
                      <code>book_list/v0</code>。列表为空时，点一下作品或再刷新一次。
                    </p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">04</span>
                  <div>
                    <h3>复制请求标头里的 Cookie</h3>
                    <p>
                      打开「标头 / Headers」→「请求标头 / Request Headers」，找到 <code>Cookie</code>，
                      复制整行的<strong>值</strong>。它通常包含 <code>sessionid</code> 等多项，用分号分隔。
                      不要复制 <code>Set-Cookie</code>、响应标头，也不要只复制其中一项。
                    </p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">05</span>
                  <div>
                    <h3>粘贴并验证保存</h3>
                    <p>
                      把完整值粘贴到左侧的 Cookie 输入框，点击「保存并验证 Cookie」。显示「登录有效」即完成；
                      若提示失效，请重新登录后复制最新的 Cookie。
                    </p>
                  </div>
                </li>
              </ol>
              <div className="guide-note">
                <p>
                  Cookie 等同于登录密码。不要截图、转发或贴到 Issue；本应用不会读取你的浏览器数据，
                  只有你手动粘贴的内容才会提交。
                </p>
                <p>
                  写令牌留空时，服务端会自动向番茄作者接口申请写令牌，通常不需要手动找 <code>csrf_token</code>；
                  只有自动申请失败时才使用输入框下方的备用项。备用项只检查格式，不会在保存时验证写权限。
                </p>
              </div>
              <div className="guide-links">
                <a
                  href={FANQIE_WRITER}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-link inline-link"
                >
                  打开番茄作家后台
                  <ArrowUpRight size={15} weight="bold" aria-hidden="true" />
                </a>
                <span className="muted-text">只打开网页，不会自动登录或读取浏览器数据。</span>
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
            清除后，账号状态变为未配置，登录探测、读取分类与标签以及章节发布都将不可用，
            直到重新填写并验证 Cookie。已经发布成功的章节不受影响。
          </Alert>
          {status?.last_checked_at ? (
            <p className="dialog-explain">
              最近一次探测：{fanqieCheckMeta(status.last_check_status).label} · {formatDateTime(status.last_checked_at)}
            </p>
          ) : null}
          {clearError ? (
            <Alert tone="danger" title={clearUnknown ? "清除结果未确认" : "未能清除凭据"}>
              <p>{clearError}</p>
              {clearUnknown ? (
                <p className="alert-note">请刷新页面核对当前是否仍保存着番茄凭据，再决定是否重试；不要重复提交清除操作。</p>
              ) : null}
            </Alert>
          ) : null}
        </div>
      </Dialog>
    </div>
  );
}
