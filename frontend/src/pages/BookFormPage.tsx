import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, Check } from "@phosphor-icons/react";
import {
  api,
  getErrorMessage,
  isAbortError,
  isUnknownOutcome,
  type Audience,
  type BookDetail,
  type OptionItem,
  type SignPattern,
} from "../api";
import {
  Alert,
  Badge,
  Button,
  Card,
  ErrorState,
  Field,
  InlineLoader,
  LoadingBlock,
  PageHeader,
  useToast,
} from "../ui";
import {
  EMPTY_BOOK_FORM,
  bookToForm,
  buildBookPayload,
  countCharacters,
  validateBookForm,
  type BookFormErrors,
  type BookFormState,
} from "../utils";

type FanqieState = "checking" | "configured" | "unconfigured" | "error";

const FIELD_FOCUS_ORDER: Array<{ key: keyof BookFormState | "category"; id: string }> = [
  { key: "title", id: "book-title" },
  { key: "synopsis", id: "book-synopsis" },
  { key: "genre", id: "book-genre" },
  { key: "audience", id: "book-audience-male" },
  { key: "tone", id: "book-tone" },
  { key: "core_hook", id: "book-core-hook" },
  { key: "setting", id: "book-setting" },
  { key: "protagonist", id: "book-protagonist" },
  { key: "supporting", id: "book-supporting" },
  { key: "main_conflict", id: "book-main-conflict" },
  { key: "innovation", id: "book-innovation" },
  { key: "extra_notes", id: "book-extra-notes" },
  { key: "total_chapters", id: "book-total-chapters" },
  { key: "target_words_per_chapter", id: "book-target-words" },
  { key: "min_words_per_chapter", id: "book-min-words" },
  { key: "sign_pattern", id: "book-sign-pattern" },
  { key: "category", id: "book-category-id" },
  { key: "platform_protagonist_1", id: "book-protagonist-1" },
  { key: "platform_protagonist_2", id: "book-protagonist-2" },
];

function describedBy(id: string, error: string | undefined, hasHint: boolean): string | undefined {
  if (error) return `${id}-error`;
  return hasHint ? `${id}-hint` : undefined;
}

export default function BookFormPage() {
  const { id } = useParams<{ id: string }>();
  const isEdit = Boolean(id);
  const bookId = Number(id);
  const validId = !isEdit || (Number.isInteger(bookId) && bookId > 0);
  const navigate = useNavigate();
  const toast = useToast();

  const [form, setForm] = useState<BookFormState>(EMPTY_BOOK_FORM);
  const [errors, setErrors] = useState<BookFormErrors>({});
  const [loadedBook, setLoadedBook] = useState<BookDetail | null>(null);
  const [pageLoading, setPageLoading] = useState(isEdit);
  const [pageError, setPageError] = useState<string | null>(null);
  const [pageReloadKey, setPageReloadKey] = useState(0);
  const [saving, setSaving] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitUnknown, setSubmitUnknown] = useState(false);
  const [submitAttempted, setSubmitAttempted] = useState(false);

  const [fanqieState, setFanqieState] = useState<FanqieState>("checking");
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [optionsError, setOptionsError] = useState<string | null>(null);
  const [categories, setCategories] = useState<OptionItem[]>([]);
  const [labels, setLabels] = useState<OptionItem[]>([]);
  const [manualCategory, setManualCategory] = useState(false);

  const submitErrorRef = useRef<HTMLDivElement>(null);
  const audience: Audience = form.audience;

  // 编辑模式：读取书籍原始数据。
  useEffect(() => {
    if (!isEdit) {
      setPageLoading(false);
      setPageError(null);
      return;
    }
    if (!validId) {
      setPageLoading(false);
      setPageError("书籍编号无效，无法打开编辑页面。");
      return;
    }
    const controller = new AbortController();
    setPageLoading(true);
    setPageError(null);
    api
      .getBook(bookId, controller.signal)
      .then((book) => {
        if (controller.signal.aborted) return;
        setLoadedBook(book);
        setForm(bookToForm(book));
        setErrors({});
      })
      .catch((error) => {
        if (isAbortError(error) || controller.signal.aborted) return;
        setPageError(getErrorMessage(error, "未能读取书籍信息，请稍后重试。"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setPageLoading(false);
      });
    return () => controller.abort();
  }, [isEdit, validId, bookId, pageReloadKey]);

  // 番茄账号是否已配置，决定是否读取平台分类与标签。
  useEffect(() => {
    const controller = new AbortController();
    api
      .getFanqieStatus(controller.signal)
      .then((status) => {
        if (controller.signal.aborted) return;
        setFanqieState(status.configured ? "configured" : "unconfigured");
      })
      .catch((error) => {
        if (isAbortError(error) || controller.signal.aborted) return;
        setFanqieState("error");
      });
    return () => controller.abort();
  }, []);

  // 按频向读取平台分类与标签；只有账号已配置时才请求。
  useEffect(() => {
    if (fanqieState !== "configured") {
      setCategories([]);
      setLabels([]);
      setOptionsError(null);
      setOptionsLoading(false);
      return;
    }
    const controller = new AbortController();
    setOptionsLoading(true);
    setOptionsError(null);
    Promise.all([api.getFanqieCategories(audience, controller.signal), api.getFanqieLabels(audience, controller.signal)])
      .then(([categoryList, labelList]) => {
        if (controller.signal.aborted) return;
        setCategories(Array.isArray(categoryList) ? categoryList.map((item) => ({ id: String(item.id), name: item.name })) : []);
        const fetchedLabels: OptionItem[] = Array.isArray(labelList)
          ? labelList.map((item) => ({
              ...item,
              id: String(item.id),
              name: String(item.name ?? ""),
            }))
          : [];
        setLabels(fetchedLabels);
        // 旧数据只保存了 id/name；读到最新目录后补回分组，便于按平台上限校验。
        const catalogById = new Map(fetchedLabels.map((item) => [String(item.id), item]));
        setForm((previous) => ({
          ...previous,
          platform_labels: previous.platform_labels.map((item) => {
            const catalogItem = catalogById.get(String(item.id));
            return catalogItem
              ? {
                  ...item,
                  group_id: catalogItem.group_id ?? item.group_id,
                  group_name: catalogItem.group_name ?? item.group_name,
                }
              : item;
          }),
        }));
      })
      .catch((error) => {
        if (isAbortError(error) || controller.signal.aborted) return;
        setCategories([]);
        setLabels([]);
        setOptionsError(getErrorMessage(error, "分类与标签加载失败，可以手动填写分类 ID 与名称。"));
      })
      .finally(() => {
        if (!controller.signal.aborted) setOptionsLoading(false);
      });
    return () => controller.abort();
  }, [fanqieState, audience]);

  const update = useCallback(<K extends keyof BookFormState>(key: K, value: BookFormState[K]) => {
    setForm((previous) => ({ ...previous, [key]: value }));
    setErrors((previous) => (previous[key] ? { ...previous, [key]: undefined } : previous));
    setSubmitError(null);
  }, []);

  const clearErrorKey = (key: keyof BookFormErrors) => {
    setErrors((previous) => (previous[key] ? { ...previous, [key]: undefined } : previous));
  };

  const handleAudienceChange = (next: Audience) => {
    if (next === form.audience) return;
    setForm((previous) => ({
      ...previous,
      audience: next,
      platform_category_id: "",
      platform_category_name: "",
      platform_labels: [],
    }));
    setErrors((previous) => ({ ...previous, audience: undefined, category: undefined }));
    setSubmitError(null);
  };

  const updateManualCategory = (field: "platform_category_id" | "platform_category_name", value: string) => {
    update(field, value);
    clearErrorKey("category");
  };

  const toggleLabel = (label: OptionItem) => {
    const exists = form.platform_labels.some((item) => String(item.id) === String(label.id));
    if (!exists && typeof label.max_count === "number" && label.group_id) {
      const used = form.platform_labels.filter((item) => {
        const catalogItem = labels.find((option) => String(option.id) === String(item.id));
        return String(catalogItem?.group_id ?? item.group_id ?? "") === String(label.group_id);
      }).length;
      if (used >= label.max_count) {
        setErrors((previous) => ({
          ...previous,
          platform_labels: `「${label.group_name || "未命名分组"}」最多选择 ${label.max_count} 个，请先取消一个已选标签。`,
        }));
        return;
      }
    }
    setForm((previous) => {
      const alreadySelected = previous.platform_labels.some((item) => String(item.id) === String(label.id));
      return {
        ...previous,
        platform_labels: alreadySelected
          ? previous.platform_labels.filter((item) => String(item.id) !== String(label.id))
          : [
              ...previous.platform_labels,
              {
                id: String(label.id),
                name: label.name,
                ...(label.group_id ? { group_id: label.group_id } : {}),
                ...(label.group_name ? { group_name: label.group_name } : {}),
              },
            ],
      };
    });
    setErrors((previous) => ({ ...previous, platform_labels: undefined }));
    setSubmitError(null);
  };

  const titleCount = countCharacters(form.title);
  const synopsisCount = countCharacters(form.synopsis);
  const titleOver = titleCount > 15;
  const synopsisStatus = synopsisCount > 500 ? "is-over" : submitAttempted && (synopsisCount < 50 || synopsisCount > 500) ? "is-over" : "";

  const optionsReady = fanqieState === "configured" && !optionsLoading && !optionsError;
  const showManualCategory = manualCategory || !optionsReady || categories.length === 0;
  const categoryOptions = useMemo(() => {
    const base = [...categories];
    if (form.platform_category_id && !base.some((item) => String(item.id) === String(form.platform_category_id))) {
      base.unshift({
        id: String(form.platform_category_id),
        name: `${form.platform_category_name || `已保存分类（${form.platform_category_id}）`}（已失效，请重新选择）`,
      });
    }
    return base;
  }, [categories, form.platform_category_id, form.platform_category_name]);

  const labelChoices = useMemo(() => {
    const base = [...labels];
    for (const selected of form.platform_labels) {
      if (!base.some((item) => String(item.id) === String(selected.id))) base.push(selected);
    }
    return base;
  }, [labels, form.platform_labels]);

  const selectedLabelIds = useMemo(
    () => new Set(form.platform_labels.map((item) => String(item.id))),
    [form.platform_labels],
  );

  const labelUsages = useMemo(() => {
    const usage = new Map<string, number>();
    for (const label of form.platform_labels) {
      const catalogItem = labels.find((item) => String(item.id) === String(label.id));
      const groupId = String(catalogItem?.group_id ?? label.group_id ?? "");
      if (groupId) usage.set(groupId, (usage.get(groupId) ?? 0) + 1);
    }
    return usage;
  }, [form.platform_labels, labels]);

  const labelGroups = useMemo(() => {
    const groups = new Map<string, { id: string; name: string; max?: number; required: boolean; items: OptionItem[] }>();
    for (const label of labelChoices) {
      const id = String(label.group_id ?? label.group_name ?? "");
      const current = groups.get(id) ?? {
        id,
        name: label.group_name || "其他标签",
        max: label.max_count,
        required: Boolean(label.required),
        items: [],
      };
      current.items.push(label);
      groups.set(id, current);
    }
    return Array.from(groups.values());
  }, [labelChoices]);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (saving) return;
    setSubmitAttempted(true);
    setSubmitError(null);
    setSubmitUnknown(false);
    const nextErrors = validateBookForm(form, labels, categories, optionsReady);
    setErrors(nextErrors);
    const firstError = FIELD_FOCUS_ORDER.find((item) => nextErrors[item.key]);
    if (firstError) {
      window.requestAnimationFrame(() => {
        const element = document.getElementById(firstError.id);
        if (element) {
          element.focus({ preventScroll: true });
          element.scrollIntoView({ behavior: "smooth", block: "center" });
        }
      });
      return;
    }

    setSaving(true);
    try {
      const payload = buildBookPayload(form);
      if (isEdit) {
        await api.updateBook(bookId, payload);
        toast.success("书籍信息已更新。");
        navigate(`/books/${bookId}`, { replace: true });
      } else {
        const created = await api.createBook(payload);
        toast.success("书籍已创建，可以启动规划任务了。");
        navigate(`/books/${created.id}`, { replace: true });
      }
    } catch (error) {
      setSubmitError(getErrorMessage(error, "保存失败，请稍后重试。"));
      setSubmitUnknown(isUnknownOutcome(error));
      window.requestAnimationFrame(() => {
        submitErrorRef.current?.scrollIntoView({ behavior: "smooth", block: "center" });
      });
    } finally {
      setSaving(false);
    }
  };

  const errorCount = Object.values(errors).filter(Boolean).length;

  if (isEdit && pageLoading) {
    return (
      <div className="page-stack">
        <PageHeader eyebrow="编辑书籍" title="正在读取书籍" description="马上就好。" />
        <Card>
          <LoadingBlock label="正在读取书籍设定" />
        </Card>
      </div>
    );
  }

  if (isEdit && pageError) {
    return (
      <div className="page-stack">
        <Link to="/books" className="text-link back-link">
          <ArrowLeft size={16} weight="bold" aria-hidden="true" />
          返回书籍列表
        </Link>
        <Card className="card-pad">
          <ErrorState
            title="未能加载书籍"
            message={pageError}
            onRetry={validId ? () => setPageReloadKey((key) => key + 1) : undefined}
          />
        </Card>
      </div>
    );
  }

  return (
    <div className="page-stack book-form-page">
      <Link to={isEdit ? `/books/${bookId}` : "/books"} className="text-link back-link">
        <ArrowLeft size={16} weight="bold" aria-hidden="true" />
        {isEdit ? "返回书籍详情" : "返回书籍列表"}
      </Link>

      <PageHeader
        eyebrow={isEdit ? "编辑书籍" : "新建书籍"}
        title={isEdit ? `编辑《${loadedBook?.title || form.title || "未命名"}》` : "为一本新书写下起点"}
        description={
          isEdit
            ? "修改设定、篇幅或平台信息。若任务正在运行，请先确认后端是否允许修改。"
            : "先写清楚故事是什么、要写多长、怎样发布。保存后可以启动规划任务，再逐章写作。"
        }
        actions={
          isEdit && loadedBook ? (
            <Badge tone="neutral">当前状态：{loadedBook.status === "draft" ? "待规划" : loadedBook.status}</Badge>
          ) : undefined
        }
      />

      <form className="book-form" onSubmit={handleSubmit} noValidate>
        {/* 01 基本信息 */}
        <Card className="form-section">
          <div className="form-section-head">
            <span className="section-index" aria-hidden="true">01</span>
            <div>
              <h2>基本信息</h2>
              <p>读者在书架上最先看到的内容。书名简洁，简介具体。</p>
            </div>
          </div>
          <div className="form-section-body">
            <div className="form-grid-2">
              <Field
                label="书名"
                htmlFor="book-title"
                required
                error={errors.title}
                counter={
                  <span className={titleOver ? "counter-over" : titleCount >= 2 ? "counter-ok" : ""}>
                    {titleCount} / 15
                  </span>
                }
                hint="2–15 个字符，建议简洁、有辨识度。"
              >
                <input
                  id="book-title"
                  className="input"
                  type="text"
                  value={form.title}
                  onChange={(event) => update("title", event.target.value)}
                  placeholder="例如：我在旧书店修复时间"
                  aria-invalid={Boolean(errors.title) || undefined}
                  aria-describedby={describedBy("book-title", errors.title, true)}
                  autoComplete="off"
                />
              </Field>

              <Field label="题材类型" htmlFor="book-genre" required error={errors.genre} hint="例如：都市异闻、古代言情、科幻悬疑；最多 120 个字符。">
                <input
                  id="book-genre"
                  className="input"
                  type="text"
                  value={form.genre}
                  onChange={(event) => update("genre", event.target.value)}
                  placeholder="填写题材或细分类型"
                  aria-invalid={Boolean(errors.genre) || undefined}
                  aria-describedby={describedBy("book-genre", errors.genre, true)}
                  autoComplete="off"
                />
              </Field>
            </div>

            <Field
              label="作品简介"
              htmlFor="book-synopsis"
              required
              error={errors.synopsis}
              counter={<span className={synopsisStatus}>{synopsisCount} / 500</span>}
              hint="50–500 个字符。写清主角是谁、遇到什么冲突、故事有什么看点。"
            >
              <textarea
                id="book-synopsis"
                className="textarea"
                rows={6}
                value={form.synopsis}
                onChange={(event) => update("synopsis", event.target.value)}
                placeholder="用一段完整的简介，让读者和写作模型都明白这本书要讲什么。"
                aria-invalid={Boolean(errors.synopsis) || undefined}
                aria-describedby={describedBy("book-synopsis", errors.synopsis, true)}
              />
            </Field>

            <div className="form-grid-2">
              <Field
                label="读者频向"
                htmlFor="book-audience-male"
                required
                error={errors.audience}
                hint={form.audience === "female" ? "当前为女频，平台分类与标签按女频读取。" : "当前为男频，平台分类与标签按男频读取。"}
              >
                <div className="radio-group" role="radiogroup" aria-label="读者频向">
                  {([
                    { value: "male" as const, label: "男频", id: "book-audience-male" },
                    { value: "female" as const, label: "女频", id: "book-audience-female" },
                  ]).map((option) => (
                    <label
                      key={option.value}
                      className={`radio-card ${form.audience === option.value ? "is-selected" : ""}`.trim()}
                      htmlFor={option.id}
                    >
                      <input
                        id={option.id}
                        type="radio"
                        name="audience"
                        value={option.value}
                        checked={form.audience === option.value}
                        onChange={() => handleAudienceChange(option.value)}
                      />
                      <span>{option.label}</span>
                    </label>
                  ))}
                </div>
                <p className="field-mini-note">切换频向会清空已选平台分类与标签，切换后请重新选择。</p>
              </Field>

              <Field label="作品基调" htmlFor="book-tone" required error={errors.tone} hint="例如：克制、温暖、带一点悬疑；或：明快、热血、节奏紧凑。最多 2000 个字符。">
                <input
                  id="book-tone"
                  className="input"
                  type="text"
                  value={form.tone}
                  onChange={(event) => update("tone", event.target.value)}
                  placeholder="用几个词描述整体气质"
                  aria-invalid={Boolean(errors.tone) || undefined}
                  aria-describedby={describedBy("book-tone", errors.tone, true)}
                  autoComplete="off"
                />
              </Field>
            </div>
          </div>
        </Card>

        {/* 02 故事核心 */}
        <Card className="form-section">
          <div className="form-section-head">
            <span className="section-index" aria-hidden="true">02</span>
            <div>
              <h2>故事核心</h2>
              <p>这些内容会进入规划提示词，越具体，分章大纲和正文越稳定。</p>
            </div>
          </div>
          <div className="form-section-body">
            <Field
              label="核心钩子"
              htmlFor="book-core-hook"
              required
              error={errors.core_hook}
              hint="用一两句话写清：读者为什么想继续读下去？最多 2000 个字符。"
            >
              <textarea
                id="book-core-hook"
                className="textarea"
                rows={3}
                value={form.core_hook}
                onChange={(event) => update("core_hook", event.target.value)}
                placeholder="例如：主角只能修复旧物，却无法修复自己错过的那一天。"
                aria-invalid={Boolean(errors.core_hook) || undefined}
                aria-describedby={describedBy("book-core-hook", errors.core_hook, true)}
              />
            </Field>

            <div className="form-grid-2">
              <Field label="世界观与背景" htmlFor="book-setting" required error={errors.setting} hint="时代、地点、社会规则，或幻想设定的边界。最多 4000 个字符。">
                <textarea
                  id="book-setting"
                  className="textarea"
                  rows={4}
                  value={form.setting}
                  onChange={(event) => update("setting", event.target.value)}
                  placeholder="故事发生在怎样的世界？"
                  aria-invalid={Boolean(errors.setting) || undefined}
                  aria-describedby={describedBy("book-setting", errors.setting, true)}
                />
              </Field>

              <Field label="主角设定" htmlFor="book-protagonist" required error={errors.protagonist} hint="身份、性格、能力、弱点，以及最想要的东西。最多 4000 个字符。">
                <textarea
                  id="book-protagonist"
                  className="textarea"
                  rows={4}
                  value={form.protagonist}
                  onChange={(event) => update("protagonist", event.target.value)}
                  placeholder="主角是谁？他或她最在意什么？"
                  aria-invalid={Boolean(errors.protagonist) || undefined}
                  aria-describedby={describedBy("book-protagonist", errors.protagonist, true)}
                />
              </Field>

              <Field label="重要配角" htmlFor="book-supporting" required error={errors.supporting} hint="至少写出一位关键配角，以及他与主角的关系。最多 4000 个字符。">
                <textarea
                  id="book-supporting"
                  className="textarea"
                  rows={4}
                  value={form.supporting}
                  onChange={(event) => update("supporting", event.target.value)}
                  placeholder="谁会和主角同行、对抗，或改变主角的选择？"
                  aria-invalid={Boolean(errors.supporting) || undefined}
                  aria-describedby={describedBy("book-supporting", errors.supporting, true)}
                />
              </Field>

              <Field label="核心冲突" htmlFor="book-main-conflict" required error={errors.main_conflict} hint="主线要解决的核心矛盾，以及阻碍来自哪里。最多 4000 个字符。">
                <textarea
                  id="book-main-conflict"
                  className="textarea"
                  rows={4}
                  value={form.main_conflict}
                  onChange={(event) => update("main_conflict", event.target.value)}
                  placeholder="主角想要什么？谁或什么在阻止他？"
                  aria-invalid={Boolean(errors.main_conflict) || undefined}
                  aria-describedby={describedBy("book-main-conflict", errors.main_conflict, true)}
                />
              </Field>
            </div>

            <Field label="创新点" htmlFor="book-innovation" required error={errors.innovation} hint="与同类作品相比，最有辨识度的设定、结构或写法是什么？最多 2000 个字符。">
              <textarea
                id="book-innovation"
                className="textarea"
                rows={3}
                value={form.innovation}
                onChange={(event) => update("innovation", event.target.value)}
                placeholder="这本书不一样的地方在哪里？"
                aria-invalid={Boolean(errors.innovation) || undefined}
                aria-describedby={describedBy("book-innovation", errors.innovation, true)}
              />
            </Field>

            <Field label="补充说明" htmlFor="book-extra-notes" error={errors.extra_notes} hint="选填：禁忌、必须出现的情节、称呼习惯或其他注意事项。最多 8000 个字符。">
              <textarea
                id="book-extra-notes"
                className="textarea"
                rows={3}
                value={form.extra_notes}
                onChange={(event) => update("extra_notes", event.target.value)}
                placeholder="还有哪些希望写作模型始终记住的事？"
                aria-invalid={Boolean(errors.extra_notes) || undefined}
                aria-describedby={describedBy("book-extra-notes", errors.extra_notes, true)}
              />
            </Field>
          </div>
        </Card>

        {/* 03 篇幅与发布 */}
        <Card className="form-section">
          <div className="form-section-head">
            <span className="section-index" aria-hidden="true">03</span>
            <div>
              <h2>篇幅与发布</h2>
              <p>决定要写多少章、每章多长，以及规划完成后如何推进。</p>
            </div>
          </div>
          <div className="form-section-body">
            <div className="form-grid-3">
              <Field label="总章节数" htmlFor="book-total-chapters" required error={errors.total_chapters} hint="填写正整数，按作品实际篇幅规划。">
                <input
                  id="book-total-chapters"
                  className="input input-number"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={1}
                  value={form.total_chapters}
                  onChange={(event) => update("total_chapters", event.target.value)}
                  aria-invalid={Boolean(errors.total_chapters) || undefined}
                  aria-describedby={describedBy("book-total-chapters", errors.total_chapters, true)}
                />
              </Field>

              <Field label="每章目标字数" htmlFor="book-target-words" required error={errors.target_words_per_chapter} hint="填写正整数，按章节需要设定目标。">
                <input
                  id="book-target-words"
                  className="input input-number"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={100}
                  value={form.target_words_per_chapter}
                  onChange={(event) => update("target_words_per_chapter", event.target.value)}
                  aria-invalid={Boolean(errors.target_words_per_chapter) || undefined}
                  aria-describedby={describedBy("book-target-words", errors.target_words_per_chapter, true)}
                />
              </Field>

              <Field label="每章最低字数" htmlFor="book-min-words" required error={errors.min_words_per_chapter} hint="0 表示自动校验；手动设置时不能高于每章目标字数。">
                <input
                  id="book-min-words"
                  className="input input-number"
                  type="number"
                  inputMode="numeric"
                  min={0}
                  step={100}
                  value={form.min_words_per_chapter}
                  onChange={(event) => update("min_words_per_chapter", event.target.value)}
                  aria-invalid={Boolean(errors.min_words_per_chapter) || undefined}
                  aria-describedby={describedBy("book-min-words", errors.min_words_per_chapter, true)}
                />
              </Field>
            </div>

            <div className="form-grid-2 form-grid-align-start">
              <Field label="签约方式" htmlFor="book-sign-pattern" required error={errors.sign_pattern}>
                <select
                  id="book-sign-pattern"
                  className="select"
                  value={form.sign_pattern}
                  onChange={(event) => update("sign_pattern", event.target.value as SignPattern)}
                  aria-invalid={Boolean(errors.sign_pattern) || undefined}
                  aria-describedby={errors.sign_pattern ? "book-sign-pattern-error" : undefined}
                >
                  <option value="1">完结作品（1）</option>
                  <option value="0">连载作品（0）</option>
                </select>
              </Field>

              <div className="check-group">
                <label className="check-row" htmlFor="book-auto-publish">
                  <input
                    id="book-auto-publish"
                    type="checkbox"
                    checked={form.auto_publish}
                    onChange={(event) => update("auto_publish", event.target.checked)}
                  />
                  <span className="check-box" aria-hidden="true"><Check size={13} weight="bold" /></span>
                  <span className="check-copy">
                    <span className="check-label">自动发布章节</span>
                    <span className="check-description">章节完成写作后，自动加入发布队列。发布前请确认作品状态、签约方式与平台要求。</span>
                  </span>
                </label>
                <label className="check-row" htmlFor="book-pause-after-planning">
                  <input
                    id="book-pause-after-planning"
                    type="checkbox"
                    checked={form.pause_after_planning}
                    onChange={(event) => update("pause_after_planning", event.target.checked)}
                  />
                  <span className="check-box" aria-hidden="true"><Check size={13} weight="bold" /></span>
                  <span className="check-copy">
                    <span className="check-label">规划完成后暂停</span>
                    <span className="check-description">开启后，规划完成时任务会停下，等你查看并确认规划后再继续写作；关闭则规划完成后继续推进。</span>
                  </span>
                </label>
              </div>
            </div>

            <Alert tone="info" title="关于完结与连载签约">
              签约方式会提交给番茄平台，并影响平台的授权范围。请按作品计划如实选择「完结作品（1）」或「连载作品（0）」，并确认所选方式与你的授权预期一致。
            </Alert>
          </div>
        </Card>

        {/* 04 平台信息 */}
        <Card className="form-section">
          <div className="form-section-head">
            <span className="section-index" aria-hidden="true">04</span>
            <div>
              <h2>平台信息</h2>
              <p>发布到番茄平台时使用的分类、标签与主角名。未配置账号时可以先跳过，发布前再补全。</p>
            </div>
          </div>
          <div className="form-section-body">
            {fanqieState === "unconfigured" ? (
              <Alert tone="neutral" title="番茄账号尚未配置">
                暂时无法读取平台分类与标签，可以先手动填写分类 ID 与分类名称；标签待配置账号后再选择。
              </Alert>
            ) : fanqieState === "error" ? (
              <Alert tone="warning" title="未能确认番茄账号状态">
                平台分类与标签列表暂不可用，可以在下方手动填写分类 ID 与分类名称，稍后在编辑页补全。
              </Alert>
            ) : null}

            <div className="form-grid-2">
              <Field
                label="平台分类"
                htmlFor={showManualCategory ? "book-category-id" : "book-category-select"}
                error={errors.category}
                hint={
                  showManualCategory
                    ? fanqieState === "configured" && !optionsError
                      ? "填写番茄平台使用的分类 ID 与分类名称，两项需同时填写或同时留空。"
                      : "分类为选填；手动填写时，分类 ID 与分类名称需同时填写或同时留空。"
                    : "按当前读者频向读取，单选；也可改为手动填写。"
                }
              >
                {showManualCategory ? (
                  <div className="manual-category">
                    <div className="manual-category-fields">
                      <div>
                        <label className="sub-label" htmlFor="book-category-id">分类 ID</label>
                        <input
                          id="book-category-id"
                          className="input"
                          type="text"
                          inputMode="numeric"
                          value={form.platform_category_id}
                          onChange={(event) => updateManualCategory("platform_category_id", event.target.value)}
                          placeholder="例如：1234"
                          aria-invalid={Boolean(errors.category) || undefined}
                          aria-describedby={errors.category ? "book-category-id-error" : undefined}
                          autoComplete="off"
                        />
                      </div>
                      <div>
                        <label className="sub-label" htmlFor="book-category-name">分类名称</label>
                        <input
                          id="book-category-name"
                          className="input"
                          type="text"
                          value={form.platform_category_name}
                          onChange={(event) => updateManualCategory("platform_category_name", event.target.value)}
                          placeholder="例如：都市生活"
                          aria-invalid={Boolean(errors.category) || undefined}
                          aria-describedby={errors.category ? "book-category-id-error" : undefined}
                          autoComplete="off"
                        />
                      </div>
                    </div>
                    {optionsReady && categories.length > 0 ? (
                      <button
                        type="button"
                        className="text-link link-button"
                        onClick={() => {
                          setManualCategory(false);
                          clearErrorKey("category");
                        }}
                      >
                        <ArrowRight size={15} weight="bold" aria-hidden="true" />
                        改从平台列表选择
                      </button>
                    ) : null}
                  </div>
                ) : (
                  <div className="category-select-wrap">
                    {optionsLoading ? (
                      <p className="inline-status"><InlineLoader /> 正在读取当前频向的平台分类…</p>
                    ) : (
                      <select
                        id="book-category-select"
                        className="select"
                        value={form.platform_category_id}
                        onChange={(event) => {
                          const value = event.target.value;
                          const chosen = categoryOptions.find((item) => String(item.id) === value);
                          setForm((previous) => ({
                            ...previous,
                            platform_category_id: chosen ? String(chosen.id) : "",
                            platform_category_name: chosen ? chosen.name : "",
                          }));
                          setErrors((previous) => ({ ...previous, category: undefined }));
                          setSubmitError(null);
                        }}
                        aria-describedby="book-category-select-hint"
                      >
                        <option value="">暂不选择分类</option>
                        {categoryOptions.map((item) => (
                          <option key={String(item.id)} value={String(item.id)}>
                            {item.name}（ID：{item.id}）
                          </option>
                        ))}
                      </select>
                    )}
                    {!optionsLoading && categories.length > 0 ? (
                      <button
                        type="button"
                        className="text-link link-button"
                        onClick={() => setManualCategory(true)}
                      >
                        无法选择？手动填写分类 ID 与名称
                      </button>
                    ) : null}
                  </div>
                )}
              </Field>

              <div className="field">
                <div className="field-label-row">
                  <span className="field-label">平台标签（可多选）</span>
                  {form.platform_labels.length > 0 ? (
                    <span className="field-counter">已选 {form.platform_labels.length} 个</span>
                  ) : null}
                </div>

                {fanqieState === "checking" ? (
                  <p className="inline-status"><InlineLoader /> 正在确认番茄账号状态…</p>
                ) : fanqieState === "configured" && optionsLoading ? (
                  <p className="inline-status"><InlineLoader /> 正在读取平台标签…</p>
                ) : optionsError ? (
                  <p className="field-hint">平台标签读取失败，已保存的标签会保留，可稍后再选。</p>
                ) : fanqieState === "unconfigured" ? (
                  <p className="field-hint">配置番茄账号后，可在此多选当前频向的平台标签。</p>
                ) : !optionsLoading && labels.length === 0 && form.platform_labels.length === 0 ? (
                  <p className="field-hint">当前账号没有读取到当前频向的可选标签，可以先留空。</p>
                ) : null}

                {labelChoices.length > 0 && !optionsLoading && fanqieState !== "checking" ? (
                  <div className="label-options" role="group" aria-label="平台标签多选">
                    {labelGroups.map((group) => {
                      const used = labelUsages.get(group.id) ?? 0;
                      const atLimit = typeof group.max === "number" && used >= group.max;
                      return (
                        <section key={group.id || "other"} className="label-group" aria-label={`${group.name}标签`}>
                          <div className="label-group-head">
                            <span>{group.name}{group.required ? "（必选）" : ""}</span>
                            <span>{typeof group.max === "number" ? `已选 ${used} / ${group.max}` : `已选 ${used} 个`}</span>
                          </div>
                          <div className="label-group-items">
                            {group.items.map((label) => {
                              const selected = selectedLabelIds.has(String(label.id));
                              const disabled = !selected && atLimit;
                              return (
                                <button
                                  key={String(label.id)}
                                  type="button"
                                  className={`label-option ${selected ? "is-selected" : ""}`.trim()}
                                  aria-pressed={selected}
                                  aria-label={`${group.name}：${label.name}${selected ? "（已选）" : ""}`}
                                  title={disabled ? `「${group.name}」最多可选 ${group.max} 个，请先取消一个` : undefined}
                                  disabled={disabled}
                                  onClick={() => toggleLabel(label)}
                                >
                                  {selected ? <Check size={14} weight="bold" aria-hidden="true" /> : null}
                                  <span>{label.name}</span>
                                </button>
                              );
                            })}
                          </div>
                        </section>
                      );
                    })}
                  </div>
                ) : null}
                {fanqieState === "configured" && optionsReady && labels.length > 0 ? (
                  <p className="field-hint">
                    标签来自番茄平台接口，每组都有平台规定的选择上限；达到上限后需先取消已选标签。修改频向后已选标签会清空，请重新选择。
                    {form.platform_labels.length > 0 ? ` 当前已选：${form.platform_labels.map((item) => item.name).join("、")}。` : ""}
                  </p>
                ) : null}
                {errors.platform_labels ? (
                  <p className="field-error" role="alert">{errors.platform_labels}</p>
                ) : null}
              </div>
            </div>

            <div className="form-grid-2">
              <Field label="主角姓名 1" htmlFor="book-protagonist-1" error={errors.platform_protagonist_1} hint="选填，用于平台发布时填写主角信息；最多 5 个字符。">
                <input
                  id="book-protagonist-1"
                  className="input"
                  type="text"
                  value={form.platform_protagonist_1}
                  onChange={(event) => update("platform_protagonist_1", event.target.value)}
                  placeholder="第一位主角的姓名"
                  aria-invalid={Boolean(errors.platform_protagonist_1) || undefined}
                  aria-describedby={describedBy("book-protagonist-1", errors.platform_protagonist_1, true)}
                  autoComplete="off"
                />
              </Field>
              <Field label="主角姓名 2" htmlFor="book-protagonist-2" error={errors.platform_protagonist_2} hint="选填，没有第二位主角可以留空；最多 5 个字符。">
                <input
                  id="book-protagonist-2"
                  className="input"
                  type="text"
                  value={form.platform_protagonist_2}
                  onChange={(event) => update("platform_protagonist_2", event.target.value)}
                  placeholder="第二位主角的姓名"
                  aria-invalid={Boolean(errors.platform_protagonist_2) || undefined}
                  aria-describedby={describedBy("book-protagonist-2", errors.platform_protagonist_2, true)}
                  autoComplete="off"
                />
              </Field>
            </div>
          </div>
        </Card>

        <div className="form-submit-area" ref={submitErrorRef}>
          {submitError ? (
            <Alert
              tone="danger"
              title={
                submitUnknown
                  ? isEdit
                    ? "保存结果未确认"
                    : "创建结果未确认"
                  : isEdit
                    ? "未能保存修改"
                    : "未能创建书籍"
              }
            >
              <p>{submitError}</p>
              {submitUnknown ? (
                <p className="alert-note">请先返回书籍列表确认内容是否已经保存或创建，不要重复提交；需要重试前请先核对最新数据。</p>
              ) : null}
            </Alert>
          ) : null}
          {submitAttempted && errorCount > 0 ? (
            <Alert tone="warning" title={`还有 ${errorCount} 项需要调整`}>
              请检查上方标注的内容。已定位到第一项，修改后再保存。
            </Alert>
          ) : null}
          <div className="form-submit-bar card">
            <p className="form-submit-note">
              {isEdit ? "保存后会立即更新书籍设定。" : "保存后书籍状态为「待规划」，你可以在详情页启动写作任务。"}
            </p>
            <div className="form-submit-actions">
              <Link to={isEdit ? `/books/${bookId}` : "/books"} className="btn btn-ghost btn-md">
                取消
              </Link>
              <Button type="submit" variant="primary" loading={saving} busyLabel="正在保存…">
                {isEdit ? "保存修改" : "创建书籍"}
              </Button>
            </div>
          </div>
        </div>
      </form>
    </div>
  );
}
