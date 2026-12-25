import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import ErrorBoundary from "./ErrorBoundary";
import { AuthProvider } from "./AuthContext";
import { ThemeProvider } from "./theme";
import { ToastProvider } from "./ui";
import "./styles.css";
import "./styles-pages.css";

const container = document.getElementById("root");
if (!container) throw new Error("找不到应用挂载节点 #root");

createRoot(container).render(
  <StrictMode>
    <ErrorBoundary>
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider>
            <App />
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>
    </ErrorBoundary>
  </StrictMode>,
);
