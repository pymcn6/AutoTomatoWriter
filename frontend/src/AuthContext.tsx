import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { api, getErrorMessage, type AuthStatus } from "./api";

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

export function AuthProvider({ children }: { children: ReactNode }) {
  const [phase, setPhase] = useState<AuthPhase>("loading");
  const [authenticated, setAuthenticated] = useState(false);
  const [mustChangeCode, setMustChangeCode] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sessionExpired, setSessionExpired] = useState(false);

  const refresh = useCallback(async () => {
    setPhase("loading");
    setError(null);
    try {
      const result = await api.getAuthStatus();
      setAuthenticated(Boolean(result.authenticated));
      setMustChangeCode(Boolean(result.must_change_code));
      setPhase("ready");
    } catch (err) {
      setError(getErrorMessage(err, "无法连接服务，请确认服务已启动。"));
      setPhase("error");
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const handleUnauthorized = () => {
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
    setAuthenticated(Boolean(result.authenticated));
    setMustChangeCode(Boolean(result.must_change_code));
    setSessionExpired(false);
    setError(null);
    setPhase("ready");
    return result;
  }, []);

  const logout = useCallback(async () => {
    await api.logout();
    setAuthenticated(false);
    setMustChangeCode(false);
    setSessionExpired(false);
    setPhase("ready");
  }, []);

  const changeCode = useCallback(async (currentCode: string, newCode: string) => {
    await api.changeCode(currentCode, newCode);
    setMustChangeCode(false);
    setAuthenticated(true);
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
