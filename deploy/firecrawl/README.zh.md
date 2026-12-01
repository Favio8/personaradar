# 自部署 Firecrawl（课题组资料 URL 抓取兜底）

本目录把 Firecrawl 作为**独立 compose 项目**运行，不并入主栈。主栈的 API / core worker 通过 `research-radar-fetch` 网络访问 `firecrawl-api:3002`。

## 版本与镜像

镜像按 digest 固定（2026-10-20 在 linux/amd64 验证）：

| 服务 | 镜像 |
|---|---|
| API/worker（harness 单容器） | `ghcr.io/firecrawl/firecrawl:latest@sha256:bb55424691980b2e042b4879706019443ed22c09acbab9491202734362f3366f` |
| Playwright | `ghcr.io/firecrawl/playwright-service:latest@sha256:378f5eb724da2499c728aa9bb42cd7c4a2af603fe9ed63c0e36eea4ec4a8a271` |
| NuQ PostgreSQL | `ghcr.io/firecrawl/nuq-postgres:latest@sha256:5a0be88215431b8dd57ae5d701ee191521cd1ac8e882a65558ae95c4587c57cb` |
| Redis | `redis:7-alpine@sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499` |
| RabbitMQ | `rabbitmq:3-management@sha256:e582c0bc7766f3342496d8485efb5a1df782b5ce3886ad017e2eaae442311f69` |

升级前先读目标 release 的 `SELF_HOST.md` 与 `docker-compose.yaml`；更新 `.env` 中的 digest 后重新 `pull`/`up -d`。不要使用浮动 `latest`（这里的 `latest@sha256` 已由 digest 固定）。

## 网络与安全

- `research-radar-fetch`：主 compose 创建，只有主栈 `backend`、`celery-worker` 和 `firecrawl-api` 加入。
- `research-radar-firecrawl_internal`：`internal: true`，只放 Redis / RabbitMQ / NuQ PostgreSQL / Playwright，不直接出网。
- `research-radar-firecrawl_egress`：只给 API harness 和 Playwright 出网。
- **不发布 3002 到宿主机**；调试时可临时加 `127.0.0.1:3002:3002`，用完删除。
- **不要添加 `extra_hosts: host.docker.internal`**，避免 Firecrawl 访问宿主机。
- 默认 `USE_DB_AUTHENTICATION=false`，API 无鉴权；安全边界是网络隔离 + 私网出口限制。若需要鉴权，按目标 release 的认证文档单独实施。
- 运维应在宿主机 `DOCKER-USER` 链限制 Firecrawl 容器：放行 `research-radar-firecrawl_internal` 网段，阻断其他 RFC1918 / 链路本地 / 云元数据地址。不要直接复制网段示例，按本机 Docker 实际网段配置。
- 应用侧只把**公开 http(s) URL** 交给 Firecrawl；上传 PDF、内网地址和带凭据 URL 永不外发。
- **`FC_ALLOW_LOCAL_WEBHOOKS` 默认必须保持 `false`**。Firecrawl 会先解析目标域名并拒绝私网地址；如果实验室使用 split-horizon DNS 或 fake-IP 代理，把公网域名解析到内网地址，Firecrawl 会直接拒绝。此时可选择：
  1. 给 Firecrawl 配置能正常解析公网的 DNS；或
  2. 配置 `PROXY_SERVER` 让抓取走实验室出口代理，并仅在 `DOCKER-USER` 私网阻断已生效时临时设 `FC_ALLOW_LOCAL_WEBHOOKS=true`。
  不要把 `FC_ALLOW_LOCAL_WEBHOOKS=true` 当作默认值，也不要在未做出口阻断时开启。
- 可选出口代理：在 `.env` 设置 `PROXY_SERVER` / `PROXY_USERNAME` / `PROXY_PASSWORD`。本地 Docker Desktop 调试时可用 `PROXY_SERVER=http://host.docker.internal:7890`；**生产 compose 不要添加 `extra_hosts`**。

## 资源

- 至少预留 **4 GB** 内存；建议 8 GB。Playwright/Chromium 单独 3 GB、2 CPU、1 GB shm。
- 首次拉取镜像较大，启动后等待 `firecrawl-api` healthy（start_period 60s）。
- 默认并发压到 2（`NUM_WORKERS_PER_QUEUE` / `CRAWL_CONCURRENT_REQUESTS` / `MAX_CONCURRENT_JOBS` / `BROWSER_POOL_SIZE`），避免实验室机器被单次抓取拖垮。

## 启动

先启动主栈（创建网络），再启动 Firecrawl：

```bash
# 1) 主栈（在 research-radar/ 根目录）
docker compose --env-file backend/.env up --build -d

# 2) Firecrawl
cp deploy/firecrawl/.env.example deploy/firecrawl/.env
# 修改 FC_PG_PASSWORD / FC_RABBITMQ_PASSWORD / FC_BULL_AUTH_KEY
# 保持 NUQ_BACKEND=pg（当前 release 只接受 pg/fdb；填 postgres 会启动失败）
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env up -d
```

当前镜像的 `firecrawl-api` 由 harness 在同一容器内启动 API、queue worker、extract worker 和 NuQ worker，因此没有单独的 worker 服务；Playwright 仍是独立容器。

## 镜像拉取很慢时的离线导入

实验室内网直连 `ghcr.io` 可能只有 ~220 KB/s（五个镜像约 5.9 GB，在线拉取要 1–2 小时）。可以在能正常出网的开发机上导出后离线导入：

```bash
# 开发机：按 .env 里的 digest 重新打标签并导出
docker tag "ghcr.io/firecrawl/firecrawl@sha256:<digest>" research-radar/fc-firecrawl:<stamp>
# …playwright / nuq-postgres / redis / rabbitmq 同理
docker save research-radar/fc-*:<stamp> | gzip -1 > firecrawl-images.tar.gz

# 内网主机：上传后执行离线安装脚本
python3 deploy_firecrawl_offline_remote.py ./firecrawl-images.tar.gz
```

脚本会 `docker load`、把 `.env` 里的五个镜像引用改成带 digest 短号的本地标签（完整上游 digest 以注释形式留在 `.env` 里备查），再生成/保留强密码、启动栈、跑 readiness 与 `/v2/scrape` 冒烟，并验证主栈能通过 `research-radar-fetch` 访问 `firecrawl-api:3002`。

注意：离线导入后 `.env` 用的是本地标签而非 `@sha256` 引用，升级时需要重新导出并替换标签，别退回浮动 `latest`。

## 健康检查

```bash
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env ps
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env exec firecrawl-api \
  node -e "fetch('http://127.0.0.1:3002/v0/health/readiness').then(r=>{console.log(r.status);process.exit(r.ok?0:1)}).catch(e=>{console.error(e);process.exit(1)})"
```

期望 `200` 和 `{"status":"ok"}`。

## 抓取冒烟

```bash
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env exec firecrawl-api \
  node -e "fetch('http://127.0.0.1:3002/v2/scrape',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({url:'https://example.com',formats:['markdown'],timeout:60000})}).then(r=>r.json()).then(d=>{console.log(d.success, (d.data&&d.data.markdown||'').slice(0,120));process.exit(d.success?0:1)})"
```

## 接入主系统

`backend/.env`：

```dotenv
LAB_URL_FETCH_MODE=auto
LAB_FIRECRAWL_BASE_URL=http://firecrawl-api:3002
LAB_FIRECRAWL_SCRAPE_PATH=/v2/scrape
LAB_FIRECRAWL_TIMEOUT_SECONDS=60
LAB_FIRECRAWL_DAILY_LIMIT=200
LAB_FIRECRAWL_MIN_BODY_CHARS=800
LAB_FIRECRAWL_ONLY_MAIN_CONTENT=true
```

然后重启主栈 API 与 core worker：

```bash
docker compose --env-file backend/.env up -d --build backend celery-worker
```

`direct` 模式完全不依赖 Firecrawl；`auto` 才会兜底。首次建议先用 `auto` 验证一条公开博客/新闻链接，确认资料展开行显示“抓取方式：Firecrawl”。

## 回滚

```bash
# 1) 主系统停止使用 Firecrawl
# backend/.env: LAB_URL_FETCH_MODE=direct
docker compose --env-file backend/.env up -d --build backend celery-worker

# 2) 停止 Firecrawl（保留 NuQ PostgreSQL / RabbitMQ 卷）
docker compose -f deploy/firecrawl/compose.app.yml \
  --env-file deploy/firecrawl/.env down
```

只有确认不再需要 Firecrawl 队列数据时才用 `down -v` 删除卷。

## 数据与许可

- NuQ PostgreSQL 和 RabbitMQ 使用命名卷；Redis 不持久化。
- Firecrawl 队列/数据库会保存页面内容；按实验室数据保留要求定期清理或整卷重建。
- Firecrawl 自托管版为 AGPL-3.0；内部使用保留许可声明，不修改后对外分发。
- 反爬/JS 站点仍可能失败；失败会回到资料 `failed`，可人工重试。
