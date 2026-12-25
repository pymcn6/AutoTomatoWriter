import { Link } from "react-router-dom";
import { ArrowLeft, Books } from "@phosphor-icons/react";

export default function NotFoundPage() {
  return (
    <main className="not-found-page" id="main-content">
      <div className="not-found-sheet">
        <div className="not-found-number" aria-hidden="true">
          <span>4</span>
          <span className="not-found-stamp">番</span>
          <span>4</span>
        </div>
        <p className="eyebrow">页面不存在</p>
        <h1>这一页还没写进大纲</h1>
        <p className="not-found-copy">
          你访问的地址不存在，或者页面已经被移动。可以回到工作台，也可以去书架继续写作。
        </p>
        <div className="not-found-actions">
          <Link to="/" className="btn btn-primary btn-md">
            <ArrowLeft size={17} weight="bold" aria-hidden="true" />
            <span>返回工作台</span>
          </Link>
          <Link to="/books" className="btn btn-secondary btn-md">
            <Books size={17} weight="bold" aria-hidden="true" />
            <span>查看书籍</span>
          </Link>
        </div>
        <p className="not-found-code">错误代码 404 · 页面未找到</p>
      </div>
    </main>
  );
}
