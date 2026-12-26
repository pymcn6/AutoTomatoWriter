import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowClockwise, ArrowRight, BookOpenText, Plus, X } from "@phosphor-icons/react";
import { api, getErrorMessage, isAbortError, type Book } from "../api";
import BookCover from "../BookCover";
import { Alert, Badge, Button, EmptyState, ErrorState, LoadingBlock, PageHeader, ProgressBar } from "../ui";
import { audienceLabel, bookStatusMeta, formatDateTime, resolveBookProgress } from "../utils";

type BookFilter = "all" | "in_progress" | "waiting" | "completed";

const FILTERS: { key: BookFilter; label: string }[] = [
  { key: "all", label: "全部" },
  { key: "in_progress", label: "创作中" },
  { key: "waiting", label: "待确认" },
  { key: "completed", label: "已完稿" },
];

const IN_PROGRESS_STATUSES = ["queued", "planning", "writing", "paused"];

function matchesFilter(book: Book, filter: BookFilter): boolean {
  if (filter === "all") return true;
  if (filter === "waiting") return book.status === "waiting_approval";
  if (filter === "completed") return book.status === "completed";
  return IN_PROGRESS_STATUSES.includes(book.status);
}

function excerpt(text: string, max = 86): string {
  const clean = text.replace(/\s+/g, " ").trim();
  return clean.length > max ? `${clean.slice(0, max)}…` : clean;
}

export default function BooksPage() {
  const [books, setBooks] = useState<Book[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<BookFilter>("all");
  const [reloadKey, setReloadKey] = useState(0);
  const requestSeqRef = useRef(0);

  const load = useCallback(async (signal?: AbortSignal, background = false) => {
    const seq = ++requestSeqRef.current;
    if (background) setRefreshing(true);
    else setLoading(true);
    setError(null);
    try {
      const list = await api.getBooks(signal);
      if (signal?.aborted || seq !== requestSeqRef.current) return;
      setBooks(Array.isArray(list) ? list : []);
    } catch (err) {
      if (isAbortError(err) || signal?.aborted || seq !== requestSeqRef.current) return;
      setError(getErrorMessage(err, "书籍列表加载失败，请稍后重试。"));
    } finally {
      if (!signal?.aborted && seq === requestSeqRef.current) {
        setLoading(false);
        setRefreshing(false);
      }
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => {
      controller.abort();
      requestSeqRef.current += 1;
    };
  }, [load, reloadKey]);

  const sorted = useMemo(
    () =>
      [...(books ?? [])].sort((a, b) => new Date(b.updated_at).getTime() - new Date(a.updated_at).getTime()),
    [books],
  );

  const filterCounts = useMemo(() => {
    const counts: Record<BookFilter, number> = { all: sorted.length, in_progress: 0, waiting: 0, completed: 0 };
    for (const book of sorted) {
      if (book.status === "waiting_approval") counts.waiting += 1;
      else if (book.status === "completed") counts.completed += 1;
      else if (IN_PROGRESS_STATUSES.includes(book.status)) counts.in_progress += 1;
    }
    return counts;
  }, [sorted]);

  const filtered = useMemo(() => {
    const normalized = query.trim().toLowerCase();
    return sorted.filter((book) => {
      if (!matchesFilter(book, filter)) return false;
      if (!normalized) return true;
      return [book.title, book.genre, book.synopsis, book.core_hook]
        .filter(Boolean)
        .some((text) => text.toLowerCase().includes(normalized));
    });
  }, [sorted, filter, query]);

  const hasActiveFilter = filter !== "all" || query.trim() !== "";
  const clearFilters = () => {
    setFilter("all");
    setQuery("");
  };

  return (
    <div className="page-stack">
      <PageHeader
        eyebrow="书架"
        title="书籍"
        description="每一本书的设定、规划、章节与发布进度，都在这里。"
        actions={
          <>
            <Button
              variant="secondary"
              icon={ArrowClockwise}
              loading={refreshing}
              busyLabel="正在刷新…"
              onClick={() => void load(undefined, true)}
              disabled={loading || refreshing}
            >
              刷新
            </Button>
            <Link to="/books/new" className="btn btn-primary btn-md">
              <Plus size={17} weight="bold" aria-hidden="true" />
              <span>新建书籍</span>
            </Link>
          </>
        }
      />

      {error && books ? (
        <Alert
          tone="danger"
          title="刷新书籍列表失败"
          action={
            <Button variant="secondary" size="sm" onClick={() => setReloadKey((key) => key + 1)}>
              重试
            </Button>
          }
        >
          <p>{error}</p>
        </Alert>
      ) : null}

      {loading && !books ? (
        <div className="card">
          <LoadingBlock label="正在翻阅书架" />
        </div>
      ) : error && !books ? (
        <div className="card card-pad">
          <ErrorState message={error} onRetry={() => setReloadKey((key) => key + 1)} title="书籍列表未能加载" />
        </div>
      ) : books && books.length === 0 ? (
        <div className="card card-pad-lg">
          <EmptyState
            icon={BookOpenText}
            title="书架还是空的"
            description="从书名、简介和核心设定开始。写好之后，可以先让模型给出分章规划，确认后再开始写作。"
            action={
              <Link to="/books/new" className="btn btn-primary btn-md">
                <Plus size={17} weight="bold" aria-hidden="true" />
                <span>新建第一本书</span>
              </Link>
            }
          />
        </div>
      ) : books ? (
        <>
          <div className="books-toolbar">
            <div className="filter-chips" role="group" aria-label="按状态筛选书籍">
              {FILTERS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  className={`filter-chip ${filter === item.key ? "is-active" : ""}`.trim()}
                  aria-pressed={filter === item.key}
                  onClick={() => setFilter(item.key)}
                >
                  {item.label}
                  <span className="filter-count">{filterCounts[item.key]}</span>
                </button>
              ))}
            </div>
            <div className="books-search">
              <label htmlFor="books-search-input" className="sr-only">
                搜索书名、题材或简介
              </label>
              <input
                id="books-search-input"
                className="input input-sm"
                type="search"
                placeholder="搜索书名、题材或简介"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
              {query ? (
                <button type="button" className="search-clear" aria-label="清空搜索关键词" onClick={() => setQuery("")}>
                  <X size={15} weight="bold" aria-hidden="true" />
                </button>
              ) : null}
            </div>
          </div>

          <p className="list-summary" role="status" aria-live="polite">
            {hasActiveFilter
              ? `在 ${sorted.length} 本书中找到 ${filtered.length} 本`
              : `共 ${sorted.length} 本书，按最近更新排列`}
          </p>

          {filtered.length === 0 ? (
            <div className="card card-pad-lg">
              <EmptyState
                icon={BookOpenText}
                title="没有找到符合条件的书籍"
                description="换一个关键词，或者清除筛选条件后再看看。"
                action={
                  <Button variant="secondary" onClick={clearFilters}>
                    清除筛选
                  </Button>
                }
              />
            </div>
          ) : (
            <ul className="books-grid">
              {filtered.map((book) => {
                const progress = resolveBookProgress(book);
                const status = bookStatusMeta(book.status);
                return (
                  <li key={book.id}>
                    <Link to={`/books/${book.id}`} className="book-card card">
                      <div className="book-card-top">
                        <BookCover title={book.title} bookId={book.id} size="md" />
                        <div className="book-card-info">
                          <div className="book-card-badges">
                            <Badge tone={status.tone}>{status.label}</Badge>
                            <Badge tone="neutral">{audienceLabel(book.audience)}</Badge>
                          </div>
                          <h2 className="book-card-title">{book.title}</h2>
                          <p className="book-card-genre">{book.genre || "未填写题材"}</p>
                          <p className="book-card-synopsis">{excerpt(book.synopsis) || "暂未填写简介。"}</p>
                        </div>
                      </div>
                      <div className="book-card-bottom">
                        <ProgressBar
                          value={progress.completed_chapters}
                          total={progress.total_chapters}
                          label={`《${book.title}》章节进度`}
                        />
                        <div className="book-card-meta">
                          <span>
                            已完成 {progress.completed_chapters} / {progress.total_chapters} 章 · 已发布 {progress.published_chapters} 章
                          </span>
                          <span>{formatDateTime(book.updated_at)}</span>
                        </div>
                        <span className="book-card-link-label">
                          查看书籍与章节
                          <ArrowRight size={15} weight="bold" aria-hidden="true" />
                        </span>
                      </div>
                    </Link>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      ) : null}
    </div>
  );
}
