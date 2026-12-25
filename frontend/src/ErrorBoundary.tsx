import { Component, type ErrorInfo, type ReactNode } from "react";

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  hasError: boolean;
}

export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { hasError: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { hasError: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("界面渲染出错：", error, info.componentStack);
  }

  render() {
    if (!this.state.hasError) return this.props.children;

    return (
      <main className="fatal-screen" id="main-content">
        <section className="fatal-card card" role="alert" aria-labelledby="fatal-title">
          <p className="eyebrow">页面出错</p>
          <h1 id="fatal-title">页面暂时无法显示</h1>
          <p className="page-description">
            写作台遇到了未预期的界面错误。你的书籍、任务和设置保存在服务端，刷新页面后可以继续。
          </p>
          <button type="button" className="btn btn-primary btn-md" onClick={() => window.location.reload()}>
            <span>刷新页面</span>
          </button>
        </section>
      </main>
    );
  }
}
