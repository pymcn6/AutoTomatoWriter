import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { PenNib, SignOut } from "@phosphor-icons/react";
import { getErrorMessage } from "../api";
import { useAuth } from "../AuthContext";
import ChangeCodeForm from "../ChangeCodeForm";
import { Alert, Button, useToast } from "../ui";
import { resolveSafeRedirect } from "../utils";

export default function ForceChangePage() {
  const { mustChangeCode, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const toast = useToast();
  const redirectTarget = resolveSafeRedirect((location.state as { from?: unknown } | null)?.from, "/");
  const [signingOut, setSigningOut] = useState(false);
  const [logoutError, setLogoutError] = useState<string | null>(null);

  if (!mustChangeCode) return <Navigate to={redirectTarget} replace />;

  const handleSuccess = () => {
    toast.success("授权码已更新，可以开始创作了。");
    navigate(redirectTarget, { replace: true });
  };

  const handleLogout = async () => {
    setSigningOut(true);
    setLogoutError(null);
    try {
      await logout();
      navigate("/login", { replace: true });
    } catch (error) {
      setLogoutError(getErrorMessage(error, "退出登录未完成或结果未知，请核对当前登录状态。"));
    } finally {
      setSigningOut(false);
    }
  };

  return (
    <div className="auth-screen">
      <div className="force-shell">
        <div className="force-brand">
          <span className="brand-seal" aria-hidden="true">
            <PenNib size={20} weight="fill" />
          </span>
          <span className="brand-name">番茄写作台</span>
        </div>

        <section className="force-card card" aria-labelledby="force-title">
          <p className="eyebrow">首次登录</p>
          <h1 id="force-title">先设置新的授权码</h1>
          <p className="page-description">
            你正在使用初始授权码。为避免初始授权码泄露，请先设置仅自己知道的新授权码。
          </p>

          <Alert tone="info" title="初始授权码从哪里来">
            首次启动的授权码见服务端日志或 <code>data/initial-access-code.txt</code>。
          </Alert>

          {logoutError ? (
            <Alert tone="danger" title="退出登录未确认完成">
              <p>{logoutError}</p>
              <p className="alert-note">请先刷新页面核对当前登录状态，再决定是否重试退出。</p>
            </Alert>
          ) : null}

          <ChangeCodeForm onSuccess={handleSuccess} submitLabel="更新授权码并进入写作台" />

          <div className="force-foot">
            <Button variant="ghost" size="sm" icon={SignOut} loading={signingOut} busyLabel="正在退出…" onClick={() => void handleLogout()}>
              退出登录
            </Button>
          </div>
        </section>
      </div>
    </div>
  );
}
