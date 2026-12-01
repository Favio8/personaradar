# 研究方向与个人学术画像（Research Directions）

> 对应规划文档：仓外 `docs-planning/研究方向采集与个人学术画像PRD.md` v1.1。
> 本文只描述已经落地的 A1（填报闭环）与 A2（推荐接入）；A3 真实学生试点未执行。

## 实验室部署状态（2026-10-18）

主系统已上线 `20261018-directions`，两个方向开关开启，论文选填；访问部署实例的 `/portal/profile`。旧账号和画像保留，未确认新版方向时继续使用旧画像。迁移 head `c2d5e8f3a4b6`，7 个应用服务健康，调度/监听恢复。真实模型内容质量和推荐效果仍需人工验收。服务器发布目录有备份与回滚脚本，禁止直接覆盖当前数据库。

## 1. 功能范围

- 学生在门户“我的画像”页的“我的研究方向”标签（`/portal/profile?tab=directions`）维护多个研究方向：名称、自由描述、主要/关注、排除主题；旧的 `/portal/research-directions` 会重定向到这里。
- 代表论文支持 6 种输入：标题、DOI、arXiv、公开链接、PDF 上传、公开 PDF 链接；解析结果逐条展示状态，需要本人点击“核对无误”。
- AI 只基于本人描述与实际取得的论文标题/摘要生成规范说明；方法、结论没有材料依据时留空并列入待确认项。
- “保存草稿”与“确认并用于推荐”严格分开；确认后发布不可变版本，旧版本继续使用直到新版本确认。
- 个人学术画像只聚合当前生效且本人已确认的版本；草稿不会混入。
- 确认版本进入现有召回、初筛、匹配与解释；方向级排除只影响该方向，全局“不看”仍然全局生效。
- 种子论文默认不再作为“新发现”推荐给本人。

2026-10-18 整改：页面只有“我的研究方向 / 推荐偏好”两个页签；“查看生效画像”打开抽屉（旧 `?tab=summary` 仍可用）。基础信息与可修改的方向说明在同一页面，“确认方向”始终可见。没有内容的旧历史文本、重复迁移提示和相同偏好的群层级已移除。真正不同的旧群偏好仍分群显示，保存关键词与全局排除时继续同步各群。

方向切换、页签切换、站内离开及浏览器返回均保护未保存编辑；刷新/关闭由浏览器提示。解析与生成状态自动刷新，失败保留输入，可重试或本人补充。生成过期时需要重新整理或明确人工核对，不能静默发布只有名称的版本。相同内容重复确认不新建版本。

操作选择：只保留本次填写，点击“保存草稿”；填写名称和研究描述后可直接点击“确认方向”。AI 整理与代表论文均可选。若选择“AI 整理说明”，后台先保存输入和生成的结构化说明，页面展示供本人修改，认可后点击“确认方向”保存生效，无须另外走确认页。修改未确认时仍使用原生效版本。

无 AI 的直接确认只把本人原文写入规范名称、概述和匹配摘要，方法等未知项目保持空白，不伪造推断。再次编辑基础信息并确认时同步更新这份基础说明；已确认历史版本不变。`RD_CONFIRM_MIN_PAPERS` 默认改为 `0`；已有部署如显式设为 `2`，需改为 `0` 才采用选填规则。已添加论文仍需本人核对或移除，避免保存未解决的错误材料。

同日真机反馈已修复模型异常来源格式：`field_basis` 只能使用字段名，不能用“低功耗”等关键词。生成结果只有完整校验通过才能标为成功；旧来源键读取时过滤，保留正文且不再阻止草稿保存。新增异常输出与旧数据兼容 PostgreSQL 回归覆盖此路径。

## 2. 开关与配置

两个服务端开关分开灰度（PRD §6.4）：

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `RESEARCH_DIRECTIONS_ENABLED` | `false` | 门户入口、方向/论文/生成/确认 API |
| `RESEARCH_DIRECTION_RECOMMENDATIONS_ENABLED` | `false` | 推荐上下文、方向命中、方向级排除、种子去重 |

其余参数见 `backend/.env.example` 的 `RD_*` 段。上线顺序建议：先开第一个开关验收 A1，再开第二个开关验收 A2；关闭第二个开关即回退到旧画像链路，新数据保留。

PDF 上传目录 `RD_UPLOAD_DIR` 必须放在运行时私有数据卷，不要使用源码目录；原文件在 `RD_UPLOAD_RETENTION_HOURS` 后由 Beat 任务清理，只保留元数据与受限文本快照。

## 3. 数据模型

| 表 | 作用 |
| --- | --- |
| `research_directions` | 方向本体：所有者账号、草稿 JSON、草稿版本号、生效版本指针、主要方向标记、归档时间 |
| `research_direction_versions` | 已确认的不可变版本：原始输入、结构化说明、类型、排除主题、材料快照、生成元信息 |
| `direction_paper_references` | 代表论文：草稿或版本归属、可空 `paper_id`、DOI/arXiv、解析状态、材料层级、本人核对时间、私有文件 ID |
| `direction_revision_events` | 保存/生成/确认/归档/恢复/主要方向变更记录 |
| `direction_generation_tasks` | 异步生成任务：输入版本与哈希、状态、错误类别、模型与提示词版本 |
| `direction_files` | 私有 PDF：哈希、大小、存储键、过期与清理时间 |
| `paper_match_directions` | 每条成员-论文匹配的方向命中快照：方向/版本、分数、命中概念、理由 |

迁移链：`b1c4d7e2f3a5` 创建方向表；`c2d5e8f3a4b6` 为既有 `member_recommendations` 增加 `direction_evidence`。旧记录默认 `[]`，保留原推荐理由，不补造历史。新推荐保存当时的方向名、版本、确认时间、概念和理由，门户“历史论文”可展开查看；后续修改方向不重写历史推荐依据。

主要方向唯一性由 `research_directions.is_active_primary` 的部分唯一索引 + 确认事务内的账号行锁共同保证；切换主要方向时，原主要方向发布一个“仅调整类型、内容不变”的新版本，原版本不修改。

## 4. 关键接口

所有接口使用门户 Cookie 会话与 CSRF；归属从登录身份计算。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/member/research-directions?include_archived=true` | 本人方向列表（含草稿/生效摘要） |
| `POST /api/member/research-directions` | 创建草稿 |
| `GET /api/member/research-directions/{id}` | 方向详情（草稿、论文、生效版本、最近任务） |
| `PATCH /api/member/research-directions/{id}` | 保存草稿；携带 `expected_revision`，冲突返回 409；可用 `removed_ref_ids` 移除论文 |
| `POST /api/member/research-directions/{id}/papers` | 新增代表论文输入（异步解析；无队列时同步降级） |
| `POST /api/member/research-directions/{id}/papers/upload?expected_revision=n` | 原始 PDF 二进制；`X-Filename` 为 UTF-8 百分号编码，配合 `X-Filename-Encoding: utf-8`；兼容旧 ASCII 文件名头 |
| `PATCH /api/member/research-directions/{id}/papers/{ref_id}` | 修改输入或本人补充标题/摘要；需版本号，修改后重新核对，不冒充出版原文 |
| `POST /api/member/research-directions/{id}/papers/{ref_id}/resolve` | 重新解析失败条目 |
| `POST /api/member/research-directions/{id}/papers/verify` | 本人核对；可用 `paper_id` 或 `candidate_index` 选择歧义候选 |
| `POST /api/member/research-directions/{id}/generate` | 创建/复用在途生成任务，202 返回 `task_id` |
| `GET /api/member/research-direction-tasks/{task_id}` | 轮询任务状态与错误 |
| `POST /api/member/research-directions/{id}/confirm` | 校验名称/描述、草稿版本与已选材料，形成结构化版本并原子切换；AI/论文选填 |
| `POST /api/member/research-directions/{id}/archive` | 归档，停止参与新匹配 |
| `POST /api/member/research-directions/{id}/restore` | 恢复为待确认草稿（清空生效指针，需再次确认） |
| `GET /api/member/research-directions/{id}/history` | 版本与修改事件 |
| `GET /api/member/academic-profile` | 当前生效画像聚合，不混入草稿 |

错误统一为 `{"detail": {"code": "...", "message": "..."}}`，常见 `code`：`revision_conflict`、`papers_not_ready`、`conflicts_unresolved`、`generation_busy`、`daily_limit`、`feature_disabled`、`not_found`。

## 5. 本地启动

```powershell
# 1) 依赖（PostgreSQL / Redis）
cd research-radar
docker compose --env-file backend/.env up -d postgres redis

# 2) 迁移
cd backend
.venv\Scripts\python.exe -m alembic upgrade head
.venv\Scripts\python.exe -m alembic check

# 3) 打开开关（本地演示；生产默认保持 false）
$env:RESEARCH_DIRECTIONS_ENABLED='true'

# 4) 启动 API / worker / beat / 前端
.venv\Scripts\python.exe -m uvicorn app.main:app --reload
.venv\Scripts\python.exe -m celery -A app.workers.celery_app.celery_app worker -Q core,llm -l info
.venv\Scripts\python.exe -m celery -A app.workers.celery_app.celery_app beat -l info
cd ..\frontend; pnpm dev
```

> 本机若 `NO_PROXY` 含 `[::1]`，httpx 0.28 会在构造客户端时报 `Invalid port ':1]'`。运行测试前在 Python 进程内把 `NO_PROXY` 设为 `localhost,127.0.0.1` 即可；这是环境变量兼容问题，与本功能无关。

## 6. 端到端示例

前置：一个已绑定飞书 `open_id` 的门户账号（管理台“组员账号”创建），并已登录门户。

1. 打开 `http://localhost:3000/portal/profile?tab=directions`（或从“我的画像”进入），点击“新增方向”。
2. 输入名称“事件相机的低功耗目标检测”，描述“关注事件相机在边缘端的目标检测精度、时延与功耗，暂不关注自动驾驶规划。”，类型选“主要方向”。
3. 点击“创建草稿”，进入编辑页。
4. 可以直接点击“确认方向”；也可以选填代表论文，解析完成后逐条点击“核对无误”。示例中的 `10.1000/example.one` 等标识符仅用于合成演示，不是真实来源验收材料。
5. 点击“AI 整理方向说明”。任务完成后，规范说明会填入规范名称、关键词、匹配摘要；没有材料支持的方法保持空白并出现在待确认项。
6. 在同一页面检查并修改字段，点击“确认方向”；无需先单独保存草稿，也无需跳到额外确认页。
7. 点击页面顶部“查看生效画像”。如需补充关键词或全局排除，切到“推荐偏好”。

预期：

- 画像出现已确认方向，版本 `v1`，带确认时间与本人选填的论文（可为空）；
- 修改描述但不确认时，画像仍显示 `v1`，列表状态变为“已确认·有新草稿”；
- 确认新版本后，后续新建推荐任务才读取新版本；
- 归档后画像为空，页面提示不再参与新匹配；恢复后必须再次确认才会重新生效。

### 6.1 可复现的自动演示

脚本使用真实 ASGI 应用 + PostgreSQL，自动创建演示账号/群/两篇本地论文，走 HTTP 接口完成“创建草稿 → 两篇论文解析与核对 → 手工规范说明 → 确认 → 画像聚合”，结束后清理演示数据。不需要真实模型、飞书或 arXiv。

```powershell
cd research-radar/backend
$env:PYTHONIOENCODING='utf-8'; chcp 65001 > $null   # Windows 控制台中文输出
.venv\Scripts\python.exe scripts/research_direction_demo.py
```

预期最后三行：

```text
### direction-list
[{ "id": <n>, "state": "confirmed", "active_version": 1 }]
DEMO OK: 填写 -> 论文核对 -> 手工规范 -> 确认 -> 画像聚合
```

服务级等价验证（不需要真实模型/飞书）：

```powershell
cd research-radar/backend
$env:RD_TEST_DATABASE_URL='postgresql+psycopg://research_radar:research_radar_dev@localhost:5432/research_radar'
.venv\Scripts\python.exe -c "import os; os.environ['NO_PROXY']='localhost,127.0.0.1'; import pytest; raise SystemExit(pytest.main(['-q','-m','integration','tests/test_research_directions.py']))"
```

该用例覆盖：草稿版本冲突、两篇已核对论文门槛、确认发布、编辑不覆盖旧版、主要方向切换、归档/恢复、AI 候选过期、方向命中与方向级排除、种子论文不进入新推荐分配。

演示脚本显式在进程内解析合成材料，只验证服务调用示例，不能证明 Celery 队列可用。完整浏览器测试为 `frontend/tests/e2e/research-directions.live.spec.ts`：通过专用隔离数据库、Redis 和真实 API/worker 验证鉴权、CSRF、中文 PDF、任务刷新、发布、历史依据、归档恢复、离开保护与旧功能兼容；仅模型、外部论文来源、飞书发送适配器使用合成结果。

隔离运行时位于 `backend/tests/e2e_direction_runtime.py`，手动依次运行 `init`（每个新数据库仅一次）、`api`、`worker`；默认数据库名 `rr_rd_e2e_20261018`，Redis 需映射到本机 6397，API 8107。运行 Playwright 时设置 `RD_LIVE_E2E=true` 与 `RR_E2E_BASE_URL=http://127.0.0.1:8107`；禁用开关测试另需 8108 服务（`RD_E2E_ENABLED=false`、`RD_E2E_RECOMMENDATIONS=false`、`RD_E2E_PORT=8108`）和 `RD_DISABLED_E2E=true`。所有测试进程使用同一个 `RD_E2E_DATABASE`，不使用真实凭据。

本机真实配置验收可先 `pnpm build`，再在 `backend/` 运行 `.venv\Scripts\python.exe scripts/local_preview.py`，同源入口 `http://127.0.0.1:8000/portal/profile`。它不替换外部适配器，使用现有账号；两个方向开关通过进程环境打开，另启动同配置的 Celery `core,llm` worker。无需启动 Beat 或飞书监听。不要把测试隔离运行时用作真实验收入口。

## 7. 测试

```powershell
cd research-radar/backend
.venv\Scripts\python.exe -m pytest -q          # 默认不含 integration
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m mypy app
.venv\Scripts\python.exe -m alembic upgrade head
.venv\Scripts\python.exe -m alembic check

cd ..\frontend
pnpm test
pnpm build
pnpm lint
```

## 8. 已知限制

- 未执行真实模型联调：自动化测试与本地演示可使用 mock；真实生成质量、外部 arXiv/Crossref/PDF 解析需单独验收（对应 PRD AC28）。
- 未执行 3～5 人试点（PRD A3），因此“本功能完成”尚不成立；当前只交付 A1+A2 代码与自动化证据。
- 不做 OCR：扫描版 PDF 只能补标题/摘要或改用标识符。
- 方向级排除是词面匹配；语义级判断仍依赖模型，无法保证零误伤。
- 推荐匹配仍是一次批量 LLM 调用；方向超过上下文预算（默认 5 个）时按主要方向优先、最近确认优先截断，不保证 10 个方向全部进入单次上下文。
- 代表论文的候选选择不会自动写入全局论文库；标题-only 条目保持“用户提供、未外部核验”。
- 飞书卡片只增加简短方向名（沿用现有 reason 文案），不公开描述、排除清单或 PDF。
- 归档最后一个方向后回退到旧 `MemberProfile` 显式偏好/通用推荐；这是现有链路行为，不是新画像。

## 9. 回滚

1. 关闭 `RESEARCH_DIRECTION_RECOMMENDATIONS_ENABLED`：推荐立即回到旧画像链路，新表与新数据保留。
2. 关闭 `RESEARCH_DIRECTIONS_ENABLED`：门户入口隐藏，已有数据保留。
3. 优先通过开关回退，保留数据。若仅撤销本轮新增字段，备份后 `alembic downgrade b1c4d7e2f3a5`；会删除推荐依据快照，须配合旧应用版本。继续降到方向功能之前的版本会删除方向表与数据，必须单独评估，不能作为常规回退步骤。不修改已应用迁移。
