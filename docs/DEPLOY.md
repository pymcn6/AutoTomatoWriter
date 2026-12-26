# 部署与备份

## Docker Compose

服务器需要 Docker Engine 与 Compose v2，并能访问 GitHub、所选模型接口和番茄网站。

```bash
git clone https://github.com/pymcn6/AutoTomatoWriter.git
cd AutoTomatoWriter
cp .env.example .env
docker compose up -d --build
docker compose ps
docker compose exec app cat /data/initial-access-code.txt
```

默认映射 `18080` 到容器 `8000`。记得在云安全组和主机防火墙放行该端口。打开 `http://服务器 IP:18080`，用初始授权码登录并立即改密。

需要从已发布镜像启动时，把 `.env` 中的 `ATW_IMAGE_TAG` 设为 [Releases](https://github.com/pymcn6/AutoTomatoWriter/releases) 中的版本号，再执行 `docker compose pull && docker compose up -d`。镜像位于 `ghcr.io/pymcn6/autotomatorwriter`，支持 `linux/amd64` 和 `linux/arm64`。

只运行一个应用副本。SQLite 和工作文件都放在一个卷里，多副本同时写会损坏任务状态。

## 公网与 HTTPS

默认仅 HTTP，监听 `0.0.0.0:18080`。访问码、会话 Cookie 和书稿在公网上是明文，只有在你接受这一风险时才直接公开端口。更稳妥的方式是在 `.env` 设置 `ATW_BIND_ADDR=127.0.0.1`、`ATW_PORT=56704`（端口可自定），用 Nginx、Caddy 或带 HTTPS 的 EdgeOne 对它反向代理，再把 `ATW_COOKIE_SECURE` 改成 `true` 后重建。代理层还应限制请求体大小并设置访问日志保留策略。

本项目没有内置 TLS 自动签发。即使启用 HTTPS，也不要在公开页面展示 Cookie 或 API Key；界面从不会回填这些值。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `ATW_BIND_ADDR` | 宿主机监听地址，默认 `0.0.0.0`；反向代理部署用 `127.0.0.1` |
| `ATW_PORT` | 宿主机发布端口 |
| `ATW_IMAGE_TAG` | GHCR 镜像标签，例如 `v1.0.0` 或 `latest` |
| `ATW_RULE_FEED_URL` | 规则 JSON 的 HTTPS 地址 |
| `ATW_RULE_REFRESH_HOURS` | 自动检查小时数，`0` 关闭 |
| `ATW_WORKER_ENABLED` | 是否处理队列 |
| `ATW_COOKIE_SECURE` | `true` 时会话 Cookie 只通过 HTTPS 发送 |
| `ATW_SESSION_DAYS` | 会话天数 |
| `TZ` | 容器时区 |

`ATW_DATABASE_URL` 在 `compose.yaml` 中固定为 `/data/autotomato.db`。其他 `ATW_*` 项可在高级部署中直接加到 `environment`，完整列表见 `backend/app/config.py`。

## 查看日志与健康状态

```bash
docker compose logs -f app
docker inspect --format '{{.State.Health.Status}}' autotomato-writer
curl http://127.0.0.1:18080/api/health   # 端口换成 ATW_PORT 的值
```

日志可能显示任务错误摘要，不会显示 Cookie、API Key 或正文全文。不要把完整环境或数据卷发给别人。

## 备份与恢复

数据卷包含数据库、凭据密文、主密钥和所有 Markdown 书稿。备份时要整个卷一起备份，缺了 `master.key` 后保存的密钥无法解密。

```bash
docker compose stop app
docker run --rm \
  -v autotomato-writer_atw-data:/data:ro \
  -v "$PWD:/backup" \
  alpine tar czf /backup/atw-data.tgz -C /data .
docker compose start app
```

恢复前先停应用，把归档解回同名卷，再启动。访问码哈希和登录会话也在一起；如果数据卷可能泄露，修改访问码、番茄密码并在平台撤销旧登录态，并更换模型 API Key。

## 升级

```bash
git pull
docker compose up -d --build
```

镜像更新代码，命名卷保留数据。升级前先备份。规则热更新只处理 `rules/fanqie.json`，不等同于程序升级。

### 从扫码版升级到 Cookie 登录版

沿用原来的数据卷，不需要重建数据库，也不需要卸载旧镜像。把 `.env` 里的 `ATW_IMAGE_TAG` 设为包含 Cookie 登录的发布版本（例如 `v1.0.0`），拉取新镜像后重建容器：

```bash
docker compose pull
docker compose up -d
docker compose ps
```

已经加密保存的番茄 Cookie、写令牌、书籍、任务和书稿都会保留。启动时会清理旧版扫码流程遗留的待确认临时会话，原扫码登录接口和页面也会移除。升级后先用“探测登录状态”检查旧凭据是否仍然有效；如提示失效，在“番茄账号”按新的获取步骤重新粘贴完整 Cookie 并保存即可。不要同时运行旧、新两个应用副本去写同一个数据卷。

## 宝塔面板提示

可直接用面板的 Docker 页面查看 `autotomato-writer` 容器状态和日志，或在终端进入项目目录执行上面的 Compose 命令。若面板提示 Docker 服务或 Compose 插件不存在，先在面板的 Docker 页面完成安装与初始化。不要通过面板再次以相同端口创建另一个同类容器。
