import { useRef, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { ArrowRight, Eye, EyeSlash, PenNib } from "@phosphor-icons/react";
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
      <section className="login-panel" aria-labelledby="login-title">
        <div className="login-panel-inner">
          <div className="login-brand">
            <span className="brand-seal brand-seal-lg" aria-hidden="true">
              <PenNib size={23} weight="fill" />
            </span>
            <span className="brand-name">番茄写作台</span>
          </div>
          <h1 id="login-title">登录</h1>
          <p className="login-sub">请输入授权码。</p>

          {sessionExpired ? (
            <Alert tone="warning" title="登录已失效">
              请重新输入授权码。
            </Alert>
          ) : null}

          <form className="form-stack" onSubmit={handleSubmit} noValidate>
            {error ? (
              <Alert tone="danger" title={errorUnknown ? "登录结果未确认" : "未能登录"}>
                <p>{error}</p>
                {errorUnknown ? (
                  <p className="alert-note">请先刷新页面确认登录状态，再决定是否重试。</p>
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
                  初始授权码见 <code>data/initial-access-code.txt</code>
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
        </div>
      </section>
    </div>
  );
}
