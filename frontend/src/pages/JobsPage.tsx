import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowClockwise,
  ArrowRight,
  ArrowUpRight,
  ListChecks,
  Plus,
  Warning,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type JobListItem,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorState,
  LoadingBlock,
  PageHeader,
} from "../ui";
import {
  formatDateTime,
  isActiveJob,
  isCancelPending,
  jobStatusMeta,
  stageLabel,
} from "../utils";

type Scope = "active" | "all";

const POLLING_JOB_STATUSES = ["queued", "running", "waiting_approval"];

export default function JobsPage() {
  const [scope, setScope] = useState<Scope>("active");
  const [jobs, setJobs] = useState<JobListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const requestSeqRef = useRef(0);

  const loadJobs = useCallback(
    async (targetScope: Scope, { signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      const seq = ++requestSeqRef.current;
      if (!silent) setLoading(true);
      try {
        const data = await api.getJobs(targetScope, 80, signal);
        if (signal?.aborted || seq !== requestSeqRef.current) return;
        setJobs(Array.isArray(data) ? data : []);
        setError(null);
      } catch (err) {
        if (isAbortError(err) || signal?.aborted || seq !== requestSeqRef.current) return;
        setError(getErrorMessage(err, "未能加载任务列表，请稍后重试。"));
        if (!silent) setJobs([]);
      } finally {
        if (!signal?.aborted && seq === requestSeqRef.current) setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    setJobs([]);
    setError(null);
    void loadJobs(scope, { signal: controller.signal });
    return () => {
      controller.abort();
      // 卸载或切换作用域后，旧请求（含静默轮询与手动刷新）不得再写入状态。
      requestSeqRef.current += 1;
    };
  }, [scope, reloadKey, loadJobs]);

  const hasPollingJob = jobs.some((job) => POLLING_JOB_STATUSES.includes(job.status));
  useEffect(() => {
    if (!hasPollingJob) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadJobs(scope, { silent: true });
    }, 4000);
    return () => window.clearInterval(timer);
  }, [hasPollingJob, scope, loadJobs]);

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      await loadJobs(scope, { silent: true });
    } finally {
      setRefreshing(false);
    }
  };

  const activeCount = jobs.filter((job) => isActiveJob(job.status)).length;

  return (
    <div className="page-stack">
      <PageHeader
        eyebrow="任务"
        title="写作任务"
        description="查看规划、写作与发布任务的运行状态，进入详情后可查看事件日志并暂停、继续或取消任务。"
        actions={
          <>
            <Button variant="secondary" icon={ArrowClockwise} loading={refreshing} busyLabel="正在刷新…" onClick={() => void handleRefresh()}>
              刷新
            </Button>
            <Link to="/books/new" className="btn btn-primary btn-md">
              <Plus size={17} weight="bold" aria-hidden="true" />
              <span>新建书籍</span>
            </Link>
          </>
        }
      />

      <Card className="jobs-card">
        <div className="jobs-toolbar">
          <div className="filter-chips" role="group" aria-label="任务范围">
            <button
              type="button"
              className={`filter-chip ${scope === "active" ? "is-active" : ""}`.trim()}
              aria-pressed={scope === "active"}
              onClick={() => setScope("active")}
            >
              进行中
            </button>
            <button
              type="button"
              className={`filter-chip ${scope === "all" ? "is-active" : ""}`.trim()}
              aria-pressed={scope === "all"}
              onClick={() => setScope("all")}
            >
              全部
            </button>
          </div>
          <p className="jobs-toolbar-note">
            {loading ? "正在读取任务…" : scope === "active" ? `共 ${jobs.length} 个进行中或已暂停的任务` : `共 ${jobs.length} 个任务`}
            {hasPollingJob ? " · 每 4 秒自动刷新" : ""}
          </p>
        </div>

        {loading ? (
          <LoadingBlock label="正在加载任务" />
        ) : error ? (
          <ErrorState
            title="未能加载任务列表"
            message={error}
            onRetry={() => setReloadKey((key) => key + 1)}
          />
        ) : jobs.length === 0 ? (
          scope === "active" ? (
            <EmptyState
              icon={ListChecks}
              title="当前没有进行中的任务"
              description="启动一本书的写作任务后，可以在「进行中」看到它。已完成、失败或已取消的任务可以在「全部」中查看。"
              action={
                <div className="empty-actions">
                  <Button variant="primary" icon={ListChecks} onClick={() => setScope("all")}>
                    查看全部任务
                  </Button>
                  <Link to="/books" className="btn btn-secondary btn-md">
                    <span>前往书籍列表</span>
                    <ArrowRight size={16} weight="bold" aria-hidden="true" />
                  </Link>
                </div>
              }
            />
          ) : (
            <EmptyState
              icon={ListChecks}
              title="还没有任务记录"
              description="先到书籍列表创建一本书并启动写作任务。任务开始后，规划、写作与发布进度都会记录在这里。"
              action={
                <Link to="/books" className="btn btn-primary btn-md">
                  <span>前往书籍列表</span>
                  <ArrowRight size={16} weight="bold" aria-hidden="true" />
                </Link>
              }
            />
          )
        ) : (
          <>
            {scope === "active" && activeCount > 0 ? (
              <p className="jobs-meta-line">其中 {activeCount} 个任务仍在推进，{jobs.length - activeCount} 个已暂停或等待处理。</p>
            ) : null}
            <ul className="job-list">
              {jobs.map((job) => {
                const status = jobStatusMeta(job.status, job.cancel_requested);
                const pendingCancel = isCancelPending(job);
                return (
                  <li key={job.id} className={`job-row job-row-${status.tone}`}>
                    <div className="job-row-main">
                      <div className="job-row-heading">
                        <span className="job-number">任务 #{job.id}</span>
                        <Badge tone={status.tone} dot>{status.label}</Badge>
                        {job.status === "running" && job.pause_requested && !pendingCancel ? (
                          <Badge tone="neutral">正在暂停</Badge>
                        ) : null}
                        {job.error_code ? <Badge tone="danger">{job.error_code}</Badge> : null}
                      </div>
                      <h2 className="job-row-title">
                        <Link to={`/jobs/${job.id}`}>{job.book_title || `书籍 #${job.book_id}`}</Link>
                      </h2>
                      <p className="job-row-meta">
                        <span>阶段：{stageLabel(job.current_stage)}</span>
                        {job.current_chapter ? <span>当前第 {job.current_chapter} 章</span> : null}
                        <span>更新于 {formatDateTime(job.updated_at)}</span>
                        {job.started_at ? <span>开始于 {formatDateTime(job.started_at)}</span> : null}
                      </p>
                      {job.error_message ? (
                        <p className="job-row-error">
                          <Warning size={15} weight="fill" aria-hidden="true" />
                          <span>{job.error_message}</span>
                        </p>
                      ) : null}
                    </div>
                    <div className="job-row-actions">
                      <Link to={`/jobs/${job.id}`} className="btn btn-secondary btn-sm">
                        <span>任务详情</span>
                        <ArrowUpRight size={16} weight="bold" aria-hidden="true" />
                      </Link>
                      <Link to={`/books/${job.book_id}`} className="text-link job-book-link">
                        所属书籍
                        <ArrowRight size={14} weight="bold" aria-hidden="true" />
                      </Link>
                    </div>
                  </li>
                );
              })}
            </ul>
            {scope === "active" ? (
              <Alert tone="info" title="任务状态说明">
                「进行中」包含排队、运行、等待确认规划与已暂停的任务。需要恢复或取消时，请进入任务详情或所属书籍页面操作。
              </Alert>
            ) : null}
          </>
        )}
      </Card>
    </div>
  );
}
