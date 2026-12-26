# 番茄写作台 · 前端

面向中文网络小说作者的写作与发布工作台。使用 React 18、TypeScript、Vite 与 React Router，图标来自 Phosphor Icons，界面样式全部为本地 CSS 设计令牌，不加载外部字体、图片或脚本。

## 开发与构建

```powershell
pnpm install
pnpm dev        # http://127.0.0.1:5173，/api 代理到 http://127.0.0.1:8000
pnpm typecheck  # tsc --noEmit
pnpm build      # 类型检查并输出生产包到 dist/
pnpm preview    # http://127.0.0.1:4173
```

- 开发代理目标可通过环境变量 `VITE_API_PROXY_TARGET` 修改。
- 生产环境由同源后端托管 `dist/`，接口均使用相对路径 `/api`，并携带 Cookie 与 `X-Requested-With: AutoTomatoWriter`。
- 访问码只保存在服务端签发的 HttpOnly Cookie 中，前端不写入本地存储；本地仅保存主题偏好。

## 页面

| 路径 | 说明 |
| --- | --- |
| `/login` | 访问码登录；首次登录且需要改密时强制跳转 `/change-code` |
| `/` | 工作台：配置清单、创作概况、进行中任务、最近书籍、快捷入口 |
| `/books`、`/books/new`、`/books/:id`、`/books/:id/edit` | 书架、新建与编辑设定、书籍详情（规划、章节阅读、发布） |
| `/jobs`、`/jobs/:id` | 写作任务列表、进度与事件时间线 |
| `/models` | 模型接口管理与角色路由 |
| `/fanqie` | 番茄账号 Cookie 登录、探测与探测记录 |
| `/rules` | 规则版本、来源、检查状态与当前 JSON |
| `/settings` | 修改访问码、主题、退出登录、服务状态 |

未匹配路径显示 404。本站会话失效（错误码 `UNAUTHORIZED`）时由统一请求层跳转登录页；番茄账号失效（`FANQIE_AUTH`）只在番茄页面显示，不会退出本站会话。

## 目录

- `src/api.ts`：按接口契约封装的请求与类型。
- `src/AuthContext.tsx`、`src/theme.tsx`：认证守卫与主题（浅色 / 深色 / 跟随系统）。
- `src/components/`：应用外壳、对话框、提示、书籍封面等通用组件。
- `src/pages/`：各业务页面。
- `src/styles.css`：设计令牌与基础组件；其余 `styles-*.css` 为各页面样式，由 `styles-pages.css` 统一引入。

## 说明

- 页面在任务或书籍处于活动状态时每 4 秒轮询一次，离开页面或任务结束后自动停止。
- 发布状态为 `needs_attention` 的章节必须在确认对话框中明确确认重试，避免重复发布。
- 规则内容只读展示；需要修改时请在仓库中编辑 `rules/fanqie.json`，再回到规则页刷新或等待自动检查。
