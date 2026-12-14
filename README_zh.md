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
  <a href="LICENSE"><img alt="Apache-2.0 许可证" src="https://img.shields.io/badge/License-Apache--2.0-B9312C?style=for-the-badge"></a>
  <a href="https://github.com/Favio8/personaradar/actions/workflows/ci.yml"><img alt="CI 状态" src="https://img.shields.io/github/actions/workflow/status/Favio8/personaradar/ci.yml?branch=main&style=for-the-badge&label=CI"></a>
  <a href="desktop/distribution/DISTRIBUTION.zh.md">Windows 安装包使用条款</a>
</p>

<p align="center"><a href="https://favio8.github.io/personaradar/">官方网站</a> · <a href="#-界面展示">界面展示</a> · <a href="#-5-分钟上手">快速启动</a> · <a href="#-智能体工作流">闭环架构</a> · <a href="docs/spark-s2-acceptance.zh.md">火种计划验收记录</a> · <a href="docs/PRD.md">工程 PRD</a></p>

PersonaRadar 主动追踪你关注方向的新论文和科研资讯。
相关性、推荐理由和中文速读帮你把有限的阅读时间留给更有价值的材料。
喜欢、不感兴趣和主动检索会更新三层科研画像，影响后续推荐。

## Windows 用户从这里开始

1. 在[官方网站](https://favio8.github.io/personaradar/)（提供[魔搭国内高速镜像](https://modelscope.cn/datasets/Favio2046/PersonaRadar-Releases)与 [GitHub Releases](https://github.com/Favio8/personaradar/releases/latest) 双通道）下载 Windows x64 安装包，从「PersonaRadar」快捷方式打开。
2. 工作台会检测本机已有的 Ollama 模型。模型缺失时，可点击「下载官方模型」准备文本与视觉模型（合计约 3.4 GB）。
3. 保存研究兴趣或确认画像，在「今日推送」输入本次研究目标即可扫描。打开「多模态取证」可对照 PDF 表格裁剪与文字层核验读数定位原文页码，打开「阅读笔记」可查阅基于完整 PDF 生成的 5 段式中文精读笔记（支持按需重新生成）。

可从设置页或系统托盘检查更新（更新器自动遵循 Windows 系统代理，优先使用魔搭国内高速镜像并支持 GitHub 自动回退与断点续传，且全程强制校验内置 Ed25519 公钥签名与 SHA-256）。覆盖升级会保留 `%LOCALAPPDATA%\cn.personaradar.standalone\workspace` 下的个人资料。安装和分发说明见[桌面使用指南](desktop/distribution/README.zh.md)和[安装包使用条款](desktop/distribution/DISTRIBUTION.zh.md)。

## 🧩 智能体工作流

```mermaid
flowchart LR
  P["用户目标与已确认画像"] --> L["MiniCPM 选择来源和检索词"]
  L --> R["检索并筛选候选论文"]
  R --> V["MiniCPM-V 核查公开 PDF 图表"]
  V --> C["文本模型质检与服务端资格检查"]
  C --> W["精读笔记或每日速览"]
  W --> Z["可选 Zotero 归档"]
  W --> F["阅读反馈与临时关注"]
  F --> P
```

工作台记录实际检索来源、补查轨迹和推荐理由。精读条目展示 MiniCPM 决策链、本文方法与基线的成对视觉核验读数及 PDF 表格裁剪预览，点击即可打开「多模态取证核验」视图或定位至对应 PDF 页，并基于完整 PDF 章节自动合成 5 段式纯净中文精读笔记。

## 🖥️ 界面展示

> 以下展示图由 PersonaRadar 桌面界面配合演示数据渲染生成。真实本机 MiniCPM 模型推理结果、对照实验与复现命令请查看[火种计划 S2 验收记录](docs/spark-s2-acceptance.zh.md)与[参赛演示复现指南](docs/demo-guide.zh.md)。

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/workbench-feed.png" alt="PersonaRadar 澄明分栏今日推送工作台" />
      <p align="center"><b>澄明分栏「今日推送」工作台</b>：左侧展示匹配分环、固定「全部 / 感兴趣 / 已归档」与未读筛选；右侧首屏呈现推荐理由、Table 2 裁剪与原文核验读数、模型决策链及底部快捷操作栏（阅读笔记 / 存入 Zotero）。</p>
    </td>
    <td width="50%">
      <img src="docs/assets/multimodal-evidence-audit.png" alt="MiniCPM 多模态取证核验抽屉" />
      <p align="center"><b>多模态取证核验工作台</b>：左侧支持 PDF 表格特写 / 整页原貌切换，右侧展示结构化核验读数与完整 Agent 决策轨迹。</p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/agent-planning.png" alt="MiniCPM 自主选源与按编号补查轨迹" width="88%" />
  <br />
  <sub><b>自主规划与空命中补查</b>：MiniCPM 按研究目标自动选源，首轮 Crossref 未命中后自主触发 arXiv 编号补查并记录每一步依据。</sub>
</p>

## ✨ 功能亮点

- **本地模型推理**。使用 Ollama 和 MiniCPM 规划检索、整理科研画像、翻译摘要和核查论文证据。[^minicpm][^ollama]
- **科研画像检索**。结合已确认的研究方向、方法和排除项检索已有论文库或联网查找。结果展示匹配理由，也可切换至严格关键词模式。
- **今日推送、全量历史与双语摘要**。设置定时推送时间，扫描中可实时查看候选与核查进度。「今日推送」聚焦当日新论文（当日暂无时自动回退最近一次推送并提示），「推送历史」按推送日期框归档全部历史，均支持固定「全部 / 感兴趣 / 已归档」分类与未读筛选；支持保留公式与代码链接的双语摘要对照，并可在「设置 → 外观」切换澄明（默认，列表与阅读 + 快捷键）、研究晨报或经典卡片布局。
- **独立资讯订阅**。从 AIHOT、AI 日报和自定义 RSS 获取最新资讯，可按主题关注或屏蔽，选择即时或定时提醒。本地模型关闭时，资讯仍可刷新和阅读。
- **Zotero 归档与纯净精读笔记**。选择分类或子分类后保存论文，随条目附上纯净 5 段式结构化精读笔记（含 1B 核验主角 vs 基线对照表）、推荐理由与可取得的 PDF；已入库条目支持补存缺失 PDF，历史精读笔记支持按需一键重新生成。
- **可选飞书扫码直连与移动端双向反馈**。个人工作台免登录，在「设置 → 连接」用手机飞书 / Lark 扫码即可自动创建并绑定个人机器人，无需手动配置开放平台；可在移动端接收定时论文推荐卡片与研究资讯摘要，桌面端按需托管飞书长连接，手机端点击卡片反馈（「感兴趣 / 不相关 / 稍后阅读」）实时回写本地科研画像。

## 🚀 5 分钟上手

首次构建镜像、下载权重以及扫描的时间取决于网络和硬件。下列步骤可启动工作台并配置模型连接。

### 1. 启动模型服务

在宿主机安装 [Ollama](https://ollama.com/download)，拉取固定标签。第三条命令用于测试模型本身。

```bash
ollama pull openbmb/minicpm5-2b:2b
ollama pull openbmb/minicpm-v4.7:1b
ollama run openbmb/minicpm5-2b:2b --think=false "Reply with LOCAL_OK."
```

| 设备条件 | 选型参考 |
| --- | --- |
| 8–16 GB 内存笔记本 | 先试 **MiniCPM5-2B Q4**，权重约 **1.56 GB**。可先用 CPU，试验短上下文 GPU 卸载可从 **4 GB 显存**预算起步。只驻留一个模型。此处为选型估算，全栈流畅度待实测。[^minicpm] |
| 内存更充足的试验设备 | **MiniCPM4.1-8B Q4** 可作为 llama.cpp 试验项。CPU 路径可从 **16 GB RAM** 起步，短上下文 GPU 卸载可从 **8 GB 显存**起步，再实测峰值。本项目尚未完成该版本的全链路验收。[^eight] |
| 精读视觉验证 | 官方 `openbmb/minicpm-v4.7:1b` 约 **1.8 GB**。已在 32 GB Windows 笔记本上用 CPU 验证单张论文表格裁剪图，已接入桌面扫描的证据核查。[^vision] |

桌面安装包可复用本机已有的 Ollama 模型，在设置的「连接」页可以修改模型配置。

### 2. 配置工作台

将 [`backend/.env.example`](backend/.env.example) 复制为 `backend/.env`。已有配置时直接修改所需项。macOS 和 Linux 可执行 `cp backend/.env.example backend/.env`。

```powershell
Copy-Item backend/.env.example backend/.env
```

示例连接 Docker 宿主机上的 Ollama 原生 API，并使用 MiniCPM-V 核查论文图表。

```dotenv
SINGLE_USER_MODE=true
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://host.docker.internal:11434
MINICPM_TEXT_MODEL=openbmb/minicpm5-2b:2b
MINICPM_VISION_MODEL=openbmb/minicpm-v4.7:1b
LLM_ENDPOINT_MAX_CONCURRENCY=1
```

| 参数或集成 | 说明 |
| --- | --- |
| `SINGLE_USER_MODE` | 默认 `true`。启动时初始化本地学者和画像。免登录工作台保持在回环地址。 |
| `OLLAMA_BASE_URL`、`MINICPM_TEXT_MODEL`、`MINICPM_VISION_MODEL` | Ollama 服务地址与已安装的模型标签。在本机直接运行后端时可用 `http://127.0.0.1:11434`。[^ollama] |
| `OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` | 可选的 OpenAI 兼容文本服务，使用 `LLM_PROVIDER=openai`。个人精读的图表核查使用 Ollama 原生接口。 |
| `LLM_JSON_MODE`、`LLM_DISABLE_THINKING` | 前者控制 `response_format`，端点拒绝 JSON 模式时可关闭。后者控制服务商特定的思考参数，Ollama 示例设为 `false`。 |
| `LLM_ENDPOINT_MAX_CONCURRENCY` | 笔记本建议从 `1` 起步，仓库模板为 `6`。 |
| `TOPIC_EMBEDDING_BASE_URL`、`TOPIC_EMBEDDING_MODEL` | 轻量关键词检索可保持为空。深度检索另有来源服务要求。 |
| 飞书通知，可选 | 桌面端与单用户模式支持在「设置 → 连接」扫码直连飞书 / Lark（自动创建个人机器人并按需托管 `feishu_worker`），也支持手动配置 `FEISHU_NOTIFICATION_MODE=off\|webhook\|app`（详见 [`docs/demo-guide.zh.md`](docs/demo-guide.zh.md)）；多用户模式使用 `FEISHU_APP_ID`、`FEISHU_APP_SECRET` 与可选服务 `feishu_worker`（见 [飞书配置说明](docs/self-deploy.zh.md)）。 |
| Zotero | 本地读取或已授权写入、Web API 密钥与目标目录可在「设置」配置。 |

凭据写入受忽略规则保护的 `backend/.env`。本地端点将推理输入留在所配置的本机。文献和资讯发现仍访问来源网站，启用远端交付后会发送选定的内容。

### 3. 启动并立即扫描

```bash
docker compose up -d
docker compose ps
```

打开 **http://127.0.0.1:3000**，在「论文推送」页点击 **立即扫描最新文献**。按钮提交异步任务，分别展示论文和资讯处理状态。后端启动时先迁移 PostgreSQL，健康后启动工作进程、调度器和前端。

默认服务为 `postgres`、`redis`、`backend`、`celery-worker`、`celery-beat`、`frontend`。当前接口可在 **http://127.0.0.1:8000/docs** 查看，`/ready` 检查数据库和 Redis。如果扫描失败，先核对模型标签与 Schema 支持，再查看：

```bash
docker compose logs -f backend celery-worker
```

启用多用户飞书 App 时，按上文配置说明设置权限与凭据，设置 `SINGLE_USER_MODE=false`，再执行 `docker compose --profile optional up -d feishu_worker`。

## 🗂️ 代码导航

| 目录或文件 | 职责 |
| --- | --- |
| [`backend/app/api/`](backend/app/api/) | FastAPI 路由与工作台身份 |
| [`backend/app/services/`](backend/app/services/) | 候选检索、模型调用、资格校验、交付与画像学习 |
| [`backend/app/workers/`](backend/app/workers/) | Celery 任务、调度与可选飞书长连接 |
| [`backend/alembic/`](backend/alembic/) | PostgreSQL 迁移 |
| [`frontend/src/`](frontend/src/) | React 和 Ant Design 工作台 |
| [`docker-compose.yml`](docker-compose.yml) | 本地运行与可选服务 |

## 🤝 致谢

感谢 [OpenBMB 社区](https://github.com/OpenBMB/MiniCPM)与 [MiniCPM 火种计划](https://openbmb.cn/spark-program)，以及 [arXiv](https://arxiv.org/)、[Semantic Scholar](https://www.semanticscholar.org/)、[OpenAlex](https://openalex.org/)、[PubMed](https://pubmed.ncbi.nlm.nih.gov/)、[Crossref](https://www.crossref.org/)和提供科研资讯订阅的发布方。

RSS 发现流程受到 MIT 许可的 [tb5z035i/arxiv-digest](https://github.com/tb5z035i/arxiv-digest) 启发。Copyright (c) 2026 Tianbei Wen。

## 📄 开源许可与社区

PersonaRadar 仓库源码采用 [Apache License 2.0](LICENSE) 开源许可。开发贡献指南、端侧安全与隐私边界、版本演进及学术引用信息请见 [CONTRIBUTING.md](CONTRIBUTING.md)、[SECURITY.md](SECURITY.md)、[CHANGELOG.md](CHANGELOG.md) 与 [CITATION.cff](CITATION.cff)。Windows 安装包内置的第三方运行时与依赖分别适用各自上游许可，详见 [`desktop/distribution/DISTRIBUTION.zh.md`](desktop/distribution/DISTRIBUTION.zh.md)。

[^minicpm]: [OpenBMB MiniCPM5 llama.cpp 部署与 GGUF 文件大小](https://github.com/OpenBMB/MiniCPM/blob/main/docs/deployment/llama_cpp.md)。
[^ollama]: [Ollama Chat Completions 兼容说明](https://docs.ollama.com/api/openai-compatibility)与[原生结构化聊天接口](https://docs.ollama.com/api/chat)。
[^eight]: [OpenBMB MiniCPM4.1-8B GGUF 模型卡](https://huggingface.co/openbmb/MiniCPM4.1-8B-GGUF)。
[^vision]: [OpenBMB MiniCPM-V 4.7 1B Ollama 标签](https://ollama.com/openbmb/minicpm-v4.7:1b)。
