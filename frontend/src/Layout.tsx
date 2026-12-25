import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import {
  ArrowClockwise,
  Books,
  Cpu,
  GearSix,
  House,
  Key,
  ListChecks,
  List,
  Moon,
  PenNib,
  Sun,
  X,
} from "@phosphor-icons/react";
import { useTheme } from "./theme";

const NAV_ITEMS = [
  { to: "/", label: "工作台", icon: House, end: true, context: "工作台" },
  { to: "/books", label: "书籍", icon: Books, end: false, context: "书籍" },
  { to: "/jobs", label: "任务", icon: ListChecks, end: false, context: "任务" },
  { to: "/models", label: "模型", icon: Cpu, end: false, context: "模型" },
  { to: "/fanqie", label: "番茄账号", icon: Key, end: false, context: "番茄账号" },
  { to: "/rules", label: "规则与更新", icon: ArrowClockwise, end: false, context: "规则与更新" },
  { to: "/settings", label: "设置", icon: GearSix, end: false, context: "设置" },
];

function sectionForPath(pathname: string): string {
  if (pathname === "/books/new") return "新建书籍";
  if (pathname.startsWith("/books/")) return "书籍详情";
  if (pathname.startsWith("/jobs/")) return "任务详情";
  if (pathname.startsWith("/change-code")) return "修改授权码";
  const match = NAV_ITEMS.find((item) => (item.end ? pathname === item.to : pathname.startsWith(item.to)));
  return match?.context ?? "工作台";
}

function SidebarContent({ onNavigate }: { onNavigate?: () => void }) {
  return (
    <>
      <div className="brand">
        <span className="brand-seal" aria-hidden="true">
          <PenNib size={20} weight="fill" />
        </span>
        <span className="brand-copy">
          <span className="brand-name">番茄写作台</span>
          <span className="brand-sub">AutoTomatoWriter</span>
        </span>
      </div>

      <div className="sidebar-label">创作空间</div>
      <nav className="sidebar-nav" aria-label="主导航">
        {NAV_ITEMS.map((item) => {
          const IconComponent = item.icon;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              onClick={onNavigate}
              className={({ isActive }) => `nav-link ${isActive ? "is-active" : ""}`.trim()}
            >
              <IconComponent size={19} weight="regular" aria-hidden="true" />
              <span>{item.label}</span>
            </NavLink>
          );
        })}
      </nav>

      <div className="sidebar-foot">
        <p className="sidebar-note">长篇小说，一章一章写稳。</p>
        <div className="sidebar-rule" aria-hidden="true" />
        <p className="sidebar-meta">本地部署 · 服务端保存密钥</p>
      </div>
    </>
  );
}

export default function AppShell() {
  const location = useLocation();
  const { resolved, toggle } = useTheme();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButtonRef = useRef<HTMLButtonElement>(null);
  const drawerRef = useRef<HTMLDivElement>(null);

  const section = sectionForPath(location.pathname);
  const isDark = resolved === "dark";

  useEffect(() => {
    setMenuOpen(false);
    window.scrollTo({ top: 0, behavior: "auto" });
  }, [location.pathname]);

  useEffect(() => {
    if (!menuOpen) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const drawer = drawerRef.current;
    drawer?.querySelector<HTMLElement>("a[href], button:not([disabled])")?.focus({ preventScroll: true });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setMenuOpen(false);
        menuButtonRef.current?.focus({ preventScroll: true });
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [menuOpen]);

  const closeMenu = () => {
    setMenuOpen(false);
    menuButtonRef.current?.focus({ preventScroll: true });
  };

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        跳到正文
      </a>

      <aside className="sidebar" aria-label="侧边导航">
        <SidebarContent />
      </aside>

      <div className="app-main-column">
        <header className="topbar">
          <div className="topbar-left">
            <button
              ref={menuButtonRef}
              type="button"
              className="icon-btn mobile-menu-button"
              aria-label="打开导航菜单"
              aria-controls="mobile-navigation"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen(true)}
            >
              <List size={21} weight="bold" aria-hidden="true" />
            </button>
            <span className="mobile-brand" aria-hidden="true">
              番茄写作台
            </span>
            <nav className="breadcrumb" aria-label="当前位置">
              <span className="breadcrumb-root">写作台</span>
              <span className="breadcrumb-sep" aria-hidden="true">/</span>
              <span className="breadcrumb-current" aria-current="page">
                {section}
              </span>
            </nav>
          </div>
          <div className="topbar-right">
            <span className="topbar-note">把灵感写成下一章</span>
            <span className="topbar-divider" aria-hidden="true" />
            <button
              type="button"
              className="theme-toggle"
              onClick={toggle}
              aria-label={isDark ? "切换为浅色外观" : "切换为深色外观"}
              title={isDark ? "切换为浅色外观" : "切换为深色外观"}
            >
              {isDark ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
              <span>{isDark ? "浅色" : "深色"}</span>
            </button>
          </div>
        </header>

        <main id="main-content" className="app-main" tabIndex={-1}>
          <div className="page-container">
            <Outlet />
          </div>
        </main>
      </div>

      {menuOpen ? (
        <div className="mobile-drawer-layer">
          <div className="mobile-drawer-overlay" aria-hidden="true" onClick={closeMenu} />
          <div
            ref={drawerRef}
            id="mobile-navigation"
            className="mobile-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="导航菜单"
          >
            <div className="mobile-drawer-head">
              <span className="drawer-title">导航</span>
              <button type="button" className="icon-btn" aria-label="关闭导航菜单" onClick={closeMenu}>
                <X size={20} weight="bold" aria-hidden="true" />
              </button>
            </div>
            <SidebarContent onNavigate={() => setMenuOpen(false)} />
          </div>
        </div>
      ) : null}
    </div>
  );
}
