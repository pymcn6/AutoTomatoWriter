import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  ArrowClockwise,
  Check,
  Monitor,
  Moon,
  SignOut,
  Sun,
  type Icon,
} from "@phosphor-icons/react";
import { api, getErrorMessage, isAbortError } from "../api";
import { useAuth } from "../AuthContext";
import ChangeCodeForm from "../ChangeCodeForm";
import { useTheme, type ThemePreference } from "../theme";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  PageHeader,
  SectionTitle,
  useToast,
} from "../ui";
import type { Tone } from "../utils";

function formatClockTime(date: Date): string {
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

interface ThemeOption {
  value: ThemePreference;
  label: string;
  description: string;
  Icon: Icon;
}

const THEME_OPTIONS: ThemeOption[] = [
  {
    value: "light",
    label: "浅色",
    description: "暖纸底色与墨色正文，适合白天写作。",
    Icon: Sun,
  },
  {
    value: "dark",
    label: "深色",
    description: "低亮度墨色界面，适合夜间阅读与校对。",
    Icon: Moon,
  },
  {
    value: "system",
    label: "跟随系统",
    description: "根据系统外观设置自动切换浅色或深色。",
    Icon: Monitor,
  },
];

type HealthState = "loading" | "ok" | "error";

function themeLabel(preference: ThemePreference): string {
  return THEME_OPTIONS.find((option) => option.value === preference)?.label ?? "浅色";
}

export default function SettingsPage() {
  const toast = useToast();
  const navigate = useNavigate();
  const { logout } = useAuth();
  const { preference, resolved, setPreference } = useTheme();

  const [logoutOpen, setLogoutOpen] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);

  const [healthState, setHealthState] = useState<HealthState>("loading");
  const [healthChecking, setHealthChecking] = useState(false);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [healthCheckedAt, setHealthCheckedAt] = useState<Date | null>(null);
  const [healthLatency, setHealthLatency] = useState<number | null>(null);
  const healthRequestRef = useRef(0);

  const checkHealth = useCallback(async (signal?: AbortSignal, silent = false) => {
    const requestId = ++healthRequestRef.current;
    if (!silent) setHealthChecking(true);
    const startedAt = Date.now();
    try {
      const result = await api.getHealth(signal);
      if (signal?.aborted || requestId !== healthRequestRef.current) return;
      if (result.status === "ok") {
        setHealthState("ok");
        setHealthError(null);
      } else {
        setHealthState("error");
        setHealthError(`服务返回了非正常状态：${result.status || "未知"}`);
      }
      setHealthCheckedAt(new Date());
      setHealthLatency(Date.now() - startedAt);
    } catch (err) {
      if (isAbortError(err) || signal?.aborted || requestId !== healthRequestRef.current) return;
      setHealthState("error");
      setHealthError(getErrorMessage(err, "无法连接到后端服务，请确认服务已启动。"));
      setHealthCheckedAt(new Date());
      setHealthLatency(null);
    } finally {
      if (requestId === healthRequestRef.current && !signal?.aborted) setHealthChecking(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void checkHealth(controller.signal, true);
    return () => controller.abort();
  }, [checkHealth]);

  const handleCodeChanged = () => {
    toast.success("授权码已更新，下次登录请使用新授权码。");
  };

  const handleThemeChange = (next: ThemePreference) => {
    if (next === preference) return;
    setPreference(next);
    toast.info(`界面外观已切换为「${themeLabel(next)}」。`);
  };

  const openLogout = () => {
    setLogoutError(null);
    setLogoutOpen(true);
  };

  const closeLogout = () => {
    if (loggingOut) return;
    setLogoutOpen(false);
    setLogoutError(null);
  };

  const handleLogout = async () => {
    if (loggingOut) return;
    setLoggingOut(true);
    setLogoutError(null);
    try {
      await logout();
      setLogoutOpen(false);
      toast.success("已退出当前会话。");
      navigate("/login", { replace: true });
    } catch (err) {
      const message = getErrorMessage(err, "退出登录未完成或结果未知，请核对当前登录状态。");
      setLogoutError(message);
      toast.error(message);
    } finally {
      setLoggingOut(false);
    }
  };

  const healthMeta: { label: string; tone: Tone; dot: boolean } =
    healthState === "loading"
      ? { label: "检查中", tone: "neutral", dot: false }
      : healthState === "ok"
        ? { label: "运行正常", tone: "success", dot: true }
        : { label: "连接失败", tone: "danger", dot: true };

  const resolvedLabel = resolved === "dark" ? "深色" : "浅色";

  return (
    <div className="page-stack settings-page">
      <PageHeader
        eyebrow="工作台偏好"
        title="设置"
        description="管理访问授权、界面外观与当前会话。授权码和各类凭据只保存在服务端，不写入浏览器存储。"
      />

      <div className="settings-layout">
        <div className="settings-main">
          <Card className="settings-code-card">
            <SectionTitle
              title="访问授权"
              description="修改进入写作台的授权码。保存成功后当前会话保持登录，下次登录请使用新授权码。"
              action={
                <Badge tone="success" dot>
                  已登录
                </Badge>
              }
            />
            <div className="settings-code-body">
              <Alert tone="info" title="授权码只保存在服务端">
                <p>本页面不会回显当前授权码，也不会把授权码写入本地存储。请使用密码管理器妥善保存新授权码。</p>
              </Alert>
              <ChangeCodeForm onSuccess={handleCodeChanged} />
              <p className="field-hint settings-code-hint">
                首次启动的授权码见服务端日志或 <code>data/initial-access-code.txt</code>。新授权码需为 8–64 位，不能与当前授权码相同。
              </p>
            </div>
          </Card>

          <Card className="settings-theme-card">
            <SectionTitle
              title="界面外观"
              description="选择适合当前光线的写作外观。外观偏好只保存在此浏览器。"
              action={<Badge tone="neutral">当前：{themeLabel(preference)}</Badge>}
            />
            <div className="theme-options" role="radiogroup" aria-label="界面外观">
              {THEME_OPTIONS.map((option) => {
                const active = preference === option.value;
                const OptionIcon = option.Icon;
                return (
                  <button
                    key={option.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`theme-option${active ? " is-active" : ""}`}
                    onClick={() => handleThemeChange(option.value)}
                  >
                    <span className={`theme-preview theme-preview-${option.value}`} aria-hidden="true">
                      <span className="theme-preview-paper">
                        <span className="theme-preview-line theme-preview-line-strong" />
                        <span className="theme-preview-line" />
                        <span className="theme-preview-line theme-preview-line-short" />
                      </span>
                      <span className="theme-preview-swatch" />
                    </span>
                    <span className="theme-option-body">
                      <span className="theme-option-title">
                        <OptionIcon size={18} weight="regular" aria-hidden="true" />
                        <span>{option.label}</span>
                        {active ? <Check size={17} weight="bold" className="theme-option-check" aria-hidden="true" /> : null}
                      </span>
                      <span className="theme-option-desc">{option.description}</span>
                    </span>
                  </button>
                );
              })}
            </div>
            <p className="field-hint settings-theme-hint">
              当前显示为{resolvedLabel}外观。
              {preference === "system"
                ? "「跟随系统」会根据系统外观设置自动切换。"
                : "已在此浏览器记住你的选择。"}
              也可以使用顶栏的外观按钮在浅色与深色之间快速切换。
            </p>
          </Card>
        </div>

        <aside className="settings-aside" aria-label="会话与服务状态">
          <Card className="settings-session-card">
            <SectionTitle title="当前会话" description="退出后需要重新输入授权码才能进入写作台。" />
            <div className="session-status">
              <span className="session-indicator" aria-hidden="true" />
              <div>
                <p className="session-title">已登录</p>
                <p className="session-desc">当前浏览器持有有效的访问会话。</p>
              </div>
            </div>
            <div className="session-divider" aria-hidden="true" />
            <p className="settings-aside-copy">
              退出登录不会删除服务端的书籍、任务、模型配置、番茄凭据和规则，也不会清除本机的外观偏好。
            </p>
            <Button variant="danger-soft" icon={SignOut} onClick={openLogout} className="settings-logout-button">
              退出登录
            </Button>
          </Card>

          <Card className="settings-health-card">
            <SectionTitle
              title="服务状态"
              description="检查浏览器能否连接到后端 API。"
              action={
                <Badge tone={healthMeta.tone} dot={healthMeta.dot}>
                  {healthMeta.label}
                </Badge>
              }
            />
            <dl className="settings-health-facts">
              <div>
                <dt>检查接口</dt>
                <dd><code>/api/health</code></dd>
              </div>
              <div>
                <dt>最近检查时间</dt>
                <dd>{healthCheckedAt ? formatClockTime(healthCheckedAt) : "尚未完成"}</dd>
              </div>
              {healthLatency !== null ? (
                <div>
                  <dt>响应耗时</dt>
                  <dd>{healthLatency} 毫秒</dd>
                </div>
              ) : null}
            </dl>
            {healthState === "error" && healthError ? (
              <Alert tone="danger" title="后端服务不可达">
                <p>{healthError}</p>
              </Alert>
            ) : healthState === "loading" ? (
              <p className="settings-health-pending">正在检查服务可达性…</p>
            ) : null}
            <div className="settings-health-actions">
              <Button
                variant="secondary"
                size="sm"
                icon={ArrowClockwise}
                loading={healthChecking || healthState === "loading"}
                busyLabel="正在检查…"
                onClick={() => void checkHealth()}
              >
                重新检查
              </Button>
            </div>
            <p className="field-hint">仅检查后端接口是否可达，不代表外部模型或番茄平台的连通性。</p>
          </Card>
        </aside>
      </div>

      <Dialog
        open={logoutOpen}
        onClose={closeLogout}
        title="退出当前会话？"
        description="需要重新输入授权码才能再次进入写作台。"
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={closeLogout} disabled={loggingOut}>
              继续留在写作台
            </Button>
            <Button
              variant="danger"
              icon={SignOut}
              loading={loggingOut}
              busyLabel="正在退出…"
              onClick={() => void handleLogout()}
            >
              退出登录
            </Button>
          </>
        }
      >
        <div className="dialog-stack">
          {logoutError ? (
            <Alert tone="danger" title="退出登录未确认完成">
              <p>{logoutError}</p>
              <p className="alert-note">
                请以服务端最新登录状态为准：刷新页面查看是否仍在写作台；如未退出，可稍后重试。若无法确认，请不要在共享设备上直接离开。
              </p>
            </Alert>
          ) : null}
          <p className="dialog-explain">
            退出登录不会删除服务端的书籍、任务、模型配置、番茄凭据和规则，也不会清除本机保存的外观偏好。
          </p>
        </div>
      </Dialog>
    </div>
  );
}
