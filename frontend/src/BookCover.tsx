function hashTitle(value: string): number {
  let hash = 0;
  for (let index = 0; index < value.length; index += 1) {
    hash = (hash * 31 + value.charCodeAt(index)) >>> 0;
  }
  return hash;
}

/**
 * 完全由标题生成的字体封面：不依赖外部图片，配色全部来自设计令牌。
 */
export default function BookCover({
  title,
  bookId,
  size = "md",
  className = "",
}: {
  title: string;
  bookId?: number;
  size?: "xs" | "sm" | "md" | "lg";
  className?: string;
}) {
  const variant = (hashTitle(title) + (bookId ?? 0)) % 6;
  const cleanTitle = title.trim() || "未命名作品";
  return (
    <div
      className={`book-cover cover-tone-${variant} cover-${size} ${className}`.trim()}
      role="img"
      aria-label={`《${cleanTitle}》封面`}
    >
      <div className="cover-frame" aria-hidden="true" />
      <span className="cover-sun" aria-hidden="true" />
      <span className="cover-kicker" aria-hidden="true">番茄写作台</span>
      <span className="cover-title" aria-hidden="true">{cleanTitle}</span>
      <span className="cover-foot" aria-hidden="true">
        <span className="cover-rule" />
        <span>长篇</span>
      </span>
    </div>
  );
}
