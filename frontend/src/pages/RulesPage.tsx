import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowClockwise,
  Check,
  Copy,
  DownloadSimple,
  FileCode,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  isUnknownOutcome,
  type RulesContent,
  type RulesMeta,
  type RulesRefreshResult,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  ErrorState,
  LoadingBlock,
  PageHeader,
  SectionTitle,
  useToast,
} from "../ui";
import { formatDateTime, rulesCheckMeta } from "../utils";

async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // 浏览器可能因权限或非安全上下文拒绝剪贴板 API，继续尝试兼容方式。
  }
  const helper = document.createElement("textarea");
  helper.value = text;
  helper.setAttribute("readonly", "");
  helper.style.position = "fixed";
  helper.style.top = "-1000px";
  helper.style.left = "-1000px";
  helper.style.opacity = "0";
  document.body.appendChild(helper);
  let ok = false;
  try {
    helper.select();
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    helper.remove();
  }
  return ok;
}

export default function RulesPage() {
  const toast = useToast();
  const [meta, setMeta] = useState<RulesMeta | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [refreshing, setRefreshing] = useState(false);
  const [refreshResult, setRefreshResult] = useState<RulesRefreshResult | null>(null);
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [refreshUnknown, setRefreshUnknown] = useState(false);
  const metaSeqRef = useRef(0);
  const jsonSeqRef = useRef(0);
  const jsonAbortRef = useRef<AbortController | null>(null);

  const [jsonOpen, setJsonOpen] = useState(false);
  const [rulesContent, setRulesContent] = useState<RulesContent | null>(null);
  const [jsonLoading, setJsonLoading] = useState(false);
  const [jsonError, setJsonError] = useState<string | null>(null);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  const loadMeta = useCallback(
    async ({ signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      const seq = ++metaSeqRef.current;
      if (!silent) setLoading(true);
      try {
        const data = await api.getRules(signal);
        if (signal?.aborted || seq !== metaSeqRef.current) return;
        setMeta(data);
        setError(null);
      } catch (err) {
        if (isAbortError(err) || signal?.aborted || seq !== metaSeqRef.current) return;
        setError(getErrorMessage(err, "未能读取规则信息，请稍后重试。"));
      } finally {
        if (!signal?.aborted && seq === metaSeqRef.current && !silent) setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadMeta({ signal: controller.signal });
    return () => {
      controller.abort();
      metaSeqRef.current += 1;
      jsonAbortRef.current?.abort();
      jsonSeqRef.current += 1;
    };
  }, [loadMeta, reloadKey]);

  const jsonText = useMemo(
    () => (rulesContent ? JSON.stringify(rulesContent.rules, null, 2) : ""),
    [rulesContent],
  );

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    setRefreshResult(null);
    setRefreshError(null);
    setRefreshUnknown(false);
    try {
      const result = await api.refreshRules();
      setRefreshResult(result);
      setRulesContent(null);
      if (result.ok) {
        toast.success(result.message || (result.updated ? "规则已更新。" : "规则已是最新。"));
      } else {
        toast.error(result.message || "规则检查未通过，当前规则仍然有效。");
      }
      await loadMeta({ silent: true });
    } catch (err) {
      const message = getErrorMessage(err, "规则检查请求未完成，请稍后重试。");
      setRefreshError(message);
      setRefreshUnknown(isUnknownOutcome(err));
      toast.error(message);
      await loadMeta({ silent: true });
    } finally {
      setRefreshing(false);
    }
  };

  const fetchRulesContent = useCallback(async () => {
    jsonAbortRef.current?.abort();
    const controller = new AbortController();
    jsonAbortRef.current = controller;
    const seq = ++jsonSeqRef.current;
    setJsonLoading(true);
    setJsonError(null);
    setCopyState("idle");
    try {
      const data = await api.getRulesContent(controller.signal);
      if (controller.signal.aborted || seq !== jsonSeqRef.current) return;
      setRulesContent(data);
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted || seq !== jsonSeqRef.current) return;
      setJsonError(getErrorMessage(err, "未能读取当前规则 JSON，请稍后重试。"));
    } finally {
      if (jsonAbortRef.current === controller) {
        jsonAbortRef.current = null;
        setJsonLoading(false);
      }
    }
  }, []);

  const openJson = () => {
    if (!meta) return;
    setJsonOpen(true);
    setCopyState("idle");
    if (!rulesContent || rulesContent.revision !== meta.revision) {
      void fetchRulesContent();
    }
  };

  const closeJson = () => {
    setJsonOpen(false);
  };

  const handleCopyJson = async () => {
    if (!jsonText) return;
    const ok = await copyText(jsonText);
    setCopyState(ok ? "copied" : "failed");
    if (ok) toast.success("当前规则 JSON 已复制到剪贴板。");
    else toast.error("未能写入剪贴板，请手动选择 JSON 文本复制。");
  };

  const handleDownloadJson = () => {
    if (!jsonText || !rulesContent) return;
    try {
      const blob = new Blob([`${jsonText}\n`], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `fanqie-rules-revision-${rulesContent.revision}.json`;
      anchor.style.display = "none";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1500);
      toast.success("已开始下载当前规则 JSON 文件。");
    } catch {
      toast.error("浏览器未能创建下载文件，请改用复制 JSON。");
    }
  };

  const checkMeta = rulesCheckMeta(meta?.last_check_status);
  const refreshTone: "success" | "info" | "warning" = refreshResult
    ? refreshResult.ok
      ? refreshResult.updated
        ? "success"
        : "info"
      : "warning"
    : "info";
  const refreshTitle = refreshResult
    ? refreshResult.ok
      ? refreshResult.updated
        ? "规则已更新"
        : "规则已是最新"
      : "本次规则检查未通过"
    : "";

  const dialogRevision = rulesContent?.revision ?? meta?.revision;

  return (
    <div className="page-stack rules-page">
      <PageHeader
        eyebrow="内容规范"
        title="规则与更新"
        description="查看当前生效的番茄平台规则、版本来源与检查结果。新规则由服务端校验后热更新，后续写作调用立即使用新版本。"
        actions={
          <>
            <Button
              variant="secondary"
              icon={FileCode}
              onClick={openJson}
              disabled={!meta || loading || refreshing}
            >
              查看规则 JSON
            </Button>
            <Button
              variant="primary"
              icon={ArrowClockwise}
              loading={refreshing}
              busyLabel="正在检查…"
              onClick={() => void handleRefresh()}
              disabled={!meta || loading}
            >
              检查更新
            </Button>
          </>
        }
      />

      {error && meta ? (
        <Alert
          tone="warning"
          title="规则信息刷新失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重新加载
            </Button>
          }
        >
          <p>{error} 当前显示的是上一次读取的信息。</p>
        </Alert>
      ) : null}

      {refreshError ? (
        <Alert tone="danger" title={refreshUnknown ? "规则检查结果未确认" : "规则检查请求未完成"}>
          <p>{refreshError}</p>
          <p className="alert-note">
            {refreshUnknown
              ? "网络或服务异常时无法确认检查是否已在服务端完成。请先点击「重新加载」查看最新规则版本与检查结果，再决定是否重试。"
              : "本次请求没有成功完成。请先点击「重新加载」核对当前规则版本与检查状态，再决定是否重试。"}
          </p>
        </Alert>
      ) : null}

      {refreshResult ? (
        <Alert tone={refreshTone} title={refreshTitle}>
          <p>{refreshResult.message}</p>
          <p className="alert-note">
            检查时间：{formatDateTime(refreshResult.checked_at)} · 当前生效修订号：{meta?.revision ?? refreshResult.revision}
          </p>
        </Alert>
      ) : null}

      {loading && !meta ? (
        <Card className="card-pad">
          <LoadingBlock label="正在读取规则版本与检查状态" />
        </Card>
      ) : !meta ? (
        <Card className="card-pad">
          <ErrorState
            title="未能读取规则信息"
            message={error ?? "请稍后重试。"}
            onRetry={() => setReloadKey((key) => key + 1)}
          />
        </Card>
      ) : (
        <div className="rules-layout">
          <div className="rules-main">
            <Card className="rules-hero-card">
              <div className="rules-revision-head">
                <div>
                  <span className="eyebrow">当前生效版本</span>
                  <div className="revision-display" aria-label={`当前规则修订号 ${meta.revision}`}>
                    <span className="revision-label">修订</span>
                    <span className="revision-number">{String(meta.revision).padStart(2, "0")}</span>
                  </div>
                  <p className="rules-revision-note">服务端只会切换到修订号更高且通过结构校验的规则。</p>
                </div>
                <span className="rules-seal" aria-hidden="true">生效中</span>
              </div>

              <dl className="rules-facts">
                <div>
                  <dt>规则修订号</dt>
                  <dd><code>revision {meta.revision}</code></dd>
                </div>
                <div>
                  <dt>规则文件更新时间</dt>
                  <dd>{meta.updated_at || "—"}</dd>
                </div>
                <div>
                  <dt>服务端载入时间</dt>
                  <dd>{formatDateTime(meta.installed_at)}</dd>
                </div>
                <div className="rules-fact-wide">
                  <dt>校验摘要（SHA-256）</dt>
                  <dd><code className="hash-value">{meta.sha256 || "—"}</code></dd>
                </div>
              </dl>
            </Card>

            <Card className="rules-source-card">
              <SectionTitle
                title="来源与上次检查"
                description="规则内容以只读方式提供给写作流程；要修改规则，请前往规则仓库更新文件。"
                action={
                  <Badge tone={checkMeta.tone} dot>
                    {checkMeta.label}
                  </Badge>
                }
              />
              <dl className="rules-facts rules-source-facts">
                <div className="rules-fact-wide">
                  <dt>当前规则来源</dt>
                  <dd className="break-all">{meta.source || "—"}</dd>
                </div>
                <div className="rules-fact-wide">
                  <dt>规则更新源地址（feed_url）</dt>
                  <dd className="break-all">{meta.feed_url || "未配置"}</dd>
                </div>
                <div>
                  <dt>上次检查时间</dt>
                  <dd>{formatDateTime(meta.last_checked_at)}</dd>
                </div>
                <div>
                  <dt>上次检查状态</dt>
                  <dd>
                    <Badge tone={checkMeta.tone} dot>
                      {checkMeta.label}
                    </Badge>
                  </dd>
                </div>
              </dl>
              <div className="rules-check-message">
                <span className="detail-label">上次检查说明</span>
                <p>{meta.last_check_message || "服务端尚未执行过规则检查。点击「检查更新」可立即检查一次。"}</p>
              </div>
            </Card>
          </div>

          <aside className="rules-aside" aria-label="规则更新说明">
            <Card className="rules-guide-card">
              <SectionTitle
                title="如何更新规则"
                description="规则文件位于仓库的 rules/fanqie.json，页面不直接编辑文件。"
              />
              <ol className="guide-steps">
                <li>
                  <span className="guide-step-index" aria-hidden="true">01</span>
                  <div>
                    <h3>在 GitHub 编辑规则文件</h3>
                    <p>
                      打开规则仓库，编辑 <code>rules/fanqie.json</code>。按现有结构修改内容并递增 <code>revision</code>，不要只改内容不升版本。
                    </p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">02</span>
                  <div>
                    <h3>提交更改</h3>
                    <p>提交到规则更新源指向的分支。服务端会从 feed_url 读取文件，提交前请确认 JSON 格式合法。</p>
                  </div>
                </li>
                <li>
                  <span className="guide-step-index" aria-hidden="true">03</span>
                  <div>
                    <h3>手动检查或等待自动检查</h3>
                    <p>
                      回到本页点击「检查更新」，或等待服务端按配置的间隔自动检查。检查成功后新规则立即生效，后续调用直接使用新版本。
                    </p>
                  </div>
                </li>
              </ol>
              <div className="guide-note">
                <p>检查失败时当前生效规则保持不变。相同修订号下内容发生变化会被拒绝，避免静默覆盖已生效规则。</p>
              </div>
            </Card>
          </aside>
        </div>
      )}

      <Dialog
        open={jsonOpen}
        onClose={closeJson}
        title={dialogRevision !== undefined ? `当前生效规则 · revision ${dialogRevision}` : "当前生效规则"}
        description="只读查看服务端当前生效的规则 JSON。编辑请前往规则仓库修改 rules/fanqie.json，再回到本页检查更新。"
        size="xl"
        footer={
          <Button variant="secondary" onClick={closeJson}>
            关闭
          </Button>
        }
      >
        <div className="dialog-stack">
          {jsonError ? (
            <Alert
              tone="danger"
              title="未能读取规则 JSON"
              action={
                <Button variant="secondary" size="sm" onClick={() => void fetchRulesContent()}>
                  重试
                </Button>
              }
            >
              <p>{jsonError}</p>
            </Alert>
          ) : null}

          {jsonLoading && !jsonText ? (
            <LoadingBlock label="正在读取规则 JSON" />
          ) : jsonText ? (
            <>
              <div className="json-toolbar">
                <span className="json-meta">
                  修订号 {rulesContent?.revision} · 载入于 {formatDateTime(rulesContent?.installed_at)}
                </span>
                <div className="json-toolbar-actions">
                  <Button
                    variant="secondary"
                    size="sm"
                    icon={copyState === "copied" ? Check : Copy}
                    onClick={() => void handleCopyJson()}
                  >
                    {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败，请手动选择" : "复制 JSON"}
                  </Button>
                  <Button variant="secondary" size="sm" icon={DownloadSimple} onClick={handleDownloadJson}>
                    下载 JSON 文件
                  </Button>
                </div>
              </div>
              <pre className="json-viewer" tabIndex={0} data-autofocus aria-label="当前生效的规则 JSON">
                <code>{jsonText}</code>
              </pre>
              <p className="field-hint">JSON 较长时可在框内滚动阅读；按 Esc 关闭对话框。</p>
            </>
          ) : !jsonLoading && !jsonError ? (
            <p className="dialog-explain">暂无可显示的规则内容。</p>
          ) : null}
        </div>
      </Dialog>
    </div>
  );
}
