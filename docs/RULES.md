# 规则更新

番茄接口地址、表单字段和请求头放在仓库根目录的 `rules/fanqie.json`。服务启动时把内置版本载入数据库，默认不自动拉取可变规则源；需要定时更新时显式把 `ATW_RULE_REFRESH_HOURS` 设为正数小时，也可以在“规则与更新”手动检查。

默认更新源是 jsDelivr 上的仓库镜像，方便不能直连 GitHub Raw 的服务器。镜像有缓存，刚推送的规则可能要等一段时间才会出现；能直连 GitHub 时可把 `ATW_RULE_FEED_URL` 改成 `https://raw.githubusercontent.com/pymcn6/AutoTomatoWriter/main/rules/fanqie.json`。

## 上线前先改版本

1. 编辑 `rules/fanqie.json`。
2. 把 `revision` 加一，例如 `2` 改为 `3`。
3. 视情况更新 `updated_at`。
4. 提交并推到 `main` 分支。
5. 若已显式启用定时更新则等待下一次检查；否则手动点“立即检查”，或重新构建包含新内置规则的镜像。

服务只接受符合约定结构且版本更高的规则。版本相同但内容哈希不同会拒绝；旧版本继续生效。更新失败不会清空当前规则。

## 文件结构

- `schema`：规则结构版本，当前为 `1`。
- `revision`：整数，只能递增。
- `updated_at`：日期字符串，仅供人和界面阅读。
- `base_url`：固定为 `https://fanqienovel.com`。
- `common_params`：每次请求都带的公共参数，当前有 `aid` 与 `app_name`。
- `csrf_header`：CSRF 请求头名称。
- `headers`：固定请求头。不能写 Cookie、Authorization、Host 或 Content-Length。
- `routes`：接口名到方法、路径、查询参数的映射。路径通常以 `/api/author/` 开头；只读分类、标签目录及 `routes.label_config`（`/app/node/config/list?config_key=serial_book_label_setting`）由代码精确放行，不能填写任意 `/app` 路径。
- `forms`：建书、建章、发布三个表单的字段映射和固定值。`fields` 的值是要发送的字段名；`fixed` 是固定表单内容。建书表单的 `category`、`roles`（JSON 数组）、`label_list` 由服务从书的分类、主角和标签生成。
- `extract`：从响应里找 id、列表、volume 名的候选路径，支持点号路径和数组下标。
- `item_fields`：列表项的 id、名称字段别名。分类可用 `group_name` 识别主分类；标签的 `group_id`、`group_name` 用于关联 `label_config` 的实时上限与必选设置。
- `child_list_keys`：响应里可嵌套列表的键名，用来展开分类或标签树。

## 发布前的实时校验

- 建书只持有一个主分类。服务端会读取当前频向的分类目录，校验提交的 ID 恰为一个现存主分类；逗号拼接、附属分类和已下架 ID 都在本地拒绝。手动填写只改变输入方式，不是校验豁免。
- 标签以 `label_config` 中的分组为白名单与限额来源。分类目录中的标签若不属于当前配置会被过滤，不会展示或提交；配置为空、条目缺分组、上限非整数/为负、重复分组、必选却上限为零，会返回 `FANQIE_LABEL_CONFIG_INVALID`，不发出建书请求。必选组从完整配置推导，即使该组当前没有可展示的标签，也不能绕过。
- 升级时若数据库里还是缺少 `label_config` 的旧内置规则，bootstrap 先按数据模型读取其 revision 比较，再整体安装新内置规则；不能用新代码的必填路由去校验待淘汰的旧规则。

## 常用调整位置

- 分类或标签列表位置变了：改 `routes.categories`、`routes.labels`、`routes.label_config` 或 `extract`。
- 建书必填字段变了：改 `forms.create_book.fields`、`fixed`，必要时在 `FanqieService.create_book` 补字段。
- 文章发布参数变了：改 `forms.publish_article.fixed` 或 `fields`；固定值只能放非敏感内容。
- 平台风控要求新的浏览器请求头：改 `headers`，但不要在仓库里写账号 Cookie。
- 列表字段改了名：改 `item_fields` 与其 `extract` 路径。

改字段映射不够用时再改 `backend/app/services/fanqie.py`，并补测试。规则热更新只解决数据层变化，不能执行任意脚本，也不会自动改代码逻辑。

## 本地验证规则

```bash
cd backend
../.venv/Scripts/python -m pytest tests/test_fanqie_service.py
```

规则结构由 `backend/app/rules.py` 校验。测试里的模拟响应不会请求真实平台。

## 安全边界

- 不把 Cookie、CSRF 令牌、API Key 写进规则文件。
- 规则源固定由部署环境配置，页面不接收任意 URL，避免把凭据发送到别处。
- 发布请求结果未知时始终进入待确认，不要用规则调整来绕过这条逻辑。
- 规则文件只描述平台请求，不承诺接口长期稳定。遇到图形验证、强风控或账号权限限制时，需要更新适配代码，不能只改 JSON。
