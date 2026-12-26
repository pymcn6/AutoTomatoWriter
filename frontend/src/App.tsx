import type { ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./AuthContext";
import AppShell from "./Layout";
import { LoadingBlock, ErrorState } from "./ui";
import DashboardPage from "./pages/DashboardPage";
import BooksPage from "./pages/BooksPage";
import BookFormPage from "./pages/BookFormPage";
import BookDetailPage from "./pages/BookDetailPage";
import JobsPage from "./pages/JobsPage";
import JobDetailPage from "./pages/JobDetailPage";
import ModelsPage from "./pages/ModelsPage";
import FanqiePage from "./pages/FanqiePage";
import RulesPage from "./pages/RulesPage";
import SettingsPage from "./pages/SettingsPage";
import ForceChangePage from "./pages/ForceChangePage";
import LoginPage from "./pages/LoginPage";
import NotFoundPage from "./pages/NotFoundPage";

function RouteLoading({ label }: { label: string }) {
  return (
    <div className="route-state">
      <div className="route-state-card card">
        <LoadingBlock label={label} />
      </div>
    </div>
  );
}

function RequireAuth({
  children,
  allowMustChangeCode = false,
}: {
  children: ReactNode;
  allowMustChangeCode?: boolean;
}) {
  const { phase, authenticated, mustChangeCode, error, refresh } = useAuth();
  const location = useLocation();

  if (phase === "loading") {
    return <RouteLoading label="正在确认登录状态" />;
  }

  if (phase === "error") {
    return (
      <div className="route-state">
        <div className="route-state-card card">
          <ErrorState
            title="暂时无法连接服务"
            message={error ?? "请确认服务端已启动，然后重试。"}
            onRetry={() => void refresh()}
          />
        </div>
      </div>
    );
  }

  if (!authenticated) {
    return (
      <Navigate
        to="/login"
        replace
        state={{ from: `${location.pathname}${location.search}${location.hash}` }}
      />
    );
  }

  if (mustChangeCode && !allowMustChangeCode) {
    return (
      <Navigate
        to="/change-code"
        replace
        state={{ from: `${location.pathname}${location.search}${location.hash}` }}
      />
    );
  }

  return <>{children}</>;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/change-code"
          element={
            <RequireAuth allowMustChangeCode>
              <ForceChangePage />
            </RequireAuth>
          }
        />

        <Route
          element={
            <RequireAuth>
              <AppShell />
            </RequireAuth>
          }
        >
          <Route index element={<DashboardPage />} />
          <Route path="books" element={<BooksPage />} />
          <Route path="books/new" element={<BookFormPage />} />
          <Route path="books/:id" element={<BookDetailPage />} />
          <Route path="books/:id/edit" element={<BookFormPage />} />
          <Route path="jobs" element={<JobsPage />} />
          <Route path="jobs/:id" element={<JobDetailPage />} />
          <Route path="models" element={<ModelsPage />} />
          <Route path="fanqie" element={<FanqiePage />} />
          <Route path="rules" element={<RulesPage />} />
          <Route path="settings" element={<SettingsPage />} />
        </Route>

        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </BrowserRouter>
  );
}
