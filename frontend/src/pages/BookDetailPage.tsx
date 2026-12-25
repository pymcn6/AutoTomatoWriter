import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowClockwise,
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  BookOpenText,
  Check,
  CheckCircle,
  Copy,
  ListChecks,
  Notebook,
  PaperPlaneTilt,
  Pause,
  PencilSimple,
  Play,
  Stop,
  Trash,
  Warning,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type BookDetail,
  type BookPlan,
  type ChapterDetail,
  type ChapterSummary,
  type Job,
  type PublicationSummary,
} from "../api";
import BookCover from "../BookCover";
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Dialog,
  EmptyState,
  ErrorState,
  LoadingBlock,
  ProgressBar,
  SectionTitle,
  Tabs,
  useToast,
} from "../ui";
import {
  audienceLabel,
  bookStatusMeta,
  chapterStatusMeta,
  copyText,
  formatDateTime,
  formatNumber,
  isChapterReady,
  jobStatusMeta,
  publicationStatusMeta,
  resolveBookProgress,
  signPatternLabel,
  stageLabel,
} from "../utils";

type MainTab = "overview" | "chapters" | "publish";
type ConfirmKind = "cancel" | "delete";

const POLLING_BOOK_STATUSES = ["queued", "planning", "writing", "waiting_approval"];
const POLLING_JOB_STATUSES = ["queued", "running", "waiting_approval"];

/* -------------------------------------------------------------------------- */
/* 正文与规划的轻量排版                                                        */
/* -------------------------------------------------------------------------- */

function inlineMarkdown(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  const pattern = /(\*\*[^*\n]+\*\*|\*[^*\n]+\*)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) nodes.push(text.slice(lastIndex, match.index));
    const token = match[0];
    if (token.startsWith("**")) {
      nodes.push(<strong key={`${keyPrefix}-${match.index}`}>{token.slice(2, -2)}</strong>);
    } else {
      nodes.push(<em key={`${keyPrefix}-${match.index}`}>{token.slice(1, -1)}</em>);
    }
    lastIndex = match.index + token.length;
  }
  if (lastIndex < text.length) nodes.push(text.slice(lastIndex));
  return nodes;
}

function ReaderContent({ content }: { content: string }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const nodes: ReactNode[] = [];
  let lineIndex = 0;

  while (lineIndex < lines.length) {
    const rawLine = lines[lineIndex];
    const line = rawLine.trim();
    if (!line) {
      lineIndex += 1;
      continue;
    }

    const key = `${lineIndex}`;
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(line)) {
      nodes.push(<hr key={key} className="reader-divider" />);
      lineIndex += 1;
      continue;
    }

    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (heading) {
      nodes.push(
        <h3 key={key} className="reader-heading">
          {inlineMarkdown(heading[2], `h${lineIndex}`)}
        </h3>,
      );
      lineIndex += 1;
      continue;
    }

    if (/^\s*[-*]\s+/.test(rawLine)) {
      const items: string[] = [];
      while (lineIndex < lines.length && /^\s*[-*]\s+/.test(lines[lineIndex])) {
        items.push(lines[lineIndex].replace(/^\s*[-*]\s+/, ""));
        lineIndex += 1;
      }
      nodes.push(
        <ul key={key} className="reader-list">
          {items.map((item, itemIndex) => (
            <li key={itemIndex}>{inlineMarkdown(item, `l${lineIndex}-${itemIndex}`)}</li>
          ))}
        </ul>,
      );
      continue;
    }

    if (/^>\s?/.test(rawLine)) {
      const quoteLines: string[] = [];
      while (lineIndex < lines.length && /^>\s?/.test(lines[lineIndex])) {
        quoteLines.push(lines[lineIndex].replace(/^>\s?/, ""));
        lineIndex += 1;
      }
      nodes.push(
        <blockquote key={key} className="reader-quote">
          {inlineMarkdown(quoteLines.join("\n"), `q${lineIndex}`)}
        </blockquote>,
      );
      continue;
    }

    const paragraph: string[] = [];
    while (lineIndex < lines.length) {
      const current = lines[lineIndex];
      const trimmed = current.trim();
      if (
        !trimmed ||
        /^(#{1,6})\s+/.test(trimmed) ||
        /^(-{3,}|\*{3,}|_{3,})$/.test(trimmed) ||
        /^\s*[-*]\s+/.test(current) ||
        /^>\s?/.test(current)
      ) {
        break;
      }
      paragraph.push(current);
      lineIndex += 1;
    }
    if (paragraph.length > 0) {
      nodes.push(<p key={key}>{inlineMarkdown(paragraph.join("\n"), `p${lineIndex}`)}</p>);
    }
  }

  if (nodes.length === 0) return <p className="reader-empty">这一章还没有正文内容。</p>;
  return (
    <div className="reader-content">
      {nodes}
    </div>
  );
}

function valueToText(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

const PLAN_KNOWN_KEYS = new Set(["outline_md", "characters_md", "style_md"]);

function PlanPreview({
  plan,
  waitingApproval,
  approving,
  approveDisabled,
  onApprove,
}: {
  plan: BookPlan | null | undefined;
  waitingApproval: boolean;
  approving: boolean;
  approveDisabled: boolean;
  onApprove: () => void;
}) {
  const sections: { key: string; title: string; text: string; wide?: boolean }[] = [];
  if (plan?.outline_md?.trim()) sections.push({ key: "outline_md", title: "分章大纲", text: plan.outline_md, wide: true });
  if (plan?.characters_md?.trim()) sections.push({ key: "characters_md", title: "人物设定", text: plan.characters_md });
  if (plan?.style_md?.trim()) sections.push({ key: "style_md", title: "文风基准", text: plan.style_md });

  const extras: { key: string; label: string; value: unknown }[] = [];
  if (plan) {
    for (const [key, value] of Object.entries(plan as unknown as Record<string, unknown>)) {
      if (PLAN_KNOWN_KEYS.has(key) || value === null || value === undefined || value === "") continue;
      if (Array.isArray(value) && value.length === 0) continue;
      if (typeof value === "object" && !Array.isArray(value) && Object.keys(value as Record<string, unknown>).length === 0) continue;
      const label = key === "outline" ? "结构化大纲" : key === "writing_plan" ? "写作规划" : key;
      extras.push({ key, label, value });
    }
  }
  const hasPlan = sections.length > 0 || extras.length > 0;

  return (
    <Card className="plan-card">
      <SectionTitle
        title="规划预览"
        description="规划由模型生成，确认前请先通读大纲、人物设定与文风要求。"
        action={
          waitingApproval ? (
            <Button
              variant="primary"
              size="sm"
              icon={CheckCircle}
              loading={approving}
              busyLabel="正在确认…"
              disabled={approveDisabled}
              onClick={onApprove}
            >
              确认规划并继续
            </Button>
          ) : undefined
        }
      />
      {waitingApproval ? (
        <Alert tone="warning" title="规划已生成，等待你确认">
          确认后任务才会继续写作。如果规划不符合预期，可以取消当前任务，调整书籍设定后再重新启动。
        </Alert>
      ) : null}

      {!hasPlan ? (
        <EmptyState
          icon={Notebook}
          title="还没有生成规划"
          description="启动写作任务后，模型会先生成规划。生成后可以在这里预览分章大纲、人物设定和文风基准。"
          compact
        />
      ) : (
        <>
          {sections.length > 0 ? (
            <div className="plan-sections">
              {sections.map((section) => (
                <article key={section.key} className={`plan-section ${section.wide ? "plan-section-wide" : ""}`.trim()}>
                  <h3>{section.title}</h3>
                  <div className="plan-text">{section.text}</div>
                </article>
              ))}
            </div>
          ) : null}
          {extras.length > 0 ? (
            <div className="plan-extras">
              {extras.map((extra) => (
                <details key={extra.key} className="plan-extra" open={extras.length === 1 && sections.length === 0}>
                  <summary>{extra.label}</summary>
                  <pre>{valueToText(extra.value)}</pre>
                </details>
              ))}
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}

/* -------------------------------------------------------------------------- */
/* 书籍详情                                                                    */
/* -------------------------------------------------------------------------- */

export default function BookDetailPage() {
  const { id } = useParams<{ id: string }>();
  const bookId = Number(id);
  const validId = Number.isInteger(bookId) && bookId > 0;
  const navigate = useNavigate();
  const toast = useToast();

  const [book, setBook] = useState<BookDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [tab, setTab] = useState<MainTab>("overview");
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const [confirmKind, setConfirmKind] = useState<ConfirmKind | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);

  const [readingNumber, setReadingNumber] = useState<number | null>(null);
  const [chapterDetail, setChapterDetail] = useState<ChapterDetail | null>(null);
  const [chapterLoading, setChapterLoading] = useState(false);
  const [chapterError, setChapterError] = useState<string | null>(null);
  const [chapterReloadKey, setChapterReloadKey] = useState(0);

  const [attentionTarget, setAttentionTarget] = useState<{ chapter: ChapterSummary; publication: PublicationSummary } | null>(null);
  const [attentionAck, setAttentionAck] = useState(false);
  const [attentionError, setAttentionError] = useState<string | null>(null);

  const loadBook = useCallback(
    async ({ signal, silent = false }: { signal?: AbortSignal; silent?: boolean } = {}) => {
      if (!validId) {
        setBook(null);
        setError("书籍编号无效，无法打开详情页。");
        setLoading(false);
        return;
      }
      if (!silent) setLoading(true);
      try {
        const data = await api.getBook(bookId, signal);
        if (signal?.aborted) return;
        setBook(data);
        setError(null);
      } catch (err) {
        if (isAbortError(err) || signal?.aborted) return;
        setError(getErrorMessage(err, "未能加载书籍，请稍后重试。"));
        if (!silent) setBook(null);
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [bookId, validId],
  );

  useEffect(() => {
    const controller = new AbortController();
    setBook(null);
    setError(null);
    void loadBook({ signal: controller.signal });
    return () => controller.abort();
  }, [loadBook, reloadKey]);

  const latestJob: Job | null = book?.latest_job ?? null;
  const pollingActive = Boolean(
    book &&
      (POLLING_BOOK_STATUSES.includes(book.status) ||
        (latestJob && POLLING_JOB_STATUSES.includes(latestJob.status))),
  );

  useEffect(() => {
    if (!pollingActive) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void loadBook({ silent: true });
    }, 4000);
    return () => window.clearInterval(timer);
  }, [pollingActive, loadBook]);

  const runAction = useCallback(
    async (key: string, action: () => Promise<unknown>, successMessage: string) => {
      setBusyKey(key);
      try {
        await action();
        toast.success(successMessage);
        await loadBook({ silent: true });
      } catch (err) {
        toast.error(getErrorMessage(err, "操作失败，请稍后重试。"));
        await loadBook({ silent: true });
      } finally {
        setBusyKey(null);
      }
    },
    [loadBook, toast],
  );

  // 正文阅读：打开时按章节读取 content_md，关闭或切换章节时中止请求。
  const loadedBookId = book?.id;
  useEffect(() => {
    if (readingNumber === null || !loadedBookId) return;
    const controller = new AbortController();
    setChapterDetail(null);
    setChapterError(null);
    setChapterLoading(true);
    api
      .getChapter(loadedBookId, readingNumber, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setChapterDetail(data);
      })
      .catch((err) => {
        if (isAbortError(err) || controller.signal.aborted) return;
        setChapterError(getErrorMessage(err, "章节内容加载失败，请稍后重试。"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setChapterLoading(false);
      });
    return () => controller.abort();
  }, [readingNumber, loadedBookId, chapterReloadKey]);

  const openChapter = (chapterNumber: number) => {
    setChapterReloadKey(0);
    setChapterDetail(null);
    setChapterError(null);
    setReadingNumber(chapterNumber);
  };

  const closeReader = () => {
    setReadingNumber(null);
    setChapterDetail(null);
    setChapterError(null);
  };

  if (loading && !book) {
    return (
      <div className="page-stack">
        <div className="card">
          <LoadingBlock label="正在打开书籍" />
        </div>
      </div>
    );
  }

  if (!book) {
    return (
      <div className="page-stack">
        <Link to="/books" className="text-link back-link">
          <ArrowLeft size={16} weight="bold" aria-hidden="true" />
          返回书籍列表
        </Link>
        <Card className="card-pad">
          <ErrorState
            title="未能加载书籍"
            message={error ?? (validId ? "书籍数据为空，请稍后重试。" : "书籍编号无效，无法打开详情页。")}
            onRetry={validId ? () => setReloadKey((key) => key + 1) : undefined}
          />
          {!validId ? (
            <div className="error-actions-center">
              <Link to="/books" className="btn btn-secondary btn-md">返回书籍列表</Link>
            </div>
          ) : null}
        </Card>
      </div>
    );
  }

  const chapters = Array.isArray(book.chapters) ? [...book.chapters].sort((a, b) => a.chapter_number - b.chapter_number) : [];
  const progress = resolveBookProgress(book, chapters);
  const bookStatus = bookStatusMeta(book.status);
  const readyCount = chapters.filter((chapter) => isChapterReady(chapter)).length;
  const publishedCount = chapters.filter((chapter) => chapter.publication?.status === "published").length;
  const publicationRecords = chapters.filter((chapter): chapter is ChapterSummary & { publication: PublicationSummary } => Boolean(chapter.publication));
  const publishCandidates = chapters.filter((chapter) => isChapterReady(chapter) && (!chapter.publication || chapter.publication.status === "cancelled"));
  const activePublishCount = publicationRecords.filter((chapter) => ["queued", "publishing"].includes(chapter.publication.status)).length;
  const attentionCount = publicationRecords.filter((chapter) => ["failed", "needs_attention"].includes(chapter.publication.status)).length;
  const failedChapters = chapters.filter((chapter) => chapter.status === "failed").length;
  const latestJobStatus = latestJob ? jobStatusMeta(latestJob.status) : null;
  const anyBusy = busyKey !== null;
  const jobInProgress = latestJob?.status === "queued" || latestJob?.status === "running";
  const waitingApproval = latestJob ? latestJob.status === "waiting_approval" : book.status === "waiting_approval";
  const paused = latestJob ? latestJob.status === "paused" : book.status === "paused";
  const canPause = Boolean(latestJob && (jobInProgress || latestJob.status === "waiting_approval") && !latestJob.pause_requested);
  const pauseRequested = Boolean(latestJob && jobInProgress && latestJob.pause_requested);
  const canCancel = Boolean(latestJob && ["queued", "running", "waiting_approval", "paused"].includes(latestJob.status));

  const handleApprove = () => {
    if (!latestJob || anyBusy) {
      if (!latestJob) toast.error("没有找到待确认的任务，请刷新后重试。");
      return;
    }
    void runAction("approve", () => api.approveJobPlan(latestJob.id), "已确认规划，写作任务继续。");
  };

  const handlePause = () => {
    if (!latestJob || anyBusy) return;
    void runAction("pause", () => api.pauseJob(latestJob.id), "已请求暂停，当前步骤结束后任务会停下。");
  };

  const handleResume = () => {
    if (anyBusy) return;
    if (latestJob) {
      void runAction("resume", () => api.resumeJob(latestJob.id), "任务已继续。");
    } else {
      void runAction("start", () => api.startBookJob(book.id), "写作任务已启动。");
    }
  };

  const handleStart = () => {
    if (anyBusy) return;
    void runAction("start", () => api.startBookJob(book.id), "写作任务已启动。");
  };

  const requestCancel = () => {
    if (!latestJob) {
      toast.error("当前没有可取消的任务。");
      return;
    }
    setConfirmError(null);
    setConfirmKind("cancel");
  };

  const requestDelete = () => {
    setConfirmError(null);
    setConfirmKind("delete");
  };

  const closeConfirm = () => {
    if (busyKey === "cancel" || busyKey === "delete") return;
    setConfirmKind(null);
    setConfirmError(null);
  };

  const handleConfirm = async () => {
    if (!confirmKind || anyBusy) return;
    setBusyKey(confirmKind);
    setConfirmError(null);
    try {
      if (confirmKind === "cancel") {
        if (!latestJob) throw new Error("当前没有可取消的任务。");
        await api.cancelJob(latestJob.id);
        toast.success("任务已取消，已完成的章节与规划会保留。");
        setConfirmKind(null);
        await loadBook({ silent: true });
      } else {
        await api.deleteBook(book.id);
        toast.success(`《${book.title}》已删除。`);
        setConfirmKind(null);
        navigate("/books", { replace: true });
      }
    } catch (err) {
      setConfirmError(getErrorMessage(err, confirmKind === "cancel" ? "取消任务失败，请稍后重试。" : "删除书籍失败，请稍后重试。"));
      if (confirmKind === "cancel") await loadBook({ silent: true });
    } finally {
      setBusyKey(null);
    }
  };

  const handlePublishChapter = (chapter: ChapterSummary) => {
    if (anyBusy) return;
    void runAction(
      `publish-${chapter.id}`,
      () => api.publishChapter(chapter.id),
      `第 ${chapter.chapter_number} 章已加入发布队列。`,
    );
  };

  const handleRetryPublication = (chapter: ChapterSummary, publication: PublicationSummary) => {
    if (anyBusy) return;
    void runAction(
      `retry-${publication.id}`,
      () => api.retryPublication(publication.id),
      `第 ${chapter.chapter_number} 章已重新加入发布队列。`,
    );
  };

  const openAttention = (chapter: ChapterSummary, publication: PublicationSummary) => {
    setAttentionAck(false);
    setAttentionError(null);
    setAttentionTarget({ chapter, publication });
  };

  const closeAttention = () => {
    if (attentionTarget && busyKey === `retry-${attentionTarget.publication.id}`) return;
    setAttentionTarget(null);
    setAttentionAck(false);
    setAttentionError(null);
  };

  const handleAttentionConfirm = async () => {
    if (!attentionTarget || !attentionAck || anyBusy) return;
    const { chapter, publication } = attentionTarget;
    const key = `retry-${publication.id}`;
    setBusyKey(key);
    setAttentionError(null);
    try {
      await api.retryPublication(publication.id, true);
      toast.success(`第 ${chapter.chapter_number} 章已重新加入发布队列。`);
      setAttentionTarget(null);
      setAttentionAck(false);
      await loadBook({ silent: true });
    } catch (err) {
      setAttentionError(getErrorMessage(err, "重试发布失败，请稍后重试。"));
    } finally {
      setBusyKey(null);
    }
  };

  const handleBatchPublish = async () => {
    if (anyBusy || publishCandidates.length === 0) return;
    setBusyKey("publish-all");
    try {
      const result = await api.publishBook(
        book.id,
        publishCandidates.map((chapter) => chapter.chapter_number),
      );
      const queuedCount = Array.isArray(result?.queued) ? result.queued.length : publishCandidates.length;
      toast.success(queuedCount > 0 ? `批量发布已提交，共 ${queuedCount} 章加入发布队列。` : "没有新的章节进入发布队列。");
      await loadBook({ silent: true });
    } catch (err) {
      toast.error(getErrorMessage(err, "批量发布失败，请稍后重试。"));
      await loadBook({ silent: true });
    } finally {
      setBusyKey(null);
    }
  };

  const handleCopyBookId = async () => {
    if (!book.fanqie_book_id) return;
    const ok = await copyText(book.fanqie_book_id);
    if (ok) toast.success("已复制番茄作品 ID。");
    else toast.error("复制失败，请手动选中并复制作品 ID。");
  };

  const canReadChapter = (chapter: ChapterSummary) =>
    !["pending", "queued", "planning", "writing", "generating"].includes(chapter.status);

  const renderPublicationAction = (chapter: ChapterSummary) => {
    const publication = chapter.publication;
    const ready = isChapterReady(chapter);
    if (publication) {
      if (publication.status === "failed") {
        const key = `retry-${publication.id}`;
        return (
          <Button
            variant="secondary"
            size="sm"
            icon={ArrowClockwise}
            loading={busyKey === key}
            busyLabel="正在重试…"
            disabled={anyBusy && busyKey !== key}
            onClick={() => handleRetryPublication(chapter, publication)}
          >
            重试发布
          </Button>
        );
      }
      if (publication.status === "needs_attention") {
        const key = `retry-${publication.id}`;
        return (
          <Button
            variant="danger-soft"
            size="sm"
            icon={Warning}
            loading={busyKey === key}
            busyLabel="正在重试…"
            disabled={anyBusy && busyKey !== key}
            onClick={() => openAttention(chapter, publication)}
          >
            核对后重试
          </Button>
        );
      }
      if (publication.status === "cancelled" && ready) {
        const key = `publish-${chapter.id}`;
        return (
          <Button
            variant="primary"
            size="sm"
            icon={PaperPlaneTilt}
            loading={busyKey === key}
            busyLabel="正在提交…"
            disabled={anyBusy && busyKey !== key}
            onClick={() => handlePublishChapter(chapter)}
          >
            重新发布
          </Button>
        );
      }
      return null;
    }
    if (!ready) return null;
    const key = `publish-${chapter.id}`;
    return (
      <Button
        variant="primary"
        size="sm"
        icon={PaperPlaneTilt}
        loading={busyKey === key}
        busyLabel="正在提交…"
        disabled={anyBusy && busyKey !== key}
        onClick={() => handlePublishChapter(chapter)}
      >
        发布本章
      </Button>
    );
  };

  const tabs = [
    { key: "overview", label: "概览与规划", icon: BookOpenText },
    { key: "chapters", label: `章节 ${chapters.length}`, icon: ListChecks },
    { key: "publish", label: `发布 ${publicationRecords.length}`, icon: PaperPlaneTilt },
  ];

  const storyFields: { label: string; value: string | null | undefined }[] = [
    { label: "核心钩子", value: book.core_hook },
    { label: "世界观与背景", value: book.setting },
    { label: "主角设定", value: book.protagonist },
    { label: "重要配角", value: book.supporting },
    { label: "核心冲突", value: book.main_conflict },
    { label: "创新点", value: book.innovation },
    { label: "补充说明", value: book.extra_notes },
  ];

  const protagonistNames = [book.platform_protagonist_1, book.platform_protagonist_2].filter(Boolean).join("、");

  return (
    <div className="page-stack book-detail-page">
      <div className="page-topline">
        <Link to="/books" className="text-link back-link">
          <ArrowLeft size={16} weight="bold" aria-hidden="true" />
          返回书籍列表
        </Link>
        <span className="topline-note">
          {pollingActive ? "任务进行中，每 4 秒自动刷新" : "书籍信息以最近一次保存为准"}
        </span>
      </div>

      {error ? (
        <Alert
          tone="warning"
          title="书籍信息刷新失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重新加载
            </Button>
          }
        >
          <p>{error} 当前显示的是上一次成功读取的内容。</p>
        </Alert>
      ) : null}

      <section className="book-hero card" aria-labelledby="book-detail-title">
        <div className="book-hero-main">
          <div className="book-hero-cover">
            <BookCover title={book.title} bookId={book.id} size="lg" />
          </div>
          <div className="book-hero-copy">
            <div className="book-hero-badges">
              <Badge tone={bookStatus.tone} dot>{bookStatus.label}</Badge>
              <Badge tone="neutral">{audienceLabel(book.audience)}</Badge>
              {book.genre ? <Badge tone="neutral">{book.genre}</Badge> : null}
              {book.tone ? <span className="book-tone">基调：{book.tone}</span> : null}
            </div>
            <h1 id="book-detail-title" className="book-hero-title">{book.title}</h1>
            <p className="book-hero-synopsis">{book.synopsis || "暂未填写简介。"}</p>

            <div className="book-hero-progress">
              <div className="book-hero-progress-head">
                <span>写作进度</span>
                <span>
                  <strong>{progress.completed_chapters}</strong> / {progress.total_chapters} 章已生成 · {publishedCount} 章已发布
                </span>
              </div>
              <ProgressBar
                value={progress.completed_chapters}
                total={progress.total_chapters}
                label={`《${book.title}》写作进度`}
              />
            </div>

            <div className="book-hero-times">
              <span>创建于 {formatDateTime(book.created_at)}</span>
              <span>更新于 {formatDateTime(book.updated_at)}</span>
            </div>
          </div>
        </div>

        <div className="book-hero-actions" aria-label="书籍操作">
          {waitingApproval ? (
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
          ) : paused ? (
            <Button
              variant="primary"
              icon={Play}
              loading={busyKey === "resume" || (busyKey === "start" && !latestJob)}
              busyLabel="正在继续…"
              disabled={anyBusy && busyKey !== "resume" && busyKey !== "start"}
              onClick={handleResume}
            >
              继续写作
            </Button>
          ) : jobInProgress ? (
            pauseRequested ? (
              <Button variant="secondary" icon={Pause} disabled>
                已请求暂停，正在收尾
              </Button>
            ) : (
              <Button
                variant="secondary"
                icon={Pause}
                loading={busyKey === "pause"}
                busyLabel="正在请求暂停…"
                disabled={anyBusy && busyKey !== "pause"}
                onClick={handlePause}
              >
                暂停写作
              </Button>
            )
          ) : (
            <Button
              variant="primary"
              icon={Play}
              loading={busyKey === "start"}
              busyLabel="正在启动…"
              disabled={anyBusy && busyKey !== "start"}
              onClick={handleStart}
            >
              {book.status === "draft" ? "启动写作任务" : book.status === "completed" ? "启动新的写作任务" : "继续写作任务"}
            </Button>
          )}

          {canPause && !jobInProgress ? (
            <Button
              variant="secondary"
              icon={Pause}
              loading={busyKey === "pause"}
              busyLabel="正在请求暂停…"
              disabled={anyBusy && busyKey !== "pause"}
              onClick={handlePause}
            >
              暂停
            </Button>
          ) : null}

          {canCancel ? (
            <Button
              variant="ghost"
              icon={Stop}
              disabled={anyBusy}
              onClick={requestCancel}
            >
              取消任务
            </Button>
          ) : null}

          <Link to={`/books/${book.id}/edit`} className="btn btn-secondary btn-md" aria-disabled={anyBusy || undefined}>
            <PencilSimple size={17} weight="bold" aria-hidden="true" />
            <span>编辑书籍</span>
          </Link>

          <Button variant="danger-soft" icon={Trash} disabled={anyBusy} onClick={requestDelete}>
            删除书籍
          </Button>
        </div>
      </section>

      <Card className="book-meta-card">
        <dl className="book-meta-grid">
          <div>
            <dt>总章节数</dt>
            <dd>{book.total_chapters} 章</dd>
          </div>
          <div>
            <dt>每章目标字数</dt>
            <dd>{formatNumber(book.target_words_per_chapter)} 字</dd>
          </div>
          <div>
            <dt>每章最低字数</dt>
            <dd>{book.min_words_per_chapter === 0 ? "自动校验" : `${formatNumber(book.min_words_per_chapter)} 字`}</dd>
          </div>
          <div>
            <dt>签约方式</dt>
            <dd>{signPatternLabel(book.sign_pattern)}</dd>
          </div>
          <div>
            <dt>自动发布</dt>
            <dd>{book.auto_publish ? "已开启" : "已关闭"}</dd>
          </div>
          <div>
            <dt>规划完成后暂停</dt>
            <dd>{book.pause_after_planning ? "已开启" : "已关闭"}</dd>
          </div>
          <div>
            <dt>平台分类</dt>
            <dd>{book.platform_category_name ? `${book.platform_category_name}${book.platform_category_id ? `（ID：${book.platform_category_id}）` : ""}` : "未设置"}</dd>
          </div>
          <div>
            <dt>平台标签</dt>
            <dd>{book.platform_labels.length > 0 ? book.platform_labels.map((label) => label.name).join("、") : "未设置"}</dd>
          </div>
          <div>
            <dt>主角姓名</dt>
            <dd>{protagonistNames || "未设置"}</dd>
          </div>
          <div>
            <dt>番茄作品 ID</dt>
            <dd>{book.fanqie_book_id ? <code className="inline-code">{book.fanqie_book_id}</code> : "尚未关联"}</dd>
          </div>
        </dl>
      </Card>

      <Tabs
        idBase="book-detail"
        ariaLabel="书籍详情分区"
        items={tabs}
        value={tab}
        onChange={(key) => setTab(key as MainTab)}
      />

      <div
        id={`book-detail-panel-${tab}`}
        role="tabpanel"
        aria-labelledby={`book-detail-tab-${tab}`}
        tabIndex={0}
        className="tab-panel"
      >
        {tab === "overview" ? (
          <div className="page-stack tab-stack">
            {latestJob ? (
              <Card className="overview-job-card">
                <div className="overview-job-head">
                  <div>
                    <p className="eyebrow">最近任务</p>
                    <h2 className="overview-job-title">
                      任务 #{latestJob.id}
                      <Badge tone={latestJobStatus?.tone ?? "neutral"}>{latestJobStatus?.label ?? latestJob.status}</Badge>
                      {latestJob.status === "running" && latestJob.pause_requested ? <Badge tone="neutral">正在暂停</Badge> : null}
                    </h2>
                  </div>
                  <Link to={`/jobs/${latestJob.id}`} className="btn btn-secondary btn-sm">
                    <span>查看任务日志</span>
                    <ArrowUpRight size={16} weight="bold" aria-hidden="true" />
                  </Link>
                </div>
                <p className="overview-job-stage">
                  当前阶段：{stageLabel(latestJob.current_stage)}
                  {latestJob.current_chapter ? ` · 第 ${latestJob.current_chapter} 章` : ""}
                  {" "}· 更新于 {formatDateTime(latestJob.updated_at)}
                  {latestJob.started_at ? ` · 开始于 ${formatDateTime(latestJob.started_at)}` : ""}
                  {latestJob.finished_at ? ` · 结束于 ${formatDateTime(latestJob.finished_at)}` : ""}
                </p>
                {latestJob.error_message ? (
                  <Alert tone="danger" title={`最近任务执行出错${latestJob.error_code ? `（${latestJob.error_code}）` : ""}`}>
                    <p>{latestJob.error_message}</p>
                  </Alert>
                ) : null}
                {latestJob.status === "paused" ? (
                  <Alert tone="warning" title="任务已暂停">确认设定与规划无误后，可在页面顶部点击「继续写作」。</Alert>
                ) : null}
              </Card>
            ) : null}

            <PlanPreview
              plan={book.plan}
              waitingApproval={waitingApproval}
              approving={busyKey === "approve"}
              approveDisabled={anyBusy && busyKey !== "approve"}
              onApprove={handleApprove}
            />

            <Card>
              <SectionTitle
                title="章节概况"
                description="已生成且通过字数校验的章节，才可以发布或加入发布队列。"
                action={
                  <Button variant="ghost" size="sm" onClick={() => setTab("chapters")}>
                    查看章节列表
                    <ArrowRight size={15} weight="bold" aria-hidden="true" />
                  </Button>
                }
              />
              <div className="overview-stats">
                <div className="mini-stat">
                  <span>已生成</span>
                  <strong>{progress.completed_chapters}<small> / {progress.total_chapters} 章</small></strong>
                </div>
                <div className="mini-stat">
                  <span>可发布</span>
                  <strong>{readyCount}<small> 章</small></strong>
                </div>
                <div className="mini-stat">
                  <span>已发布</span>
                  <strong>{publishedCount}<small> 章</small></strong>
                </div>
                <div className={`mini-stat ${failedChapters + attentionCount > 0 ? "mini-stat-warn" : ""}`.trim()}>
                  <span>需要关注</span>
                  <strong>{failedChapters + attentionCount}<small> 章</small></strong>
                  <small className="mini-stat-note">{failedChapters} 章生成失败 · {attentionCount} 章发布异常</small>
                </div>
              </div>
            </Card>

            <details className="book-settings card">
              <summary>
                <span>完整故事设定</span>
                <span className="book-settings-hint">核心钩子、人物、冲突等创作设定</span>
              </summary>
              <dl className="story-settings">
                {storyFields.map((field) => (
                  <div key={field.label}>
                    <dt>{field.label}</dt>
                    <dd>{field.value?.trim() ? field.value : "未填写"}</dd>
                  </div>
                ))}
              </dl>
            </details>
          </div>
        ) : null}

        {tab === "chapters" ? (
          <div className="page-stack tab-stack">
            <Card className="chapters-card">
              <SectionTitle
                title="章节列表"
                description="点击章节标题或「阅读」查看正文；通过字数校验的章节可以发布。"
                action={
                  <div className="chapter-legend">
                    <Badge tone="success">已就绪 {readyCount}</Badge>
                    <Badge tone="neutral">已发布 {publishedCount}</Badge>
                  </div>
                }
              />

              {chapters.length === 0 ? (
                <EmptyState
                  icon={BookOpenText}
                  title="还没有章节"
                  description="启动写作任务并确认规划后，章节会按顺序生成，并逐章显示在这里。"
                  action={
                    waitingApproval ? null : (
                      <Button variant="primary" size="sm" icon={Play} onClick={handleStart} disabled={anyBusy}>
                        启动写作任务
                      </Button>
                    )
                  }
                />
              ) : (
                <>
                  <div className="chapter-list-head" aria-hidden="true">
                    <span>章节</span>
                    <span>状态</span>
                    <span>字数</span>
                    <span>发布</span>
                    <span>操作</span>
                  </div>
                  <ol className="chapter-list">
                    {chapters.map((chapter) => {
                      const chapterStatus = chapterStatusMeta(chapter.status);
                      const publication = chapter.publication;
                      const pubStatus = publication ? publicationStatusMeta(publication.status) : null;
                      const readable = canReadChapter(chapter);
                      return (
                        <li key={chapter.id} className="chapter-row">
                          <div className="chapter-cell chapter-main">
                            <button
                              type="button"
                              className="chapter-title-button"
                              onClick={() => openChapter(chapter.chapter_number)}
                              disabled={!readable}
                              title={readable ? "打开阅读窗口" : "章节尚未生成正文"}
                            >
                              <span className="chapter-number">第 {String(chapter.chapter_number).padStart(2, "0")} 章</span>
                              <span className="chapter-name">{chapter.title || "未命名章节"}</span>
                            </button>
                            {chapter.last_error ? <p className="chapter-error">{chapter.last_error}</p> : null}
                            {chapter.retry_count > 0 ? <p className="chapter-meta-small">已重试 {chapter.retry_count} 次</p> : null}
                          </div>

                          <div className="chapter-cell chapter-status">
                            <span className="cell-label">状态</span>
                            <div className="chapter-badge-stack">
                              <Badge tone={chapterStatus.tone}>{chapterStatus.label}</Badge>
                              {chapter.word_count_pass ? (
                                <span className="pass-note"><Check size={12} weight="bold" aria-hidden="true" />字数通过</span>
                              ) : null}
                            </div>
                          </div>

                          <div className="chapter-cell chapter-words">
                            <span className="cell-label">字数</span>
                            <span className="chapter-word-count">{chapter.word_count === null || chapter.word_count === undefined ? "—" : `${formatNumber(chapter.word_count)} 字`}</span>
                          </div>

                          <div className="chapter-cell chapter-pub">
                            <span className="cell-label">发布</span>
                            <div className="chapter-badge-stack">
                              <Badge tone={pubStatus ? pubStatus.tone : "neutral"}>{pubStatus ? pubStatus.label : "未发布"}</Badge>
                              {publication && (publication.status === "failed" || publication.status === "needs_attention") && publication.error_message ? (
                                <span className="pub-error-note">{publication.error_message}</span>
                              ) : null}
                            </div>
                          </div>

                          <div className="chapter-cell chapter-actions">
                            {readable ? (
                              <Button variant="ghost" size="sm" icon={BookOpenText} onClick={() => openChapter(chapter.chapter_number)}>
                                阅读
                              </Button>
                            ) : null}
                            {renderPublicationAction(chapter)}
                          </div>
                        </li>
                      );
                    })}
                  </ol>
                </>
              )}
            </Card>
          </div>
        ) : null}

        {tab === "publish" ? (
          <div className="page-stack tab-stack">
            <div className="publish-top-grid">
              <Card className="external-id-card">
                <p className="eyebrow">番茄平台</p>
                <h2 className="publish-card-title">外部作品 ID</h2>
                {book.fanqie_book_id ? (
                  <>
                    <div className="external-id-row">
                      <code className="external-id-code">{book.fanqie_book_id}</code>
                      <Button variant="secondary" size="sm" icon={Copy} onClick={() => void handleCopyBookId()}>
                        复制
                      </Button>
                    </div>
                    <p className="field-hint">这是服务端记录的番茄作品 ID，在番茄作家后台可据此定位作品。</p>
                  </>
                ) : (
                  <>
                    <p className="external-id-empty">尚未关联番茄作品</p>
                    <p className="field-hint">当前书籍还没有记录番茄作品 ID。完成发布流程后，可在此查看服务端返回的作品编号。</p>
                  </>
                )}
              </Card>

              <Card className="batch-publish-card">
                <p className="eyebrow">批量操作</p>
                <h2 className="publish-card-title">发布可发布章节</h2>
                <p className="publish-batch-desc">
                  将已通过字数校验、尚未进入发布队列的章节一次性提交到发布队列。已发布、发布中、发布失败或需人工核对的章节不会包含在内。
                </p>
                <div className="batch-publish-foot">
                  <Button
                    variant="primary"
                    icon={PaperPlaneTilt}
                    loading={busyKey === "publish-all"}
                    busyLabel="正在提交批量发布…"
                    disabled={(anyBusy && busyKey !== "publish-all") || publishCandidates.length === 0}
                    onClick={() => void handleBatchPublish()}
                  >
                    批量发布全部可发布章节
                  </Button>
                  <span className="batch-count">
                    {publishCandidates.length > 0 ? `本次可提交 ${publishCandidates.length} 章` : readyCount === 0 ? "还没有可发布的章节" : "可发布章节均已提交"}
                  </span>
                </div>
              </Card>
            </div>

            <section className="publish-summary-grid" aria-label="发布概况">
              <div className="mini-stat">
                <span>已发布</span>
                <strong>{publishedCount}<small> 章</small></strong>
              </div>
              <div className="mini-stat">
                <span>发布中</span>
                <strong>{activePublishCount}<small> 章</small></strong>
              </div>
              <div className={`mini-stat ${attentionCount > 0 ? "mini-stat-warn" : ""}`.trim()}>
                <span>发布异常</span>
                <strong>{attentionCount}<small> 章</small></strong>
              </div>
              <div className="mini-stat">
                <span>已就绪待提交</span>
                <strong>{publishCandidates.length}<small> 章</small></strong>
              </div>
            </section>

            <Card className="publication-card">
              <SectionTitle
                title="发布记录"
                description="这里只显示已经创建发布记录的章节。发布失败的章节可直接重试；结果不确定的章节必须先核对再重试。"
              />
              {publicationRecords.length === 0 ? (
                <EmptyState
                  icon={PaperPlaneTilt}
                  title="还没有发布记录"
                  description={
                    readyCount > 0
                      ? "已有章节通过字数校验，可以在上方批量发布，或到「章节」中逐章发布。"
                      : "章节生成并通过字数校验后，发布记录会显示在这里。"
                  }
                />
              ) : (
                <>
                  <div className="publication-list-head" aria-hidden="true">
                    <span>章节</span>
                    <span>发布状态</span>
                    <span>尝试次数</span>
                    <span>平台章节 ID</span>
                    <span>更新时间</span>
                    <span>操作</span>
                  </div>
                  <ol className="publication-list">
                    {publicationRecords.map((chapter) => {
                      const publication = chapter.publication;
                      const pubStatus = publicationStatusMeta(publication.status);
                      const showError = publication.status === "failed" || publication.status === "needs_attention";
                      return (
                        <li key={publication.id} className="publication-row">
                          <div className="publication-main">
                            <span className="chapter-number">第 {String(chapter.chapter_number).padStart(2, "0")} 章</span>
                            <strong>{chapter.title || "未命名章节"}</strong>
                          </div>
                          <div className="publication-cell">
                            <span className="cell-label">发布状态</span>
                            <Badge tone={pubStatus.tone}>{pubStatus.label}</Badge>
                          </div>
                          <div className="publication-cell">
                            <span className="cell-label">尝试次数</span>
                            <span>{publication.attempts ?? 0} 次</span>
                          </div>
                          <div className="publication-cell">
                            <span className="cell-label">平台章节 ID</span>
                            {publication.fanqie_item_id ? <code className="inline-code">{publication.fanqie_item_id}</code> : <span>—</span>}
                          </div>
                          <div className="publication-cell">
                            <span className="cell-label">更新时间</span>
                            <span>{formatDateTime(publication.updated_at)}</span>
                          </div>
                          <div className="publication-actions">
                            {renderPublicationAction(chapter)}
                            {!renderPublicationAction(chapter) ? <span className="muted-text">暂无操作</span> : null}
                          </div>
                          {showError && publication.error_message ? (
                            <div className="publication-error">
                              <Warning size={16} weight="fill" aria-hidden="true" />
                              <span>
                                {publication.error_code ? `[${publication.error_code}] ` : ""}
                                {publication.error_message}
                              </span>
                            </div>
                          ) : null}
                        </li>
                      );
                    })}
                  </ol>
                </>
              )}
            </Card>
          </div>
        ) : null}
      </div>

      {/* 阅读正文 */}
      <Dialog
        open={readingNumber !== null}
        onClose={closeReader}
        title={
          chapterDetail
            ? `第 ${chapterDetail.chapter_number} 章　${chapterDetail.title || "未命名章节"}`
            : readingNumber !== null
              ? `第 ${readingNumber} 章`
              : "章节阅读"
        }
        description="正文预览"
        size="xl"
        footer={
          <Button variant="secondary" onClick={closeReader}>
            关闭
          </Button>
        }
      >
        {chapterLoading ? (
          <LoadingBlock label="正在读取章节正文" />
        ) : chapterError ? (
          <ErrorState
            title="章节正文未能加载"
            message={chapterError}
            onRetry={() => setChapterReloadKey((key) => key + 1)}
          />
        ) : chapterDetail ? (
          <>
            <div className="reader-meta">
              <Badge tone={chapterStatusMeta(chapterDetail.status).tone}>{chapterStatusMeta(chapterDetail.status).label}</Badge>
              {chapterDetail.word_count !== null && chapterDetail.word_count !== undefined ? (
                <span>{formatNumber(chapterDetail.word_count)} 字</span>
              ) : null}
              {chapterDetail.word_count_pass ? (
                <span className="pass-note"><Check size={12} weight="bold" aria-hidden="true" />字数通过</span>
              ) : null}
              {chapterDetail.publication ? (
                <Badge tone={publicationStatusMeta(chapterDetail.publication.status).tone}>
                  {publicationStatusMeta(chapterDetail.publication.status).label}
                </Badge>
              ) : null}
            </div>
            <ReaderContent content={chapterDetail.content_md ?? ""} />
            {chapterDetail.summary ? (
              <div className="reader-summary">
                <h3>章节摘要</h3>
                <p>{chapterDetail.summary}</p>
              </div>
            ) : null}
          </>
        ) : (
          <EmptyState icon={BookOpenText} title="暂无章节内容" compact />
        )}
      </Dialog>

      {/* 需人工核对：确认不存在重复后再重试 */}
      <Dialog
        open={attentionTarget !== null}
        onClose={closeAttention}
        title={
          attentionTarget
            ? `确认重新发布第 ${attentionTarget.chapter.chapter_number} 章？`
            : "确认重新发布？"
        }
        description="上一次发布结果不确定，继续前请先核对番茄平台。"
        size="md"
        footer={
          <>
            <Button variant="secondary" onClick={closeAttention} disabled={Boolean(attentionTarget && busyKey === `retry-${attentionTarget.publication.id}`)}>
              暂不重试
            </Button>
            <Button
              variant="danger"
              icon={Warning}
              loading={Boolean(attentionTarget && busyKey === `retry-${attentionTarget.publication.id}`)}
              busyLabel="正在重新提交…"
              disabled={!attentionAck || (anyBusy && !(attentionTarget && busyKey === `retry-${attentionTarget.publication.id}`))}
              onClick={() => void handleAttentionConfirm()}
            >
              确认未发布，继续重试
            </Button>
          </>
        }
      >
        {attentionTarget ? (
          <div className="dialog-stack">
            <Alert tone="danger" title="存在重复发布的风险">
              这一章上一次发布的结果不明确，番茄平台上可能已经存在这一章。直接重试可能造成章节重复或重复提交。
            </Alert>
            <div className="attention-chapter">
              <span className="chapter-number">第 {String(attentionTarget.chapter.chapter_number).padStart(2, "0")} 章</span>
              <strong>{attentionTarget.chapter.title || "未命名章节"}</strong>
            </div>
            {attentionTarget.publication.error_message ? (
              <p className="dialog-explain">
                <strong>上次异常：</strong>
                {attentionTarget.publication.error_code ? `[${attentionTarget.publication.error_code}] ` : ""}
                {attentionTarget.publication.error_message}
              </p>
            ) : null}
            <div className="dialog-explain">
              <p>请先登录番茄作家后台，核对该章节是否已经出现在作品目录中：</p>
              <ul className="dialog-list">
                <li>如果章节已经存在，请不要重试，关闭本窗口即可。</li>
                <li>如果确认章节尚未发布，再勾选下方确认项并重试。</li>
              </ul>
            </div>
            {attentionError ? <Alert tone="danger" title="重试发布失败">{attentionError}</Alert> : null}
            <div className="attention-ack">
              <Checkbox
                label="我已在番茄平台核对，确认这一章尚未发布"
                description="我了解重试可能导致重复章节，并愿意承担继续发布的结果。"
                checked={attentionAck}
                onChange={setAttentionAck}
                disabled={Boolean(attentionTarget && busyKey === `retry-${attentionTarget.publication.id}`)}
              />
            </div>
          </div>
        ) : null}
      </Dialog>

      {/* 取消任务 / 删除书籍确认 */}
      <Dialog
        open={confirmKind !== null}
        onClose={closeConfirm}
        title={confirmKind === "delete" ? "删除这本书？" : "取消当前写作任务？"}
        description={
          confirmKind === "delete"
            ? "删除后无法恢复，请确认你不再需要这本书及其记录。"
            : "取消后任务会停止继续推进，请确认是否现在停止。"
        }
        size="sm"
        footer={
          <>
            <Button variant="secondary" onClick={closeConfirm} disabled={anyBusy}>
              暂不操作
            </Button>
            <Button
              variant="danger"
              icon={confirmKind === "delete" ? Trash : Stop}
              loading={busyKey === confirmKind}
              busyLabel={confirmKind === "delete" ? "正在删除…" : "正在取消…"}
              onClick={() => void handleConfirm()}
            >
              {confirmKind === "delete" ? "确认删除书籍" : "确认取消任务"}
            </Button>
          </>
        }
      >
        {confirmKind === "delete" ? (
          <div className="dialog-stack">
            <Alert tone="danger" title={`将删除《${book.title}》`}>
              这本书的规划、章节正文、任务记录与发布记录都会一并删除，且无法恢复。如果任务仍在进行，建议先取消任务。
            </Alert>
            {confirmError ? <Alert tone="danger" title="未能删除书籍">{confirmError}</Alert> : null}
            <p className="dialog-explain">如果只是暂时不想继续，可以关闭对话框，在页面顶部选择「暂停写作」或「取消任务」。</p>
          </div>
        ) : (
          <div className="dialog-stack">
            <Alert tone="warning" title="取消任务会停止当前写作">
              取消后，当前正在执行的步骤不会继续，已经完成的章节与已生成的规划会保留。此操作不可撤销；之后可以重新启动新的写作任务。
            </Alert>
            {latestJob ? (
              <p className="dialog-explain">
                当前任务：<strong>任务 #{latestJob.id}</strong> · {latestJobStatus?.label} · {stageLabel(latestJob.current_stage)}
              </p>
            ) : null}
            {confirmError ? <Alert tone="danger" title="未能取消任务">{confirmError}</Alert> : null}
          </div>
        )}
      </Dialog>
    </div>
  );
}
