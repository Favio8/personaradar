# 多论文源集成 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在现有 arXiv-only 发现流水线上，增加 Semantic Scholar / PubMed / Crossref 源适配层，支持画像驱动的辅助发现、跨源 DOI 去重、引用 enrich，以及管理台 source 筛选展示。

**Architecture:** 新增 `app/services/sources/` 插件层，统一 `PaperCandidate` 候选模型；arXiv 继续作为主源（RSS + Search），辅助源经 `ThreadPoolExecutor` 并行拉取后并入候选池，再走现有 LLM 初筛；`PipelineService._persist_paper` 按 `source+external_id` upsert，可选 Crossref 补 DOI；不引入 `requests`，HTTP 统一用已有 `httpx`。

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2, Alembic, httpx, Celery (sync), React 19 + Ant Design 6

**Branch:** `feature/multi-source`（从 `main` 拉出）

**Spec sources:** `多论文源集成.md` + `实现前必读-跨文档分析与遗漏检查.md`；与现有代码冲突处以本计划为准。

---

## 0. 现状与规格差异（实现前必读）

| 项 | 现状 | 规格 | 本计划决策 |
|---|---|---|---|
| HTTP 客户端 | `httpx` 已在用；无 `requests` | 写 `requests` | **用 `httpx`**，不新增依赖 |
| `Paper.doi` | **模型无 doi 列** | persist 写 `paper.doi` | **新增 migration + 模型字段** |
| 发现返回值 | `CandidateDiscovery(list[ArxivPaper], ...)` | 返回 `list[PaperCandidate]` | **候选统一为 `PaperCandidate`**，保留 `CandidateDiscovery` 元数据 |
| 显式搜索 | 仅 arXiv Search | 「搜索逻辑不变」 | **显式 `query` 仍只走 arXiv** |
| 辅助源时机 | 无 | 与 RSS 合并后返回 | **合并进 RSS 池后再 `screen_papers`**，质量过滤一致 |
| S2 enrich / Crossref | 无 | 对全部候选串行 | **仅对初筛后的 top-N**（`min(len, candidate_limit)`）补 DOI/引用，单源失败不阻断 |
| `_resolve_extra_sources` | — | 用 `c.direction` | **用 `research_direction` + `keywords`** |
| 管理端 source 筛选 | API **已有** `source` 参数 | 增加筛选 | **后端不动契约，只补前端 UI + Tag 颜色** |
| Migration parent | head = `d3a1f7e8b2c4` | 文档写独立链 | 本功能 revision parent = `d3a1f7e8b2c4` |

### 目标数据流（日常/测试 digest）

```text
contexts
  → select_arxiv_categories
  → arXiv RSS (主源)
  → _resolve_extra_sources(contexts)
  → ThreadPool: S2.fetch_recent / PubMed.fetch_recent (失败只 warning)
  → 按 (source, external_id) 合并 + DOI 优先级去重
  → LLM screen_papers (统一 PaperCandidate)
  → top candidate_limit
  → (可选) S2.enrich + Crossref.resolve_doi 仅 top-N
  → _persist_paper(source 正确赋值)
  → 后续分析/推送不变
```

### DOI 优先级（同 DOI 只留一条）

`arxiv(0) < crossref(1) < semantic_scholar(2) < pubmed(3)` —— 数值越小优先级越高；冲突时丢弃低优先级副本。

---

## 1. 文件地图

### 新建

| 文件 | 职责 |
|---|---|
| `backend/app/services/sources/__init__.py` | 导出 `PaperSource`, `PaperCandidate`, 各源类 |
| `backend/app/services/sources/base.py` | `PaperCandidate` + `PaperSource` 抽象 + `from_arxiv_paper` 适配 |
| `backend/app/services/sources/semantic_scholar.py` | S2 search / fetch_recent / enrich |
| `backend/app/services/sources/pubmed.py` | PubMed esearch + efetch + XML 解析 |
| `backend/app/services/sources/crossref.py` | 标题模糊 DOI 解析 |
| `backend/alembic/versions/<rev>_add_paper_doi_index.py` | `papers.doi` + `ix_papers_doi` + `ix_papers_source` |
| `backend/tests/test_sources/test_semantic_scholar.py` | S2 单元测试（httpx mock） |
| `backend/tests/test_sources/test_pubmed.py` | PubMed 单元测试 |
| `backend/tests/test_sources/test_crossref.py` | Crossref 单元测试 |
| `backend/tests/test_pipeline_multi_source.py` | 多源发现去重 / 画像启停 / persist source |

### 修改

| 文件 | 改动 |
|---|---|
| `backend/app/core/config.py` | `semantic_scholar_api_key`, `crossref_mailto` |
| `backend/.env.example` | 对应环境变量 |
| `backend/app/db/models.py` | `Paper.doi` |
| `backend/app/schemas/admin.py` | Create/Update 可选 `doi` |
| `backend/app/services/pipeline.py` | `_init_sources`, 改造 discover/persist, `is_excluded` 类型 |
| `backend/app/services/llm_service.py` | 类型注解改为 `PaperCandidate`（字段用法不变） |
| `backend/tests/test_candidate_discovery.py` | 适配 `PaperCandidate` + 额外源 mock |
| `backend/tests/test_pipeline_rules.py` 等 | 如有 `ArxivPaper` 入 pipeline 处改为适配 |
| `frontend/src/pages/PapersPage.tsx` | source 颜色 Tag + 筛选下拉 |
| `frontend/src/types.ts` | `Paper.doi?: string \| null` |
| `research-radar/AGENTS.md` | 状态快照补一句多源能力 |
| `research-radar/README.md` | 环境变量说明 |

**不改：** 飞书卡片、推荐分配、Celery 任务编排（仍按 paper_id 工作）。

---

## 2. 核心类型与接口

### `PaperCandidate`（`base.py`）

```python
@dataclass
class PaperCandidate:
    source: str  # arxiv | semantic_scholar | pubmed | crossref
    external_id: str
    title: str
    authors: list[str]
    abstract: str
    url: str
    pdf_url: str | None = None
    doi: str | None = None
    categories: list[str] = field(default_factory=list)
    published_at: datetime | None = None
    raw: dict[str, object] = field(default_factory=dict)
```

- **非 frozen**，`enrich()` 可改字段。
- `from_arxiv_paper(paper: ArxivPaper) -> PaperCandidate`：`source="arxiv"`，其余字段透传，`doi` 从 raw 取若有。

### `PaperSource`

```python
class PaperSource:
    source_type: str

    def fetch_recent(
        self, categories: list[str], since: datetime, max_results: int = 50
    ) -> list[PaperCandidate]:
        raise NotImplementedError

    def search(self, query: str, max_results: int = 10) -> list[PaperCandidate]:
        raise NotImplementedError

    def enrich(self, paper: PaperCandidate) -> PaperCandidate:
        return paper
```

---

## 3. 任务拆解

### Task 1: 配置 + migration + `Paper.doi`

**Files:**
- Modify: `backend/app/core/config.py`
- Modify: `backend/.env.example`
- Modify: `backend/app/db/models.py`
- Modify: `backend/app/schemas/admin.py`
- Create: Alembic revision（parent `d3a1f7e8b2c4`）

- [ ] **Step 1:** 在 `Settings` 增加：

```python
semantic_scholar_api_key: SecretStr = SecretStr("")
crossref_mailto: str = ""
```

`.env.example`：

```dotenv
SEMANTIC_SCHOLAR_API_KEY=
CROSSREF_MAILTO=
```

- [ ] **Step 2:** `Paper` 增加：

```python
doi: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
```

`PaperCreate`/`PaperUpdate` 增加可选 `doi`。

- [ ] **Step 3:** 新建 migration：
  - `op.add_column("papers", sa.Column("doi", sa.String(128), nullable=True))`
  - `op.create_index("ix_papers_doi", "papers", ["doi"])`
  - `op.create_index("ix_papers_source", "papers", ["source"]`（若尚无）
  - `down_revision = "d3a1f7e8b2c4"`

- [ ] **Step 4:** 本地/容器 `alembic upgrade head` + `alembic check`。

- [ ] **Step 5:** Commit  
  `✨ feat: add paper doi field and multi-source settings`

---

### Task 2: `sources/base.py` + 适配器

**Files:**
- Create: `backend/app/services/sources/base.py`
- Create: `backend/app/services/sources/__init__.py`
- Test: `backend/tests/test_sources/test_base.py`（可并入 semantic 测试）

- [ ] **Step 1:** 实现 `PaperCandidate`、`PaperSource`、`from_arxiv_paper`。
- [ ] **Step 2:** 单测：`ArxivPaper` → `PaperCandidate` 字段完整、`source=="arxiv"`。
- [ ] **Step 3:** Commit  
  `✨ feat: add PaperCandidate source base types`

---

### Task 3: SemanticScholarSource（httpx + 限流）

**Files:**
- Create: `backend/app/services/sources/semantic_scholar.py`
- Create: `backend/tests/test_sources/test_semantic_scholar.py`

**实现要点：**
- `httpx.Client` 或模块级 `httpx.get`，timeout=10，headers 可选 `x-api-key`。
- `_rate_limit()`：最小间隔 0.35s（与规格一致）。
- `search(query, max_results)` → Graph API `/paper/search`。
- `fetch_recent(categories, since, max_results)`：用 categories 拼 query（空则 `"computer science"`），调用 `search`；过滤 `published_at >= since`（解析失败则保留）。
- `enrich(paper)`：`paper_id = doi or f"ARXIV:{external_id}"`（注意 S2 用 `ARXIV:` 前缀）；成功则写 `raw["citation_count"]`、`raw["tldr"]`；非 200 静默返回原 paper。
- `_parse`：`external_id = paperId`，url = semanticscholar paper 页；缺 abstract 用 `""`。
- 任意网络异常向上抛给调用方（pipeline 捕获）。

**测试（unittest.mock.patch `httpx.get`）：**
- `test_search_returns_candidates`
- `test_enrich_adds_citation_count`
- `test_fetch_recent_uses_categories_as_query`
- `test_non_200_enrich_is_noop`

- [ ] Commit: `✨ feat: add Semantic Scholar paper source`

---

### Task 4: PubMedSource

**Files:**
- Create: `backend/app/services/sources/pubmed.py`
- Create: `backend/tests/test_sources/test_pubmed.py`

**实现要点：**
- `base_url = https://eutils.ncbi.nlm.nih.gov/entrez/eutils`
- `search` / `fetch_recent`：`fetch_recent` 把 categories 经 `TOPIC_MAP` 映射成 term，未映射的 category 原样拼接；`since` 用 `[YYYY/MM/DD:YYYY/MM/DD][pdat]` 日期过滤（可选，实现失败则仅 term）。
- `_esearch` → id 列表；`_efetch` → XML；`_parse_xml` 解析 `PubmedArticle`：
  - `external_id` = PMID
  - title / abstract / authors / `https://pubmed.ncbi.nlm.nih.gov/{pmid}/`
  - DOI 从 `ArticleIdList` 的 `IdType=doi`
  - `published_at` 从 PubDate 尽力解析，失败则 `None`
- 限流 0.35s。

**测试：** mock esearch JSON + 最小 XML fixture。

- [ ] Commit: `✨ feat: add PubMed paper source`

---

### Task 5: CrossrefSource

**Files:**
- Create: `backend/app/services/sources/crossref.py`
- Create: `backend/tests/test_sources/test_crossref.py`

**实现要点：**
- `User-Agent: ResearchRadar/1.0 (mailto:...)`
- `resolve_doi(title) -> str | None`：`/works?query.title=&rows=3&filter=type:journal-article`，`SequenceMatcher` > 0.8 取 DOI。
- `search` / `fetch_recent`：`NotImplementedError` 或返回 `[]`（规格：不做日常发现）。

**测试：** mock 200 + 相似标题；不相似返回 None；非 200 返回 None。

- [ ] Commit: `✨ feat: add Crossref DOI resolver`

---

### Task 6: Pipeline 多源发现 + persist

**Files:**
- Modify: `backend/app/services/pipeline.py`
- Modify: `backend/app/services/llm_service.py`（类型 `ArxivPaper` → `PaperCandidate`）
- Modify: 相关测试 fake 构造

#### 6.1 `_init_sources`

在 `__init__` 末尾：

```python
self._sources: dict[str, PaperSource] = {}
self._init_sources()
```

- 始终注册 `semantic_scholar`、`crossref`（构造失败则 skip + log）。
- PubMed **不**预创建；启用时在 `_resolve_extra_sources` 路径里 `self._sources.setdefault("pubmed", PubMedSource())`。

测试注入：允许测试直接 `service._sources = {...}`。

#### 6.2 `_resolve_extra_sources`

```python
def _resolve_extra_sources(self, contexts: list[MemberContext]) -> list[str]:
    text = " ".join(
        f"{c.research_direction} {' '.join(c.keywords)}" for c in contexts
    ).casefold()
    medical_kw = ("医学", "生物", "临床", "medical", "bio", "clinical", "pubmed", "影像")
    enabled: list[str] = []
    # S2 作为通用辅助源：默认开启（失败可降级）
    if "semantic_scholar" in self._sources:
        enabled.append("semantic_scholar")
    if any(kw.casefold() in text for kw in medical_kw):
        enabled.append("pubmed")
    return enabled
```

> 决策：S2 默认参与日常发现（规格 Phase 1 偏 enrich，但 Phase 3–4 要并行发现；默认开 S2 更符合「多源」目标）。若调用失败只 warning，不阻断 arXiv。

#### 6.3 `_discover_candidates` 改造（保留现有分支）

1. **`query` 非空：** 逻辑不变，但 `candidates` 经 `from_arxiv_paper` 转成 `PaperCandidate`。
2. **RSS 成功：**
   - 转 `PaperCandidate` 列表；
   - `enabled = _resolve_extra_sources`；
   - `ThreadPoolExecutor(max_workers=4)` 调各源 `fetch_recent(categories, since, 30)`，`since = now - arxiv_lookback_days`；
   - 合并到 `dict[(source, external_id)]`；
   - DOI 去重（见上优先级）；
   - **整池** `screen_papers` → top `candidate_limit`；
   - 对 top-N 调 `_enrich_candidates`（S2 enrich + 可选 Crossref，单失败 ignore）；
   - `CandidateDiscovery.source` 仍为 `"arxiv_rss"` 或若含额外源可写 `"multi_source_rss"`（建议：`arxiv_rss` 若无额外成功，否则 `multi_source`）。
3. **RSS 失败/空：** fallback 搜索后同样 `from_arxiv_paper`，**不**强制额外源（保持 fallback 快路径）；可选：fallback 后也跑额外源——本计划 **不** 在 fallback 路径加额外源，降低失败放大。

#### 6.4 `_enrich_candidates`（新私有方法）

```python
def _enrich_candidates(self, candidates: list[PaperCandidate]) -> None:
    ss = self._sources.get("semantic_scholar")
    if ss is not None:
        for cand in candidates:
            try:
                ss.enrich(cand)
            except Exception as exc:
                logger.warning("S2 enrich failed for %s: %s", cand.external_id, exc)
    # Crossref only when doi missing — sequential, already top-N only
    xref = self._sources.get("crossref")
    if xref is None:
        return
    for cand in candidates:
        if cand.doi:
            continue
        try:
            doi = xref.resolve_doi(cand.title)  # type: ignore[attr-defined]
            if doi:
                cand.doi = doi
        except Exception as exc:
            logger.warning("Crossref resolve failed: %s", exc)
```

#### 6.5 `_persist_paper`

- 入参改为 `PaperCandidate`。
- `source=candidate.source`（**禁止写死 arxiv**）。
- upsert 包含 `doi=candidate.doi`（冲突更新时：新 doi 非空才覆盖）。
- `published_at`：`candidate.published_at or datetime.now(UTC)`。
- `raw` 合并保留 citation_count / tldr。

#### 6.6 类型连锁

- `CandidateDiscovery.candidates: list[PaperCandidate]`
- `is_excluded(paper: PaperCandidate, ...)`
- `llm_service` 中 `screen_papers` / `analyze_paper` / `PaperScreeningOutcome` 使用 `PaperCandidate`
- pipeline 内 `pending` / reanalyze 构造 `PaperCandidate` 而非 `ArxivPaper`

#### 6.7 测试

`test_pipeline_multi_source.py`：

1. 医学画像 → `pubmed` 被 resolve 启用。
2. 非医学 → 无 pubmed。
3. 同 DOI 不同 source → 只保留高优先级（arxiv 赢）。
4. 额外源抛错 → 仍返回 arXiv 初筛结果。
5. `_persist_paper` 写入 `source="semantic_scholar"` 且 `doi` 正确。

更新 `test_candidate_discovery.py`：断言仍通过；必要时在 service 上 `_sources = {}` 避免真实网络。

- [ ] Commit: `✨ feat: integrate multi-source discovery into pipeline`

---

### Task 7: 前端 Papers 页

**Files:**
- Modify: `frontend/src/pages/PapersPage.tsx`
- Modify: `frontend/src/types.ts`

- [ ] `Paper` 类型加 `doi?: string | null`
- [ ] 查询参数增加 `source` state；`queryString({ page, page_size, search, source })`
- [ ] 筛选项：全部 / arxiv / semantic_scholar / pubmed / crossref / manual
- [ ] 来源列：

```tsx
const sourceColors: Record<string, string> = {
  arxiv: 'blue',
  semantic_scholar: 'green',
  pubmed: 'red',
  crossref: 'orange',
  openreview: 'purple',
  manual: 'default',
}
// render: <Tag color={sourceColors[value] ?? 'default'}>{value}</Tag>
```

- [ ] 详情/表格可选展示 doi（有则显示）
- [ ] `pnpm test` + `pnpm build`（e2e 若栈在跑可补一眼）

- [ ] Commit: `✨ feat: show multi-source tags and filter on papers page`

---

### Task 8: 文档与验收

- [ ] 更新 `README.md`：环境变量、多源行为简述（S2 默认辅助、PubMed 画像触发、Crossref 仅 DOI）。
- [ ] 更新 `AGENTS.md` 状态快照（2026-07-17）：多源已落地；Docker 验收命令。
- [ ] 全量验证：

```powershell
# backend
Set-Location backend
uv run --active pytest tests/test_sources tests/test_pipeline_multi_source.py tests/test_candidate_discovery.py -q
uv run --active pytest -q
uv run --active ruff check .
uv run --active ruff format --check .
uv run --active mypy app
uv run --active alembic check

# frontend
Set-Location ../frontend
pnpm test
pnpm build
```

- [ ] Docker：`docker compose --env-file backend/.env up --build -d` 后 `alembic` 迁移成功，`/ready` OK。
- [ ] 最终 Commit: `📝 docs: document multi-source paper ingestion`

---

## 4. 明确不做（YAGNI）

- OpenReview 源（规格仅列 enum，无实现）
- 显式「搜索」命令多源并行
- 把 citation_count 写入独立 DB 列（仅放 `raw`）
- 修改推荐阈值 / 推送卡片结构（`paper_source` 字段留给其他功能）
- 新增 Python/npm 依赖

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| S2 无 key 严格限流 | 限流 0.35s；失败不阻断；可选空 key |
| PubMed 摘要短 | 仍走 LLM；后续可观测 |
| Crossref 串行 | 仅 top-N 且无 DOI 时调用 |
| 外部源污染初筛池 | 与 arXiv 一并 screen，按分数截断 |
| 测试误触真网 | 默认 mock；`_sources={}` 或 Fake 源 |
| migration 与其他 feature 分支冲突 | 本分支独立 parent；合并时再 `alembic merge` |

---

## 6. Spec 覆盖自检

| 规格章节 | 任务 |
|---|---|
| §2 PaperCandidate | Task 2 |
| §3 PaperSource | Task 2–5 |
| §4 SemanticScholar + env | Task 1, 3 |
| §5 PubMed | Task 4, 6.2 |
| §6 Crossref | Task 5, 6.4–6.5 |
| §7 Pipeline | Task 6 |
| §8 Admin UI + source filter | Task 7（API 已有） |
| §9 Tests | Task 3–6 |
| 实现前必读：httpx、doi migration、内部 `_init_sources` | Task 1, 3, 6 |

开放问题处理：
1. DOI 解析并行 → **否**，改为 top-N 串行 soft-fail。
2. PubMed 质量 → **先上线**，不做额外启发式。

---

## 7. 执行顺序小结

```text
Task1 配置/DOI migration
  → Task2 base 类型
  → Task3 S2 ∥ Task4 PubMed ∥ Task5 Crossref
  → Task6 Pipeline 集成
  → Task7 前端
  → Task8 文档与全量验收
```

Task 3/4/5 可并行；其余串行。
