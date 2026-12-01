<p align="center"><a href="README.md">English</a> | <strong>简体中文</strong></p>

<h1 align="center">PersonaRadar</h1>

<p align="center"><strong>越用越懂你课题的本地科研雷达，面向 MiniCPM 构建证据驱动的精读智能体。</strong></p>

<p align="center">
  <img alt="Python 3.11" src="https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-API-009688?style=for-the-badge">
  <img alt="React 与 Ant Design" src="https://img.shields.io/badge/React-Ant%20Design-1677FF?style=for-the-badge">
  <img alt="OpenBMB MiniCPM" src="https://img.shields.io/badge/OpenBMB-MiniCPM-6D28D9?style=for-the-badge">
  <img alt="Ollama 本机模型冒烟测试" src="https://img.shields.io/badge/Ollama-Model%20Smoke%20Tested-262626?style=for-the-badge">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge">
  <img alt="仓库尚未声明许可证" src="https://img.shields.io/badge/License-Undeclared-9F1239?style=for-the-badge">
</p>

<p align="center"><a href="#-5-分钟上手">快速启动</a> · <a href="#-智能体闭环">闭环架构</a> · <a href="docs/PRD.md">工程 PRD</a></p>

PersonaRadar 主动追踪你关注方向的新论文和科研资讯。
相关性、推荐理由和中文速读帮你把有限的阅读时间留给更有价值的材料。
喜欢、不感兴趣和主动检索会更新三层科研画像，影响后续推荐。

> **当前可用**为单人 Web 工作台、手动与定时扫描、论文与资讯推荐、关键词检索、画像学习。**待开发**为 MiniCPM 原生 Ollama 工作流、带证据的值得精读分级、Zotero 入库与单人工作台飞书通知。

## 🧭 为什么需要 PersonaRadar？

| 常见痛点 | PersonaRadar 当前能力 | 参赛路线 |
| --- | --- | --- |
| 关键词 RSS 把每次命中都变成待办 | 结合画像预筛候选，为留下的论文与资讯提供推荐理由。 | 用证据判断论文是否值得精读。 |
| 固定查询跟不上课题变化 | 显式方向、推断兴趣和近期搜索影响后续扫描。 | 高价值推荐给出具体的画像命中依据与原文证据。 |
| 云端推理可能接触科研上下文 | 连接经验证的本机模型端点时，推理输入留在本机。检索来源仍需发网络请求。 | Zotero 优先本地写入，外部交付由用户选择目的地。 |
| 日报看完便找不到原文 | 工作台保留推荐记录和兴趣反馈。 | 将论文与精读笔记存入指定 Zotero 文件夹，或发送飞书汇总链接和高优论文卡片。 |

## 🧩 智能体闭环

实线为仓库已有链路，虚线为规划链路。图中的可选飞书 App 发送器运行在现有多用户模式。

```mermaid
flowchart TB
  accTitle: PersonaRadar 科研与交付闭环
  accDescr: 当前链路根据画像检索并检查推荐资格，由 Web 工作台交付。规划的 MiniCPM 决策增加证据精读分流、本地 Zotero 入库和单人飞书通知。

  profile["科研目标与三层画像"] --> retrieval["来源选择与候选检索"]
  retrieval --> analysis["模型筛选、相关性与摘要"]
  analysis --> gate["资格复核、排除与去重"]
  gate --> web["Web 工作台"]
  gate -->|"可选多用户模式"| feishu_app["飞书 App 发送器"]
  web --> events["反馈与检索事件"]
  feishu_app -->|"App 卡片回调"| events
  events --> profile

  profile -.-> local_plan["P0 · MiniCPM 查询与来源计划"]
  local_plan -.-> retrieval
  analysis -.-> tier["P0 · 值得精读、每日速览或丢弃"]
  tier -.-> verification["P0 · MiniCPM 证据与结果质检"]
  verification -.-> gate
  gate -.->|"通过资格门"| zotero["P0 · 指定 Zotero 文件夹"]
  gate -.->|"通过资格门"| personal_feishu["P1 · 单人飞书通知"]
  zotero -.->|"回读确认入库"| events

  classDef planned fill:#ede9fe,stroke:#6d28d9,color:#2e1065
  class local_plan,tier,verification,zotero,personal_feishu planned
```

| 智能体环节 | 当前实现 | 本地 MiniCPM 增量 |
| --- | --- | --- |
| **理解目标与画像** | 后端从当前画像组装模型上下文，画像学习代码将近期 `profile_events` 转为权重。 | 结合用户目标、三层画像和相关的近期事件生成有界检索计划。 |
| **多源工具选择** | 即时扫描优先 arXiv RSS，失败或为空时回退搜索。Semantic Scholar 可补充候选，PubMed 按条件启用，Crossref 用于元数据补全或按会议期刊查询。主动联网关键词搜索另有 OpenAlex 适配器，资讯来自 RSS。 | 从服务端允许列表中选工具和查询，记录模型决策如何影响后续检索。 |
| **价值识别与精读分流** | 已配置的模型可初筛候选、评估相关性并生成摘要。工作台展示推荐理由与论文贡献字段。 | 明确分为 `must_read`、`daily_digest`、`discard`。在授予值得精读前，由 MiniCPM-V 读取选定 PDF 图表区域并核查证据。 |
| **质检与完成判断** | 后端用类型模型校验 JSON，并在发布前检查原始相关性、负向排除、证据新鲜度与重复。 | 增加本地 MiniCPM 质检，对照输入证据审查结论。模型质检或程序资格门失败时拦截交付。 |
| **画像演化** | 画像页展示 Explicit 显式、Inferred 推断、Ephemeral 临时三层。临时层的存储键是 `temporary`。单人模式的喜欢、不感兴趣与检索写入事件，定时任务负责衰减与淘汰。 | 用户主动存入 Zotero 并经回读确认后，记入去重后的正向信号。 |

## ✨ 功能亮点

- **本地优先部署**。六个 Compose 服务连接你指定的 Chat Completions 端点。OpenBMB 提供可在 Ollama 和 llama.cpp 运行的权重，PersonaRadar 原生 Ollama 适配与硬件验收见 [PRD](docs/PRD.md)。[^minicpm][^ollama]
- **三层动态科研画像**。在 `/profile` 编辑显式方向与关键词，查看推断兴趣、临时关注和近期行为权重。
- **有理由的速读卡片**。现有推荐包含论文和资讯摘要、匹配分与理由。规划中的 **🔥 值得精读** 卡片会增加核心方法、实验结果、课题结合点与页码证据。
- **精读材料归档**。规划中的 Zotero 导出保留元数据与子笔记，并按用户选择存入对应 Collection。
- **Web 与可选通知**。默认工作台单人免登录。多用户模式保留飞书 App 发送与卡片回调能力，单人飞书通知在路线图中。

## 🚀 5 分钟上手

首次构建镜像、下载权重以及扫描的时间取决于网络和硬件。下列步骤可启动工作台并配置模型连接。

### 1. 启动模型服务

在宿主机安装 [Ollama](https://ollama.com/download)，拉取固定标签。第二条命令用于测试模型本身。

```bash
ollama pull openbmb/minicpm5-2b:2b
ollama run openbmb/minicpm5-2b:2b --think=false "Reply with LOCAL_OK."
```

| 设备条件 | 选型参考 |
| --- | --- |
| 8–16 GB 内存笔记本 | 先试 **MiniCPM5-2B Q4**，权重约 **1.56 GB**。可先用 CPU，试验短上下文 GPU 卸载可从 **4 GB 显存**预算起步。只驻留一个模型。此处为选型估算，全栈流畅度待实测。[^minicpm] |
| 内存更充足的试验设备 | **MiniCPM4.1-8B Q4** 可作为 llama.cpp 试验项。CPU 路径可从 **16 GB RAM** 起步，短上下文 GPU 卸载可从 **8 GB 显存**起步，再实测峰值。本项目尚未完成该版本的全链路验收。[^eight] |
| 精读视觉验证 | 官方 `openbmb/minicpm-v4.7:1b` 约 **1.8 GB**。已在 32 GB Windows 笔记本上用 CPU 验证单张论文表格裁剪图，当前仍属于独立模型测试。[^vision] |

> **已知模型边界**。本机用 Ollama 原生接口和专用提示词生成了中文速读，相关性评分仍有波动。仓库现有兼容请求对首条论文重试三次仍无法解析。视觉模型的原生结构化请求读对四个数值，缺少数据行时返回证据不足，兼容接口的测试请求曾取错列。下文扫描需要已经过项目论文及资讯 Schema 验证的 OpenAI 兼容端点。[^ollama][^paper]

### 2. 配置工作台

将 [`backend/.env.example`](backend/.env.example) 复制为 `backend/.env`。已有配置时直接修改所需项。macOS 和 Linux 可执行 `cp backend/.env.example backend/.env`。

```powershell
Copy-Item backend/.env.example backend/.env
```

示例指向 Docker 宿主机上的 Ollama 兼容地址。若使用其他已验证的端点，请同步更新地址、凭据和模型标签。

```dotenv
SINGLE_USER_MODE=true
OPENAI_BASE_URL=http://host.docker.internal:11434/v1
OPENAI_MODEL=openbmb/minicpm5-2b:2b
OPENAI_API_KEY=ollama
LLM_JSON_MODE=true
LLM_DISABLE_THINKING=false
LLM_ENDPOINT_MAX_CONCURRENCY=1
```

| 参数或集成 | 说明 |
| --- | --- |
| `SINGLE_USER_MODE` | 默认 `true`。启动时初始化本地学者和画像。免登录工作台保持在回环地址。 |
| `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` | 填写带 `/v1` 的基址、服务端模型标签和凭据。三者齐全才能提交扫描。Ollama 本地接口可用占位值 `ollama`。本机直接跑后端可用 `http://127.0.0.1:11434/v1`。[^ollama] |
| `LLM_JSON_MODE`、`LLM_DISABLE_THINKING` | 前者控制 `response_format`，端点拒绝 JSON 模式时可关闭。后者控制服务商特定的思考参数，Ollama 示例设为 `false`。 |
| `LLM_ENDPOINT_MAX_CONCURRENCY` | 笔记本建议从 `1` 起步，仓库模板为 `6`。 |
| `TOPIC_EMBEDDING_BASE_URL`、`TOPIC_EMBEDDING_MODEL` | 轻量关键词检索可保持为空。深度检索另有来源服务要求。 |
| 飞书 App，可选 | `FEISHU_APP_ID` 和 `FEISHU_APP_SECRET` 是多用户模式的现有配置，可选服务名为 `feishu_worker`。应用权限和长连接事件见 [飞书配置说明](docs/self-deploy.zh.md)。 |
| Zotero，规划 | [工程 PRD](docs/PRD.md) 约定 `ZOTERO_MODE`、可选 Web API 凭据和 `ZOTERO_DEFAULT_COLLECTION_KEY`，均属拟新增适配器。 |

凭据写入受忽略规则保护的 `backend/.env`。本地端点将推理输入留在所配置的本机。文献和资讯发现仍访问来源网站，启用远端交付后会发送选定的内容。

### 3. 启动并立即扫描

```bash
docker compose up -d
docker compose ps
```

打开 **http://127.0.0.1:3000**，在每日情报流点击 **立即扫描最新文献**。按钮提交异步任务，分别展示论文和资讯处理状态。后端启动时先迁移 PostgreSQL，健康后启动工作进程、调度器和前端。

默认服务为 `postgres`、`redis`、`backend`、`celery-worker`、`celery-beat`、`frontend`。当前接口可在 **http://127.0.0.1:8000/docs** 查看，`/ready` 检查数据库和 Redis。如果扫描失败，先核对模型标签与 Schema 支持，再查看：

```bash
docker compose logs -f backend celery-worker
```

启用可选飞书 App 时，按上文配置说明设置权限与凭据，设置 `SINGLE_USER_MODE=false`，再执行 `docker compose --profile optional up -d feishu_worker`。

## 🗂️ 代码导航

| 目录或文件 | 职责 |
| --- | --- |
| [`backend/app/api/`](backend/app/api/) | FastAPI 路由与工作台身份 |
| [`backend/app/services/`](backend/app/services/) | 候选检索、模型调用、资格校验、交付与画像学习 |
| [`backend/app/workers/`](backend/app/workers/) | Celery 任务、调度与可选飞书长连接 |
| [`backend/alembic/`](backend/alembic/) | PostgreSQL 迁移 |
| [`frontend/src/`](frontend/src/) | React 和 Ant Design 工作台 |
| [`docker-compose.yml`](docker-compose.yml) | 本地运行与可选服务 |

## 🗺️ 路线图

- [x] 单人免登录工作台、按需扫描、定时入库与推荐历史。
- [x] 论文和资讯展示、画像活动记录、方向编辑与反馈。
- [ ] **M1** · Ollama 原生适配、MiniCPM 检索决策、MiniCPM-V 图表核查与值得精读卡片。
- [ ] **M2** · Zotero 文件夹选择、一键入库、子笔记与可选自动归档。
- [ ] **M3** · 单人飞书链接及卡片、交互回调与可复现的参赛演示。

## 🤝 致谢

感谢 [OpenBMB 社区](https://github.com/OpenBMB/MiniCPM)与 [MiniCPM 火种计划](https://openbmb.cn/spark-program)，以及 [arXiv](https://arxiv.org/)、[Semantic Scholar](https://www.semanticscholar.org/)、[OpenAlex](https://openalex.org/)、[PubMed](https://pubmed.ncbi.nlm.nih.gov/)、[Crossref](https://www.crossref.org/)和提供科研资讯订阅的发布方。

RSS 发现流程受到 MIT 许可的 [tb5z035i/arxiv-digest](https://github.com/tb5z035i/arxiv-digest) 启发。Copyright (c) 2026 Tianbei Wen。当前 PersonaRadar 快照尚未声明仓库级许可证。

[^minicpm]: [OpenBMB MiniCPM5 llama.cpp 部署与 GGUF 文件大小](https://github.com/OpenBMB/MiniCPM/blob/main/docs/deployment/llama_cpp.md)。
[^ollama]: [Ollama Chat Completions 兼容说明](https://docs.ollama.com/api/openai-compatibility)与[原生结构化聊天接口](https://docs.ollama.com/api/chat)。
[^eight]: [OpenBMB MiniCPM4.1-8B GGUF 模型卡](https://huggingface.co/openbmb/MiniCPM4.1-8B-GGUF)。
[^vision]: [OpenBMB MiniCPM-V 4.7 1B Ollama 标签](https://ollama.com/openbmb/minicpm-v4.7:1b)。
[^paper]: [Attention Is All You Need，表 2](https://arxiv.org/pdf/1706.03762#page=8)。
