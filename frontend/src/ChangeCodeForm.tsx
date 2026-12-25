import { useRef, useState, type FormEvent } from "react";
import { LockKey } from "@phosphor-icons/react";
import { getErrorMessage } from "./api";
import { useAuth } from "./AuthContext";
import { Alert, Button, Field } from "./ui";
import { validateCodeChange, type CodeChangeErrors } from "./utils";

export default function ChangeCodeForm({
  onSuccess,
  submitLabel = "保存新授权码",
}: {
  onSuccess?: () => void;
  submitLabel?: string;
}) {
  const { changeCode } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [errors, setErrors] = useState<CodeChangeErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const currentRef = useRef<HTMLInputElement>(null);
  const nextRef = useRef<HTMLInputElement>(null);
  const confirmRef = useRef<HTMLInputElement>(null);

  const clearError = (key: keyof CodeChangeErrors) => {
    setErrors((previous) => (previous[key] ? { ...previous, [key]: undefined } : previous));
    setFormError(null);
  };

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    const nextErrors = validateCodeChange(current, next, confirm);
    setErrors(nextErrors);
    setFormError(null);
    if (nextErrors.current) {
      currentRef.current?.focus();
      return;
    }
    if (nextErrors.next) {
      nextRef.current?.focus();
      return;
    }
    if (nextErrors.confirm) {
      confirmRef.current?.focus();
      return;
    }
    setSaving(true);
    try {
      await changeCode(current.trim(), next);
      setCurrent("");
      setNext("");
      setConfirm("");
      onSuccess?.();
    } catch (error) {
      setFormError(getErrorMessage(error, "授权码修改失败，请稍后重试。"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <form className="form-stack" onSubmit={handleSubmit} noValidate>
      {formError ? <Alert tone="danger" title="未能修改授权码">{formError}</Alert> : null}

      <Field
        label="当前授权码"
        htmlFor="code-current"
        required
        error={errors.current}
        hint="首次登录时，填写服务端日志或 data/initial-access-code.txt 中的初始授权码。"
      >
        <input
          ref={currentRef}
          id="code-current"
          className="input"
          type="password"
          name="current_code"
          autoComplete="current-password"
          value={current}
          onChange={(event) => {
            setCurrent(event.target.value);
            clearError("current");
          }}
          aria-invalid={Boolean(errors.current) || undefined}
          aria-describedby={errors.current ? "code-current-error" : "code-current-hint"}
        />
      </Field>

      <Field
        label="新授权码"
        htmlFor="code-next"
        required
        error={errors.next}
        hint="8–64 位，建议使用密码管理器生成并保存。请勿使用初始授权码。"
      >
        <input
          ref={nextRef}
          id="code-next"
          className="input"
          type="password"
          name="new_code"
          autoComplete="new-password"
          value={next}
          onChange={(event) => {
            setNext(event.target.value);
            clearError("next");
          }}
          aria-invalid={Boolean(errors.next) || undefined}
          aria-describedby={errors.next ? "code-next-error" : "code-next-hint"}
        />
      </Field>

      <Field label="确认新授权码" htmlFor="code-confirm" required error={errors.confirm}>
        <input
          ref={confirmRef}
          id="code-confirm"
          className="input"
          type="password"
          name="confirm_code"
          autoComplete="new-password"
          value={confirm}
          onChange={(event) => {
            setConfirm(event.target.value);
            clearError("confirm");
          }}
          aria-invalid={Boolean(errors.confirm) || undefined}
          aria-describedby={errors.confirm ? "code-confirm-error" : undefined}
        />
      </Field>

      <div className="form-actions">
        <Button type="submit" variant="primary" loading={saving} busyLabel="正在保存…" icon={LockKey}>
          {submitLabel}
        </Button>
      </div>
    </form>
  );
}
