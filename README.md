# AutoTomatoWriter

[![Release](https://img.shields.io/github/v/release/pymcn6/AutoTomatoWriter)](https://github.com/pymcn6/AutoTomatoWriter/releases)

把 [chinese-novelist-skill](https://github.com/PenglongHuang/chinese-novelist-skill) 的写书流程与番茄小说作者后台放进同一个网站：配置书籍、模型和番茄登录态，交给任务去规划、写作、检查字数并上传。

项目提供完整源码、测试和 Docker Compose。单管理员、SQLite；默认只监听宿主机回环地址并要求 HTTPS 反向代理访问。

线上实例：<https://writer.pym.plus>

![番茄写作台工作台界面](docs/screenshots/dashboard.png)

![番茄账号 Cookie 登录界面](docs/screenshots/fanqie-login.png)

界面截图使用内置测试数据；不包含有效 Cookie、写令牌或真实账号凭据。

## 能做什么

- 按书配置题材、卖点、角色、章节数、目标字数、完结或连载模式。
- 添加多个 OpenAI 兼容模型，按规划、写作、修复、摘要、日历分配优先级和失败回退。
- 后台任务逐章生成，调用上游脚本检查最低字数，保存进度，可暂停、恢复、取消和重试。
- 人物卡显式承载欲望、恐惧、矛盾、压力习惯与声线；初稿达标后再做一次可回退的三层自然叙事审校，只改表达，不偷改剧情。
- 先看规划再决定是否继续；也可手动确认规划后一直写到完稿。
- 需要时创建番茄书、创建章节并发布。登录态和 API Key 加密保存，浏览器拿不到明文。
- 发布结果不明时停在待确认，避免重复发章。
- 番茄接口规则放在仓库的一个 JSON 文件里，可手动拉取；定时拉取默认关闭，需显式设置间隔。
- 编辑风格、暗色模式、移动端布局和首次登录强制改密。

## 快速开始

需要 Docker Engine 与 Docker Compose v2。

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec app cat /data/initial-access-code.txt
```

默认只监听服务器回环地址，不能从公网直接打开 `http://服务器地址:18080`。请按[部署说明](docs/DEPLOY.md)先配置 HTTPS 反向代理，或通过 SSH 本机端口转发临时访问，再输入上一步的随机初始授权码并按提示改成自己的访问码。初始码只在首次初始化时生成；改密后文件会删除。

也可以直接使用已发布的镜像。把 `.env` 中的 `ATW_IMAGE_TAG` 设为 [Releases](https://github.com/pymcn6/AutoTomatoWriter/releases) 里的版本号，然后执行：

```bash
docker compose pull
docker compose up -d
```

镜像地址为 `ghcr.io/pymcn6/autotomatorwriter`，同时提供 `linux/amd64` 与 `linux/arm64`。推送 `main` 或 `v*` 标签时，GitHub Actions 会自动构建并推送。

推荐顺序：

1. 在“模型”里添加至少一个可用模型，并在“角色分工”中安排规划与写作模型。想先看流程可添加 `mock` 模型，它只生成结构完整的测试文本。
2. 在“番茄账号”按页面步骤，从本人浏览器的请求标头复制完整 Cookie 并粘贴保存。写令牌留空时，服务端会先自动申请写令牌，再用 Cookie 与写令牌探测登录，成功后加密保存。保存后点一次“探测登录状态”；获取方法见[使用说明](docs/USAGE.md#番茄账号怎么用-cookie-登录)。
3. 新建书籍。可先开启“规划后暂停”，确认规划后再继续。
4. 在任务页看进度与日志；章节写好后可自动发布，也可在书稿里手动发布或重试。

首次登录强制改密，没有所有部署通用的默认密码。公开访问必须经 HTTPS；不要直接公开容器端口，也不要关闭会话 Cookie 的 Secure 默认值。旧 `.env` 中覆盖安全默认值的变量也应先按[部署说明](docs/DEPLOY.md)检查并更新。

## 在线更新规则

修改 GitHub 仓库中的 [`rules/fanqie.json`](rules/fanqie.json)，把顶层 `revision` 加一后提交到 `main` 分支。运行中的服务默认只使用镜像内置规则，不会自动追 `main`；需要定时更新时显式把 `ATW_RULE_REFRESH_HOURS` 设为正数小时。也可在“规则与更新”点击手动检查。只接受合法且更高版本的规则；同一版本改内容会被拒绝，旧版本继续生效。

这只更新番茄接口的路径、表单字段、响应提取方式和固定请求头。后端程序与前端页面不会热更新，改代码后要重新构建镜像。详细字段见[规则说明](docs/RULES.md)。

默认从 jsDelivr 读取，避开部分国内服务器无法直连 GitHub Raw 的问题；CDN 缓存可能让新版本晚一些出现。能直连 GitHub 时，可在 `.env` 中改成 `https://raw.githubusercontent.com/pymcn6/AutoTomatoWriter/main/rules/fanqie.json`。

## 常用操作

```bash
docker compose ps
docker compose logs -f app
docker compose restart app
docker compose up -d --build   # 改代码或升级后重建
```

数据都在命名卷 `atw-data` 中：SQLite 数据库、主密钥、首次授权码文件和每本书的 Markdown 工作区。升级镜像前请先备份整个卷，见[部署说明](docs/DEPLOY.md)。

## 配置

Compose 会读取项目根目录的 `.env`。常用变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ATW_BIND_ADDR` | `127.0.0.1` | 宿主机回环监听地址；通过 HTTPS 反向代理访问，不要直接公开端口 |
| `ATW_PORT` | `18080` | 宿主机端口 |
| `ATW_IMAGE_TAG` | `latest` | GHCR 镜像标签，生产部署建议固定版本号 |
| `ATW_RULE_FEED_URL` | 本仓库 `main` 分支的 `rules/fanqie.json`（jsDelivr 镜像） | 规则更新源 |
| `ATW_RULE_REFRESH_HOURS` | `0` | 自动拉取规则的小时数；默认关闭，设为正数前请评估规则源可变且未验签的风险 |
| `ATW_WORKER_ENABLED` | `true` | 是否运行写作与发布队列 |
| `ATW_COOKIE_SECURE` | `true` | 会话 Cookie 只经 HTTPS 发送；仅回环 + 加密 SSH 隧道的临时纯 HTTP 调试可短暂关闭 |
| `ATW_TRUSTED_PROXIES` | 空 | 可信反向代理的 IP/CIDR，逗号分隔；只在请求确实经过该代理时才填写，切勿填 `0.0.0.0/0` |
| `ATW_SESSION_DAYS` | `7` | 登录会话有效天数 |

其余 `ATW_*` 变量见 [backend/app/config.py](backend/app/config.py)。

## 本地开发

后端需要 Python 3.12，前端构建和上游字数检查需要 Node 22 或更新版本。

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements-dev.txt
cd backend
../.venv/Scripts/python -m pytest

cd ../frontend
pnpm install
pnpm run dev
```

Linux/macOS 把 `.venv/Scripts/python` 换成 `.venv/bin/python`。前端开发服务器位于 `http://localhost:5173`，后端接口默认在 `http://127.0.0.1:8000`。更完整的说明见[使用说明](docs/USAGE.md)。

本地开发服务器默认经 HTTP 访问；仅在本地调试时可在启动后端的环境里显式设置 `ATW_COOKIE_SECURE=false`，不要把该设置用于公开或反代部署。

## 文档

- [使用说明](docs/USAGE.md)
- [部署与备份](docs/DEPLOY.md)
- [规则更新](docs/RULES.md)
- [安全说明](SECURITY.md)
- [第三方署名与许可](THIRD_PARTY_NOTICES.md)
- [开发接口约定](docs/api-contract.md)

## 说明与署名

写作方法、阶段提示词、字数检查与项目校验来自 [PenglongHuang/chinese-novelist-skill](https://github.com/PenglongHuang/chinese-novelist-skill)（MIT）。番茄作者后台的接口行为参考 [fuhei/tomato-writer-mcp](https://github.com/fuhei/tomato-writer-mcp)，番茄写令牌的获取方式参考 [fysh1010/mcp-server-fanqie](https://github.com/fysh1010/mcp-server-fanqie)（MIT）；Python 适配层重写，没有打包对方源码。完整署名与许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

本项目以 MIT 许可发布。使用前请确认你拥有相关账号的授权，并遵守番茄平台规则和所在地法律。平台接口会变化，作者不对账号处罚、内容发布结果或模型生成质量作保证。
