<p align="center"><strong>English</strong> | <a href="README_zh.md">简体中文</a></p>

<h1 align="center">PersonaRadar</h1>

<p align="center"><strong>A local-first research radar that learns what you care about. The deeper reading workflow is designed around MiniCPM.</strong></p>

<p align="center">
  <img alt="Python 3.11" src="https://img.shields.io/badge/Python-3.11-3776AB?style=for-the-badge">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-API-009688?style=for-the-badge">
  <img alt="React and Ant Design" src="https://img.shields.io/badge/React-Ant%20Design-1677FF?style=for-the-badge">
  <img alt="OpenBMB MiniCPM" src="https://img.shields.io/badge/OpenBMB-MiniCPM-6D28D9?style=for-the-badge">
  <img alt="Ollama model smoke-tested" src="https://img.shields.io/badge/Ollama-Model%20Smoke%20Tested-262626?style=for-the-badge">
  <img alt="Docker Compose" src="https://img.shields.io/badge/Docker-Compose-2496ED?style=for-the-badge">
  <a href="desktop/distribution/DISTRIBUTION.zh.md">Windows distribution terms</a>
</p>

<p align="center"><a href="#-5-minute-quickstart">Quickstart</a> · <a href="#-agent-architecture">Architecture</a> · <a href="docs/PRD.md">Engineering PRD</a></p>

PersonaRadar tracks recent papers and research news across the topics you follow.
It surfaces relevance scores, reasons, and Chinese summaries so you can decide where to spend your reading time.
Likes, dislikes, and searches update a three-layer research profile that shapes future recommendations.

> The personal desktop workspace uses local MiniCPM for goal planning, profile drafts and evidence-based paper review. Confirmed research profiles guide scans. Must-Read papers keep a local PDF and reading note and can be filed in a selected writable Zotero collection. See the [reproduction guide](docs/demo-guide.zh.md).

## Start here on Windows

1. Run [PersonaRadar-0.2.7-Windows-x64-Setup.exe](https://github.com/Favio8/personaradar/releases/tag/v0.2.7) and open **PersonaRadar 独立版**.
2. The app can use existing Ollama models. If the required models are missing, select **下载官方模型** to download the text and vision models (about 3.4 GB together).
3. Save your interests, enter a goal under **论文推送**, and start a scan. Open a reading note and follow its evidence to the cited PDF page.

The installer includes the local database, queue, worker and CPU inference runtime. Upgrades and uninstall preserve your workspace in `%LOCALAPPDATA%\cn.personaradar.standalone\workspace`. See the [desktop guide](desktop/distribution/README.zh.md) and [distribution terms](desktop/distribution/DISTRIBUTION.zh.md).

## 🧭 Why PersonaRadar?

| Common friction | PersonaRadar today | Competition roadmap |
| --- | --- | --- |
| Keyword feeds turn every match into reading material | Profile-aware screening produces a shorter list with reasons and a digest of papers and news. | Evidence determines whether a paper deserves a deep read. |
| A saved query ignores changing interests | Explicit interests, inferred preferences, and recent searches shape later scans. | Each high-value recommendation shows the profile signals and evidence behind it. |
| Hosted inference can send research context to a third party | A verified local model endpoint keeps inference inputs on the machine. Source discovery still makes outbound requests. | The Zotero adapter uses local writes by default. Remote delivery requires a chosen destination. |
| Papers disappear into a feed after being read | The workspace keeps recommendation history and records feedback. | Save a paper and its reading note to a chosen Zotero collection. Receive a digest link or a high-priority Feishu card. |

## 🧩 Agent workflow

```mermaid
flowchart LR
  P["Goal and confirmed profile"] --> L["MiniCPM selects sources and queries"]
  L --> R["Retrieve and screen candidates"]
  R --> V["MiniCPM-V reads public PDF figures and tables"]
  V --> C["Critic and delivery checks"]
  C --> W["Reading note or daily digest"]
  W --> Z["Optional Zotero archive"]
  W --> F["Feedback and temporary interests"]
  F --> P
```

The workspace records source choices, model tags, eligibility and page-level observations. A legible abstract can still qualify for a digest when the table rows are missing. [Public-paper reproduction guide](docs/demo-guide.zh.md)

## ✨ Feature highlights

- **Local-first workload.** Run the six-service Compose stack and point its Chat Completions client at an endpoint you control. OpenBMB publishes local weights for Ollama and llama.cpp. The PersonaRadar Ollama adapter and hardware acceptance matrix are tracked in the [PRD](docs/PRD.md).[^minicpm][^ollama]
- **Three-layer research profile.** Edit explicit topics, inspect inferred interests and temporary focus, and follow recent activity under `/profile`.
- **Readable recommendations.** The daily feed presents paper and news summaries, relevance, and reasons. The **🔥 Must-Read** card adds method, results, project fit, and page-level evidence.
- **A destination for deep reads.** The Zotero export preserves bibliographic metadata and a linked reading note in a collection you choose.
- **Web plus optional notifications.** The personal workspace opens without sign-in. A Feishu application sender and callback worker already exist for multi-user mode. Personal scans can send signed webhook cards or private app cards with feedback.

## 🚀 5-minute quickstart

Allow extra time for the first image build, model download, and scan. The commands below start the workspace and show where to connect your model.

### 1. Start a model endpoint

Install [Ollama](https://ollama.com/download) on the host and pull the pinned text model. The CLI command is a standalone model check.

```bash
ollama pull openbmb/minicpm5-2b:2b
ollama run openbmb/minicpm5-2b:2b --think=false "Reply with LOCAL_OK."
```

| Hardware profile | Model choice and expected use |
| --- | --- |
| 8–16 GB system RAM | Start with MiniCPM5-2B Q4, about **1.56 GB** of weights. CPU inference is an option. If testing GPU offload, start with a **4 GB VRAM** budget and a short context. Keep one model loaded at a time. These are planning estimates, with full-stack speed on these RAM sizes still to be verified.[^minicpm] |
| Higher-memory experiment | MiniCPM4.1-8B Q4 is an optional llama.cpp candidate. Start a trial with **16 GB RAM** for CPU inference or **8 GB VRAM** for short-context GPU offload, then measure peak memory. Project end-to-end compatibility for this variant is unverified.[^eight] |
| Vision evaluation | The official `openbmb/minicpm-v4.7:1b` Ollama tag is about **1.8 GB**. It was tested with one cropped table image on a Windows notebook with 32 GB RAM and CPU inference. It remains a standalone model test.[^vision] |

> The default desktop models use the native Ollama API. The [reading verification guide](docs/demo-guide.zh.md) runs a full-versus-masked public-table comparison on your machine.

### 2. Configure the workspace

Copy [`backend/.env.example`](backend/.env.example) to `backend/.env`. Run the copy once, or update the existing file in place. On macOS and Linux use `cp backend/.env.example backend/.env`.

```powershell
Copy-Item backend/.env.example backend/.env
```

Set these entries in `backend/.env`. The example targets an Ollama-compatible endpoint on the Docker host. Change the URL, key, and model together if you use a different verified endpoint.

```dotenv
SINGLE_USER_MODE=true
OPENAI_BASE_URL=http://host.docker.internal:11434/v1
OPENAI_MODEL=openbmb/minicpm5-2b:2b
OPENAI_API_KEY=ollama
LLM_JSON_MODE=true
LLM_DISABLE_THINKING=false
LLM_ENDPOINT_MAX_CONCURRENCY=1
```

| Key or integration | Meaning |
| --- | --- |
| `SINGLE_USER_MODE` | Defaults to `true`. Startup seeds a local scholar and profile. Keep the sign-in-free workspace on loopback. |
| `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY` | Base URL with `/v1`, exact served model ID, and endpoint credential. The app needs all three to enqueue a scan. `ollama` is the local Ollama placeholder. A native backend can use `http://127.0.0.1:11434/v1`.[^ollama] |
| `LLM_JSON_MODE`, `LLM_DISABLE_THINKING` | The first controls `response_format`. Set it to `false` for servers that reject JSON mode. The second controls a provider-specific thinking parameter. Keep it `false` for the Ollama example. |
| `LLM_ENDPOINT_MAX_CONCURRENCY` | Start at `1` on a laptop. The repository template uses `6`. |
| `TOPIC_EMBEDDING_BASE_URL`, `TOPIC_EMBEDDING_MODEL` | Both may stay empty for lightweight keyword search. Deep retrieval has additional provider requirements. |
| Feishu application, optional | `FEISHU_APP_ID` and `FEISHU_APP_SECRET` are current settings for the multi-user Feishu app. Its optional Compose service is `feishu_worker`. The [Feishu setup](docs/self-deploy.zh.md) covers app permissions and long-connection events. |
| Zotero | Use Settings to select a local or Web API library and a writable destination. |

Keep credentials in the ignored `backend/.env`. Local inference data stays on the configured local host. Literature and news discovery requests go to the selected sources, and chosen remote delivery channels send their payloads off the device.

### 3. Start PersonaRadar and scan

```bash
docker compose up -d
docker compose ps
```

Open **http://127.0.0.1:3000**, go to the daily feed, and select **立即扫描最新文献**. The button queues a scan and shows separate paper and news states. The backend migrates PostgreSQL during startup. Compose then brings up the worker, scheduler, and frontend against the healthy backend.

Default services are `postgres`, `redis`, `backend`, `celery-worker`, `celery-beat`, and `frontend`. See `/docs` on **http://127.0.0.1:8000** for the current API and `/ready` for database and Redis readiness. If the scan fails, check the endpoint ID and schema support, then inspect:

```bash
docker compose logs -f backend celery-worker
```

For the multi-user Feishu app, follow the linked setup guide, set `SINGLE_USER_MODE=false`, and start `docker compose --profile optional up -d feishu_worker`.

## 🗂️ Repository map

| Path | Responsibility |
| --- | --- |
| [`backend/app/api/`](backend/app/api/) | FastAPI routes and workspace identity |
| [`backend/app/services/`](backend/app/services/) | Discovery, model calls, eligibility, delivery, and profile learning |
| [`backend/app/workers/`](backend/app/workers/) | Celery tasks, schedules, and the optional Feishu connection |
| [`backend/alembic/`](backend/alembic/) | PostgreSQL migrations |
| [`frontend/src/`](frontend/src/) | React and Ant Design workspace |
| [`docker-compose.yml`](docker-compose.yml) | Local stack and optional services |

## 🗺️ Roadmap

- [x] Sign-in-free personal workspace, on-demand scanning, scheduled ingestion, and recommendation history.
- [x] Paper, news, and profile-event views with editable topics and feedback.
- [ ] **M1** · Native Ollama adapter, MiniCPM query decisions, MiniCPM-V figure and table verification, and Must-Read cards.
- [ ] **M2** · Zotero collection selection, one-click save, child reading notes, and opt-in auto-export.
- **M3** · Personal Feishu delivery, receipt-bound callbacks and five executable demo stages. See [setup and acceptance](docs/demo-guide.zh.md).

## 🤝 Acknowledgments

Thanks to [OpenBMB](https://github.com/OpenBMB/MiniCPM) and the [MiniCPM Spark Program](https://openbmb.cn/spark-program), plus [arXiv](https://arxiv.org/), [Semantic Scholar](https://www.semanticscholar.org/), [OpenAlex](https://openalex.org/), [PubMed](https://pubmed.ncbi.nlm.nih.gov/), [Crossref](https://www.crossref.org/), and the publishers providing research news feeds.

RSS discovery was inspired by [tb5z035i/arxiv-digest](https://github.com/tb5z035i/arxiv-digest), licensed under MIT. Copyright (c) 2026 Tianbei Wen. PersonaRadar itself has no repository-wide license file at this snapshot.

[^minicpm]: [OpenBMB MiniCPM5 llama.cpp deployment and GGUF sizes](https://github.com/OpenBMB/MiniCPM/blob/main/docs/deployment/llama_cpp.md).
[^ollama]: [Ollama Chat Completions compatibility](https://docs.ollama.com/api/openai-compatibility) and [native chat with structured output](https://docs.ollama.com/api/chat).
[^eight]: [OpenBMB MiniCPM4.1-8B GGUF model card](https://huggingface.co/openbmb/MiniCPM4.1-8B-GGUF).
[^vision]: [OpenBMB MiniCPM-V 4.7 1B Ollama tag](https://ollama.com/openbmb/minicpm-v4.7:1b).
[^paper]: [Attention Is All You Need, Table 2](https://arxiv.org/pdf/1706.03762#page=8).
