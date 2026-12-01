# 课题组方向与学术资料库

课题组级方向目录与共享资料库：管理员/成员提交方向、管理员审批并指派博士负责人，成员向已批准方向贡献论文、博客、新闻、报告等资料，系统自动抽取元数据、生成中文摘要并去重。

## 功能开关

默认关闭，关闭时导航仍显示但页面提示未开启，写接口返回 403。

```dotenv
LAB_DIRECTIONS_ENABLED=false
LAB_UPLOAD_DIR=data/lab_directions
LAB_MAX_UPLOAD_MB=50
LAB_MAX_PDF_PAGES=100
LAB_URL_FETCH_TIMEOUT_SECONDS=20
LAB_URL_FETCH_MODE=direct
LAB_FIRECRAWL_BASE_URL=http://firecrawl-api:3002
LAB_FIRECRAWL_SCRAPE_PATH=/v2/scrape
LAB_FIRECRAWL_API_KEY=
LAB_FIRECRAWL_TIMEOUT_SECONDS=60
LAB_FIRECRAWL_DAILY_LIMIT=200
LAB_FIRECRAWL_MIN_BODY_CHARS=800
LAB_FIRECRAWL_ONLY_MAIN_CONTENT=true
LAB_AI_TIMEOUT_SECONDS=90
LAB_MAX_MATERIALS_PER_DIRECTION=2000
LAB_MAX_PENDING_PER_MEMBER=5
LAB_SIMILARITY_THRESHOLD=0.85
LAB_PROCESSING_TIMEOUT_SECONDS=600
LAB_PROMPT_VERSION=lab-mat-v1
```

Docker Compose 使用命名卷 `lab_direction_uploads` 挂载到 `/app/data/lab_directions`。不要挂载源码目录。

上传走前端 nginx 反代：`frontend/nginx.conf` 的 `client_max_body_size` 设为 `210m`，必须 ≥ 后端上限（`LAB_MAX_UPLOAD_MB` 允许到 200、`RD_MAX_UPLOAD_MB` 到 100），否则大 PDF 会被 nginx 以 413 拦下，后端来不及返回可读的超限提示。

## 数据库与迁移

- 迁移：`f1a2b3c4d5e6_add_lab_directions.py`，`down_revision=c2d5e8f3a4b6`。
- 新表：
  - `lab_directions`：方向、状态、负责人、审批与归档信息。
  - `lab_direction_materials`：资料元数据、处理/AI 状态、去重键、贡献人。
  - `lab_material_files`：永久 PDF 存储（SHA-256、大小、路径、软删时间）。
  - `lab_direction_events`：方向与资料的事件轨迹。
- 与个人「我的研究方向」完全独立，不影响推荐链路；`direction_files` 的 24 小时私有暂存策略也不复用。

```bash
cd backend
alembic upgrade head
alembic check
```

## 权限

| 动作 | 组员 | 方向负责人 | 管理员 |
|---|---|---|---|
| 浏览已批准方向与资料 | ✓ | ✓ | ✓ |
| 提交新方向 | ✓ | ✓ | ✓ |
| 审批/驳回/指派负责人 | ✗ | ✗ | ✓ |
| 编辑待审批方向 | 仅自己提交 | 仅自己提交 | ✓ |
| 编辑进行中方向 | ✗ | 本方向 | ✓ |
| 归档 | ✗ | 本方向 | ✓ |
| 恢复/删除 | ✗ | ✗ | ✓ |
| 向进行中方向投稿 | ✓ | ✓ | ✓ |
| 编辑/删除资料 | 仅自己贡献 | 本方向 | ✓ |
| 下载 PDF | 进行中方向 | 本方向（含归档） | 含归档 |

审批通过必须指派负责人；删除仅限已归档方向，且需输入完整方向名称确认。

## 入库方式

| 方式 | 行为 |
|---|---|
| PDF 上传 | 上传前选择资料类型（默认论文）；校验 `.pdf`、大小、`%PDF` 魔数与 MIME；落盘后异步解析标题/作者/年份/DOI/摘要，并生成中文摘要与标签 |
| 粘贴链接 | 可选资料类型；不选则按链接域名、页面 `og:type`/schema 元数据与正文自动判断；只允许公网 http/https。默认直接抓取，失败或正文过短时可按配置由内网 Firecrawl 兜底 |
| 手动录入 | 可选资料类型；不选则按 DOI/arXiv、URL、期刊/会议名与标题自动判断；标题必填 |
| 论文库导入 | 固定为论文，单次最多 20 篇；已有 `PaperSummary` 直接复用并跳过 AI |

类型判断优先级：

1. 用户显式选择（记为“本人设置”，后续解析和 AI 不再覆盖）；
2. URL/HTML/PDF 结构化规则（DOI/arXiv、citation 元数据、schema `NewsArticle`/`BlogPosting`/`Report`、域名与路径）；
3. AI 分类（复用摘要调用，返回 paper/blog/news/report/other 或 null）；
4. 默认“其他”（PDF 默认论文）。

资料表展开行显示“类型来源：本人设置 / 自动判断 / AI 判断 / 论文库”。

## 网页抓取

`LAB_URL_FETCH_MODE` 控制链接资料抓取方式：

| 模式 | 行为 |
|---|---|
| `direct` | 只用本机 `safe_http` 直接抓取（默认，保持旧行为） |
| `firecrawl` | 只用内网 Firecrawl `/v2/scrape` |
| `auto` | 先直接抓取；失败（`unsafe_url` 除外）或 HTML 正文少于 `LAB_FIRECRAWL_MIN_BODY_CHARS` 时改用 Firecrawl；直接抓取到 PDF 不再兜底 |

- 直接抓取：DNS 校验 + 重定向校验，HTML 用 `trafilatura` 抽正文，PDF 沿用原件保存与解析。
- Firecrawl：提交前只做不解析 DNS 的形状校验（拒绝 localhost、私网 IP、单标签服务名、凭据、非法字符）；实际 SSRF 防线是专用 Docker 网络与出口私网阻断，部署见 `docs/self-deploy.zh.md`。
- 每日调用预算记录在 Redis `lab:firecrawl:calls:{Asia/Shanghai 日期}`，超过 `LAB_FIRECRAWL_DAILY_LIMIT` 拒绝调用；Redis 故障时放行并记录 warning。
- 抓取元数据写入 `extracted_payload`：`fetch_provider`（direct/firecrawl）、`fetch_fallback`、`fetch_status`、`fetch_body_chars`、`fetch_final_url`、`fetch_duration_ms`；资料展开行显示“抓取方式”。
- Firecrawl 返回 markdown 时，正文摘录（≤6000 字符）写入 `excerpt` 供 AI 摘要；若目标是 PDF，只得到文本，不保存原 PDF（`has_file=false`）。
- 抓取失败会把资料标记为 `failed` 并写入可读错误，保留原链接，可重试。

去重键优先级：`doi:` → `arxiv:` → `paper:<id>` → `file:<sha256>` → `url:<规范化URL>` → `manual:<sha1(标题|年份|第一作者)>`。同方向唯一，跨方向允许重复。

## AI 摘要

- 输入仅标题、作者、年份、DOI/URL 与摘要/正文摘录（≤6000 字符）。
- 输出：`summary_zh`（≤120 字）、3–5 个标签，以及可选的缺失元数据。
- AI 失败/超时/未配置不改变资料 `ready` 状态，只标记 `ai_status`，可人工编辑或重试。
- AI 只填空字段，不覆盖人工已填内容。

## 方向知识条目

在方向详情页的「知识条目」中，当前负责人可输入研究问题，从已就绪的同方向资料中选 2–8 份，生成带引用的草稿。证据来自现有 PDF 分页文本、网页/手录原文，或可公开复用的已存论文全文。仅有书目信息的资料需要补充正文。

负责人检查引用、编辑草稿后点击「确认发布」。其他组员按方向和资料权限查看已发布版本，管理员可预览草稿。可在同条目生成下一版，组员在新版发布前继续阅读上一版。任一选定资料被撤回、变更或失去使用资格后，受影响版本显示待复核，正文和引文暂停展示。

上线先执行 Alembic 升级到 `e6b8d1f3a5c7`。在 API、Beat 和 LLM worker 共用的后端环境配置中启用 `LAB_KNOWLEDGE_ENABLED=true`，试点用 `LAB_KNOWLEDGE_DIRECTION_IDS=[方向ID]`，配置值须为有效 JSON 数字数组。功能复用现有模型、`llm` 队列和资料卷。草稿生成由版本记录持续跟踪，Beat 每两分钟补派仍待处理的任务。回滚可关闭开关，数据库保留已有知识条目和历史。

## 本地运行

1. 启动 PostgreSQL/Redis 并执行迁移。
2. 设置环境变量：

```dotenv
DATABASE_URL=postgresql+psycopg://...
REDIS_URL=redis://127.0.0.1:6379/0
CELERY_BROKER_URL=redis://127.0.0.1:6379/1
LAB_DIRECTIONS_ENABLED=true
LAB_UPLOAD_DIR=data/lab_directions
```

3. 启动 API；如需异步解析/摘要，再启动 Celery worker：

```bash
cd backend
.venv/Scripts/python.exe -m uvicorn app.main:app --reload
.venv/Scripts/python.exe -m celery -A app.workers.celery_app.celery_app worker -Q core,llm -l info
```

4. 前端：

```bash
cd frontend
pnpm dev
```

入口：

- 管理台：`/lab-directions`、`/lab-directions/:id`
- 组员门户：`/portal/lab-directions`、`/portal/lab-directions/:id`

没有启动 Celery 时，PDF/链接解析会在请求内同步执行；AI 任务会保持 `pending`，启动 worker 后重试即可。

## API

管理端前缀 `/api/admin/lab-directions`，门户前缀 `/api/member/lab-directions`：

- `GET ""`：列表（状态/关键词/负责人/分页）
- `POST ""`：管理员新建（直接生效）或成员提交（待审批）
- `GET/PATCH /{id}`：详情/编辑
- `POST /{id}/approve|reject|archive|restore|withdraw`
- `DELETE /{id}`：仅已归档
- `GET/POST /{id}/materials`：资料列表/新增（手动、链接、论文库）
- `POST /{id}/materials/upload`：原始 body 上传 PDF，文件名通过 `X-Filename`（UTF-8 用 `X-Filename-Encoding: utf-8`）
- `PATCH/DELETE /{id}/materials/{material_id}`
- `POST /{id}/materials/{material_id}/retry`
- `GET /{id}/materials/{material_id}/file`：鉴权下载
- `GET /api/member/papers/search?q=`：门户论文库搜索（用于导入）

## 白名单与清理

- 软删资料 30 天后由 Beat `cleanup-lab-materials`（每天 03:45）清理文件与记录；同时清理失败事务遗留的孤儿文件。
- Beat `expire-lab-materials`（每 10 分钟）把超过 `LAB_PROCESSING_TIMEOUT_SECONDS` 仍停留在解析中/摘要中的资料转为失败，便于人工重试。
- 每名成员最多保留 5 个待审批方向（`LAB_MAX_PENDING_PER_MEMBER`），避免刷提交。
- 方向删除为物理删除，需先归档并输入名称确认；文件在提交成功后清理。
- 下载始终校验方向可见性、软删状态与路径归属；不暴露静态目录。

## 验证

```bash
cd backend
.venv/Scripts/python.exe -m pytest tests/test_lab_directions_unit.py -q
LAB_TEST_DATABASE_URL='postgresql+psycopg://...' \
  .venv/Scripts/python.exe -m pytest -m integration tests/test_lab_directions_integration.py -q
.venv/Scripts/python.exe -m ruff check .
.venv/Scripts/python.exe -m mypy app

cd ../frontend
pnpm test
pnpm build
pnpm lint
```

## 已知限制

- 不做扫描件 OCR；扫描 PDF 会解析失败。
- 不做全文/向量检索；当前为标题/DOI/摘要/标签的 ILIKE 搜索。
- 不支持 DOCX/PPT/EPUB；直接抓取响应体上限 2 MB。
- Firecrawl 抓取 PDF 链接只保存文本与摘录，不保留原件；需要原件请直接上传或确保直接抓取成功。
- 反爬站点即使经 Firecrawl 也可能返回 403/挑战；资料会标记失败，不保证绕过。
- 无飞书审批/入库通知；一个方向一名负责人。
- 类型自动判断基于常见域名、页面元数据和文本信号；未命中时由 AI 兜底，仍可通过资料编辑人工修正。
- AI 摘要质量与真实外部来源稳定性需人工验收。

## 方向成员与综合推荐（2026-10-27）

门户列表和详情可自主加入/退出多个进行中方向；方向卡片展示成员姓名和人数。「我加入的」可筛选本人关系。加入只增加推荐偏好，不赋予方向管理权限；退出保留个人画像、已上传资料与历史推荐。方向归档暂停其推荐，已退出的关系不会因恢复方向而复活。

方向画像由名称、简介及已有资料自动提炼并生效。负责人/管理员可在详情查看与修正，人工修改在后续自动重建中保留。每个自动字段/关键词保留资料 ID 依据；页面悬停关键词可查看来源。资料移除或内容变化后先按有效名称/简介及人工修改推荐，再有界重建；无资料不调用模型，失败显示降级状态。不会要求各组重新上传。

论文和资讯均独立评估个人画像及已加入方向，任一方过门槛即可，两者都过门槛时优先；不会把多个低分方向累加。个人排除词拦截全部分支，方向排除只限制本方向。发送前重查成员关系和画像版本，退出后旧方向依据失效；个人依据仍成立时保留并修正说明。已有配额、订阅、频控、去重、夜间静默保持；加入不会立刻发送或补发历史。

配置 `LAB_MEMBERSHIPS_ENABLED` 与 `LAB_RECOMMENDATIONS_ENABLED` 默认均为 false，前者控制加入关系，后者控制推荐增强。还需既有 `LAB_DIRECTIONS_ENABLED=true`。每两分钟检查方向资料变化，默认每轮最多处理 3 个方向，每方向最多取 40 份分散类型的可用资料；超过范围展示覆盖数。手动重新提炼走 `llm` 队列并去重。

新增迁移 `6036d5523a3c`，只增加成员关系、画像版本及推荐依据列；不搬移旧资料。关闭推荐增强保留成员关系与资料，待发内容按个人依据重新校验。恢复旧应用镜像时须使用发布包回滚脚本，先将未发送的综合分数还原为个人分数；不修改已发送推荐历史，也不自动回滚数据库。

成员人数和名单包含当前负责人，并标识负责人身份；负责人已自主加入时只计一次。负责人变更立即按新负责人统计。计入展示不自动创建加入关系，方向推荐仍由本人加入偏好决定。
