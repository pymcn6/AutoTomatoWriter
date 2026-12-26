import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { ApiError, api, getErrorMessage, isUnknownOutcome, type AuthStatus } from "./api";

type AuthPhase = "loading" | "ready" | "error";

interface AuthContextValue {
  phase: AuthPhase;
  authenticated: boolean;
  mustChangeCode: boolean;
  error: string | null;
  sessionExpired: boolean;
  login: (accessCode: string) => Promise<AuthStatus>;
  logout: () => Promise<void>;
  changeCode: (currentCode: string, newCode: string) => Promise<void>;
  refresh: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function isValidAuthStatus(value: unknown): value is AuthStatus {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const record = value as Record<string, unknown>;
  return typeof record.authenticated === "boolean";
}

const INVALID_AUTH_STATUS = "服务返回的登录状态格式无效，请稍后重试。";

export function AuthProvider({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<AuthPhase>("loading");
  const [authenticated, setAuthenticated] = useState(false);
  const [mustChangeCode, setMustChangeCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);
  // 所有会写认证状态的异步流程共用代次：只有最新一代的响应可以落地，
  // 避免初始 refresh 的旧“未登录”响应覆盖刚完成的登录。
  const authSeqRef = useRef(0);

  const refresh = useCallback(async () => {
    const seq = ++authSeqRef.current;
    setPhase("loading");
    setError(null);
    try {
      const result = await api.getAuthStatus();
      if (seq !== authSeqRef.current) return;
      if (!isValidAuthStatus(result)) throw new Error(INVALID_AUTH_STATUS);
      setAuthenticated(result.authenticated);
      setMustChangeCode(Boolean(result.must_change_code));
      if (result.authenticated) setSessionExpired(false);
      setPhase("ready");
    } catch (err) {
      if (seq !== authSeqRef.current) return;
      setError(getErrorMessage(err, "无法连接服务，请确认服务已启动。"));
      setPhase("error");
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => {
      // 卸载（含开发 StrictMode 的模拟卸载）时让尚未返回的旧请求失效。
      authSeqRef.current += 1;
    };
  }, [refresh]);

  useEffect(() => {
    const handleUnauthorized = () => {
      authSeqRef.current += 1;
      setAuthenticated(false);
      setMustChangeCode(false);
      setSessionExpired(true);
      setPhase("ready");
    };
    window.addEventListener("atw:unauthorized", handleUnauthorized);
    return () => window.removeEventListener("atw:unauthorized", handleUnauthorized);
  }, []);

  const login = useCallback(async (accessCode: string): Promise<AuthStatus> => {
    const result = await api.login(accessCode);
    if (!isValidAuthStatus(result)) throw new Error(INVALID_AUTH_STATUS);
    // 使登录前发出的 refresh 等旧读取失效，旧响应不得再改认证状态。
    authSeqRef.current += 1;
    setAuthenticated(result.authenticated);
    setMustChangeCode(Boolean(result.must_change_code));
    setSessionExpired(false);
    setError(null);
    setPhase("ready");
    return result;
  }, []);

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } catch (err) {
      // 明确的 401 表示会话已经失效，本地直接按已退出处理。
      if (!(err instanceof ApiError && err.status === 401 && !isUnknownOutcome(err))) {
        // 网络中断、代理异常页面或服务端错误都会让退出结果不确定：用 GET 登录状态对账。
        let stillAuthenticated: boolean | null = null;
        try {
          const status = await api.getAuthStatus();
          if (isValidAuthStatus(status)) stillAuthenticated = status.authenticated;
        } catch {
          stillAuthenticated = null;
        }
        if (stillAuthenticated === true) {
          throw new Error(
            `退出登录未完成：${getErrorMessage(err, "服务端未确认退出请求")}。重新读取登录状态显示会话仍未退出，请稍后重试。`,
          );
        }
        if (stillAuthenticated === null) {
          throw new Error(
            `退出登录结果未知：${getErrorMessage(err, "网络请求失败")}。无法确认服务端会话是否已退出，请刷新页面核对登录状态。`,
          );
        }
      }
    }
    authSeqRef.current += 1;
    setAuthenticated(false);
    setMustChangeCode(false);
    setSessionExpired(false);
    setError(null);
    setPhase("ready");
  }, []);

  const changeCode = useCallback(async (currentCode: string, newCode: string) => {
    await api.changeCode(currentCode, newCode);
    authSeqRef.current += 1;
    setMustChangeCode(false);
    setAuthenticated(true);
    setError(null);
    setPhase("ready");
  }, []);

  const value = useMemo<AuthContextValue>(
    () => ({
      phase,
      authenticated,
      mustChangeCode,
      error,
      sessionExpired,
      login,
      logout,
      changeCode,
      refresh,
    }),
    [phase, authenticated, mustChangeCode, error, sessionExpired, login, logout, changeCode, refresh],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth 必须在 AuthProvider 内使用");
  return context;
}
