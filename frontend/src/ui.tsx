import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import {
  ArrowClockwise,
  Check,
  CheckCircle,
  Info,
  SpinnerGap,
  Warning,
  WarningCircle,
  X,
  type Icon,
} from "@phosphor-icons/react";
import { percent, type Tone } from "./utils";

/* -------------------------------------------------------------------------- */
/* 基础控件                                                                    */
/* -------------------------------------------------------------------------- */

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger" | "danger-soft";
  size?: "sm" | "md";
  loading?: boolean;
  busyLabel?: string;
  icon?: Icon;
}

export function Button({
  variant = "secondary",
  size = "md",
  loading = false,
  busyLabel,
  icon: IconComponent,
  children,
  className = "",
  disabled,
  type = "button",
  ...rest
}: ButtonProps) {
  return (
    <button
      {...rest}
      type={type}
      className={`btn btn-${variant} btn-${size} ${children ? "" : "btn-icon-only"} ${className}`.trim()}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
    >
      {loading ? (
        <SpinnerGap size={17} className="spin" aria-hidden="true" />
      ) : IconComponent ? (
        <IconComponent size={17} weight="bold" aria-hidden="true" />
      ) : null}
      {children ? <span>{loading && busyLabel ? busyLabel : children}</span> : null}
    </button>
  );
}

export function Spinner({ label = "正在加载" }: { label?: string }) {
  return (
    <span className="spinner-inline" role="status">
      <SpinnerGap size={18} className="spin" aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

export function LoadingBlock({ label = "正在加载内容" }: { label?: string }) {
  return (
    <div className="loading-block" role="status" aria-live="polite">
      <SpinnerGap size={22} className="spin" aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}

export function Badge({
  tone = "neutral",
  children,
  dot = false,
  className = "",
}: {
  tone?: Tone;
  children: ReactNode;
  dot?: boolean;
  className?: string;
}) {
  return (
    <span className={`badge badge-${tone} ${className}`.trim()}>
      {dot ? <span className="badge-dot" aria-hidden="true" /> : null}
      {children}
    </span>
  );
}

export function ProgressBar({
  value,
  total,
  label,
  showPercent = true,
  tone = "accent",
}: {
  value: number;
  total: number;
  label: string;
  showPercent?: boolean;
  tone?: "accent" | "leaf" | "ink";
}) {
  const pct = percent(value, total);
  return (
    <div className="progress-wrap">
      <div
        className={`progress-track progress-${tone}`}
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={total > 0 ? total : 100}
        aria-valuenow={Math.min(value, total > 0 ? total : 100)}
        aria-valuetext={`${value} / ${total > 0 ? total : "未设置"}`}
      >
        <span className="progress-fill" style={{ width: `${pct}%` }} />
      </div>
      {showPercent ? <span className="progress-number">{pct}%</span> : null}
    </div>
  );
}

export function PageHeader({
  eyebrow,
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="page-header">
      <div className="page-header-copy">
        {eyebrow ? <p className="eyebrow">{eyebrow}</p> : null}
        <h1>{title}</h1>
        {description ? <p className="page-description">{description}</p> : null}
      </div>
      {actions ? <div className="page-header-actions">{actions}</div> : null}
    </header>
  );
}

export function Card({
  children,
  className = "",
  as: Component = "section",
}: {
  children: ReactNode;
  className?: string;
  as?: "section" | "div" | "article" | "aside";
}) {
  return <Component className={`card ${className}`.trim()}>{children}</Component>;
}

export function SectionTitle({
  title,
  description,
  action,
  level = 2,
}: {
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  level?: 2 | 3;
}) {
  const Heading = level === 2 ? "h2" : "h3";
  return (
    <div className="section-title-row">
      <div>
        <Heading className="section-title">{title}</Heading>
        {description ? <p className="section-description">{description}</p> : null}
      </div>
      {action ? <div className="section-title-action">{action}</div> : null}
    </div>
  );
}

export function Alert({
  tone = "info",
  title,
  children,
  action,
  className = "",
}: {
  tone?: "info" | "success" | "warning" | "danger" | "neutral";
  title?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  const icons = {
    info: Info,
    success: CheckCircle,
    warning: Warning,
    danger: WarningCircle,
    neutral: Info,
  } as const;
  const IconComponent = icons[tone];
  return (
    <div
      className={`alert alert-${tone} ${className}`.trim()}
      role={tone === "danger" || tone === "warning" ? "alert" : undefined}
    >
      <IconComponent size={19} weight="fill" aria-hidden="true" className="alert-icon" />
      <div className="alert-copy">
        {title ? <p className="alert-title">{title}</p> : null}
        {children ? <div className="alert-body">{children}</div> : null}
      </div>
      {action ? <div className="alert-action">{action}</div> : null}
    </div>
  );
}

export function EmptyState({
  icon: IconComponent,
  title,
  description,
  action,
  compact = false,
}: {
  icon: Icon;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div className={`empty-state ${compact ? "empty-compact" : ""}`.trim()}>
      <span className="empty-icon" aria-hidden="true">
        <IconComponent size={compact ? 22 : 28} weight="regular" />
      </span>
      <p className="empty-title">{title}</p>
      {description ? <p className="empty-description">{description}</p> : null}
      {action ? <div className="empty-action">{action}</div> : null}
    </div>
  );
}

export function ErrorState({
  message,
  onRetry,
  title = "内容加载失败",
}: {
  message: string;
  onRetry?: () => void;
  title?: string;
}) {
  return (
    <Alert
      tone="danger"
      title={title}
      action={
        onRetry ? (
          <Button variant="secondary" size="sm" icon={ArrowClockwise} onClick={onRetry}>
            重新加载
          </Button>
        ) : undefined
      }
    >
      <p>{message}</p>
    </Alert>
  );
}

export function InlineLoader({ label }: { label?: string }) {
  if (!label) return <SpinnerGap size={17} className="spin" aria-hidden="true" />;
  return (
    <span className="spinner-inline" role="status">
      <SpinnerGap size={17} className="spin" aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}

/* -------------------------------------------------------------------------- */
/* 表单字段                                                                    */
/* -------------------------------------------------------------------------- */

export function Field({
  label,
  htmlFor,
  required = false,
  hint,
  error,
  counter,
  children,
  className = "",
}: {
  label: ReactNode;
  htmlFor?: string;
  required?: boolean;
  hint?: ReactNode;
  error?: string;
  counter?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`field ${error ? "has-error" : ""} ${className}`.trim()}>
      <div className="field-label-row">
        <label className="field-label" htmlFor={htmlFor}>
          {label}
          {required ? (
            <>
              <span className="required-mark" aria-hidden="true"> *</span>
              <span className="sr-only">（必填）</span>
            </>
          ) : null}
        </label>
        {counter ? <span className="field-counter">{counter}</span> : null}
      </div>
      {children}
      {error ? (
        <p className="field-error" id={htmlFor ? `${htmlFor}-error` : undefined} role="alert">
          {error}
        </p>
      ) : hint ? (
        <p className="field-hint" id={htmlFor ? `${htmlFor}-hint` : undefined}>{hint}</p>
      ) : null}
    </div>
  );
}

export function Checkbox({
  label,
  description,
  checked,
  onChange,
  disabled,
  id,
}: {
  label: ReactNode;
  description?: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  id?: string;
}) {
  const generated = useId();
  const inputId = id ?? `checkbox-${generated}`;
  return (
    <label className={`check-row ${disabled ? "is-disabled" : ""}`.trim()} htmlFor={inputId}>
      <input
        id={inputId}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="check-box" aria-hidden="true">
        <Check size={13} weight="bold" />
      </span>
      <span className="check-copy">
        <span className="check-label">{label}</span>
        {description ? <span className="check-description">{description}</span> : null}
      </span>
    </label>
  );
}

export interface TabItem {
  key: string;
  label: ReactNode;
  icon?: Icon;
}

export function Tabs({
  idBase,
  ariaLabel,
  items,
  value,
  onChange,
}: {
  idBase: string;
  ariaLabel: string;
  items: TabItem[];
  value: string;
  onChange: (key: string) => void;
}) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  const handleKeyDown = (event: React.KeyboardEvent, index: number) => {
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (index + 1) % items.length;
    else if (event.key === "ArrowLeft") nextIndex = (index - 1 + items.length) % items.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = items.length - 1;
    if (nextIndex !== null) {
      event.preventDefault();
      const item = items[nextIndex];
      onChange(item.key);
      refs.current[item.key]?.focus();
    }
  };
  return (
    <div className="tabs" role="tablist" aria-label={ariaLabel}>
      {items.map((item, index) => {
        const selected = item.key === value;
        const IconComponent = item.icon;
        return (
          <button
            key={item.key}
            ref={(node) => {
              refs.current[item.key] = node;
            }}
            id={`${idBase}-tab-${item.key}`}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={`${idBase}-panel-${item.key}`}
            tabIndex={selected ? 0 : -1}
            className={`tab-button ${selected ? "is-active" : ""}`.trim()}
            onClick={() => onChange(item.key)}
            onKeyDown={(event) => handleKeyDown(event, index)}
          >
            {IconComponent ? <IconComponent size={17} aria-hidden="true" /> : null}
            <span>{item.label}</span>
          </button>
        );
      })}
    </div>
  );
}

/* -------------------------------------------------------------------------- */
/* 对话框（焦点收束、Escape 关闭、焦点归还）                                     */
/* -------------------------------------------------------------------------- */

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled]):not([type='hidden'])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  "[tabindex]:not([tabindex='-1'])",
].join(",");

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  description?: ReactNode;
  children?: ReactNode;
  footer?: ReactNode;
  size?: "sm" | "md" | "lg" | "xl";
}

export function Dialog({ open, onClose, title, description, children, footer, size = "md" }: DialogProps) {
  const titleId = useId();
  const descriptionId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    const panel = panelRef.current;
    if (!panel) return;
    restoreRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    const preferred =
      panel.querySelector<HTMLElement>("[data-autofocus]") ??
      panel.querySelector<HTMLElement>(".dialog-body input:not([disabled]):not([type='hidden']), .dialog-body select:not([disabled]), .dialog-body textarea:not([disabled])") ??
      panel.querySelector<HTMLElement>(".dialog-foot button:not([disabled])") ??
      panel.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ??
      panel;
    preferred.focus({ preventScroll: true });

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (event.defaultPrevented) return;
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const nodes = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
        (node) => node.getClientRects().length > 0,
      );
      if (nodes.length === 0) {
        event.preventDefault();
        panel.focus({ preventScroll: true });
        return;
      }
      const first = nodes[0];
      const last = nodes[nodes.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !panel.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !panel.contains(active)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
      const restore = restoreRef.current;
      if (restore && restore.isConnected) restore.focus({ preventScroll: true });
    };
  }, [open]);

  if (!open) return null;

  return createPortal(
    <div className="dialog-layer">
      <div
        className="dialog-overlay"
        aria-hidden="true"
        onMouseDown={(event) => {
          if (event.target === event.currentTarget) onCloseRef.current();
        }}
      />
      <div
        ref={panelRef}
        className={`dialog-panel dialog-${size}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
        tabIndex={-1}
      >
        <header className="dialog-head">
          <div className="dialog-heading">
            <h2 id={titleId}>{title}</h2>
            {description ? <p id={descriptionId}>{description}</p> : null}
          </div>
          <button type="button" className="icon-btn dialog-close" aria-label="关闭对话框" onClick={() => onCloseRef.current()}>
            <X size={19} weight="bold" aria-hidden="true" />
          </button>
        </header>
        {children ? <div className="dialog-body">{children}</div> : null}
        {footer ? <footer className="dialog-foot">{footer}</footer> : null}
      </div>
    </div>,
    document.body,
  );
}

/* -------------------------------------------------------------------------- */
/* 应用内通知                                                                  */
/* -------------------------------------------------------------------------- */

type ToastTone = "success" | "error" | "info" | "warning";

interface ToastItem {
  id: number;
  tone: ToastTone;
  message: string;
}

interface ToastContextValue {
  push: (message: string, tone?: ToastTone) => void;
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

const TOAST_ICONS = {
  success: CheckCircle,
  error: WarningCircle,
  info: Info,
  warning: Warning,
} as const;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());
  const nextId = useRef(0);

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const push = useCallback(
    (message: string, tone: ToastTone = "info") => {
      const id = ++nextId.current;
      setToasts((current) => [...current.slice(-3), { id, tone, message }]);
      const timer = setTimeout(() => dismiss(id), tone === "error" || tone === "warning" ? 7000 : 4800);
      timers.current.set(id, timer);
    },
    [dismiss],
  );

  useEffect(() => {
    const map = timers.current;
    return () => {
      map.forEach((timer) => clearTimeout(timer));
      map.clear();
    };
  }, []);

  const value = useMemo<ToastContextValue>(
    () => ({
      push,
      success: (message) => push(message, "success"),
      error: (message) => push(message, "error"),
      info: (message) => push(message, "info"),
    }),
    [push],
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      {createPortal(
        <div className="toast-region" aria-label="操作通知">
          {toasts.map((toast) => {
            const IconComponent = TOAST_ICONS[toast.tone];
            return (
              <div
                key={toast.id}
                className={`toast toast-${toast.tone}`}
                role={toast.tone === "error" ? "alert" : "status"}
                aria-live={toast.tone === "error" ? "assertive" : "polite"}
              >
                <IconComponent size={19} weight="fill" aria-hidden="true" className="toast-icon" />
                <p className="toast-message">{toast.message}</p>
                <button type="button" className="toast-close" aria-label="关闭通知" onClick={() => dismiss(toast.id)}>
                  <X size={16} weight="bold" aria-hidden="true" />
                </button>
              </div>
            );
          })}
        </div>,
        document.body,
      )}
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast 必须在 ToastProvider 内使用");
  return context;
}
