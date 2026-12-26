# AutoTomatoWriter 漏洞与缺陷审计报告

审计日期：2026-12-26（Asia/Shanghai）

代码基准：`git HEAD 1f017a6`

范围：`backend/app`、`frontend/src`、构建/部署配置、GitHub Actions、锁定的 Python 与前端依赖。

限制：未连接真实番茄、模型服务或生产数据库，未运行 Docker；所有写入型实验均使用本地临时目录与测试替身。未对第三方上游项目做完整逐行审计。源码未修改。

## 一、结论与优先级

- **未发现可直接未授权接管应用的认证绕过、CSRF 绕过、RCE 或 XSS 利用链。** 登录、Cookie 属性、改密、会话失效、发布前确认等主路径总体设计清楚。
- 但存在 **5 项高优先级风险**：一项无需登录的依赖拒绝服务、默认暴露明文 HTTP、缩减章数后仍自动发布旧章节、删除书后仍继续远端发布，以及取消任务时的误导性承诺。
- 共整理 **34 项主条目**：高 5、中 15、低 14。严重度按本项目部署与影响综合判断，不等同于厂商 CVSS。
- 现有质量门禁不能拦住这些问题：后端测试 **48 项全部通过**（API 18、Fanqie 21、Worker 9），前端 TypeScript 类型检查通过。下方若干缺陷已用额外探针复现，且测试未覆盖。

建议修复顺序：

1. 立即升级 FastAPI/Starlette 至包含 Range 修复的兼容版本；在完成前用代理限制请求头大小，并避免直接暴露应用端口。
2. 处理发布状态机：禁止/排空发布中删除、修正延迟取消文案、为章数和规划加版本与一致性约束。
3. 修复内容转换（正文二级标题、分隔线），并让缩减章数及修改作品设定真正失效旧规划和旧完成章。
4. 将默认部署改为本机回环 + HTTPS，再处理登录限流、并发任务、依赖锁定与供应链。
5. 清理低优先级 UI/竞态与契约不一致，并补回归测试。

## 二、高优先级

### H-01｜未登录即可触发 Starlette Range 解析 CPU 拒绝服务【依赖漏洞，已验证可达】

- **位置**：`backend/requirements.txt:1–7`（FastAPI 0.115.6 实际安装 Starlette 0.41.3）；`backend/app/main.py:315–335` 的公开 `spa_fallback` 对 `index.html` 和静态资源返回 `FileResponse`，无认证依赖。
- **证据**：OSV [GHSA-7f5h-v6xp-fcq8](https://github.com/advisories/GHSA-7f5h-v6xp-fcq8)（CVE-2025-62727，修复版本 0.49.1）指出 `FileResponse` 的 Range 解析/合并可被构造的 `Range: bytes=...` 触发二次复杂度。项目安装的 `starlette.responses.FileResponse` 确有受影响代码；本机计时：输入形状 2,000 字符约 0.017s、5,000 约 0.105s、10,000 约 0.418s，呈明显 O(n²)。
- **影响**：攻击者不需要会话，只要访问任意静态文件或 SPA 回退路径并携带恶意 Range 头，即可消耗服务端 CPU；并发请求可拖垮单进程应用。现有默认 `0.0.0.0:18080` 让该入口可能直接面向公网。
- **建议**：升级到包含修复的 FastAPI 与 Starlette 组合（升级后实际安装的 `starlette>=0.49.1`），验证 Range 归一化；在代理层限制请求头和并发仅作缓解，不替代升级。

### H-02｜默认公网部署使用明文 HTTP，且会话 Cookie 默认不带 Secure【配置风险，文档已披露】

- **位置**：`compose.yaml:11–12,23`（默认绑定 `0.0.0.0:18080`，`ATW_COOKIE_SECURE=false`）；`backend/app/config.py:81`；`backend/app/routers/auth.py:97–104` 据此签发不带 `Secure` 的 7 天 Cookie；`docs/DEPLOY.md:16,24` 明示默认 HTTP 的明文风险。
- **影响**：按快速开始直接公开端口时，同一链路上的被动窃听者可以拿到登录访问码、会话 Cookie、书稿、模型 API Key 和番茄凭据的请求/响应，进而接管单管理员会话并调用写作或发布能力。这不是隐蔽漏洞，但默认值不是安全部署，且文档的警告不会阻止实际误用。
- **建议**：默认绑定 `127.0.0.1`，把 TLS 终结放在受支持的代理/编排模板中；HTTPS 模式下默认 `ATW_COOKIE_SECURE=true`，代理加 HSTS。如果曾按明文公网方式运行，应轮换访问码、所有会话、模型 Key 和番茄凭据。

### H-03｜缩减总章数或修改作品设定不会正确失效旧章节，旧内容仍可被自动发布【动态复现】

- **位置**：`backend/app/routers/books.py:115–166` 编辑设定只改 Book 字段，不清理 `plan_approved`/规划；`worker.py:558–570` 遍历数据库中**全部**章节；`worker.py:590–607` 章数相等就直接接受旧规划；`worker.py:682–703` 重规划时仅更新非 completed 行，从不删除多余的旧章；`worker.py:1336–1377` 收尾按 Book 的目标数结案。
- **复现结果**：先完成 7 章，再 `PATCH total_chapters=5, auto_publish=true`，启动新任务后任务状态为 `completed`、作品显示 5 章，但数据库仍处理 7 章，模拟平台收到 7 次发布；新发布列表仍可手动发布超出的旧章。另有静态问题：若任务失败后修改标题/简介/基调等再续跑，只要章数相同且 `plan_approved` 仍为真，新任务直接沿用旧规划；已 completed 的旧设定章节也不会被替换。
- **影响**：用户明确设定“5 章”后仍可能把第 6、7 章或旧设定的正文自动发到番茄，且最终校验只看新 plan 的 5 章，不检查数据库多出的行；属于不可逆内容与平台状态污染。
- **建议**：为规划增加版本/输入摘要；任何影响写作的字段变化、缩减章数时显式作废旧规划/审批并重新确认。重规划应决定并执行对 completed 章节的处理（拒绝修改、归档或明确重建）；所有遍历与发布入口都只能使用当前 plan 且 `1<=number<=total_chapters`，收尾前断言实际章集合与 plan 一致。补 7→5 和改设定后续写的回归用例。

### H-04｜发布进行中删除作品返回成功，但远端提交继续且本地已无记录【动态复现】

- **位置**：`backend/app/routers/books.py:169–185` 删除只检查活动 Job，不检查 queued/publishing 的 Publication；`backend/app/worker.py:1426–1452` 在开始远端操作前把书/章/正文做成快照，`1536–1544` 之后无重新校验；`1573–1584` 成功回写时如果 Publication 已被级联删除则静默 return。
- **复现结果**：任务早已 completed，手动发布单章返回 201 queued；在测试替身已建好书/章草稿、阻塞于 `publish_article` 时调用 `DELETE /api/books/{id}` 得到 200，随后 GET 404；放行后替身记录到一次成功的远端发布，而应用无任何本地发布记录。此时远端书/章 ID 已经产生。
- **影响**：用户删除作品以为停止后续动作，实际仍可能提交发布，造成远端孤本、无法追溯/重试的章节和后续重复发布；属外部不可逆副作用。
- **建议**：至少删除前检查 queued/publishing 的 Publication 并返回 409；needs_attention 应在明确核对远端状态后允许用户确认删除。服务端实现取消/等待栅栏，或明确设计为先停止并确认远端状态后才允许删除。所有远端调用前重新确认主体存在，成功后至少持久化远端结果或审计标记，不能静默丢结果。

### H-05｜取消弹窗承诺“当前正在执行的步骤不会继续”，后端实际仅在步骤之间取消【静态确定；触发依赖时序】

- **位置**：`frontend/src/pages/JobDetailPage.tsx:225–228,515–516`，同类文案/按钮在 `frontend/src/pages/BookDetailPage.tsx:526–527,1420–1422`；后端 `backend/app/routers/books.py:425–446` 对 running 只写 `cancel_requested=True`，`worker.py:432–476` 仅在检查点处理。
- **证据**：运行中点击取消，接口仍返回 running，前端却立即 toast“任务已取消”；弹窗还说“当前正在执行的步骤不会继续”。后端事件日志明确写的是“当前步骤完成后停止”。若此时正在调用模型或等待发布，尤其是 `_publish_one` 已开始远端发布，取消请求不会中止该步骤，发布仍可完成。
- **影响**：用户以“已经取消”为前提决定离开/删除/换号，却仍产生新稿或已发布章节；这是高危误导，不是单纯的按钮文案。
- **建议**：前端区分“已请求取消，当前步骤完成后停止”和终态“已取消”，在终态前持续显示停止中；若产品要求真正立即阻止发布，必须在后端为 pending 发布加取消栅栏，而不能只改文案。

## 三、中优先级

### M-01｜请求体上限只信 Content-Length，分块/无长度可绕过【动态复现】

- **位置**：`backend/app/main.py:273–286` 只读请求头。将 `max_request_bytes` 设为 1024 后，普通 200KB 请求得到 413，而用 `Transfer-Encoding: chunked` 迭代发送同样 200KB 的 JSON 穿过中间件到达登录处理并得到 401。
- **影响**：未登录即可让 Starlette/FastAPI/Pydantic 完整读取并解析任意大的 JSON 或长文本，造成内存/CPU 压力；默认无入口代理限体时风险更高。
- **建议**：在 ASGI receive 层累计原始字节并提前断开/返回 413（不能只看头），同时用反向代理限制 body。

### M-02｜登录限流“先检查、验证后再记账”，并发尝试可突破失败锁【动态复现】

- **位置**：`backend/app/routers/auth.py:66–81`；`backend/app/security.py:113–133`（默认 5 次失败锁 60 秒）；Argon2 参数 `security.py:16` 为每次约 64MiB。
- **证据**：同一实例并发发送 10 个错误授权码请求，10 个全部返回 401、无 429；下一次请求才返回 429。顺序基线应先 5 次 401 后进入锁定。并发到达的请求都在任何失败被记录前通过了 `retry_after` 检查；正确并发登录成功后的 `reset` 还可能清掉其他并发失败的计数。
- **影响**：主要不是离线爆破（初始随机码熵较高），而是可放大 Argon2 CPU/内存峰值（默认 anyio 线程池可同时进入多次校验，极端可达数 GiB 瞬时占用）及使锁定控制失效；至少应按单次并发成本加固。
- **建议**：在昂贵校验前原子预留/记账并限制同一键的并发校验数，失败与成功用同一锁保护；锁定到期后的尝试也按速率限制。

### M-03｜反向代理部署下所有真实客户端共用代理 IP，任一未登录者可用 5 次错码锁住管理员登录【静态确定；条件为文档推荐的反代】

- **位置**：`backend/app/deps.py:99–103` 的 `client_ip` 仅用 `request.client.host`，不解析可信代理；`docs/DEPLOY.md:20–24` 推荐 Nginx/Caddy/EdgeOne 反代；限流键在 `auth.py:66–80`。
- **影响**：经反代后所有请求 peer 均为 127.0.0.1，任意公网匿名者发送 5 次错误授权码即可让同键管理员即使输入正确也被 429 锁 60 秒，到期可重复。直连时降为同源 NAT/代理群体共享，不应当把此问题与 M-02 的并发绕过混为一谈。
- **建议**：配置明确的 `TRUSTED_PROXIES` 并只从可信代理链提取真实客户端地址（不能盲信任意 X-Forwarded-For），同时增加管理员登录的保护/告警；保持直连时忽略转发头。

### M-04｜模型接口允许 HTTP，并可在保留旧密文 Key 时改 Base URL；Key 的存储保护缺少上下文绑定【静态确定；需管理员配置或会话/DB 写权限】

- **位置**：`backend/app/schemas.py:217–218` 和 `backend/app/services/llm.py:50–61` 只验 http(s)；`llm.py:162,177–191` 解密后以 `Authorization: Bearer` 明文发到该地址；`routers/models.py:96–134` 改了 provider 之外可保留旧 Key；`security.py:88–99` 的 Fernet 密文不绑定模型行/用途；`llm.py:162` 在调用时直接解密。
- **影响**：管理员误填 `http://` 地址时，中转链路可见 API Key 与完整提示词/回包。更进一步，取得管理员会话但无法读 `master.key` 的攻击者（或仅能改 DB 者）可把 `base_url` 指向自己并触发“测试/写作”，让服务端解密并外送已有 Key；也能把 A 行密文移植到 B 行。这突破了“界面永不明文回显 Key”的承诺。
- **建议**：默认拒绝非 loopback 的 HTTP 模型地址（显式危险确认才允许）；改 URL/用途时要求重填 Key。Fernet 仅解决静态加密，若要隔离“能用但不可导出”，需把密钥与模型行/用途/域名做 AEAD AAD 绑定并限制解密使用，或在进程权限层隔离 DB 写者。

### M-05｜每 24 小时自动信任可变 main/CDN 的规则且不验签；影响限于番茄作者域内授权调用【静态确定；前提为上游账号/CDN/HTTP 配置被控】

- **位置**：`compose.yaml:20`、`backend/app/config.py:75–78`（默认 `cdn.jsdelivr.net/gh/...@main/rules/fanqie.json`）；`backend/app/rules.py:288–329` 只做结构校验与 revision 比较，没有签名/固定摘要；默认 24h 自动生效。
- **边界说明**：代码把 `base_url` 硬钉为 `https://fanqienovel.com`、路径限 `/api/author/*`、禁重定向并禁止规则覆盖 Cookie/Authorization/Host/Content-Length 等敏感头，因此不能仅凭恶意规则把已存 Cookie 发到任意第三方域；SHA-256 是同响应的自算摘要，不是签名。
- **影响**：被控的 main/CDN 或未强制 HTTPS 的规则源可改写 method/path/query/固定表单与提取映射，借本地有效凭据对番茄作者域做非预期操作、破坏或篡改发布流程，默认一天内自动生效。
- **建议**：规则走受签名/透明日志的不可变版本，客户端固定公钥或摘要白名单，强制 HTTPS，默认人工确认高风险变更；至少把自动更新改为关闭或只接受已签名元数据。

### M-06｜活动任务检查无原子性：并发创建同一作品两个任务；同类竞态也影响 PATCH/DELETE【动态复现】

- **位置**：`backend/app/routers/books.py:45–62` 只读 `_has_active_job`；`205–241` 的 `create_job` 检查后普通插入并 commit；Job 表没有限定每书一个活动任务的 DB 约束（模型仅见 `id` 等主键）。
- **证据**：worker 关闭时对 12 本新书各并发发两次 `POST /jobs`，**11/12** 两请求同时 201，且该部分成对产生两条 queued/running Job。检查与写入之间没有事务级互斥或条件更新。
- **影响**：同一作品可出现多个活动任务，worker 会依次重复处理；并发 PATCH 还可在任务领取后继续改设定/章数，DELETE 的检查后窗口也可能删掉刚被领取的任务与章节，破坏运行中前提。不是仅影响 API 返回码。
- **建议**：SQLite 下用带数据库约束的“活动任务”唯一索引/排他锁或串行化写事务，并将状态转换写成条件 UPDATE；PATCH/DELETE 与创建使用同一互斥/版本检查，补并发回归。

### M-07｜正文里出现任意 `## ` 二级标题都会切换章节，导致后续正文被截断【动态复现】

- **位置**：`backend/app/services/fanqie.py:189–207` 把每个 `^## ` 当结构段，最终只拼接名为“章首引子”“正文”的段；`165–181` 又把 `#` 开头行视为结构而丢弃。
- **复现结果**：正文中出现 `## 第二节 风起` 后，其后直到下一个“正文”之前的文字（包括结尾钩子）均不进入 `content_text/html`；实际输入“这是引子。/第一段正文。/## 第二节…/整段正文/---/结尾/作者备注”最终只剩“这是引子。\n第一段正文。”。不会清零整章，但会静默丢失该段后文。现有 `test_fanqie_service.py:285–300` 仅断言包含关系，未发现丢段。
- **建议**：只把模板生成的顶层结构标题作为分段标记；正文中的二级/三级标题按普通文字处理并安全转义/转换为段落。补正文含多个 `##`、`###`、话题符号的发布快照测试。

### M-08｜前端把所有非 GET 的 HTML 404 自动重放最多 4 次，非幂等写会重复创建/假失败【静态确定；触发为异常代理响应】

- **位置**：`frontend/src/api.ts:461–485`：`method !== "GET"` 且 404+text/html 时重放 3 次；所有写接口经此，包括 `changeCode`/`createBook`/`createModel`/`startBookJob`（`api.ts:527–548,573`）。
- **影响**：代理若在上游已提交后丢失响应并返回 HTML 404，重复 POST 可创建多本书/多个模型；启动任务首次成功、重试得到 JOB_ACTIVE，界面却显示失败；改授权码首次成功、重试旧码失败却提示“修改失败”。这是把网络歧义变真实重复副作用。
- **建议**：仅对服务端保证幂等且有幂等键的请求重试；非幂等写遇 HTML 404 转“结果未知”，先 GET 对账或用户确认，不自动重放。

### M-09｜已完成作品手动发布后不启轮询；排队/发布中画面长期停在旧状态【静态确定；停留时间依赖时序】

- **位置**：`frontend/src/pages/BookDetailPage.tsx:67–68,352–365` 的 `pollingActive` 只看 book 状态与 latest_job，不看约第 460 行已计算的 `activePublishCount`；手动单章/批量/重试在 `544–610` 只写后 GET 一次。
- **影响**：completed 作品（job 已终态）点发布后，首次 GET 若尚未到最终状态，再无定时器刷新，界面可永久停在“排队中/发布中”，诱导重复点击或误判；直到整页刷新。
- **建议**：把 `activePublishCount>0`（以及 publication 的 queued/publishing）纳入轮询条件，终态后停；写后刷新也要合并新状态。

### M-10｜多个页面的异步读取没有“仅最新响应可写状态”的保护，旧响应可覆盖新状态【静态确定；时序触发】

- **位置**：任务列表 `frontend/src/pages/JobsPage.tsx:46–90`：interval/手动刷新不带 signal/代次，旧 scope 晚到可覆盖新 scope；任务详情 `JobDetailPage.tsx:86–152` 与作品详情 `BookDetailPage.tsx:330–381` 的轮询/写后刷新可让旧快照回退刚完成的取消/暂停/确认；模型页 `ModelsPage.tsx:477–513` 的静默加载、规则页 `RulesPage.tsx:131–151` 也可晚到覆盖。
- **影响**：标签显示“进行中”而列表内容属于“全部”、取消后旧快照重新显示可操作、错误横幅被旧成功响应清掉、刚删除模型重新出现，或规则编辑器显示旧 revision。多数后端写会有状态校验兜底，但 UI 可持续误导并诱发重复操作。
- **建议**：统一请求代次/AbortController 和基于作用域的过期判定；写后让更早的读取失效；轮询静默失败不清空较新的状态。这也属于 M-09 的同类修复面。

### M-11｜Docker 构建实际忽略已提交的 pnpm 锁文件；Python 传递依赖和基础镜像也未锁定【静态确定】

- **位置**：`Dockerfile:4–5` 的 `COPY frontend/package*.json` 不匹配 `frontend/pnpm-lock.yaml`，随后 `npm install`（不是 `npm ci`，npm 也不消费 pnpm lock）；`package.json:12–24` 用 `^` 范围；`Dockerfile:25–26` 仅钉 7 个直接 Python 版本，无 hash/constraints；基础镜像 `node:22-bookworm-slim`、`python:3.12-slim-bookworm` 非 digest。
- **影响**：同 commit 的重新构建可能解析出不同前端/传递依赖。即使锁定了版本，也仍需主动扫描和升级；本次由 FastAPI 带入的旧 Starlette 就是被 OSV 命中的传递依赖。上游包或基础镜像被接管/重打标签时，新构建还会自动纳入未审计版本。当前注册表的 react-router-dom 6.x 最新仍为 6.30.6，所以不能声称本次构建一定已经产出不同版本。
- **建议**：Docker 使用固定版本 pnpm + `--frozen-lockfile`（或生成并强制 `npm ci` 的 package-lock）；Python 生成完整约束锁并发 `--require-hashes`；基础镜像钉 digest，定期受控更新并跑依赖审计。

### M-12｜发布工作流有 packages:write，但 Actions 使用可移动标签未钉 commit SHA【静态确定；供应链条件风险】

- **位置**：`.github/workflows/docker-ghcr.yml:9–11` 工作流级授予 `packages: write`；`22,28,31,34,42,57` 使用 `actions/checkout@v6.0.3`、`docker/setup-qemu-action@v3` 等可移动 tag，而非 40 位 SHA。
- **影响**：任一上游 action 仓库/标签被接管或重打，即可在流水线运行中滥用令牌及发布凭据，推送被篡改镜像。已只读核对这些引用目前存在，未发现实际入侵；属于供应链攻击面，不是当前构建失败。
- **建议**：所有 actions 钉完整 commit SHA，用 Dependabot/Renovate 更新；缩小 job 权限、checkout 的 `persist-credentials:false`、写包步骤置于受保护 environment，重要发布加 attestation/SBOM。

### M-13｜锁定 React Router 6.30.6 命中声明式路由的 ReDoS 公告【OSV+静态可达；未跑 DoS PoC】

- **位置**：`frontend/pnpm-lock.yaml:602–613` 锁定 `react-router-dom@6.30.6` 与 `react-router@6.30.6`；`frontend/src/App.tsx:71–104` 使用 declarative `BrowserRouter/Routes`，`backend/app/main.py:315–335` 对不存在 SPA 路径回退 index。
- **证据**：OSV [GHSA-x8j4-g9rr-8j87](https://github.com/advisories/GHSA-x8j4-g9rr-8j87) / CVE-2026-139998（2026-12-01 发布）称声明式/data 等模式受影响；此版本在影响范围内。其余三项 React Router 命中偏 SSR hydration、数据模式 redirect 或可控导航路径，本项目静态用法未确认可达，不另计。
- **影响**：给用户/管理员一条含极长尾斜杠的站内 URL，客户端路由匹配可消耗过量 CPU、卡死该标签页；仅在受害者浏览器，不拖垮后端，所以本项目实际定级中。
- **建议**：计划升级到 OSV 列出的修复分支（7.18.3+/8.3.1+）并回归声明式 API；不要只改 `^` 或 `pnpm update` 仍留 6.x。

### M-14｜发布远端成功与本地状态落盘之间有错误窗口：可能误报 failed 致重复远端资源，或永久卡 publishing【静态确定；需瞬态 DB/意外异常】

- **位置**：`backend/app/worker.py:1482–1529` 远端 create_book/create_article 返回后才保存远端 ID；`1380–1388,1556–1571` 对 stage!="publish" 的非 ServiceError 一律写 failed 并称“本章未发布，可重试”；`1573–1584` 的最终成功回写不在 `_publish_one` 的 try 内；`_settle_publication` `1390–1402` 自身失败也只记日志；`240–252` 异常后仅 sleep，`1301–1312` 的等待循环无超时，`208–219` 的 recover 只在重启执行。
- **影响**：例：远端已建好书/草稿，保存 `fanqie_book_id`/`fanqie_item_id` 时 DB 锁冲突或意外异常 → 本地没有 ID、Publication 被置 failed“本章未发布，可重试”；用户重试会再次建书/建章。另一个窗口：publish_article 已成功，最终把 published 写回时 DB 异常 → Publication 留 publishing、无人再领取，任务永久停在“等待发布结果”，只有重启 recover 才转待核对。
- **建议**：从“调用前”到“结果记录”作为完整受保护状态机；远端返回即视为不确定，绝不可置安全 failed；持久化先后要有幂等键/去重、重试和启动外周期性对账；等待设上限并转 needs_attention；补并发锁/提交失败注入测试。

### M-15｜常见 Markdown 章节分隔线 `---` 被发布成字面段落 `<p>---</p>`【动态复现】

- **位置**：`backend/app/services/fanqie.py:40` 的 `_STRUCTURE_LINE` 写成 `-\s{3,}$`（要求连字符后多个空白），不匹配裸 `---`；`fanqie.py:165–181` 因而不跳过它，还会 `html.escape` 后包成 `<p>`；模板 `backend/app/services/novel.py:289–311` 会产生章节分隔线。
- **复现结果**：`plain_text_to_html("上一段\n\n---\n\n下一段")` 得到 `<p>上一段</p><p>---</p><p>下一段</p>`。这不是显示换行，而是把 Markdown 标记本身发给番茄。
- **建议**：按 Markdown 规范识别水平线（至少裸 `---`/`***`/`___`）并跳过，不要用错误正则碰运气；补发布快照验证。

## 四、低优先级与体验/健壮性

| ID | 严重度 | 问题与位置 | 触发/影响与建议 |
|---|---|---|---|
| L-01 | 低 | `backend/app/bootstrap.py:23–33` 先 commit 管理员，再写初始授权码文件 | 文件目录不可写/进程在两步间崩溃后，下次启动因已有用户不再生成码，随机码已丢失，正常 UI 无法登录；应原子写文件或留下可恢复初始化机制。 |
| L-02 | 低 | `backend/app/routers/health.py:8–10` 永远 `{"status":"ok"}`；`compose.yaml:28–37` 只探此接口 | SQLite 只读/锁死、worker 循环死亡等仍 healthy，restart 也不会因 unhealthy 动作；建议做轻量 DB/worker 心跳并区分 503。 |
| L-03 | 低 | `.github/workflows/docker-ghcr.yml:3–7,44–50`；`compose.yaml:8` | `latest` 无条件随任意分支 workflow_dispatch 或 `v*` 预发布标签移动，默认部署可能拉到非正式版本；应仅稳定 tag 推进 latest，部署钉 digest。 |
| L-04 | 低 | `frontend/src/AuthContext.tsx:35–51` 与 `main.tsx:14–25`（仅开发 StrictMode） | 初始 refresh 无取消/代次，两个 status GET 中旧未登录响应可覆盖刚登录成功并踢回登录页；生产不双调用，属开发体验竞态；用 AbortSignal/请求代次。 |
| L-05 | 低 | `frontend/src/pages/JobDetailPage.tsx:191,322–332`；`BookDetailPage.tsx:468,827–837`；`books.py:273–317` | waiting_approval 显示暂停按钮但后端仅允许 queued/running，点击必 409；移除按钮或支持该状态。 |
| L-06 | 低 | `frontend/src/api.ts:491–510` | 成功 2xx 的非 JSON/截断被当 `null as T`：列表展示假空态、Dashboard 误判无错误、Auth 读 null.authenticated 抛原始 TypeError；校验成功响应 Content-Type/JSON 并抛明确错误。 |
| L-07 | 低 | `frontend/src/App.tsx:58–60`；`LoginPage.tsx:43–66` | 未登录深链虽保存 state.from，登录后固定回 `/`，未恢复原目标 path/search/hash；校验同源 path 后恢复。 |
| L-08 | 低 | `frontend/src/pages/DashboardPage.tsx:138–174`；`fanqie.py:147–162` | 只凭 configured（密文存在）就标绿“已登录/已就绪”，即使最近探测 auth_error；应区分已保存与已验证成功。 |
| L-09 | 低 | `frontend/src/utils.ts:535–545`；`ChangeCodeForm.tsx:51`；`schemas.py:16–20`；`auth.py:121–126` | 前端用原始 next 做长度和相等校验，后端 strip 后校验；`"ab      "` 前端过、后端 422；`" 当前码 "` 前端认为不同、后端认为相同；两边统一 trim 与字符规则。 |
| L-10 | 低 | `frontend/src/utils.ts:430–492,583–641`；`FanqiePage.tsx:107–112`；`schemas.py:41–63,134–138,191–192` | 表单缺后端多项长度/数量上限（设定长文本、标签20、主角5字、URL500、Cookie20000等），通过前端仍422且只显示泛化错误；把约束映射到字段。 |
| L-11 | 低 | `backend/app/routers/books.py:94–101,128–146`；`frontend/src/utils.ts:401,511`；`BookFormPage.tsx:262–266` | 创建时最低字数0会变显式 target*0.8；编辑表单回填该数并每次全量 PATCH，改目标后后端把1600当显式值而非自动3200；保留 auto 状态或缺省 min。 |
| L-12 | 低 | `frontend/src/api.ts:532–533`；`AuthContext.tsx:74–80`；`FanqiePage.tsx:128–131,377–381`；`RulesPage.tsx:121–125,247–250`；`SettingsPage.tsx:151–154,342–345` | 任意网络异常都断言服务端未改/会话仍有效；尤其登出若会话已过期返回401，前端因 skipAuthEvent 不清本地态还谎称“当前会话仍然有效”。应区分拒绝与结果未知并重查。 |
| L-13 | 低 | `frontend/src/utils.ts:319–322`；`worker.py:1146–1158`；`publications.py:65–66` | 前端仅凭 `word_count_pass` 就认为可发布，后端要求 completed；word_count_pass 先单独 commit，若查看/中断落在两次提交之间会出现“已就绪”但发布 409。前后端统一为 completed，或原状态与 pass 一次事务写。 |
| L-14 | 低 | `frontend/src/pages/BookDetailPage.tsx:1029–1040,494–497`；`books.py:45–62` | 规划尚未落库时 chapters 为空，空态只排除 waiting_approval，不排除 queued/running 的规划前任务而显示“启动写作任务”，点击必 JOB_ACTIVE；空态应根据 latest_job 显示进度/恢复入口。 |

## 五、已检查但未计为漏洞的事项

- **XSS/富文本/URL**：前端未使用 `dangerouslySetInnerHTML`/`innerHTML`/动态 `eval`/`javascript:`；正文按 React 文本节点渲染，服务端错误与事件经 React 转义，外链为常量且有 `noopener noreferrer`。发布的 HTML 对正文做了 `html.escape`。
- **CSRF**：所有 cookie 写请求经中间件/依赖要求 `X-Requested-With: AutoTomatoWriter`，同源 fetch 设置，SameSite=Lax；未发现绕过路径。Bearer API token 路径不依赖 cookie，CSRF 不适用。
- **会话/改密**：会话 token 随机且只存 SHA-256；修改授权码会删除其他会话并删除初始码文件；未发现强制改密绕过。
- **SQL/模板注入**：ORM 参数化查询，未发现拼接 SQL；规则参数模板只做字符串占位并校验，不执行表达式；未发现命令注入（wordcount 的 subprocess 用数组，无 shell）。
- **路径访问**：SPA 静态 fallback 用 `resolve()+relative_to(dist)` 约束，未确认任意文件读取；`snapshot` 由内部生成，不接收客户端路径。
- **响应头/容器基线**：有 nosniff、XFO、Referrer-Policy、Permissions-Policy、COOP、API no-store、前端 CSP；Docker 最终进程非 root，有 `no-new-privileges`，未挂 Docker socket。`.tmp` 未打进镜像（虽 Docker context 会包含，建议 `.dockerignore` 排除）；未发现当前跟踪文件中有真实密钥/数据库/私钥。

## 六、依赖与供应链扫描补充

2026-12-26 通过 OSV API 扫描了当前 Python 环境 32 个包与 `frontend/pnpm-lock.yaml` 中 127 个 package/version（findings 按公告 ID 去重）：

- **Starlette 0.41.3**：还命中 multipart 大文件阻塞（GHSA-2c2j-9gv5-cj73）、表单限制失效（GHSA-82w8-qh3p-5jfq）、Host 污染 `request.url.path`（GHSA-86qp-5c8j-p5mr）、Windows StaticFiles UNC（GHSA-wqp7-x3pw-xc5r）、HTTPEndpoint getattr（GHSA-x746-7m8f-x49c）等。本应用不使用 multipart/form 解析、StaticFiles、HTTPEndpoint；`request.url.path` 仅用于响应缓存/CSP 与404文案、非认证决策，故这些未计为已证实可达漏洞。**Range FileResponse 问题已计 H-01，升级 Starlette 应一并解决其余公告。**
- **cryptography 44.0.0**：命中多条涉及 wheel OpenSSL、X.509 名称/路径、PKCS#7、EC 点校验的公告。项目自有代码只使用 Fernet/InvalidToken，未调用这些受影响 API，未证明可利用；仍建议受控升级，勿当作已发生泄漏。
- **pytest 8.3.4**：命中 GHSA-6w46-j5rx-g56g（tmpdir 处理，偏本地多用户开发机）；只在 requirements-dev，Docker 运行镜像不安装，未计生产漏洞。
- **react-router 6.30.6**：4 条命中，仅 declarative 路由 DoS 确认适用（M-13）；其余 SSR hydration/redirect 等未确认可达。

## 七、复现与验证附件

本次额外探针在 `.tmp/audit/`（已被 `.gitignore` 忽略，不属于产品代码），均在本地 TestClient/ASGITransport 与临时 SQLite 上运行，未使用真实密钥或服务：

- `chunked_limit.py`：1024 字节上限下，普通 200KB 请求 413，分块 200KB 请求穿过限体返回 401。
- `concurrent_jobs.py`：12 本书各两个并发 `POST /jobs`，11/12 同时 201。
- `shrink_book.py`：7章→完成→PATCH 5章并自动发布→新任务 completed、仍7章全部 published/发布调用7次。
- `delete_publishing.py`：手动发布阻塞于 publish_article 时 DELETE=200；放行后替身记录远端发布调用1次，本地 GET=404。
- `login_throttle_race.py`：10 个并发错码全 401，无 429；下一次请求 429。
- `content_conversion.py`：H2 后正文丢失、`---` 变 `<p>---</p>`。
- `starlette_range.py`：Starlette `_parse_range_header` 的 O(n²) 本地计时。
- `osv_scan.py`：OSV 批量查询脚本（只读外部数据库）。

**测试建议补充**：把上述探针转成正式回归测试，修订仅检查 `in` 的宽松断言；为发布记录加“远端成功 + DB 提交失败”“删除时 queued/publishing”“规划版本失效/降章数”的状态机/故障注入测试。
