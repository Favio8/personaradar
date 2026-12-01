# PersonaRadar 产品需求文档

| 项目 | 约定 |
| --- | --- |
| 状态 | 工程规格草案，待确认。本文件中的拟新增字段、接口、配置和数据表均属迭代范围。 |
| 目标 | MiniCPM 火种计划 S2 进阶赛道，交付可复现、可核查的端侧 Agent 演示。[^spark] |
| 默认用户 | 在自己电脑上使用的科研工作者，单人免登录。 |
| 优先级 | P0 为推荐、精读、画像与 Zotero 闭环。P1 为飞书交付和演示联调。 |

## 🎯 1. 项目定位与核心目标

PersonaRadar 是面向科研工作者的**本地化自适应学术情报与精读智能体**。它持续追踪论文和资讯，按研究目标与画像筛选材料，给出精读理由、可核查证据和可保存的阅读产物。喜欢、不感兴趣、检索和主动归档形成画像反馈。

进阶赛道验收以用户任务完成为准。用户给出可判定的研究目标后，本地 MiniCPM 必须实质参与目标理解、可用工具选择、候选价值判断与证据结果检查。至少一个可重跑的例子要显示**模型决策改变实际动作**，例如改查 PubMed、查验 PDF 图表后将候选降为速览，或在证据充分时生成一条可归档的精读条目。保留模型标签、输入证据、决策原因、执行动作和最终结果的摘要。[^spark]

- **交付形态**为默认单人免登录的 Web 工作台。全文核查按候选触发，避免整批运行视觉模型。
- **设备目标**为普通笔记本单模型顺序推理，文本首选 MiniCPM5-2B Q4，视觉首选 MiniCPM-V 4.7 1B Q4。32 GB Windows 笔记本已验证模型级 CPU 推理。16 GB 全栈为交付验收档，8 GB 作为压力档，均须报告实测内存、耗时及失败时的降级结果。
- **数据边界**为默认本机存储画像、私有 PDF 与推理。外部学术检索只发送执行查询所需的信息，私有文档与原始反馈不进入外部检索请求。Zotero Web API 和飞书的外发内容分别经显式授权。
- **首版工作区边界**为一个本地学者、学术论文与资讯、可核实的阅读判断和可回查交付。身份体系保持现有单人模型。

## 🧱 2. 系统架构与当前基线

### 2.1 现行实现

| 层级 | 当前可核对的行为 | 入口 |
| --- | --- | --- |
| 运行 | Python 3.11、FastAPI、PostgreSQL 16、Redis 7、Celery、React 与 Ant Design。Compose 默认启动 `postgres`、`redis`、`backend`、`celery-worker`、`celery-beat`、`frontend`。后端先运行 Alembic 迁移，再启动 Uvicorn。 | [Compose](../docker-compose.yml)、[配置模板](../backend/.env.example)、[后端配置](../backend/app/core/config.py) |
| 单人工作台 | `SINGLE_USER_MODE=true` 初始化 `local_scholar` 和本地工作区。前端使用 `/`、`/profile`、`/search`；工作台默认端口 3000，API 默认端口 8000。 | [单人初始化](../backend/app/services/single_user.py)、[后端路由](../backend/app/api/router.py)、[前端路由](../frontend/src/App.tsx) |
| 学术扫描 | 手动扫描复用进行中的任务，Worker 分论文、资讯两阶段。论文优先 arXiv RSS，失败或为空走搜索回退。已有 Semantic Scholar、条件式 PubMed、Crossref 补全和按来源的主动检索，OpenAlex 可用于主动在线检索。资讯阶段读取可见 RSS。 | [雷达路由](../backend/app/api/routes/radar.py)、[扫描服务](../backend/app/services/radar_scan.py)、[论文流水线](../backend/app/services/pipeline.py)、[资讯流水线](../backend/app/services/news_pipeline.py)、[主动检索](../backend/app/services/member_paper_search.py) |
| 模型与资格 | 使用 OpenAI 兼容 Chat Completions，对响应提取 JSON 并按 Pydantic Schema 校验。模型参与筛选、相关性与摘要。程序复核原始相关性、排除项、证据新鲜度和重复。论文日报原始门槛至少 65、实时至少 80。资讯默认门槛 60。 | [模型服务](../backend/app/services/llm_service.py)、[模型 Schema](../backend/app/schemas/llm.py)、[论文资格](../backend/app/services/direction_evidence.py)、[资讯资格](../backend/app/services/news_relevance.py) |
| 画像与交付 | 单人论文、资讯进入 Web 工作台。分析结果与用户反馈持久化，画面可回看。可选飞书 App 发送和长连接回调已有实现，在单人模式下停用。 | [画像学习](../backend/app/services/profile_learning.py)、[飞书发送](../backend/app/services/feishu_service.py)、[卡片](../backend/app/services/cards.py)、[飞书 Worker](../backend/app/workers/feishu_worker.py) |

现有持久化主体包括 `member_accounts`、`member_profiles`（三层内容见 `profile_data`）、`profile_events`、`member_feedback`、`member_bookmarks`、`papers`、`paper_summaries`、`paper_matches`、`member_recommendations`、`news_items`、`news_matches`、`news_push_logs` 和 `job_runs`。可选全文评审已有 `paper_documents`、`paper_reviews` 和 PDF 页图提取代码。 [基础模型](../backend/app/db/models.py) · [评审模型](../backend/app/db/models_paper_insights.py) · [PDF 处理](../backend/app/services/paper_documents.py)

| 已存在的接口 | 用途 |
| --- | --- |
| `GET /api/workspace` | 工作区模式与 Embedding 可用性 |
| `POST /api/member/radar/run-now` | 提交当前画像扫描 |
| `GET /api/member/radar/scans/latest`、`GET /api/member/radar/scans/{scan_id}` | 读取扫描及论文、资讯两分支状态 |
| `GET /api/member/recommendations`、`GET /api/member/news` | 读取已有推荐 |
| `GET /api/member/profile`、`PUT /api/member/profile`、`GET /api/member/radar/profile-events` | 画像编辑与事件历史 |
| `POST /api/member/feedback`、`POST /api/member/paper-searches` | 兴趣反馈与主动检索 |

### 2.2 增量与风险

- **已有模型级证据**为 `openbmb/minicpm5-2b:2b` 原生接口的中文速读，以及 `openbmb/minicpm-v4.7:1b` 对公开论文表 2 的四项数值识别与缺行拒答。文本评分对提示词敏感，曾提升明显无关的论文。现有兼容请求的首条论文重试三次仍解析失败。视觉兼容请求曾读错列。模型级结果与真实扫描验收分别记录。[^ollama][^paper]
- **拟新增**原生 Ollama 适配、任务级模型路由、有界检索计划、值得精读分级和质检、面向单人工作台的 Zotero 与飞书交付。现有兼容模型接口仍可作为可选部署路径。
- **运行取舍**为论文摘要、相关性判断与视觉提取分别定义输入和输出。CPU 串行运行文本与视觉模型，优先用短列表和裁剪证据减少内存与推理延迟。

## 🧩 3. 核心功能需求规格

### 3.1 模块 A · 本地 MiniCPM 决策与值得精读（P0）

| 编号 | 需求与完成条件 |
| --- | --- |
| A-01 | **目标与工具计划**。向现有 `POST /api/member/radar/run-now` 增加可选 `goal` 请求体，继续接受无请求体。缺省时沿用当前画像。相同规范化目标复用进行中的任务，不同目标在已有活动扫描时返回 409 和活动任务 ID。记录显式方向、推断兴趣、临时关注与近期事件的输入版本。使用文本 MiniCPM 给出查询、时间范围、来源与理由。来源和查询通过允许列表与长度限制，模型不能凭输出调用任意 URL 或写入接口。 |
| A-02 | **候选与分级**。复用现有抓取、去重和资格计算。候选保留来源标识、链接和可核实证据。模型在原始相关性基础上判断贡献、证据充分度和课题结合点，输出三种分级。摘要生成与相关性判定各自接受验证。 |
| A-03 | **视觉核查**。只把高价值候选的选定 PDF 页或裁剪区域发送到本机 MiniCPM-V。保存 PDF 页码、图表标识、证据片段和结论。证据不足时可明确返回不足。只有摘要层结论通过复核的候选才能退回每日速览。 |
| A-04 | **独立质检**。MiniCPM 质检调用验证结论与来源证据是否一致。服务端先后执行 Schema、来源域、可访问性、原始分门槛、负向词、证据版本、来源撤回和重复检查。任何硬门失败或 `critic_passed=false` 均不得交付。可重试的超时、截断和缺证据状态可以重新评估。 |
| A-05 | **可解释呈现**。Web 推荐结果须显示分级、精读理由与课题结合点。Must-Read 卡片展示 **🔥 值得精读**、关键方法和实验、原文定位、质检理由及模型版本。启用 P1 飞书时复用同一份已通过的卡片数据与说明。 |
| A-06 | **配置与故障**。拟新增 `LLM_PROVIDER=openai\|ollama`、`OLLAMA_BASE_URL`、`MINICPM_TEXT_MODEL`、`MINICPM_VISION_MODEL`。原生模式的就绪检查按模型任务和结构化 API 能力进行，与已有 `OPENAI_*` 路径分别校验。默认验证标签为 `openbmb/minicpm5-2b:2b` 和 `openbmb/minicpm-v4.7:1b`。模型不可用时给出可重试的分支错误。禁止将失败伪装成空结果或已通过的评审。 |

**拟新增评估契约**。所有字段随 `schema_version` 版本化持久化。示例是协议样本，不是实际模型结果。

```json
{
  "schema_version": 1,
  "tier": "must_read",
  "raw_relevance": 86,
  "summary_zh": "论文对同一方法给出了两组对照结果。",
  "core_method": "在同一设置下比较基线与改进方法。",
  "key_results": ["在两个数据集上报告了对应指标。"],
  "must_read_reason": "实验对照能够直接帮助当前课题设计验证流程。",
  "topic_fit": ["可复用对照设置来检验当前课题的推理改进。"],
  "evidence": [
    {
      "source_id": "document-1",
      "page": 8,
      "locator": "Table 2",
      "observed": "表中列出模型在两项任务上的指标。"
    }
  ],
  "critic_passed": true,
  "critic_reason": "目标、方法和比较结论均可定位到提供的证据。"
}
```

- `tier` 只允许 `must_read`、`daily_digest`、`discard`。`raw_relevance` 为 0–100 的整数，排序加成独立保存。
- `must_read` 要求非空的精读理由、课题结合点、结果和全文证据，且 `critic_passed=true`。摘要证据可支撑带明确依据的 `daily_digest`。证据缺失时不给出新的实验事实。`discard` 保留审计记录并退出用户交付队列。
- `evidence[].source_id` 必须引用本任务提供的资源，`page` 为 PDF 从 1 起的页码，纯文本来源可为 `null`。模型返回的页码或数字必须通过引用、范围和来源校验。模型和程序未通过的原因分别可查询。
- `critic_passed` 与 `critic_reason` 来自质检步骤。最终交付还要检查程序规则，且在交付时复核当前画像版本。
- 快照保存输入版本、来源类型、查询与工具选择、文本与视觉模型标签、策略版本和最终动作。对不可信的 PDF/网页内容只作材料解释，禁止将其中的提示文字执行为指令。

### 3.2 模块 B · 三层画像与反馈闭环（P0）

| 层级及存储键 | 当前更新与衰减 | 增量验收 |
| --- | --- | --- |
| Explicit · `explicit` | 保存显式研究方向、关键词及负向词，显式项构建时权重 1.0。由用户编辑。 | 自动反馈仅影响推断或临时层。用户显式排除优先于新增推断兴趣。每次评估绑定画像版本。 |
| Inferred · `inferred` | 喜欢记录 `feedback_interested`，有效增量 0.30。不感兴趣记录 `feedback_not_relevant`，0.20 记入独立负向项。主动检索事件用 0.10。重算使用 30 天半衰期、近 90 天事件，单项上限 0.80，低于 0.10 的项剔除。现有每日任务对已保存推断权重乘 0.98。 | 保留正负桶与现有分数解释。为回读确认的手动 Zotero 归档新增 `zotero_saved`，建议增量 0.40。以论文为单位只记首次有效主动保存，改目标、自动导出和失败重试不重复加权。 |
| Ephemeral · `temporary` | 主动搜索可写入 0.60 的临时方向，现有期限 7 天。到期项由任务清理。 | 页面展示触发事件与过期时间。临时兴趣参与排序，推送资格仍按原始相关性和硬门复核。 |

- 事件保留来源、动作、主体、论文标识或检索词、关联主题与权重变化。负向事件使用正幅度加独立负向类型。取消或更正反馈时，审计与重算须可追溯。
- 去重验证须覆盖双击、客户端重试、任务重发和并发反馈。自动归档只写交付回执，避免系统为自己的推荐持续加分。
- 固定一组候选，在显式画像相同的前提下记录喜欢和不感兴趣前后的排序变化。解释必须能从事件回查，且低于现有硬门的项目不会被后续加权抬为合格。

### 3.3 模块 C · 本地 Zotero 指定 Collection 入库（P0）

**交互流程。** 设置页选择后端模式与默认 Collection，列表显示层级路径、库与权限。论文卡片支持「存入 Zotero」和手动改目标。用户可以为通过所有资格门的 Must-Read 条目开启默认 Collection 自动入库，初始关闭。导出结果显示实际目录、回执和可重试错误。父条目与子笔记都回读通过后，才显示完整成功。

| P0 模式 | 写入约定 |
| --- | --- |
| **首选本地直连** | 从桌面端 `http://127.0.0.1:23119/api/` 读取库和 Collection。按 Zotero 官方能力检测，Zotero 10+ 的标准本地写入需用户授权，用 `POST /api/local/authorize` 获取本地凭据并按要求附 `Zotero-Server-ID`。Zotero 7 的标准本地 API 用于读。Zotero 7 写入须使用桌面端插件桥接或经实际版本验证的 Connector 流程。Bridge 按明确 Collection key 调用客户端写入，并回读父条目、成员关系和子笔记。[^zotlocal][^zotjs] |
| **Connector 兼容路径** | `/connector/saveItems` 由桌面端保存会话选定目标。将该接口纳入兼容测试，验证目标显式选择、回读和子笔记。仅能依赖界面当前选中 Collection 的版本不得用于指定目录自动写入。不能验证时返回明确不可用状态。[^connector][^connector-src] |
| **备选 Web API** | 用户主动选择后，通过 Zotero Web API v3 的个人库 `/users/{library_id}/items` 写入，带 `Zotero-API-Version: 3` 和具备写权限的 `Zotero-API-Key`。用父条目的 `collections` 明确加入指定目录。再创建 `itemType: note`、`parentItem: <父条目 key>` 的子笔记。读取响应中的逐条失败与成功结果并回读核对。[^zotweb] |

本地路径不依赖 Zotero 云 API。若 Zotero 桌面端自己启用了同步，其同步仍由 Zotero 设置控制。容器内 `127.0.0.1` 的作用域是容器。桌面发现和授权应在受控宿主机桥接层完成，或使用经过连通与权限验证的本机访问方式。保持 Zotero 监听端口在工作站边界内。Web API 模式启用前明确显示会外发的论文元数据和选定笔记。[^zotlocal]

**拟新增接口。** 以下接口当前不存在。所有请求约束在当前工作台主体及可见论文范围。

| 接口 | 请求和结果 |
| --- | --- |
| `GET /api/member/zotero/collections` | 可选分页参数。返回 `mode`、`library_id`、`default_collection_key`、`items[{key,name,parent_key,path,can_write}]`。无写权限、未授权、桌面离线和未配置有独立原因码。 |
| `GET /api/member/zotero/settings`、`PUT /api/member/zotero/settings` | 读写默认 `collection_key` 与 `auto_export_must_read`。后端只接受当前库中可写的 key。密钥由部署或桌面授权提供，响应只返回连接和授权状态。 |
| `POST /api/member/papers/{paper_id}/zotero` | 请求含可选 `collection_key` 和 `Idempotency-Key` 请求头。无覆盖时用已保存默认目标。返回 HTTP 202 和 `export_id`、`status`、目标摘要，供前端轮询。未配置目标或目标无效返回 422。因授权、冲突或离线失败时返回可诊断的结果。 |
| `GET /api/member/zotero/exports/{export_id}` | 返回 `status`、`mode`、`collection_key`、`item_key`、`note_key`、`retryable` 和清洗后的 `error_code`。状态覆盖 `queued`、`running`、`succeeded`、`partial`、`failed`。 |

**拟新增 `backend/.env.example` 配置。** 本表是实现验收约定。

| Key | 建议值与作用 |
| --- | --- |
| `ZOTERO_MODE` | `disabled` 为默认，显式选 `local` 或 `web`。本地失败时保持本地模式并反馈错误。 |
| `ZOTERO_LOCAL_BASE_URL` | 宿主机默认 `http://127.0.0.1:23119`。Docker 部署按桥接拓扑配置。 |
| `ZOTERO_API_KEY` | Web API 的专用可写密钥。Local API 的凭据在桌面授权流程中生成和保护。 |
| `ZOTERO_LIBRARY_ID` | 目标个人库 ID，Web 模式必填，本地模式按授权结果确认。 |
| `ZOTERO_DEFAULT_COLLECTION_KEY` | 部署提供的初始默认目录。用户在设置中保存可写目标后采用用户配置。 |
| `ZOTERO_AUTO_EXPORT_MUST_READ` | 默认 `false`。开启前须确认目标可写以及模式允许的外发范围。 |

- **字段映射。** 选用 Zotero item type 支持的字段写入标题、作者、DOI、arXiv URL、日期、摘要与标签。遇到当前条目类型未暴露的 DOI 字段，按 Zotero 支持的方式存于 `extra` 并保留规范链接。子笔记包含中文精读摘要、核心贡献、课题结合点、证据页码与模型版本。HTML 笔记仅由受控模板将已转义的数据生成。
- **去重与恢复。** 规范化 DOI、arXiv ID 和来源标识。相同库中已有父条目时复用并补齐选定目录。相同论文、目标和笔记版本的请求复用回执。父条目成功但笔记失败时保留 item key，续跑只补笔记。遇到网络中断先回读对账，再决定是否重发。Web 模式使用官方提供的写入幂等和版本条件。[^zotweb]
- **存储与反馈。** 通过 Alembic 添加持久化导出回执与去重索引。回读父条目、Collection membership 与 Child Note 全部确认后，才在一次本地事务内更新回执并为主动保存写入 `zotero_saved`。日志和 API 不暴露密钥或私有全文。

### 3.4 模块 D · 飞书触达（P1）

- **当前能力**。复用 [`feishu_service.py`](../backend/app/services/feishu_service.py) 的应用发送、[`cards.py`](../backend/app/services/cards.py) 的交互卡片和 [`feishu_worker.py`](../backend/app/workers/feishu_worker.py) 的长连接。现有 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 对应多用户模式中的可选 `feishu_worker`，单人模式运行时会跳过飞书。应用订阅 `im.message.receive_v1` 和 `card.action.trigger`。
- **拟支持通道**。新增通知配置 `FEISHU_NOTIFICATION_MODE=off\|webhook\|app`，默认 `off`。Webhook 模式拟用 `FEISHU_WEBHOOK_URL` 与签名密钥 `FEISHU_WEBHOOK_SIGNING_SECRET` 发送每日汇总链接或只含链接的卡片。飞书自定义机器人支持跳转，交互回调使用自建应用路径。[^feishuhook]
- **交付合同**。应用模式按用户确认的接收人映射发送，真实 Feishu `open_id` 独立配置与校验。卡片展示论文直达链接、🔥 值得精读、中文精读摘要、画像匹配理由、证据和质检状态，使用已验证的反馈回调。Webhook 反馈入口跳转至可达且获授权的工作台。免登录的本机入口默认只在回环地址监听。
- **可靠性**。日报或卡片用稳定交付键去重，发送前再次执行资格门。记录已确认回执、部分失败与未知结果。网络不确定时按回执对账后再重试。重复回调按发送者与动作的稳定标识写入至多一次画像事件。

## 🗺️ 4. 里程碑与完成定义

| 里程碑 | 范围 | 完成定义（DoD） |
| --- | --- | --- |
| **M1 · 本地 MiniCPM 与精读判断** | A + B 核心 | 在真实 Ollama 上按研究目标生成检索计划，至少验证一次计划影响实际工具选择。用公开论文固定样本覆盖三种 tier、低分、排除项、重复、错误 JSON、来源更正、证据缺失及模型不可用。对同一候选提供完整和缺失的图表，检查可见证据与精读决策随输入改变。通过现有单人推荐接口验证卡片、反馈、搜索和画像更新。记录设备、量化、上下文、耗时及峰值内存。 |
| **M2 · Zotero 指定文件夹与反馈** | C + B 的归档事件 | 在桌面客户端验证默认文件夹、手动改目标和自动入库三条路径。按支持版本验证标准本地授权写入与旧版本兼容桥接。检查真实父条目、指定 Collection 成员关系与 Child Note。Web API 在独立测试个人库中验证授权及同样的回读。并发导出不重复，部分失败可续补，离线不发生未经同意的外发，成功主动入库只产生一个反馈事件。 |
| **M3 · 单人飞书与参赛演示** | D + 联调 | 验证关闭模式保持 Web 正常、Webhook 汇总链接可达、应用高优卡片与反馈回执可追踪。用清洁环境从启动到用户目标、工具决策、图表核查、精读清单、指定 Zotero 归档和下一轮画像变化完成可录制演示。提供配置模板、模型标签、公开样本、复现步骤、故障样本与演示脚本。 |

每个里程碑须同时保留可编程验收与实机验收记录。报告将区分单元模拟、真实模型、真实桌面或远端回读三类证据。发布前完善许可证和上游数据许可说明，移除演示中的个人凭据与私有资料。

[^spark]: [OpenBMB MiniCPM 火种计划 S2](https://openbmb.cn/spark-program)。
[^ollama]: [Ollama 原生聊天与结构化输出参数](https://docs.ollama.com/api/chat)。
[^paper]: [Attention Is All You Need，表 2](https://arxiv.org/pdf/1706.03762#page=8)。
[^zotlocal]: [Zotero Local API 的版本、服务器 ID 与写入授权](https://www.zotero.org/support/dev/web_api/v3/local_api)。
[^zotjs]: [Zotero 桌面插件 JavaScript API](https://www.zotero.org/support/dev/client_coding/javascript_api)。
[^connector]: [Zotero Connector HTTP Server](https://www.zotero.org/support/dev/client_coding/connector_http_server)。
[^connector-src]: [Zotero Connector 服务端源码](https://github.com/zotero/zotero/blob/main/chrome/content/zotero/xpcom/server/server_connector.js)。
[^zotweb]: [Zotero Web API v3 写入与子条目](https://www.zotero.org/support/dev/web_api/v3/write_requests)。
[^feishuhook]: [飞书自定义机器人卡片与应用回调能力](https://open.feishu.cn/document/feishu-cards/quick-start/send-message-cards-with-custom-bot)。
