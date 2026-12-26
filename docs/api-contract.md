# AutoTomatoWriter API 约定

开发契约，供前端与后端并行实现。所有路径以 `/api` 开头，请求和响应均为 JSON。

## 通用约定

- 成功响应直接返回资源对象或数组。
- 失败响应为 `{"error": {"code": "错误码", "message": "可读说明", "extra": {}}}`。422 也使用这个格式。
- Cookie 会话的写请求必须带 `X-Requested-With: AutoTomatoWriter`。前端对所有请求都带这个头。
- 只有本站会话失效的 401 才使用 `UNAUTHORIZED` 错误码并触发重新登录；`FANQIE_AUTH` 表示番茄登录态失效，前端不得据此退出本站会话。
- 时间使用 UTC ISO 8601 字符串，建议带 `Z`。
- 除 `/health`、`/auth/status`、`/auth/login` 外都需要登录。未改初始授权码时只允许访问认证接口。
- 列表接口直接返回数组。`/books/{id}` 返回完整书籍详情。

## 认证

- `GET /api/health` → `{"status":"ok"}`
- `GET /api/auth/status` → `{"authenticated": bool, "must_change_code": bool}`
- `POST /api/auth/login` `{access_code}` → 同上；设置 HttpOnly 会话 Cookie。错误码 `INVALID_ACCESS_CODE`、`LOGIN_THROTTLED`。
- `POST /api/auth/change-code` `{current_code, new_code}` → `{"ok":true}`。新码 8–64 位且不能与旧码相同；成功后其他会话失效。
- `POST /api/auth/logout` → `{"ok":true}`。

## 书籍与任务

Book 字段：`id,title,synopsis,genre,audience,tone,core_hook,setting,protagonist,supporting,main_conflict,innovation,extra_notes,total_chapters,min_words_per_chapter,target_words_per_chapter,auto_publish,pause_after_planning,sign_pattern,platform_category_id,platform_category_name,platform_labels,platform_protagonist_1,platform_protagonist_2,status,created_at,updated_at,completed_at,fanqie_book_id`。`audience` 为 `male|female`，`sign_pattern` 为 `"1"`（完结）或 `"0"`（连载，需按账号实际权限选择）。`platform_labels` 为 `[{"id":"...","name":"...","group_id":"...","group_name":"..."}]`；后两项用于按平台分组限额，新目录可用，旧数据可缺省。`status` 使用 `draft|queued|planning|waiting_approval|writing|completed|failed|paused|cancelled`。

Book 写字段及默认值：`title*`（2–15 字）、`synopsis*`（50–500 字）、`genre*`、`audience="male"`、`tone*`、`core_hook*`、`setting*`、`protagonist*`、`supporting*`、`main_conflict*`、`innovation*`、`extra_notes=""`、`total_chapters=30`（正整数）、`target_words_per_chapter=2000`（正整数）、`min_words_per_chapter=0`（0 表示取目标的 80%，否则不能高于目标值）、`auto_publish=true`、`pause_after_planning=false`、`sign_pattern="1"`、`platform_category_id=""`、`platform_category_name=""`、`platform_labels=[]`、`platform_protagonist_1=""`、`platform_protagonist_2=""`。章节数、每章目标与最低字数不再设置固定业务上限（仅保留正数、最小不高于目标值等语义校验与可精确保存的数值范围）。带 `*` 的文本字段去掉空白后至少 2 字。支持 `PATCH` 编辑；有活动任务时返回 409 `JOB_ACTIVE`。

- `GET /api/books` → Book 数组（另带 `progress: {completed_chapters,published_chapters,total_chapters}` 与 `latest_job: Job|null`，不要带大段正文和规划）。
- `POST /api/books` → 201 Book 详情。
- `GET /api/books/{id}` → `{...Book, chapters: Chapter[], latest_job: Job|null}`。Chapter 摘要字段：`id,book_id,chapter_number,title,status,word_count,word_count_pass,retry_count,last_error,summary,publication`；`publication` 为 `null` 或 `{id,status,error_code,error_message,attempts,fanqie_item_id,updated_at}`。另含 `plan: {outline: outline_json, writing_plan: writing_plan_json, outline_md, characters_md, style_md}`。
- `DELETE /api/books/{id}` → `{"ok":true}`；有活动任务时 409。
- `GET /api/books/{id}/chapters/{chapter_number}` → `{...Chapter 摘要, content_md}`。
- `POST /api/books/{id}/jobs` → 201 Job。用书籍现有内容续跑/重试；已有活动任务时 409。活动状态：`queued|running|waiting_approval|paused`。书籍尚无已确认规划时，根据 `pause_after_planning` 决定是否产生 `waiting_approval`。
- `GET /api/jobs?scope=all|active&limit=80` → `[...Job, book_title]`，最新的在前。`scope` 默认 `all`。
- `GET /api/jobs/{id}` → `{...Job, book_title, events: [{id,chapter_number,level,step,message,created_at}]}`。
- `POST /api/jobs/{id}/pause`、`/resume`、`/approve-plan`、`/cancel` → 更新后的 Job。状态不允许时 409 `INVALID_JOB_STATE`。`approve-plan` 仅用于 `waiting_approval`，设置 `plan_approved=true` 后回到 `queued`。`resume` 用于 `paused`。`cancel` 对 queued/waiting_approval/paused 立即终止，对 running 设置停止标记并在检查点停止。

## 发布

Publication 状态：`queued|publishing|published|failed|needs_attention|cancelled`。`needs_attention` 表示网络中断等无法确认平台是否已接收，必须由用户明确确认后才能重试，不能自动重复发布。

- `POST /api/chapters/{chapter_id}/publish` → 201 或 200 Publication（为已写好的章节排队发布；已完成则原样返回；有活动任务时也允许，worker 会处理）。章节未写好 409。若已有 `failed` 且非结果不明的发布记录，可重新排队。
- `POST /api/publications/{id}/retry` `{confirm_unknown?: bool}` → Publication。`needs_attention` 且没有 `confirm_unknown=true` 时返回 409 `CONFIRMATION_REQUIRED`。其他非 published 记录可重新排队。
- `POST /api/books/{id}/publish` `{chapter_numbers?: [int]}` → `{"queued": Publication[]}`；不给章节号则选择所有已写好且尚未发布成功的章节。不自动重试 `needs_attention`。

## 模型与路由

模型字段：`id,name,provider,base_url,model_name,key_hint,has_key,context_window,max_output_tokens,temperature,timeout_seconds,thinking_effort,enabled,roles,created_at,updated_at`。`provider` 支持 `openai|deepseek|openrouter|siliconflow|custom|mock`。`thinking_effort` 的模型默认挡位是 `phase|off|low|medium|high|max`：`phase` 沿用内置分阶段策略，`off` 关闭思考，其余显式挡位随支持该参数的接口发送。API Key 只进不出。

- `GET /api/models` → Model 数组。`POST /api/models`（201）与 `PATCH /api/models/{id}` 写字段：`name,provider,base_url,model_name,api_key,context_window,max_output_tokens,temperature,timeout_seconds,thinking_effort,enabled`；`thinking_effort` 新建时默认 `phase`。`api_key` 为空或省略时编辑不改旧 Key；`mock` 不要求 Key。`DELETE /api/models/{id}` → `{"ok":true}`，同时清理路由。
- `GET /api/routes` → `{"roles":["planner","writer","repair","summary","calendar"],"routes":{"planner":[模型 id 按优先级去重],...},"route_entries":{"planner":[{"model_id":1,"thinking_effort":"inherit"}],...}}`。`routes` 保留给旧客户端；`route_entries` 是完整路由，同一模型可出现多次，每项挡位是 `inherit|off|low|medium|high|max`。`inherit` 动态跟随模型默认值，显式挡位只覆盖该调用条目。
- `PUT /api/routes` 请求 `routes` 的每个角色可提交整数模型 ID（等价于 `inherit`，兼容旧客户端）或 `{"model_id":int,"thinking_effort":"inherit|off|low|medium|high|max"}`，返回与 GET 相同的完整结构。同一模型 + 同一挡位在同一角色内去重；模型 + 不同挡位可并存。只允许启用中的模型；角色未知、模型不存在或停用返回 400，非法挡位返回 422。
- `POST /api/models/{id}/test` 可选请求 `{prompt?: string}` → `{"ok":true,"text":"...","latency_ms":123,"model_name":"..."}`；失败返回 502 `MODEL_TEST_FAILED` 和可读信息。

## 番茄账号与规则

- `GET /api/fanqie/status` → `{"configured":bool,"updated_at":string|null,"last_checked_at":string|null,"last_check_status":"never|untested|ok|error|auth_error|rate_limited","last_check_message":string}`。
- `POST /api/fanqie/credentials` `{cookie,csrf_token?}` → 验证并保存 Cookie：先规整输入，未提供 `csrf_token` 时用该 Cookie 向番茄作者接口自动申请写令牌，再用它探测登录并读取作品数。验证成功后在同一事务里加密保存 Cookie 与写令牌并写入最近探测 `ok`，返回状态；任何一步失败都不替换已有凭据。手动填写 `csrf_token` 时只检查格式，跳过自动申请；没有可用的无损写权限探测，因此保存成功只代表 Cookie 已探测有效，不能视为写令牌已验证。`cookie` 必填（最多 20000 字符，服务端规整到最多 12000，只接受可见 ASCII）；`csrf_token` 可省略或留空，填写时最多 4000 字符。失败：400 `FANQIE_CREDENTIAL_INVALID`（输入格式）、401 `FANQIE_AUTH`（番茄登录态无效，包括自动申请写令牌时所有路由均返回 401/403）、429 `FANQIE_RATE_LIMITED` 或 502 `FANQIE_CSRF_FAILED`/其他上游错误。
- `DELETE /api/fanqie/credentials` → 清除已保存的 Cookie 与写令牌，返回状态；也会清理旧版扫码流程遗留的临时登录状态。
- `POST /api/fanqie/probe` → 返回状态；验证登录并尽量读取分类与书籍。凭据无效更新为 `auth_error`；限流 `rate_limited`；网络错误 `error`；成功 `ok`。不让探测失败变成 500。
- `GET /api/fanqie/categories?gender=male|female` → 当前频道的主分类 `[{"id":"...","name":"..."}]`；`GET /api/fanqie/labels?gender=...` 返回内容标签，另带 `group_id`、`group_name`、`max_count`（实时平台上限）与 `required`。未配置番茄账号返回 409 `FANQIE_NOT_CONFIGURED`，平台失败返回 502/401 等带错误码的 JSON。
- `GET /api/fanqie/books?fallback=false|true` → 同样的 id/name 数组（可附原始可用字段，只选安全标量）。
- 升级启动、保存凭据或清除凭据时会删除旧版扫码留下的 `fanqie_login_pending_encrypted`；已经加密保存的 Cookie 与写令牌不受影响。原 `/api/fanqie/login/*` 扫码接口已移除。
- `GET /api/rules` → RuleService.meta 的结果；`GET /api/rules/content` → `{...meta, rules: 当前规则 JSON}`；`POST /api/rules/refresh` → `{"ok":bool,"updated":bool,"revision":int,"message":string,"checked_at":string}`。

## worker 行为

- 启动时 `init_db`，首次创建管理员并生成随机初始授权码，打印到日志并写 `data_dir/initial-access-code.txt`（仅首次、仅该文件，不写日志以外的位置）。改密成功后删除该文件。管理员唯一。
- 后台循环：领取 queued job → 必要时规划 → `waiting_approval` 或继续 → 逐章调用角色路由生成/修复至超过最低字数 → 经 `repair` 路由（缺失时回退 `writer`）做一次保真自然叙事审校，候选字数不达标或调用/格式失败则保留原稿 → 保存/验证 → 汇总 → 若 `auto_publish=true` 调用发布 → 完成。审校事件 `step="polish"`，不增加章节 `retry_count`。每个角色按 `route_entries` 顺序尝试全部候选（同模型的不同挡位分别算候选），某条失败后继续下一条。模型默认或条目显式指定的非 `phase` 挡位覆盖内置分阶段策略。章节检查点、失败原因和事件写数据库；重启可续跑，不重复已完成章节。发布前需要时可自动建番茄书：无 `fanqie_book_id` 时用书的平台字段调用 `create_book` 并保存 id；字段不足则失败并给出明确原因。发布成功后保存 `fanqie_item_id`，重试不得重复建章或重复发布已成功项。
- 建书前按实时标签目录与分组上限校验：`FANQIE_LABEL_INVALID` 表示所选标签已下架或不在当前频道，`FANQIE_LABEL_LIMIT_EXCEEDED` 表示某组超过上限，`FANQIE_LABEL_REQUIRED` 表示缺少必选组。这三种情况在发出建书请求前失败；按提示在书籍设置中调整标签后重试即可，不会产生部分创建。
- 暂停/取消在步骤之间检查；取消后保留已生成内容。`needs_attention` 时停止该发布，不自动重试。网络临时故障按有限次数退避重试；读接口可重试，发布请求结果不明不能重试。
- 规则刷新循环：若 `rule_refresh_hours > 0`，启动后先检查一次，再按间隔检查；手动刷新走同一服务。`worker_enabled=false` 时不启动循环。
- 单进程 SQLite。设置 busy timeout/WAL，短事务，外部请求期间不持有长事务。
- 应用挂载位于 `frontend/dist` 的 SPA，非 `/api` 路径回退到 `index.html`（仅 GET，`/api` 路径的 404 仍返回 JSON）。
