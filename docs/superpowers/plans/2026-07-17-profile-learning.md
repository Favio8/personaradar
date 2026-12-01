# 画像学习 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为成员画像增加事件流、分层加权 `profile_data`（explicit / inferred / temporary）、日衰减与搜索学习，并让 LLM 匹配上下文使用加权关键词；管理台可查看画像事件时间线。

**Architecture:** 新增 `profile_events` 表与 `MemberProfile.profile_data` JSONB；`profile_learning` 服务负责记事件、重算 inferred、日衰减；画像命令/管理端更新同步 explicit 层；搜索经 Celery 异步记事件；`to_member_context` 合并加权方向。反馈闭环尚未实现，本功能只暴露 `record_feedback_event` 钩子，不阻塞主路径。

**Tech Stack:** Python 3.11, SQLAlchemy 2, Alembic, Celery Beat, FastAPI, React + Ant Design

**Branch:** `feature/profile-learning`（从当前 `main` @ `cd44a65` 拉出）

**Spec:** `画像学习.md` + `实现前必读-跨文档分析与遗漏检查.md`；冲突以本计划与现有代码为准。

---

## 0. 规格与现状差异（必读）

| 项 | 规格 | 现状 | 本计划决策 |
|---|---|---|---|
| migration parent | `d3a1f7e8b2c4` | head = **`e5b2c8d4a1f6`** | parent 用 `e5b2c8d4a1f6` |
| `member_profiles.id` | 文档写 UUID | **BigInteger int** | `ProfileEvent.member_profile_id` 用 `BigInteger` FK |
| `ProfileEvent.id` | UUID | 项目核心表多用 int | **BigInteger 自增**（与 Paper/Member 一致） |
| 反馈闭环 | 依赖 `process_feedback` | **未实现** | 实现 `record_feedback_event` 公共 API；本分支不接卡片回调 |
| 事件 payload | `topics` 列表 vs 重算用 `topic` 单数 | — | **统一 `topics: list[str]`**，重算时展开 |
| `MemberContext` | 写 `profile_id` / `direction` | 实际是 `member_profile_id` / `research_direction` / `keywords` | **不改 schema 字段名**，只改 keywords 填充逻辑 |
| JSONB 原地改 | 直接 `p.profile_data = pd` | SQLAlchemy 可能不 dirty | 使用 `flag_modified(profile, "profile_data")` |
| explicit 同步 | 仅文档结构 | 命令只改 keywords 数组 | 命令/管理端更新时 **`sync_explicit_layer`** + `admin_update` 事件 |
| 事件表膨胀 | 90 天 TTL 风险 | — | 日衰减任务顺带 **purge >90 天事件** |

### 不做（YAGNI / 依赖未到）

- 飞书卡片 `process_feedback` 全链路（属反馈闭环文档）
- LLM 从摘要抽细粒度 topic（规格 Phase 2）
- 独立环境变量（本功能无必须配置项）

### 数据流

```text
画像命令 / 管理端更新
  → sync_explicit_layer(profile_data.explicit)
  → ProfileEvent(admin_update)

飞书「搜索」
  → enqueue 搜索任务（不变）
  → Celery record_search(member_id, query)
  → ProfileEvent(search) + 轻量 update_inferred（或批量懒更新）

日 Beat 03:00
  → daily_profile_decay：inferred 权重 *0.98 + 清过期 temporary + purge 旧事件

推荐/匹配
  → to_member_context：explicit(1.0) + inferred(≤0.8) 合并 top 关键词
  → is_excluded：negative_keywords ∪ inferred.negative_topics

反馈闭环（未来）
  → record_feedback_event(...) + update_inferred_profile(...)
```

---

## 1. 文件地图

### 新建

| 文件 | 职责 |
|---|---|
| `backend/alembic/versions/<rev>_add_profile_learning.py` | `profile_data` 列 + `profile_events` 表 |
| `backend/app/services/profile_learning.py` | 事件记录、重算、衰减、显式同步、上下文合并 |
| `backend/tests/test_profile_learning.py` | 权重/衰减/同步/上下文单测 |

### 修改

| 文件 | 改动 |
|---|---|
| `backend/app/db/models.py` | `MemberProfile.profile_data`、`ProfileEvent` |
| `backend/app/services/profiles.py` | 更新画像后调用 sync + 事件（可选直接调 learning） |
| `backend/app/services/pipeline.py` | `to_member_context`、`is_excluded` |
| `backend/app/services/message_handler.py` | SEARCH 异步记事件；画像命令后 sync explicit |
| `backend/app/workers/tasks.py` | `record_search`、`daily_profile_decay` |
| `backend/app/workers/celery_app.py` | beat 注册日衰减 |
| `backend/app/api/routes/admin_management.py` | `GET .../profile-events`；成员详情带 `profile_data`；PATCH 同步 explicit |
| `backend/app/schemas/admin.py` | 响应字段（如需要） |
| `frontend/src/types.ts` | `profile_data`、事件类型 |
| `frontend/src/pages/MembersPage.tsx` | 详情「画像演化」Tab / Timeline |
| `AGENTS.md` / `README.md` | 状态与行为简述 |

---

## 2. 数据模型

### 2.1 Migration（parent = `e5b2c8d4a1f6`）

```python
# member_profiles.profile_data JSONB default '{}'
# profile_events:
#   id BigInteger PK
#   member_profile_id BigInteger FK member_profiles.id ON DELETE CASCADE
#   event_type String(30) not null
#   payload JSONB nullable
#   created_at timestamptz server_default now()
# indexes: ix_profile_events_member, ix_profile_events_created
```

### 2.2 `profile_data` 形状

```json
{
  "explicit": {
    "directions": [{"name": "医学图像分割", "weight": 1.0}],
    "negative_topics": [{"name": "区块链", "weight": 1.0}]
  },
  "inferred": {
    "directions": [{"name": "半监督学习", "weight": 0.45}],
    "negative_topics": []
  },
  "temporary": {
    "directions": [{"name": "3D高斯溅射", "weight": 0.6, "expires_at": "2026-07-25"}]
  }
}
```

权重约束：**explicit 固定 1.0**；**inferred 单条 weight 上限 0.8**；**min_weight = 0.1**。

### 2.3 常量

```python
W = {
    "interested": 0.3,
    "deep_dive": 0.5,
    "not_relevant": 0.2,
    "search": 0.1,
    "daily_decay": 0.98,
    "min_weight": 0.1,
    "temp_days": 7,
    "half_life_days": 30,
    "inferred_cap": 0.8,
    "event_ttl_days": 90,
}
```

---

## 3. 任务拆解

### Task 1: Migration + Models

**Files:** alembic revision、`app/db/models.py`

- [ ] 创建 revision `add_profile_learning`，`down_revision = "e5b2c8d4a1f6"`
- [ ] `MemberProfile.profile_data: Mapped[dict[str, object]]` JSONB default `{}`
- [ ] `ProfileEvent` 模型（int PK）
- [ ] `docker compose` / 本地 `alembic upgrade head` + `alembic check`

- [ ] Commit: `✨ feat: add profile_data and profile_events schema`

---

### Task 2: `profile_learning` 核心服务

**Create:** `backend/app/services/profile_learning.py`  
**Test:** `backend/tests/test_profile_learning.py`

#### 2.1 工具

```python
def empty_profile_data() -> dict: ...
def ensure_profile_data(profile: MemberProfile) -> dict: ...
def _flag(profile: MemberProfile) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(profile, "profile_data")
```

#### 2.2 `sync_explicit_layer(profile) -> None`

- 从 `research_direction` / `keywords` / `negative_keywords` 写 `explicit.directions` / `explicit.negative_topics`，weight=1.0
- direction 整句可作为一条 direction；keywords 各一条
- 不 commit（由调用方事务控制）

#### 2.3 `record_event(session, member_profile_id: int, event_type: str, payload: dict) -> ProfileEvent`

- 插入事件；不强制 commit（提供 `commit: bool = False` 参数，或统一由调用方 commit）

#### 2.4 `record_feedback_event(session, member_profile_id: int, paper_id: int, action: str, topics: list[str] | None)`

- action map: interested / deep_dive / not_relevant
- payload: `{paper_id, topics, weight_delta}`
- 供未来反馈闭环调用；本分支单测覆盖

#### 2.5 `record_search_event(session, member_profile_id: int, search_query: str)`

- topics：用现有 `split_topics(search_query)` 或简单按空格/逗号切分
- payload: `{search_query, topics, weight_delta: W["search"]}`
- 可选：搜索词写入 `temporary.directions`，`expires_at = today + 7d`

#### 2.6 `record_admin_update(session, profile: MemberProfile, source: str)`

- 先 `sync_explicit_layer`
- 事件 `admin_update`，payload 含 keywords 快照

#### 2.7 `update_inferred_profile(session, member_profile_id: int) -> dict`

- 取 90 天内事件
- 对每条 event 的 `topics[]`：指数衰减 `exp(-λ * days)`，λ = ln2 / half_life
- not_relevant → negative_topics；其余正反馈/search → directions
- clamp inferred weight 到 `[0, 0.8]`，过滤 `< min_weight`，directions top 20 / neg top 10
- 清理 `temporary.directions` 中已过期项
- `flag_modified` + commit（或由调用方）

#### 2.8 `daily_decay_all(session) -> dict[str, int]`

- 分页 enabled 成员，inferred 权重 * 0.98，低于 min 删除
- purge `ProfileEvent.created_at < now-90d`
- 返回 `{profiles: n, purged_events: m}`

#### 2.9 `build_context_keywords(profile) -> tuple[str, list[str], list[str]]`

- 返回 `(research_direction, positive_keywords, negative_keywords)`
- 合并：explicit 全量 + temporary 未过期 + inferred 按 weight 排序取 top，总数控制约 12
- **research_direction 仍用 profile.research_direction 原文**（不拼碎词）

#### 单测要点

1. sync_explicit 从 keywords 生成 weight=1.0  
2. 多事件 + 时间衰减后 inferred 排序正确  
3. not_relevant 进 negative  
4. inferred_cap 0.8  
5. daily_decay 降权并剔除过低  
6. build_context_keywords 合并顺序 / 去重  
7. flag_modified 后 session dirty（可选）

- [ ] Commit: `✨ feat: add profile learning service`

---

### Task 3: 集成画像命令与搜索

**Files:** `profiles.py`、`message_handler.py`、`tasks.py`、`celery_app.py`

#### 3.1 profiles

在 `set_direction` / `add_keywords` / `add_negative_keywords` 末尾调用 `sync_explicit_layer`（不写事件，避免无 session 上下文）；事件由 message_handler 在同一事务里 `record_admin_update`。

更干净做法：`message_handler` 在改完 profile 后：

```python
from app.services.profile_learning import record_admin_update
record_admin_update(self._session, profile, source="feishu_command")
# session 随后 commit（沿用现有路径）
```

确认 `MessageHandler` 的 session 生命周期：若 profile 变更后会 commit，则在 commit 前记事件。

#### 3.2 SEARCH

```python
# message_handler SEARCH 分支，enqueue 后：
from app.workers.tasks import enqueue_record_search
enqueue_record_search(profile.id, argument)
```

#### 3.3 Celery

```python
@celery_app.task(name="research_radar.record_search")
def record_search(member_profile_id: int, query: str) -> dict:
    with SessionLocal() as session:
        record_search_event(session, member_profile_id, query)
        update_inferred_profile(session, member_profile_id)
        session.commit()
        return {"ok": True}

@celery_app.task(name="research_radar.daily_profile_decay")
def daily_profile_decay() -> dict:
    ...
```

`beat_schedule` 增加：

```python
"daily-profile-decay": {
    "task": "research_radar.daily_profile_decay",
    "schedule": crontab(hour=3, minute=0),
},
```

任务名遵循现有 `research_radar.*` 前缀。

- [ ] Commit: `✨ feat: wire profile events to commands search and decay`

---

### Task 4: LLM 上下文 + 排除词

**Files:** `pipeline.py`、相关测试

```python
def to_member_context(profile: MemberProfile) -> MemberContext:
    direction, keywords, _neg = build_context_keywords(profile)
    return MemberContext(
        member_profile_id=profile.id,
        open_id=profile.open_id,
        research_direction=direction or profile.research_direction,
        keywords=keywords or list(profile.keywords),
    )

def is_excluded(paper: PaperCandidate, profile: MemberProfile) -> bool:
    _, _, negatives = build_context_keywords(profile)
    # 若 learning 不可用则回退 profile.negative_keywords
    haystack = f"{paper.title}\n{paper.abstract}".casefold()
    return any(k.strip().casefold() in haystack for k in negatives if k.strip())
```

更新 `test_pipeline_rules.py`：带 `profile_data.inferred.negative_topics` 的排除用例。

- [ ] Commit: `✨ feat: use weighted profile in member matching context`

---

### Task 5: 管理 API + 前端

**Backend**

- `GET /api/admin/members/{member_id}/profile-events?limit=50`
  - 返回 `{items: [{id, event_type, payload, created_at}], total}`
  - `require_admin` + 404
- 成员 detail / list 的 `model_snapshot` 自然含 `profile_data`（若用通用序列化）；确认前端能读到
- `update_member` PATCH 成功后 `record_admin_update` + 可选 `update_inferred`（仅 sync explicit 即可）

**Frontend `MembersPage.tsx`**

- 增加「详情」入口（或编辑抽屉内 Tabs）：
  - Tab「基本信息」：现有表单
  - Tab「分层画像」：展示 explicit / inferred / temporary（Tag + weight）
  - Tab「画像演化」：Timeline 拉 `/profile-events`
- `types.ts`：

```ts
export interface ProfileTopic { name: string; weight: number; expires_at?: string }
export interface ProfileData {
  explicit?: { directions?: ProfileTopic[]; negative_topics?: ProfileTopic[] }
  inferred?: { directions?: ProfileTopic[]; negative_topics?: ProfileTopic[] }
  temporary?: { directions?: ProfileTopic[] }
}
export interface ProfileEvent {
  id: number
  event_type: string
  payload: Record<string, unknown> | null
  created_at: string
}
```

- [ ] Commit: `✨ feat: show profile learning timeline in admin console`

---

### Task 6: 文档与验收

- [ ] 更新 `AGENTS.md` 状态快照（画像学习能力 + migration head）
- [ ] `README` 一句话：画像会从搜索与反馈事件学习（反馈待闭环）
- [ ] 验证：

```powershell
# backend
.\.venv\Scripts\python.exe -m pytest tests/test_profile_learning.py tests/test_pipeline_rules.py tests/test_commands.py -q
.\.venv\Scripts\python.exe -m pytest -q -m "not integration"
.\.venv\Scripts\python.exe -m ruff check app/services/profile_learning.py app/db/models.py
.\.venv\Scripts\python.exe -m mypy app
.\.venv\Scripts\python.exe -m alembic check

# frontend
pnpm test
pnpm exec tsc -b
```

- [ ] 可选 Docker：upgrade head 后改一次「我的方向」/ 管理端 PATCH，查 `profile_events` 与 `profile_data`

- [ ] 最终 Commit: `📝 docs: document profile learning behavior`

---

## 4. 与反馈闭环的接口约定（给后续分支）

```python
# 反馈闭环实现后调用：
from app.services.profile_learning import record_feedback_event, update_inferred_profile

record_feedback_event(session, member_profile_id, paper_id, action="interested", topics=paper.categories)
update_inferred_profile(session, member_profile_id)
```

本分支不实现卡片按钮与 `member_feedback` 表。

---

## 5. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 无反馈时 inferred 几乎空 | 搜索 + 显式层仍可用；上下文回退 keywords |
| categories 作 topic 太粗 | 接受；事件 payload 预留 topics 字符串 |
| JSONB 不 dirty | 强制 `flag_modified` |
| 日衰减与日推送时区 | Beat 用 `schedule_timezone`（已在 celery conf） |
| 搜索任务失败影响主流程 | 异步 fire-and-forget，异常只打日志 |

---

## 6. Spec 覆盖自检

| 规格章节 | 任务 |
|---|---|
| §2 profile_events / profile_data | Task 1 |
| §3 JSON 结构 | Task 2 |
| §4 服务层 | Task 2 |
| §5.1 process_feedback | 钩子 only（Task 2.4） |
| §5.2 搜索事件 | Task 3 |
| §5.3 日衰减 | Task 3 |
| §6 LLM 上下文 | Task 4 |
| §7 管理后台 | Task 5 |
| 事件 TTL | Task 2.8 |
| explicit 优先 / inferred cap | Task 2.7 / 2.9 |

---

## 7. 执行顺序

```text
Task1 schema
  → Task2 profile_learning + tests
  → Task3 命令/搜索/Beat
  → Task4 to_member_context / is_excluded
  → Task5 admin API + MembersPage
  → Task6 文档验收
```
