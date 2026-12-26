# 部署与备份

## 安全默认与推荐拓扑

Compose 与 `.env.example` 的安全默认值一致：

- 只监听宿主机回环地址 `127.0.0.1:18080`，公网无法直接连接。
- `ATW_COOKIE_SECURE=true`：会话 Cookie 只在 HTTPS 连接中发送。
- `ATW_RULE_REFRESH_HOURS=0`：关闭规则定时拉取，只使用镜像内置规则。
- `ATW_TRUSTED_PROXIES` 为空：不信任 `X-Forwarded-For`，只使用 TCP 对端地址。

公网可用拓扑是：浏览器经 HTTPS 访问 Caddy、Nginx 或云负载均衡（由它终结 TLS、启用 HSTS、限制请求体大小），代理再通过回环地址转发到 `127.0.0.1:18080` 上的容器。本项目不内置 TLS 自动签发。**不要**把 `18080` 直接映射到公网，也不要在公网链路上设置 `ATW_BIND_ADDR=0.0.0.0` 或 `ATW_COOKIE_SECURE=false`；那会让访问码、会话 Cookie、书稿与 API 凭据以明文传输。

## Docker Compose

服务器需要 Docker Engine 与 Compose v2，并能访问 GitHub、所选模型接口和番茄网站。

```bash
git clone https://github.com/pymcn6/AutoTomatoWriter.git
cd AutoTomatoWriter
cp .env.example .env
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:18080/api/health   # 在服务器本机验证；端口随 ATW_PORT 调整
docker compose exec app cat /data/initial-access-code.txt
```

默认只在服务器回环地址发布 `18080 -> 8000`，不需要、也不应该在云安全组或主机防火墙放行 `18080`。首次登录见下一节。

### 首次访问：HTTPS 反向代理或本机转发

服务器默认不对外监听，第一次打开界面应任选一种受保护的入口：

1. **推荐：先配置 HTTPS 反向代理。** 把域名解析到服务器，用 Caddy、Nginx 或带证书的云代理监听 `443`，把请求转发到 `http://127.0.0.1:18080`，再由浏览器打开 `https://你的域名`，用初始授权码登录并立即改密。`ATW_COOKIE_SECURE=true` 在该链路下正常工作。
2. **暂时没有域名或证书：用 SSH 本机端口转发做首次验证。**

   ```bash
   ssh -N -L 18080:127.0.0.1:18080 <user>@<server>
   ```

   保持 SSH 会话，在个人电脑打开 `http://127.0.0.1:18080`。默认 `ATW_COOKIE_SECURE=true` 时，浏览器可能不会在明文 HTTP 上保存登录 Cookie；仅在这种“服务只绑定回环地址 + 明文只经过加密 SSH 隧道”的临时场景下，可在服务器的 `.env` 临时设置 `ATW_COOKIE_SECURE=false` 并执行 `docker compose up -d` 完成登录改密，随后**立即改回 `true`** 再执行 `docker compose up -d`。不要在服务对外监听时关闭它。

反向代理至少应做到：终结 TLS 1.2+、设置 HSTS、限制请求头与请求体（例如 Nginx `client_max_body_size 1m`、Caddy `request_body { max_size 1m }`，不超过 `ATW_MAX_REQUEST_BYTES`），并在转发时保留 `Host`、`X-Forwarded-For`、`X-Forwarded-Proto`。

后端只在 TCP 对端命中 `ATW_TRUSTED_PROXIES` 时才解析转发头。代理与容器在同一台宿主机时，容器看到的来源通常是 Docker 网桥网关而不是 `127.0.0.1`：用 `docker network inspect autotomato-writer_default` 查看实际 Gateway，再把该单个地址或最小网段填入 `.env` 的 `ATW_TRUSTED_PROXIES`（多个用逗号分隔）。**不要填 `0.0.0.0/0`**，也不要填客户端可伪造的任意地址。不确定时留空：登录仍可用，但登录失败限流会按代理 IP 合并计数。

也不要通过公开的明文 HTTP 页面输入访问码、Cookie 或 API Key；界面从不会回填这些值。

## 镜像与版本标签

镜像位于 `ghcr.io/pymcn6/autotomatorwriter`，支持 `linux/amd64` 和 `linux/arm64`。GitHub Actions 只在推送 `v` 开头的数字版本标签时更新 `latest`：

| 事件 | 产生的镜像标签 |
| --- | --- |
| 发布标签 `v1.0.0-fixed` | `1.0.0-fixed`、`v1.0.0-fixed`、`latest` |
| 发布稳定版本标签，例如 `v1.2.3` | `1.2.3`、`1.2`、`v1.2.3`、`latest` |
| 推送到 `main` 或手动运行 workflow | 仅 `main`；不会移动 `latest` |

每个版本都保留自己的版本标签。`latest` 仅跟随版本标签发布，供默认体验使用；生产部署建议把 `.env` 的 `ATW_IMAGE_TAG` 固定为版本号（如 `1.0.0-fixed`），或进一步固定摘要 `1.0.0-fixed@sha256:<digest>`，然后执行：

```bash
docker compose pull && docker compose up -d
```

只运行一个应用副本。SQLite 和工作文件都放在一个卷里，多副本同时写会损坏任务状态。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `ATW_BIND_ADDR` | 宿主机监听地址，默认 `127.0.0.1`；公网部署保持回环并通过 HTTPS 反代访问，不要直接改成 `0.0.0.0` |
| `ATW_PORT` | 宿主机回环发布端口，默认 `18080` |
| `ATW_IMAGE_TAG` | GHCR 镜像标签/摘要引用，默认 `latest`；生产建议固定为 `1.0.0-fixed` 或 `1.0.0-fixed@sha256:<digest>` |
| `ATW_RULE_FEED_URL` | 规则 JSON 的 HTTPS 地址；只在手动刷新或启用定时更新时访问 |
| `ATW_RULE_REFRESH_HOURS` | 自动拉取规则的小时数，默认 `0` 关闭。规则源可变且未验签，设为正数前请评估风险 |
| `ATW_WORKER_ENABLED` | 是否处理队列 |
| `ATW_COOKIE_SECURE` | 默认 `true`，会话 Cookie 只经 HTTPS 发送；仅本机回环纯 HTTP 调试时临时设为 `false` |
| `ATW_TRUSTED_PROXIES` | 可信反向代理的 IP/CIDR，逗号分隔，默认空（忽略 `X-Forwarded-For`）；只填实际代理来源，切勿填 `0.0.0.0/0` |
| `ATW_MAX_REQUEST_BYTES` | 单个请求体上限（字节），默认 `1048576`（1 MiB）；反向代理层应同步限制 |
| `ATW_SESSION_DAYS` | 会话天数 |
| `TZ` | 容器时区 |

`ATW_DATABASE_URL` 在 `compose.yaml` 中固定为 `/data/autotomato.db`。其他 `ATW_*` 项可在高级部署中直接加到 `environment`，完整列表见 `backend/app/config.py`。

### 从旧版 `.env` 升级

旧版 `.env.example` 里显式写有 `ATW_BIND_ADDR=0.0.0.0`、`ATW_COOKIE_SECURE=false`、`ATW_RULE_REFRESH_HOURS=24`；如果你当初复制过它，这些旧值会覆盖新的安全默认。请把它们改为 `127.0.0.1`、`true`、`0`（并补上需要的 `ATW_TRUSTED_PROXIES`）后再重建容器。若曾按旧默认把明文 HTTP 端口暴露到公网，请视为凭据可能泄露：修改访问码，重新登录，并在平台轮换或重新保存模型 API Key 与番茄凭据。

## 查看日志与健康状态

```bash
docker compose logs -f app
docker inspect --format '{{.State.Health.Status}}' autotomato-writer
curl http://127.0.0.1:18080/api/health   # 在服务器本机执行；端口换成 ATW_PORT 的值
```

镜像和 Compose 都定义了健康检查（容器内访问 `http://127.0.0.1:8000/api/health`）。日志可能显示任务错误摘要，不会显示 Cookie、API Key 或正文全文。不要把完整环境或数据卷发给别人。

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

镜像更新代码，命名卷保留数据。升级前先备份。规则热更新只处理 `rules/fanqie.json`，不等同于程序升级；自动规则刷新默认关闭，需要时请显式开启并自行评估规则源风险。

### 从扫码版升级到 Cookie 登录版

沿用原来的数据卷，不需要重建数据库，也不需要卸载旧镜像。把 `.env` 里的 `ATW_IMAGE_TAG` 设为包含 Cookie 登录的发布版本（例如 `1.0.0-fixed` 或 `v1.0.0-fixed`），拉取新镜像后重建容器：

```bash
docker compose pull
docker compose up -d
docker compose ps
```

已经加密保存的番茄 Cookie、写令牌、书籍、任务和书稿都会保留。启动时会清理旧版扫码流程遗留的待确认临时会话，原扫码登录接口和页面也会移除。升级后先用“探测登录状态”检查旧凭据是否仍然有效；如提示失效，在“番茄账号”按新的获取步骤重新粘贴完整 Cookie 并保存即可。不要同时运行旧、新两个应用副本去写同一个数据卷。

## 宝塔面板提示

可直接用面板的 Docker 页面查看 `autotomato-writer` 容器状态和日志，或在终端进入项目目录执行上面的 Compose 命令。若面板提示 Docker 服务或 Compose 插件不存在，先在面板的 Docker 页面完成安装与初始化。不要通过面板再次以相同端口创建另一个同类容器。
