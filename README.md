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
  <a href="LICENSE"><img alt="License Apache-2.0" src="https://img.shields.io/badge/License-Apache--2.0-B9312C?style=for-the-badge"></a>
  <a href="https://github.com/Favio8/personaradar/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/Favio8/personaradar/ci.yml?branch=main&style=for-the-badge&label=CI"></a>
  <a href="desktop/distribution/DISTRIBUTION.zh.md">Windows distribution terms</a>
</p>

<p align="center"><a href="https://favio8.github.io/personaradar/">Official Website</a> · <a href="#-interface-showcase">Showcase</a> · <a href="#-5-minute-quickstart">Quickstart</a> · <a href="#-agent-workflow">Architecture</a> · <a href="docs/spark-s2-acceptance.zh.md">Acceptance Report</a> · <a href="docs/PRD.md">Engineering PRD</a></p>

PersonaRadar tracks recent papers and research news across the topics you follow.
It surfaces relevance scores, reasons, and Chinese summaries so you can decide where to spend your reading time.
Likes, dislikes, and searches update a three-layer research profile that shapes future recommendations.

## Start here on Windows

1. Download the Windows x64 installer from the [Official Website](https://favio8.github.io/personaradar/) (includes the [ModelScope China fast mirror](https://modelscope.cn/datasets/Favio2046/PersonaRadar-Releases) and [GitHub Releases](https://github.com/Favio8/personaradar/releases/latest)) and open **PersonaRadar**.
2. The app can use existing Ollama models. If the required models are missing, select **下载官方模型** to download the text and vision models (about 3.4 GB together).
3. Save your interests, enter a research goal under **今日推送** (Today's Feed), and start a scan. Open **多模态取证** (Multimodal Evidence Audit) to inspect cropped PDF tables and corroborated readings linked to exact PDF pages, or open **阅读笔记** (Reading Note) for a clean 5-section Chinese deep-reading note built from the full PDF (regenerable on demand).

The installer includes the local database, queue, worker and inference runtime. Check for updates from Settings or the system tray (the updater automatically respects Windows system proxy, uses the ModelScope China mirror with GitHub fallback and HTTP Range resume, and verifies every release with the embedded Ed25519 key). Installing an update preserves your workspace in `%LOCALAPPDATA%\cn.personaradar.standalone\workspace`. See the [desktop guide](desktop/distribution/README.zh.md) and [distribution terms](desktop/distribution/DISTRIBUTION.zh.md).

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

The workspace records which sources it searched and why it recommended each paper. Must-Read items surface the MiniCPM decision trail, paired method-vs-baseline visual table readings with text-layer corroboration, and cropped PDF previews that open the Multimodal Evidence Audit drawer or jump to the cited PDF page—alongside a clean 5-section reading note synthesized from full PDF sections.

## 🖥️ Interface showcase

> The preview screenshots below are rendered from the PersonaRadar desktop UI using synthetic paper and trace payloads. For live local MiniCPM model verification results and reproduction steps, see the [Spark Program S2 Acceptance Report](docs/spark-s2-acceptance.zh.md) and [Reproduction Guide](docs/demo-guide.zh.md).

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/workbench-feed.png" alt="PersonaRadar Clarity Split-Pane Today's Feed" />
      <p align="center"><b>Clarity split-pane Today's Feed</b> — left list with match score rings and fixed All/Interested/Archived &amp; unread filters; right deep reader with profile reasons, cropped Table 2 verified reading, MiniCPM decision trail, and keyboard-shortcut Zotero/note dock.</p>
    </td>
    <td width="50%">
      <img src="docs/assets/multimodal-evidence-audit.png" alt="MiniCPM Multimodal Evidence Audit Workbench" />
      <p align="center"><b>Multimodal Evidence Audit Drawer</b> — cropped PDF table view (crop / full-page toggle) side-by-side with text-layer verified cells and the full Agent decision trace.</p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/assets/agent-planning.png" alt="Autonomous Multi-Source Planning & Reference Replanning" width="88%" />
  <br />
  <sub><b>Autonomous planning & replanning</b> — MiniCPM chooses sources by research goal, recovers from 0-hit searches via arXiv reference lookup, and records every executed step.</sub>
</p>

## ✨ Feature highlights

- **Local inference.** PersonaRadar uses Ollama and MiniCPM to plan searches, organize your research profile, translate abstracts and examine paper evidence.[^minicpm][^ollama]
- **Profile-aware search.** Search your library or online sources using confirmed directions, methods and exclusions. Results show why they match. A strict keyword mode is also available.
- **Today's feed, full history, and bilingual abstracts.** Set a daily delivery time and monitor candidate checks live. **Today's Feed** focuses on new papers from today (automatically falling back to the latest delivery date with a clear notice when none arrived yet), while **Delivery History** keeps all past deliveries grouped by date; both share fixed **All / Interested / Archived** collections and an unread filter. Abstracts support URL- and formula-safe side-by-side Chinese translations, and Settings → Appearance lets you switch between Clarity (default list-and-reader with shortcuts), Morning Edition, and classic cards.
- **Independent news subscriptions.** Browse the latest items from AIHOT, AI Daily and your own RSS sources. Follow or mute topics and choose instant or scheduled reminders. The news feed works with local inference turned off.
- **Zotero archiving & clean reading notes.** Choose a collection or subcollection to save the paper with a clean 5-section structured reading note (including paired 1B visual benchmark comparisons), a recommendation note, and the PDF when available. Existing items can backfill missing PDFs, and reading notes can be regenerated on demand.
- **Optional Feishu mobile delivery & QR onboarding.** Open the personal workspace without signing in and scan a QR code in **Settings → Connection** to provision and bind a personal Feishu/Lark bot—no developer portal setup required. Receive scheduled paper recommendations and research news digests on mobile, and tap interactive card feedback buttons (`Interested` / `Not relevant` / `Read later`) synced back to your local research profile via the desktop-managed long-connection worker.

## 🚀 5-minute quickstart

Allow extra time for the first image build, model download, and scan. The commands below start the workspace and show where to connect your model.

### 1. Start a model endpoint

Install [Ollama](https://ollama.com/download) on the host and pull the pinned text model. The CLI command is a standalone model check.

```bash
ollama pull openbmb/minicpm5-2b:2b
ollama pull openbmb/minicpm-v4.7:1b
ollama run openbmb/minicpm5-2b:2b --think=false "Reply with LOCAL_OK."
```

| Hardware profile | Model choice and expected use |
| --- | --- |
| 8–16 GB system RAM | Start with MiniCPM5-2B Q4, about **1.56 GB** of weights. CPU inference is an option. If testing GPU offload, start with a **4 GB VRAM** budget and a short context. Keep one model loaded at a time. These are planning estimates, with full-stack speed on these RAM sizes still to be verified.[^minicpm] |
| Higher-memory experiment | MiniCPM4.1-8B Q4 is an optional llama.cpp candidate. Start a trial with **16 GB RAM** for CPU inference or **8 GB VRAM** for short-context GPU offload, then measure peak memory. Project end-to-end compatibility for this variant is unverified.[^eight] |
| Vision evaluation | The official `openbmb/minicpm-v4.7:1b` Ollama tag is about **1.8 GB**. It was verified with cropped academic table images on a Windows notebook with 32 GB RAM (CPU inference) and is integrated directly into the desktop scan multimodal evidence audit.[^vision] |

The desktop installer can use the Ollama models you already have. Configure the model connection in Settings.

### 2. Configure the workspace

Copy [`backend/.env.example`](backend/.env.example) to `backend/.env`. Run the copy once, or update the existing file in place. On macOS and Linux use `cp backend/.env.example backend/.env`.

```powershell
Copy-Item backend/.env.example backend/.env
```

Set these entries in `backend/.env` to connect to the native Ollama API on the Docker host. This configuration uses MiniCPM-V for paper figures and tables.

```dotenv
SINGLE_USER_MODE=true
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://host.docker.internal:11434
MINICPM_TEXT_MODEL=openbmb/minicpm5-2b:2b
MINICPM_VISION_MODEL=openbmb/minicpm-v4.7:1b
LLM_ENDPOINT_MAX_CONCURRENCY=1
```

| Key or integration | Meaning |
| --- | --- |
| `SINGLE_USER_MODE` | Defaults to `true`. Startup seeds a local scholar and profile. Keep the sign-in-free workspace on loopback. |
| `OLLAMA_BASE_URL`, `MINICPM_TEXT_MODEL`, `MINICPM_VISION_MODEL` | Ollama server address and exact installed model tags. On a directly installed backend, use `http://127.0.0.1:11434`.[^ollama] |
| `OPENAI_BASE_URL`, `OPENAI_MODEL`, `OPENAI_API_KEY` | Optional OpenAI-compatible text endpoint with `LLM_PROVIDER=openai`. The personal paper figure check uses native Ollama. |
| `LLM_JSON_MODE`, `LLM_DISABLE_THINKING` | The first controls `response_format`. Set it to `false` for servers that reject JSON mode. The second controls a provider-specific thinking parameter. Keep it `false` for the Ollama example. |
| `LLM_ENDPOINT_MAX_CONCURRENCY` | Start at `1` on a laptop. The repository template uses `6`. |
| `TOPIC_EMBEDDING_BASE_URL`, `TOPIC_EMBEDDING_MODEL` | Both may stay empty for lightweight keyword search. Deep retrieval has additional provider requirements. |
| Feishu notifications, optional | Single-user and desktop modes support QR-code onboarding in **Settings → Connection** (auto-provisions a personal Feishu/Lark bot and manages `feishu_worker` on demand) as well as manual `FEISHU_NOTIFICATION_MODE=off\|webhook\|app` (see [`docs/demo-guide.zh.md`](docs/demo-guide.zh.md)). Multi-user mode uses `FEISHU_APP_ID` and `FEISHU_APP_SECRET` with the optional `feishu_worker` Compose service ([Feishu setup](docs/self-deploy.zh.md)). |
| Zotero | Use Settings to select a local or Web API library and a writable destination. |

Keep credentials in the ignored `backend/.env`. Local inference data stays on the configured local host. Literature and news discovery requests go to the selected sources, and chosen remote delivery channels send their payloads off the device.

### 3. Start PersonaRadar and scan

```bash
docker compose up -d
docker compose ps
```

Open **http://127.0.0.1:3000**, open **论文推送** (Paper Feed), and select **立即扫描最新文献**. The button queues a scan and shows separate paper and news states. The backend migrates PostgreSQL during startup. Compose then brings up the worker, scheduler, and frontend against the healthy backend.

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

## 🤝 Acknowledgments

Thanks to [OpenBMB](https://github.com/OpenBMB/MiniCPM) and the [MiniCPM Spark Program](https://openbmb.cn/spark-program), plus [arXiv](https://arxiv.org/), [Semantic Scholar](https://www.semanticscholar.org/), [OpenAlex](https://openalex.org/), [PubMed](https://pubmed.ncbi.nlm.nih.gov/), [Crossref](https://www.crossref.org/), and the publishers providing research news feeds.

RSS discovery was inspired by [tb5z035i/arxiv-digest](https://github.com/tb5z035i/arxiv-digest), licensed under MIT. Copyright (c) 2026 Tianbei Wen.

## 📄 License & Community

PersonaRadar source code is licensed under the [Apache License 2.0](LICENSE). See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md), and [CITATION.cff](CITATION.cff) for contribution, privacy boundary, release history, and citation details. Third-party runtime packages bundled in the Windows installer follow their respective upstream licenses documented in [`desktop/distribution/DISTRIBUTION.zh.md`](desktop/distribution/DISTRIBUTION.zh.md).

[^minicpm]: [OpenBMB MiniCPM5 llama.cpp deployment and GGUF sizes](https://github.com/OpenBMB/MiniCPM/blob/main/docs/deployment/llama_cpp.md).
[^ollama]: [Ollama Chat Completions compatibility](https://docs.ollama.com/api/openai-compatibility) and [native chat with structured output](https://docs.ollama.com/api/chat).
[^eight]: [OpenBMB MiniCPM4.1-8B GGUF model card](https://huggingface.co/openbmb/MiniCPM4.1-8B-GGUF).
[^vision]: [OpenBMB MiniCPM-V 4.7 1B Ollama tag](https://ollama.com/openbmb/minicpm-v4.7:1b).
