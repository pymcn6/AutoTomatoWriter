import { useCallback, useEffect, useState } from "react";
import { ArrowClockwise, ArrowUpRight, QrCode, Trash } from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type FanqieCheckStatus,
  type FanqieLoginStatus,
  type FanqieQrLogin,
  type FanqieStatus,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  ErrorState,
  LoadingBlock,
  PageHeader,
  SectionTitle,
  useToast,
} from "../ui";
import { fanqieCheckMeta, fanqieLoginMeta, formatDateTime } from "../utils";

interface ProbeRecord {
  key: string;
  status: FanqieCheckStatus | string;
  message: string;
  checked_at: string;
}

const FANQIE_HOME = "https://fanqienovel.com";
const ACTIVE_LOGIN_STATUSES: FanqieLoginStatus[] = [
  "waiting_scan",
  "scanned",
  "confirming",
  "connecting",
];

function recordFromStatus(status: FanqieStatus, key: string): ProbeRecord | null {
  if (!status.last_checked_at) return null;
  return {
    key,
    status: status.last_check_status,
    message: status.last_check_message,
    checked_at: status.last_checked_at,
  };
}

function loginHint(status: FanqieLoginStatus | null, serverMessage: string): string {
  if (status === "waiting_scan") return "请按页面官方提示，用本人已登录的手机 App 扫码。";
  if (status === "scanned" || status === "confirming") return "已扫码，请在手机上确认登录。";
  if (status === "connecting") return "已确认登录，正在验证账号并获取写令牌……";
  if (status === "connected") return serverMessage || "扫码登录成功，凭据已加密保存。";
  if (status === "expired") return serverMessage || "二维码已过期，请重新生成。";
  if (status === "cancelled") return serverMessage || "已取消扫码登录。";
  return "请按页面官方提示，用本人已登录的手机 App 扫码登录。";
}

export default function FanqiePage() {
  const toast = useToast();
  const [status, setStatus] = useState<FanqieStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [qrLogin, setQrLogin] = useState<FanqieQrLogin | null>(null);
  const [loginStatus, setLoginStatus] = useState<FanqieLoginStatus | null>(null);
  const [loginMessage, setLoginMessage] = useState("");
  const [loginError, setLoginError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [cancelling, setCancelling] = useState(false);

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

  const configured = Boolean(status?.configured);
  const checkMeta = fanqieCheckMeta(status?.last_check_status);
  const loginActive = Boolean(
    qrLogin &&
      loginStatus &&
      ACTIVE_LOGIN_STATUSES.includes(loginStatus) &&
      !loginError,
  );
  const loginCancellable = Boolean(
    qrLogin && loginStatus && ACTIVE_LOGIN_STATUSES.includes(loginStatus),
  );
  const loginMeta = fanqieLoginMeta(loginStatus);
  const busy = starting || probing || clearing || cancelling || loginActive;

  useEffect(() => {
    if (!qrLogin || !loginActive) return;
    const loginId = qrLogin.login_id;
    let disposed = false;
    let timer: number | null = null;
    let controller: AbortController | null = null;

    const schedule = (delay: number) => {
      if (disposed) return;
      timer = window.setTimeout(() => {
        void tick();
      }, delay);
    };

    const tick = async () => {
      if (disposed) return;
      controller = new AbortController();
      try {
        const result = await api.pollFanqieLogin(loginId, controller.signal);
        if (disposed) return;
        setLoginStatus(result.status);
        if (result.message) setLoginMessage(result.message);
        if (result.status === "connected") {
          toast.success("扫码登录成功，凭据已加密保存。");
          setProbeError(null);
          setProbeHistory([]);
          await loadStatus({ silent: true });
          return;
        }
        if (!ACTIVE_LOGIN_STATUSES.includes(result.status)) return;
        schedule(Math.max(1000, Math.round((result.poll_interval_seconds || 3) * 1000)));
      } catch (err) {
        if (disposed || isAbortError(err)) return;
        setLoginError(getErrorMessage(err, "获取扫码状态失败，请重新生成二维码。"));
      }
    };

    schedule(Math.max(1000, Math.round((qrLogin.poll_interval_seconds || 3) * 1000)));
    return () => {
      disposed = true;
      if (timer !== null) window.clearTimeout(timer);
      controller?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [qrLogin?.login_id, loginActive]);

  const handleStart = async () => {
    if (starting || cancelling || clearing || probing) return;
    setStarting(true);
    setLoginError(null);
    setLoginMessage("");
    setLoginStatus(null);
    setQrLogin(null);
    try {
      const started = await api.startFanqieLogin();
      setQrLogin(started);
      setLoginStatus(started.status);
      setLoginMessage(started.instruction);
      toast.success("二维码已生成，请按页面提示扫码。");
    } catch (err) {
      const message = getErrorMessage(err, "生成登录二维码失败，请稍后重试。");
      setLoginError(message);
      toast.error(message);
    } finally {
      setStarting(false);
    }
  };

  const handleCancelLogin = async () => {
    if (!qrLogin || starting || cancelling || !loginCancellable) return;
    setCancelling(true);
    setLoginError(null);
    try {
      const result = await api.cancelFanqieLogin();
      setLoginStatus("cancelled");
      setLoginMessage(result.message || "已取消扫码登录。");
      toast.success("已取消本次扫码登录。");
    } catch (err) {
      const message = getErrorMessage(err, "取消扫码登录失败，请稍后重试。");
      setLoginError(message);
      toast.error(message);
    } finally {
      setCancelling(false);
    }
  };

  const handleProbe = async () => {
    if (busy || !configured) return;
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
      setQrLogin(null);
      setLoginStatus(null);
      setLoginMessage("");
      setLoginError(null);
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

  return (
    <div className="page-stack fanqie-page">
      <PageHeader
        eyebrow="发布渠道"
        title="番茄账号"
        description="按页面官方提示，用本人已登录的手机 App 扫码。登录凭据只在服务端加密保存，用于验证账号、同步分类与标签，以及发布章节。"
        actions={
          <a href={FANQIE_HOME} target="_blank" rel="noopener noreferrer" className="btn btn-secondary btn-md">
            <span>打开番茄小说官网</span>
            <ArrowUpRight size={16} weight="bold" aria-hidden="true" />
          </a>
        }
      />

      <Alert tone="info" title="凭据安全">
        <p>登录凭据仅保存在服务端并加密，不回显到页面或浏览器存储。二维码等同于一次登录授权，请勿转发。</p>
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
                description="这里只显示登录状态与探测结果，不显示 Cookie、写令牌或二维码内容。"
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
                    disabled={!configured || (busy && !probing)}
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
                      : "尚未扫码登录。生成二维码并完成手机确认后即可探测登录状态。"}
                </p>
                {!configured ? (
                  <p className="field-hint">探测按钮会在扫码登录成功后启用。探测只使用服务端已保存的凭据。</p>
                ) : null}
              </div>

              {probeError ? (
                <Alert tone="danger" title="探测请求失败">
                  <p>{probeError}</p>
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
                  <p className="probe-history-empty">尚无探测记录。扫码登录后点击「探测登录状态」查看结果。</p>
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

            <Card className="fanqie-form-card fanqie-qr-card">
              <SectionTitle
                title="扫码登录番茄账号"
                description="按页面提示用本人已登录的手机 App 扫码，并在手机上确认。登录成功后会自动取得写令牌并替换已保存的凭据。"
                action={
                  <Badge tone={configured ? "success" : "neutral"}>
                    {configured ? "已保存凭据" : "尚未登录"}
                  </Badge>
                }
              />

              {loginError ? (
                <Alert tone="danger" title="扫码登录未完成">
                  <p>{loginError}</p>
                </Alert>
              ) : null}

              {!qrLogin ? (
                <div className="fanqie-qr-empty">
                  <div className="fanqie-qr-empty-icon" aria-hidden="true">
                    <QrCode size={44} weight="duotone" />
                  </div>
                  <div>
                    <h3>生成二维码后扫码登录</h3>
                    <p>
                      二维码只在本次登录有效。
                      {configured ? "登录成功后会替换当前保存的凭据。" : "扫码成功后会自动保存凭据。"}
                    </p>
                  </div>
                </div>
              ) : loginStatus === "connected" ? (
                <Alert tone="success" title="扫码登录成功">
                  <p>
                    {loginMessage || "登录凭据已加密保存。"}
                    可以点击上方「探测登录状态」检查账号是否可用。
                  </p>
                </Alert>
              ) : (
                <div className="fanqie-qr-layout">
                  <div className={`fanqie-qr-frame${loginActive ? "" : " fanqie-qr-inactive"}`}>
                    <img
                      src={qrLogin.qrcode}
                      alt="番茄账号扫码登录二维码"
                      width={220}
                      height={220}
                    />
                  </div>
                  <div className="fanqie-qr-info">
                    <div className="fanqie-qr-status" role="status" aria-live="polite">
                      <Badge tone={loginMeta.tone} dot>
                        {loginMeta.label}
                      </Badge>
                      {loginActive ? (
                        <span className="fanqie-qr-time">有效期至 {formatDateTime(qrLogin.expires_at)}</span>
                      ) : null}
                    </div>
                    <p className="fanqie-qr-message">{loginHint(loginStatus, loginMessage)}</p>
                    <p className="field-hint">{qrLogin.instruction}</p>
                    <p className="field-hint">请按二维码页面的官方提示，用本人已登录的手机 App 扫码确认；当前可能是抖音 App。</p>
                  </div>
                </div>
              )}

              <div className="fanqie-qr-actions">
                <Button
                  variant="primary"
                  icon={QrCode}
                  loading={starting}
                  busyLabel="正在生成二维码…"
                  onClick={() => void handleStart()}
                  disabled={!starting && (cancelling || clearing || probing)}
                >
                  {qrLogin ? "重新生成二维码" : "生成登录二维码"}
                </Button>
                {loginCancellable ? (
                  <Button
                    variant="secondary"
                    loading={cancelling}
                    busyLabel="正在取消…"
                    onClick={() => void handleCancelLogin()}
                    disabled={starting || cancelling}
                  >
                    取消本次登录
                  </Button>
                ) : null}
                {configured ? (
                  <Button
                    variant="danger-soft"
                    icon={Trash}
                    onClick={openClear}
                    disabled={busy}
                  >
                    清除已保存凭据
                  </Button>
                ) : null}
              </div>

              <p className="field-hint fanqie-form-note">
                扫码成功后保存的是登录 Cookie 与自动取得的写令牌，两者不会在页面显示，也不会写入浏览器存储。
                已登录状态下重新扫码时，成功后才会替换旧凭据。
              </p>
            </Card>
          </div>

          <aside className="fanqie-aside" aria-label="扫码登录步骤与说明">
            <Card className="fanqie-guide-card">
              <SectionTitle
                title="如何扫码登录"
                description="全程只需手机扫码，不需要从浏览器复制 Cookie 或写令牌。"
              />
              <ol className="guide-steps">
                <li>
                  <span className="guide-step-index" aria-hidden="true">01</span>
                  <div>
                    <h3>生成登录二维码</h3>
                    <p>点击「生成登录二维码」，二维码只在本次登录有效。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">02</span>
                  <div>
                    <h3>按提示用手机 App 扫码</h3>
                    <p>打开二维码页面提示的 App（当前可能是抖音 App），扫描页面上的二维码。请确认二维码来自本站。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">03</span>
                  <div>
                    <h3>在手机上确认</h3>
                    <p>等待页面状态变为已登录。扫码成功后，服务端会保存 Cookie 并自动取得写令牌。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">04</span>
                  <div>
                    <h3>探测账号状态</h3>
                    <p>点击「探测登录状态」确认账号可用。若提示登录失效，请重新扫码。</p>
                  </div>
                </li>
              </ol>
              <div className="guide-note">
                <p>二维码等同于一次登录授权，请勿转发或截图给他人。登录凭据只在服务端加密保存。</p>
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
            清除后，账号状态变为未配置，登录探测、读取分类与标签以及章节发布都将不可用，直到重新扫码登录。已经发布成功的章节不受影响。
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
