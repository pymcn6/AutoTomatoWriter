import { useRef, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { ArrowRight, Eye, EyeSlash, LockKey, PenNib, ShieldCheck } from "@phosphor-icons/react";
import { getErrorMessage, isUnknownOutcome } from "../api";
import { useAuth } from "../AuthContext";
import { Alert, Button, Field, LoadingBlock, useToast } from "../ui";
import { countCharacters, resolveSafeRedirect } from "../utils";

export default function LoginPage() {
  const { phase, authenticated, mustChangeCode, sessionExpired, error: authError, login, refresh } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const toast = useToast();
  const redirectTarget = resolveSafeRedirect((location.state as { from?: unknown } | null)?.from, "/");
  const [code, setCode] = useState("");
  const [showCode, setShowCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [errorUnknown, setErrorUnknown] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  if (phase === "loading") {
    return (
      <div className="auth-screen">
        <div className="auth-loading">
          <LoadingBlock label="正在确认登录状态" />
        </div>
      </div>
    );
  }

  if (phase === "error") {
    return (
      <div className="auth-screen">
        <div className="auth-error card">
          <p className="eyebrow">连接失败</p>
          <h1>暂时无法连接服务</h1>
          <p className="page-description">{authError ?? "请确认服务端已启动，然后重试。"}</p>
          <Button variant="primary" onClick={() => void refresh()}>
            重试
          </Button>
        </div>
      </div>
    );
  }

  if (authenticated) {
    return (
      <Navigate
        to={mustChangeCode ? "/change-code" : redirectTarget}
        replace
        state={mustChangeCode ? location.state ?? { from: redirectTarget } : undefined}
      />
    );
  }

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const normalized = code.trim();
    if (!normalized) {
      setError("请输入授权码。");
      setErrorUnknown(false);
      inputRef.current?.focus();
      return;
    }
    if (countCharacters(normalized) > 256) {
      setError("授权码不能超过 256 个字符。");
      setErrorUnknown(false);
      inputRef.current?.focus();
      return;
    }
    setSubmitting(true);
    setError(null);
    setErrorUnknown(false);
    try {
      const result = await login(normalized);
      if (result.must_change_code) {
        toast.info("首次登录，请先修改初始授权码。");
        navigate("/change-code", {
          replace: true,
          state: location.state ?? { from: redirectTarget },
        });
      } else {
        toast.success("已登录。");
        navigate(redirectTarget, { replace: true });
      }
    } catch (err) {
      setError(getErrorMessage(err, "登录失败，请稍后重试。"));
      setErrorUnknown(isUnknownOutcome(err));
      inputRef.current?.focus();
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-screen">
      <div className="login-shell">
        <section className="login-editorial" aria-label="产品介绍">
          <div className="login-brand">
            <span className="brand-seal brand-seal-lg" aria-hidden="true">
              <PenNib size={23} weight="fill" />
            </span>
            <span className="brand-copy">
              <span className="brand-name">番茄写作台</span>
              <span className="brand-sub">AutoTomatoWriter</span>
            </span>
          </div>

          <div className="login-editorial-body">
            <p className="eyebrow">长篇创作工作台</p>
            <h1>
              把故事，
              <br />
              写成下一章。
            </h1>
            <p className="login-lead">
              从大纲到正文，从校验到发布。把已经想清楚的故事交给写作任务，把判断留给作者。
            </p>
            <div className="login-manifesto" aria-hidden="true">
              <span>规划</span>
              <span className="manifesto-line" />
              <span>写作</span>
              <span className="manifesto-line" />
              <span>发布</span>
            </div>
          </div>

          <div className="login-editorial-foot">
            <ShieldCheck size={17} aria-hidden="true" />
            <span>凭据仅保存在服务端并加密，请妥善保管授权码与账号信息。</span>
          </div>
        </section>

        <section className="login-panel" aria-labelledby="login-title">
          <div className="login-panel-inner">
            <p className="eyebrow">作者入口</p>
            <h2 id="login-title">使用授权码登录</h2>
            <p className="login-sub">授权码用于保护你的书稿与发布凭据，仅在本站使用。</p>

            {sessionExpired ? (
              <Alert tone="warning" title="登录已失效">
                为保护书稿安全，请重新输入授权码。
              </Alert>
            ) : null}

            <form className="form-stack" onSubmit={handleSubmit} noValidate>
              {error ? (
                <Alert tone="danger" title={errorUnknown ? "登录结果未确认" : "未能登录"}>
                  <p>{error}</p>
                  {errorUnknown ? (
                    <p className="alert-note">请先刷新页面或重新打开本站核对登录状态，再决定是否重试。</p>
                  ) : null}
                </Alert>
              ) : null}

              <Field
                label="授权码"
                htmlFor="login-code"
                required
                error={error && !code.trim() ? error : undefined}
                hint={
                  <>
                    首次启动的授权码见服务端日志或 <code>data/initial-access-code.txt</code>
                  </>
                }
              >
                <div className="input-with-action">
                  <input
                    ref={inputRef}
                    id="login-code"
                    className="input"
                    type={showCode ? "text" : "password"}
                    name="access_code"
                    autoComplete="current-password"
                    autoCapitalize="none"
                    spellCheck={false}
                    placeholder="输入授权码"
                    value={code}
                    onChange={(event) => {
                      setCode(event.target.value);
                      setError(null);
                      setErrorUnknown(false);
                    }}
                    aria-invalid={Boolean(error) || undefined}
                    aria-describedby={error ? "login-code-error" : "login-code-hint"}
                    disabled={submitting}
                  />
                  <button
                    type="button"
                    className="input-action"
                    aria-label={showCode ? "隐藏授权码" : "显示授权码"}
                    aria-pressed={showCode}
                    onClick={() => setShowCode((visible) => !visible)}
                  >
                    {showCode ? <EyeSlash size={18} aria-hidden="true" /> : <Eye size={18} aria-hidden="true" />}
                  </button>
                </div>
              </Field>
              <p id="login-code-help" className="help-line">
                <LockKey size={15} aria-hidden="true" />
                授权码不会保存在浏览器存储中。
              </p>

              <Button
                type="submit"
                variant="primary"
                className="btn-block"
                loading={submitting}
                busyLabel="正在验证…"
                icon={ArrowRight}
              >
                进入写作台
              </Button>
            </form>

            <p className="login-panel-foot">本地部署 · 密钥不出服务端</p>
          </div>
        </section>
      </div>
    </div>
  );
}
