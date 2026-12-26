import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  ArrowUpRight,
  BookOpenText,
  Books,
  CheckCircle,
  Cpu,
  Key,
  ListChecks,
  Plus,
  ShieldCheck,
} from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  type Book,
  type FanqieStatus,
  type JobListItem,
  type LLMModel,
  type RoutesResponse,
} from "../api";
import BookCover from "../BookCover";
import { Alert, Badge, Button, Card, EmptyState, ErrorState, LoadingBlock, PageHeader, ProgressBar, SectionTitle } from "../ui";
import {
  ROLE_DEFS,
  bookStatusMeta,
  fanqieCheckMeta,
  formatDateTime,
  formatNumber,
  jobStatusMeta,
  resolveBookProgress,
  stageLabel,
} from "../utils";

interface Loaded<T> {
  value: T | null;
  error: string | null;
}

async function settle<T>(promise: Promise<T>): Promise<Loaded<T>> {
  try {
    return { value: await promise, error: null };
  } catch (error) {
    if (isAbortError(error)) throw error;
    return { value: null, error: getErrorMessage(error) };
  }
}

interface DashboardData {
  models: Loaded<LLMModel[]>;
  routes: Loaded<RoutesResponse>;
  fanqie: Loaded<FanqieStatus>;
  books: Loaded<Book[]>;
  activeJobs: Loaded<JobListItem[]>;
  recentJobs: Loaded<JobListItem[]>;
}

function sortByUpdated<T extends { updated_at: string }>(items: T[]): T[] {
  return [...items].sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime());
}

function todayLabel(): string {
  try {
    return new Intl.DateTimeFormat("zh-CN", { year: "numeric", month: "long", day: "numeric", weekday: "long" }).format(new Date());
  } catch {
    return "";
  }
}

export default function DashboardPage() {
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(true);
  const [reloadKey, setReloadKey] = useState(0);
  const requestSeqRef = useRef(0);

  const load = useCallback(async (signal?: AbortSignal) => {
    const seq = ++requestSeqRef.current;
    setLoading(true);
    try {
      const [models, routes, fanqie, books, activeJobs, recentJobs] = await Promise.all([
        settle(api.getModels(signal)),
        settle(api.getRoutes(signal)),
        settle(api.getFanqieStatus(signal)),
        settle(api.getBooks(signal)),
        settle(api.getJobs("active", 12, signal)),
        settle(api.getJobs("all", 8, signal)),
      ]);
      if (signal?.aborted || seq !== requestSeqRef.current) return;
      setData({ models, routes, fanqie, books, activeJobs, recentJobs });
    } catch (error) {
      if (isAbortError(error) || signal?.aborted || seq !== requestSeqRef.current) return;
      setData({
        models: { value: null, error: getErrorMessage(error) },
        routes: { value: null, error: getErrorMessage(error) },
        fanqie: { value: null, error: getErrorMessage(error) },
        books: { value: null, error: getErrorMessage(error) },
        activeJobs: { value: null, error: getErrorMessage(error) },
        recentJobs: { value: null, error: getErrorMessage(error) },
      });
    } finally {
      if (!signal?.aborted && seq === requestSeqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => {
      controller.abort();
      // 卸载/重试后，之前那一轮工作台读取（含部分已成功的请求）不得回写旧数据。
      requestSeqRef.current += 1;
    };
  }, [load, reloadKey]);

  const retry = () => setReloadKey((key) => key + 1);

  if (!data) {
    return (
      <div className="page-stack">
        <PageHeader title="工作台" description="查看创作进度，处理待确认的事项，然后继续下一章。" />
        <Card>
          <LoadingBlock label="正在整理工作台" />
        </Card>
      </div>
    );
  }

  const errors = Object.values(data)
    .map((item) => item.error)
    .filter((message): message is string => Boolean(message));

  const enabledModels = data.models.value?.filter((model) => model.enabled) ?? [];
  const enabledModelIds = new Set(enabledModels.map((model) => model.id));
  const routeReady = Boolean(data.models.value && data.routes.value) &&
    ROLE_DEFS.every((role) => (data.routes.value?.routes?.[role.key] ?? []).some((id) => enabledModelIds.has(id)));
  const readyRoleCount = data.models.value && data.routes.value
    ? ROLE_DEFS.filter((role) => (data.routes.value?.routes?.[role.key] ?? []).some((id) => enabledModelIds.has(id))).length
    : 0;
  const routeError = data.models.error ?? data.routes.error;

  const fanqieConfigured = data.fanqie.value?.configured === true;
  const fanqieCheck = fanqieCheckMeta(data.fanqie.value?.last_check_status);
  const fanqieProbeOk = fanqieCheck.tone === "success";
  const fanqieVerified = fanqieConfigured && fanqieProbeOk;
  const bookCount = data.books.value?.length ?? 0;
  const checklistDone = Number(routeReady) + Number(fanqieVerified) + Number(bookCount > 0);

  const checklist = [
    {
      key: "route",
      number: "01",
      title: "模型路由已就绪",
      done: routeReady,
      error: Boolean(routeError),
      description: routeError
        ? "暂时无法读取模型与路由，请稍后重试。"
        : routeReady
          ? `五个写作角色均已分配可用模型。`
          : data.models.value && enabledModels.length === 0
            ? "还没有启用的模型。先添加或启用一个模型，再为五个角色安排顺序。"
            : `已有 ${readyRoleCount} / ${ROLE_DEFS.length} 个角色分配了可用模型。`,
      note: routeError ? "读取失败" : routeReady ? "已就绪" : `${readyRoleCount} / ${ROLE_DEFS.length}`,
      to: "/models",
      action: routeReady ? "查看模型与路由" : "去配置模型路由",
      icon: Cpu,
    },
    {
      key: "fanqie",
      number: "02",
      title: fanqieVerified
        ? "番茄发布凭据已保存，登录探测有效"
        : fanqieConfigured
          ? "番茄发布凭据已保存，登录尚未确认有效"
          : "保存并验证番茄发布凭据",
      done: fanqieVerified,
      error: Boolean(data.fanqie.error),
      description: data.fanqie.error
        ? "暂时无法读取番茄发布凭据与探测状态，请稍后重试。"
        : fanqieConfigured
          ? fanqieProbeOk
            ? `已保存发布凭据；最近探测：登录有效${data.fanqie.value?.last_check_message ? ` · ${data.fanqie.value.last_check_message}` : ""}。该结果仅代表最近一次探测，之后仍可能失效，可在「番茄账号」页重新验证。`
            : `已保存发布凭据；最近探测：${fanqieCheck.label}${data.fanqie.value?.last_check_message ? ` · ${data.fanqie.value.last_check_message}` : ""}。保存凭据不等于当前登录有效，请到「番茄账号」页查看状态并重新验证。`
          : "尚未保存番茄发布凭据。在“番茄账号”页粘贴本人浏览器中的 Cookie 并验证后，才能发布章节或同步分类与标签。",
      note: data.fanqie.error
        ? "读取失败"
        : fanqieConfigured
          ? fanqieProbeOk
            ? "已保存凭据 · 最近探测有效"
            : `已保存凭据 · ${fanqieCheck.label}`
          : "未保存凭据",
      to: "/fanqie",
      action: fanqieConfigured ? "查看账号状态" : "去填写 Cookie",
      icon: Key,
    },
    {
      key: "books",
      number: "03",
      title: "至少有一本书",
      done: bookCount > 0,
      error: Boolean(data.books.error),
      description: data.books.error
        ? "暂时无法读取书籍列表，请稍后重试。"
        : bookCount > 0
          ? `书架上有 ${bookCount} 本书，可以开始规划与写作。`
          : "新建第一本书，写好简介、设定与章节规划，再启动写作任务。",
      note: data.books.error ? "读取失败" : bookCount > 0 ? `${bookCount} 本` : "待创建",
      to: bookCount > 0 ? "/books" : "/books/new",
      action: bookCount > 0 ? "查看书籍" : "新建第一本书",
      icon: BookOpenText,
    },
  ];

  const books = sortByUpdated(data.books.value ?? []);
  const recentBooks = books.slice(0, 4);
  const activeJobs = [...(data.activeJobs.value ?? [])].sort((a, b) => {
    const priority = (job: JobListItem) => (job.status === "waiting_approval" ? 0 : job.status === "running" ? 1 : 2);
    return priority(a) - priority(b);
  });
  const recentJobs = sortByUpdated(data.recentJobs.value ?? []).slice(0, 6);
  const finishedBooks = books.filter((book) => book.status === "completed").length;
  const totalPublished = books.reduce((sum, book) => sum + (book.progress?.published_chapters ?? 0), 0);
  const totalChapters = books.reduce((sum, book) => sum + (book.progress?.total_chapters ?? book.total_chapters ?? 0), 0);
  const pausedJobs = activeJobs.filter((job) => job.status === "paused").length;
  const waitingJobs = activeJobs.filter((job) => job.status === "waiting_approval").length;

  return (
    <div className="page-stack">
      <PageHeader
        eyebrow={todayLabel() || "写作台"}
        title="工作台"
        description="查看创作进度，处理待确认的事项，然后继续下一章。"
        actions={
          <>
            <Link to="/jobs" className="btn btn-secondary btn-md">
              <ListChecks size={17} weight="bold" aria-hidden="true" />
              <span>查看任务</span>
            </Link>
            <Link to="/books/new" className="btn btn-primary btn-md">
              <Plus size={17} weight="bold" aria-hidden="true" />
              <span>新建书籍</span>
            </Link>
          </>
        }
      />

      {errors.length > 0 ? (
        <Alert
          tone="warning"
          title="部分数据未能加载"
          action={
            <Button variant="secondary" size="sm" onClick={retry} loading={loading} busyLabel="正在重试…">
              重试
            </Button>
          }
        >
          <p>已显示成功读取的内容。{errors[0]}</p>
        </Alert>
      ) : null}

      <Card className="checklist-card">
        <SectionTitle
          title="开篇准备"
          description="完成三项准备，就可以让写作任务开始工作。"
          action={
            <Badge tone={checklistDone === 3 ? "success" : "neutral"}>
              {checklistDone === 3 ? "准备就绪" : `已完成 ${checklistDone} / 3`}
            </Badge>
          }
        />
        <div className="checklist-grid">
          {checklist.map((item) => {
            const IconComponent = item.icon;
            return (
              <Link
                key={item.key}
                to={item.to}
                className={`checklist-item ${item.done ? "is-done" : ""} ${item.error ? "has-error" : ""}`.trim()}
              >
                <div className="checklist-item-top">
                  <span className="checklist-number" aria-hidden="true">{item.number}</span>
                  <span className={`checklist-status ${item.done ? "is-done" : ""}`.trim()}>
                    {item.done ? (
                      <CheckCircle size={18} weight="fill" aria-hidden="true" />
                    ) : (
                      <IconComponent size={18} aria-hidden="true" />
                    )}
                    <span>{item.note}</span>
                  </span>
                </div>
                <h3>{item.title}</h3>
                <p>{item.description}</p>
                <span className="checklist-action">
                  {item.action}
                  <ArrowRight size={15} weight="bold" aria-hidden="true" />
                </span>
              </Link>
            );
          })}
        </div>
      </Card>

      <section className="stat-grid" aria-label="创作概况">
        <div className="stat-card">
          <p className="stat-label">书籍总数</p>
          <p className="stat-value">{data.books.value ? bookCount : "—"}<span>本</span></p>
          <p className="stat-note">{data.books.value ? `其中 ${finishedBooks} 本已完稿` : "暂时无法读取"}</p>
        </div>
        <div className="stat-card stat-card-accent">
          <p className="stat-label">进行中的任务</p>
          <p className="stat-value">{data.activeJobs.value ? activeJobs.length : "—"}<span>个</span></p>
          <p className="stat-note">
            {data.activeJobs.value
              ? waitingJobs > 0
                ? `${waitingJobs} 个等待确认规划${pausedJobs > 0 ? ` · ${pausedJobs} 个已暂停` : ""}`
                : pausedJobs > 0
                  ? `${pausedJobs} 个已暂停`
                  : "没有待处理事项"
              : "暂时无法读取"}
          </p>
        </div>
        <div className="stat-card">
          <p className="stat-label">可用模型</p>
          <p className="stat-value">{data.models.value ? enabledModels.length : "—"}<span>个</span></p>
          <p className="stat-note">
            {data.models.value ? `已配置 ${data.models.value.length} 个模型` : "暂时无法读取"}
          </p>
        </div>
        <div className="stat-card">
          <p className="stat-label">已发布章节</p>
          <p className="stat-value">{data.books.value ? formatNumber(totalPublished) : "—"}<span>章</span></p>
          <p className="stat-note">
            {data.books.value ? `当前计划共 ${formatNumber(totalChapters)} 章` : "暂时无法读取"}
          </p>
        </div>
      </section>

      <div className="dashboard-grid">
        <Card className="dashboard-active">
          <SectionTitle
            title="进行中的任务"
            description="任务会在后台持续推进，可随时查看详情或暂停。"
            action={
              <Link to="/jobs" className="text-link">
                全部任务
                <ArrowRight size={15} weight="bold" aria-hidden="true" />
              </Link>
            }
          />
          {data.activeJobs.error ? (
            <ErrorState message={data.activeJobs.error} onRetry={retry} title="任务列表未能加载" />
          ) : activeJobs.length === 0 ? (
            <EmptyState
              icon={ListChecks}
              title="当前没有进行中的任务"
              description="打开一本书，在确认设定与简介后启动写作任务。"
              action={
                <Link to="/books" className="btn btn-secondary btn-sm">
                  去书架看看
                </Link>
              }
              compact
            />
          ) : (
            <ul className="job-list-compact">
              {activeJobs.slice(0, 5).map((job) => {
                const status = jobStatusMeta(job.status);
                const book = data.books.value?.find((item) => item.id === job.book_id);
                const stageText = job.current_chapter
                  ? `第 ${job.current_chapter} 章 · ${stageLabel(job.current_stage)}`
                  : stageLabel(job.current_stage);
                return (
                  <li key={job.id}>
                    <Link to={`/jobs/${job.id}`} className="job-row">
                      <div className="job-row-main">
                        <div className="job-row-title">
                          <span className="job-row-book">{job.book_title || book?.title || `书籍 #${job.book_id}`}</span>
                          <Badge tone={status.tone}>{status.label}</Badge>
                          {job.status === "running" && job.pause_requested ? <Badge tone="neutral">正在暂停</Badge> : null}
                        </div>
                        <p className="job-row-stage">{stageText}</p>
                        <p className="job-row-time">更新于 {formatDateTime(job.updated_at)}</p>
                      </div>
                      <span className="job-row-go" aria-hidden="true">
                        <ArrowUpRight size={18} />
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="quick-card">
          <SectionTitle title="快捷操作" description="常去的地方，一步直达。" />
          <div className="quick-grid">
            <Link to="/books/new" className="quick-action">
              <span className="quick-icon"><Plus size={19} weight="bold" aria-hidden="true" /></span>
              <span>
                <strong>新建书籍</strong>
                <small>填写设定并生成规划</small>
              </span>
            </Link>
            <Link to="/models" className="quick-action">
              <span className="quick-icon"><Cpu size={19} aria-hidden="true" /></span>
              <span>
                <strong>模型与路由</strong>
                <small>管理接口和角色分工</small>
              </span>
            </Link>
            <Link to="/fanqie" className="quick-action">
              <span className="quick-icon"><Key size={19} aria-hidden="true" /></span>
              <span>
                <strong>番茄账号</strong>
                <small>配置、探测发布凭据</small>
              </span>
            </Link>
            <Link to="/rules" className="quick-action">
              <span className="quick-icon"><ShieldCheck size={19} aria-hidden="true" /></span>
              <span>
                <strong>规则与更新</strong>
                <small>查看版本与检查状态</small>
              </span>
            </Link>
          </div>
        </Card>
      </div>

      <div className="dashboard-grid">
        <Card className="dashboard-books">
          <SectionTitle
            title="最近书籍"
            description="按最近更新时间排列。"
            action={
              <Link to="/books" className="text-link">
                <Books size={15} aria-hidden="true" />
                全部书籍
              </Link>
            }
          />
          {data.books.error ? (
            <ErrorState message={data.books.error} onRetry={retry} title="书籍列表未能加载" />
          ) : recentBooks.length === 0 ? (
            <EmptyState
              icon={BookOpenText}
              title="书架还是空的"
              description="从书名和简介开始，写下第一本准备完成的长篇。"
              action={
                <Link to="/books/new" className="btn btn-primary btn-sm">
                  <Plus size={16} weight="bold" aria-hidden="true" />
                  <span>新建第一本书</span>
                </Link>
              }
              compact
            />
          ) : (
            <ul className="recent-books-list">
              {recentBooks.map((book) => {
                const progress = resolveBookProgress(book);
                const status = bookStatusMeta(book.status);
                return (
                  <li key={book.id}>
                    <Link to={`/books/${book.id}`} className="recent-book-row">
                      <BookCover title={book.title} bookId={book.id} size="xs" />
                      <div className="recent-book-copy">
                        <div className="recent-book-top">
                          <div>
                            <h3>{book.title}</h3>
                            <p>{book.audience === "female" ? "女频" : "男频"} · {book.genre || "未分类"}</p>
                          </div>
                          <Badge tone={status.tone}>{status.label}</Badge>
                        </div>
                        <ProgressBar
                          value={progress.completed_chapters}
                          total={progress.total_chapters}
                          label={`《${book.title}》章节进度`}
                        />
                        <p className="recent-book-meta">
                          已完成 {progress.completed_chapters} / {progress.total_chapters} 章 · 已发布 {progress.published_chapters} 章
                          <span>更新于 {formatDateTime(book.updated_at)}</span>
                        </p>
                      </div>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </Card>

        <Card className="dashboard-activity">
          <SectionTitle
            title="最近动态"
            description="最近的写作与发布任务。"
            action={
              <Link to="/jobs" className="text-link">
                任务记录
                <ArrowRight size={15} weight="bold" aria-hidden="true" />
              </Link>
            }
          />
          {data.recentJobs.error ? (
            <ErrorState message={data.recentJobs.error} onRetry={retry} title="最近动态未能加载" />
          ) : recentJobs.length === 0 ? (
            <EmptyState icon={ListChecks} title="暂无任务记录" description="启动写作任务后，进度会显示在这里。" compact />
          ) : (
            <ol className="activity-list">
              {recentJobs.map((job) => {
                const status = jobStatusMeta(job.status);
                return (
                  <li key={job.id}>
                    <Link to={`/jobs/${job.id}`} className="activity-row">
                      <span className={`activity-dot tone-${status.tone}`} aria-hidden="true" />
                      <span className="activity-copy">
                        <span className="activity-title">
                          {job.book_title || `书籍 #${job.book_id}`}
                          <Badge tone={status.tone}>{status.label}</Badge>
                        </span>
                        <span className="activity-meta">
                          {job.current_chapter ? `第 ${job.current_chapter} 章 · ` : ""}{stageLabel(job.current_stage)} · {formatDateTime(job.updated_at)}
                        </span>
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ol>
          )}
        </Card>
      </div>
    </div>
  );
}
