import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  ArrowLeft,
  ArrowUpRight,
  BookOpenText,
  CheckCircle,
  ListChecks,
  Pause,
  Play,
  Stop,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type BookDetail,
  type JobDetail,
  type JobEvent,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  EmptyState,
  ErrorState,
  LoadingBlock,
  PageHeader,
  ProgressBar,
  SectionTitle,
  useToast,
} from "../ui";
import {
  formatDateTime,
  jobStatusMeta,
  resolveBookProgress,
  stageLabel,
  type Tone,
} from "../utils";

const POLLING_JOB_STATUSES = ["queued", "running", "waiting_approval"];

function eventLevelMeta(level: string | null | undefined): { tone: Tone; label: string } {
  const normalized = (level ?? "").toLowerCase();
  if (normalized === "error" || normalized === "critical" || normalized === "fatal") return { tone: "danger", label: "错误" };
  if (normalized === "warning" || normalized === "warn") return { tone: "warning", label: "警告" };
  if (normalized === "success" || normalized === "done") return { tone: "success", label: "完成" };
  return { tone: "neutral", label: "记录" };
}

function TimelineItem({ event }: { event: JobEvent }) {
  const level = eventLevelMeta(event.level);
  return (
    <li className={`timeline-item timeline-${level.tone}`}>
      <span className="timeline-marker" aria-hidden="true" />
      <div className="timeline-card">
        <div className="timeline-meta">
          <time dateTime={event.created_at}>{formatDateTime(event.created_at)}</time>
          <Badge tone={level.tone}>{level.label}</Badge>
          {event.step ? <span className="timeline-step">{stageLabel(event.step)}</span> : null}
          {event.chapter_number ? <span className="timeline-chapter">第 {event.chapter_number} 章</span> : null}
        </div>
        <p className="timeline-message">{event.message}</p>
      </div>
    </li>
  );
}

export default function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const jobId = Number(id);
  const validId = Number.isInteger(jobId) && jobId > 0;
  const toast = useToast();

  const [job, setJob] = useState<JobDetail | null>(null);
  const [book, setBook] = useState<BookDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);

  const loadJob = useCallback(
    async ({ signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      if (!validId) {
        setJob(null);
        setError("任务编号无效，无法打开详情页。");
        setLoading(false);
        return;
      }
      if (!silent) setLoading(true);
      try {
        const data = await api.getJob(jobId, signal);
        if (signal?.aborted) return;
        setJob(data);
        setError(null);

        // 任务详情返回后，再尽力读取所属书籍，用于展示真实的章节进度。
        try {
          const bookData = await api.getBook(data.book_id, signal);
          if (!signal?.aborted) setBook(bookData);
        } catch (bookErr) {
          if (isAbortError(bookErr) || signal?.aborted) return;
          if (!silent) setBook(null);
        }
      } catch (err) {
        if (isAbortError(err) || signal?.aborted) return;
        setError(getErrorMessage(err, "未能加载任务详情，请稍后重试。"));
        if (!silent) {
          setJob(null);
          setBook(null);
        }
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [jobId, validId],
  );

  useEffect(() => {
    const controller = new AbortController();
    setJob(null);
    setBook(null);
    setError(null);
    void loadJob({ signal: controller.signal });
    return () => controller.abort();
  }, [loadJob, reloadKey]);

  const pollingActive = Boolean(job && POLLING_JOB_STATUSES.includes(job.status));
  useEffect(() => {
    if (!pollingActive) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadJob({ silent: true });
    }, 4000);
    return () => window.clearInterval(timer);
  }, [pollingActive, loadJob]);

  const runAction = async (key: string, action: () => Promise<unknown>, successMessage: string) => {
    setBusyKey(key);
    try {
      await action();
      toast.success(successMessage);
      await loadJob({ silent: true });
    } catch (err) {
      toast.error(getErrorMessage(err, "操作失败，请稍后重试。"));
      await loadJob({ silent: true });
    } finally {
      setBusyKey(null);
    }
  };

  if (loading && !job) {
    return (
      <div className="page-stack">
        <div className="card">
          <LoadingBlock label="正在读取任务详情" />
        </div>
      </div>
    );
  }

  if (!job) {
    return (
      <div className="page-stack">
        <Link to="/jobs" className="text-link back-link">
          <ArrowLeft size={16} weight="bold" aria-hidden="true" />
          返回任务列表
        </Link>
        <Card className="card-pad">
          <ErrorState
            title="未能加载任务详情"
            message={error ?? (validId ? "任务数据为空，请稍后重试。" : "任务编号无效，无法打开详情页。")}
            onRetry={validId ? () => setReloadKey((key) => key + 1) : undefined}
          />
          {!validId ? (
            <div className="error-actions-center">
              <Link to="/jobs" className="btn btn-secondary btn-md">返回任务列表</Link>
            </div>
          ) : null}
        </Card>
      </div>
    );
  }

  const status = jobStatusMeta(job.status);
  const anyBusy = busyKey !== null;
  const pauseRequested = Boolean(job.pause_requested && ["queued", "running"].includes(job.status));
  const canPause = ["queued", "running", "waiting_approval"].includes(job.status) && !job.pause_requested;
  const canCancel = ["queued", "running", "waiting_approval", "paused"].includes(job.status);
  const isWaitingApproval = job.status === "waiting_approval";
  const isPaused = job.status === "paused";
  const progress = book && book.id === job.book_id ? resolveBookProgress(book, book.chapters ?? []) : null;
  const bookTitle = job.book_title || book?.title || `书籍 #${job.book_id}`;
  const events = Array.isArray(job.events) ? [...job.events].sort((a, b) => a.id - b.id) : [];

  const handleApprove = () => {
    if (anyBusy) return;
    void runAction("approve", () => api.approveJobPlan(job.id), "已确认规划，写作任务继续。");
  };
  const handlePause = () => {
    if (anyBusy) return;
    void runAction("pause", () => api.pauseJob(job.id), "已请求暂停，当前步骤结束后任务会停下。");
  };
  const handleResume = () => {
    if (anyBusy) return;
    void runAction("resume", () => api.resumeJob(job.id), "任务已继续。");
  };
  const openCancel = () => {
    setConfirmError(null);
    setConfirmOpen(true);
  };
  const closeCancel = () => {
    if (busyKey === "cancel") return;
    setConfirmOpen(false);
    setConfirmError(null);
  };
  const handleCancel = async () => {
    if (anyBusy) return;
    setBusyKey("cancel");
    setConfirmError(null);
    try {
      await api.cancelJob(job.id);
      toast.success("任务已取消，已完成的章节与规划会保留。");
      setConfirmOpen(false);
      await loadJob({ silent: true });
    } catch (err) {
      setConfirmError(getErrorMessage(err, "取消任务失败，请稍后重试。"));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="page-stack job-detail-page">
      <div className="page-topline">
        <Link to="/jobs" className="text-link back-link">
          <ArrowLeft size={16} weight="bold" aria-hidden="true" />
          返回任务列表
        </Link>
        <span className="topline-note">
          {pollingActive ? "任务进行中，每 4 秒自动刷新" : "任务已不在运行中"}
        </span>
      </div>

      {error ? (
        <Alert
          tone="warning"
          title="任务详情刷新失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重新加载
            </Button>
          }
        >
          <p>{error} 当前显示的是上一次成功读取的内容。</p>
        </Alert>
      ) : null}

      <PageHeader
        eyebrow="任务详情"
        title={`任务 #${job.id}`}
        description={
          <>
            所属书籍：
            <Link to={`/books/${job.book_id}`} className="text-link inline-link">
              《{bookTitle}》
            </Link>
            。这里记录任务从规划到写作、修复与发布的全过程。
          </>
        }
      />

      <Card className="job-summary-card">
        <div className="job-detail-head">
          <div className="job-detail-heading">
            <div className="badge-row">
              <Badge tone={status.tone} dot>{status.label}</Badge>
              {pauseRequested ? <Badge tone="neutral">正在暂停</Badge> : null}
              {job.cancel_requested && !["cancelled", "completed", "failed"].includes(job.status) ? (
                <Badge tone="warning">正在取消</Badge>
              ) : null}
              {!job.plan_approved && ["planning", "waiting_approval", "running", "queued"].includes(job.status) ? (
                <Badge tone="neutral">规划尚未确认</Badge>
              ) : null}
            </div>
            <h2 className="job-detail-title">{bookTitle}</h2>
            <p className="job-detail-stage">
              当前阶段：{stageLabel(job.current_stage)}
              {job.current_chapter ? ` · 第 ${job.current_chapter} 章` : ""}
              {" "}· 更新于 {formatDateTime(job.updated_at)}
            </p>
          </div>

          <div className="job-detail-actions" aria-label="任务操作">
            {isWaitingApproval ? (
              <Button
                variant="primary"
                icon={CheckCircle}
                loading={busyKey === "approve"}
                busyLabel="正在确认…"
                disabled={anyBusy && busyKey !== "approve"}
                onClick={handleApprove}
              >
                确认规划并继续
              </Button>
            ) : null}
            {isPaused ? (
              <Button
                variant="primary"
                icon={Play}
                loading={busyKey === "resume"}
                busyLabel="正在继续…"
                disabled={anyBusy && busyKey !== "resume"}
                onClick={handleResume}
              >
                继续任务
              </Button>
            ) : null}
            {canPause ? (
              <Button
                variant={isWaitingApproval ? "secondary" : "primary"}
                icon={Pause}
                loading={busyKey === "pause"}
                busyLabel="正在请求暂停…"
                disabled={anyBusy && busyKey !== "pause"}
                onClick={handlePause}
              >
                暂停任务
              </Button>
            ) : null}
            {pauseRequested ? (
              <Button variant="secondary" icon={Pause} disabled>
                已请求暂停，正在收尾
              </Button>
            ) : null}
            <Link to={`/books/${job.book_id}`} className="btn btn-secondary btn-md">
              <BookOpenText size={17} weight="bold" aria-hidden="true" />
              <span>查看所属书籍</span>
              <ArrowUpRight size={15} weight="bold" aria-hidden="true" />
            </Link>
            {canCancel ? (
              <Button variant="danger-soft" icon={Stop} disabled={anyBusy} onClick={openCancel}>
                取消任务
              </Button>
            ) : null}
          </div>
        </div>

        {job.error_message ? (
          <Alert tone="danger" title={`任务执行出错${job.error_code ? `（${job.error_code}）` : ""}`}>
            <p>{job.error_message}</p>
          </Alert>
        ) : null}
        {pauseRequested ? (
          <Alert tone="info" title="已请求暂停">
            当前步骤完成后，任务会进入暂停状态。届时可在此页面或所属书籍页面继续任务。
          </Alert>
        ) : null}
        {isPaused ? (
          <Alert tone="warning" title="任务已暂停">
            任务已停下，已完成的章节会保留。确认设定与规划无误后，点击「继续任务」即可恢复写作。
          </Alert>
        ) : null}
        {job.status === "failed" && job.error_message ? (
          <Alert
            tone="neutral"
            title="下一步"
            action={
              <Link to={`/books/${job.book_id}`} className="btn btn-secondary btn-sm">
                前往书籍页
              </Link>
            }
          >
            <p>排除错误原因后，可以回到所属书籍页面重新启动写作任务。</p>
          </Alert>
        ) : null}

        <div className="job-progress-panel">
          <div className="job-progress-head">
            <span className="job-progress-label">写作进度</span>
            {progress ? (
              <strong>{progress.completed_chapters} / {progress.total_chapters} 章已生成</strong>
            ) : (
              <strong>阶段：{stageLabel(job.current_stage)}</strong>
            )}
          </div>
          {progress ? (
            <ProgressBar
              value={progress.completed_chapters}
              total={progress.total_chapters}
              label={`《${bookTitle}》写作进度`}
            />
          ) : (
            <div className="job-progress-fallback">
              <span>暂时无法读取所属书籍的章节进度。任务阶段与事件日志仍会正常更新。</span>
            </div>
          )}
          {progress && progress.total_chapters > 0 ? (
            <p className="field-hint">
              已发布 {progress.published_chapters} 章
              {job.current_chapter ? ` · 任务当前进行到第 ${job.current_chapter} 章` : ""}
              {progress.completed_chapters >= progress.total_chapters ? " · 所有章节均已生成" : ""}
            </p>
          ) : null}
        </div>

        <dl className="detail-grid">
          <div>
            <dt>任务编号</dt>
            <dd>#{job.id}</dd>
          </div>
          <div>
            <dt>任务状态</dt>
            <dd>{status.label}</dd>
          </div>
          <div>
            <dt>当前阶段</dt>
            <dd>{stageLabel(job.current_stage)}</dd>
          </div>
          <div>
            <dt>当前章节</dt>
            <dd>{job.current_chapter ? `第 ${job.current_chapter} 章` : "—"}</dd>
          </div>
          <div>
            <dt>规划确认</dt>
            <dd>{job.plan_approved ? "已确认" : "尚未确认"}</dd>
          </div>
          <div>
            <dt>自动发布</dt>
            <dd>{job.auto_publish === undefined ? "—" : job.auto_publish ? "已开启" : "已关闭"}</dd>
          </div>
          <div>
            <dt>创建时间</dt>
            <dd>{formatDateTime(job.created_at)}</dd>
          </div>
          <div>
            <dt>开始时间</dt>
            <dd>{job.started_at ? formatDateTime(job.started_at) : "尚未开始"}</dd>
          </div>
          <div>
            <dt>最近更新</dt>
            <dd>{formatDateTime(job.updated_at)}</dd>
          </div>
          <div>
            <dt>结束时间</dt>
            <dd>{job.finished_at ? formatDateTime(job.finished_at) : "尚未结束"}</dd>
          </div>
          <div>
            <dt>错误代码</dt>
            <dd>{job.error_code ? <code className="inline-code">{job.error_code}</code> : "无"}</dd>
          </div>
          <div>
            <dt>暂停请求</dt>
            <dd>{job.pause_requested ? "已请求暂停" : "无"}</dd>
          </div>
        </dl>
      </Card>

      <Card className="job-timeline-card">
        <SectionTitle
          title="事件时间线"
          description="按发生顺序记录规划、写作、修复与发布等关键步骤。"
          action={<Badge tone="neutral">{events.length} 条事件</Badge>}
        />
        {events.length === 0 ? (
          <EmptyState
            icon={ListChecks}
            title="还没有事件记录"
            description="任务开始执行后，规划、写作与修复过程会实时记录在这里。"
            compact
          />
        ) : (
          <ol className="timeline" aria-label="任务事件时间线">
            {events.map((event) => (
              <TimelineItem key={event.id} event={event} />
            ))}
          </ol>
        )}
        <div className="job-timeline-foot">
          <Link to={`/books/${job.book_id}`} className="btn btn-secondary btn-md">
            <BookOpenText size={17} weight="bold" aria-hidden="true" />
            <span>查看所属书籍与章节</span>
            <ArrowUpRight size={15} weight="bold" aria-hidden="true" />
          </Link>
        </div>
      </Card>

      <Dialog
        open={confirmOpen}
        onClose={closeCancel}
        title="取消这个写作任务？"
        description="取消后任务会停止继续推进，请确认是否现在停止。"
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={closeCancel} disabled={anyBusy}>
              暂不操作
            </Button>
            <Button
              variant="danger"
              icon={Stop}
              loading={busyKey === "cancel"}
              busyLabel="正在取消…"
              onClick={() => void handleCancel()}
            >
              确认取消任务
            </Button>
          </>
        }
      >
        <div className="dialog-stack">
          <Alert tone="warning" title="取消任务会停止当前写作">
            取消后，当前正在执行的步骤不会继续，已经完成的章节与已生成的规划会保留。此操作不可撤销；之后可以到所属书籍页面重新启动新的写作任务。
          </Alert>
          <p className="dialog-explain">
            当前任务：<strong>任务 #{job.id}</strong> · {bookTitle} · {status.label} · {stageLabel(job.current_stage)}
          </p>
          {confirmError ? <Alert tone="danger" title="未能取消任务">{confirmError}</Alert> : null}
        </div>
      </Dialog>

      <span className="sr-only" aria-live="polite">
        {pollingActive ? "任务状态正在自动刷新" : ""}
      </span>
    </div>
  );
}
