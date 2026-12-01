# 反馈闭环 + 画像学习联动 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 在推荐卡片上加入飞书交互按钮，接收 `card.action.trigger`，落库 `member_feedback`，异步调用已有 `profile_learning.record_feedback_event` + `update_inferred_profile`，并在管理台展示反馈统计。

**Architecture:** 卡片按钮 value 携带 `paper_id`（int）与 action；`feishu_worker` 注册卡片回调 → `feedback.handle_feedback` 快写 DB（唯一约束幂等）→ Celery `process_feedback` 更新画像；与现有 `feature/profile-learning` 同分支交付。

**Tech Stack:** Python 3.11, lark-oapi WS, SQLAlchemy 2, Celery, FastAPI, React + Ant Design

**Branch:** 继续在 `feature/profile-learning`（已含 `b7de017` 画像学习；migration head `f6c3d9e0a2b1`）

**Spec:** `反馈闭环.md`、`反馈闭环（卡片交互）.md`；冲突以本计划 + 现有代码为准。

---

## 0. 规格 vs 现状

| 项 | 规格 | 现状 | 决策 |
|---|---|---|---|
| migration parent | `d3a1f7e8b2c4` | head = **`f6c3d9e0a2b1`** | parent 用 `f6c3d9e0a2b1` |
| paper / member id | 文档 UUID | **BigInteger int** | FK 用 int；卡片 value 传 `paper_id` 数字 |
| `DigestItem.paper_id` | 文档误写 str | **int** | 保持 int；可选加 `paper_source` 仅展示 |
| 画像学习 | 文档 try/import | **已实现** | `process_feedback` 直接调用并 `update_inferred` |
| open_id 定位成员 | 仅 open_id | 同人多群多 profile | 优先「open_id + 对该 paper 有推荐」 |
| 深度解读 LLM | 产品 Phase 3 | — | **本轮只记事件+画像，不调 LLM** |
| 按钮反馈 UI 回写 | 置灰卡片 | 改卡片复杂 | 本轮：**回复确认文本**（有 message_id 时）；DB 幂等防重复 |
| 回调超时 | 3s | — | 同步只写 DB；画像异步 |

### 联动数据流

```text
推送卡片（带按钮）
  → 用户点击「感兴趣/不相关/稍后阅读/深度解读」
  → WS card.action.trigger
  → handle_feedback（SessionLocal 快写）
       · member_feedback 唯一约束幂等
       · member_recommendations.feedback 同步
  → process_feedback.delay(member_id, paper_id, action)
       · topics = paper.categories + summary.keywords（若有）
       · record_feedback_event + update_inferred_profile
  → 可选：reply_text 确认
```

### 本轮范围 / 不做

**做：** migration、卡片按钮、WS 回调、feedback 服务、Celery 画像联动、管理台反馈列表+统计。

**不做：** 卡片按钮置灰更新原卡片、深度解读 LLM 长文、稍后阅读独立列表页、社会信号文案。

---

## 1. 文件地图

### 新建

| 文件 | 职责 |
|---|---|
| `backend/alembic/versions/<rev>_add_member_feedback.py` | `member_feedback` 表 + `member_recommendations.feedback` |
| `backend/app/services/feedback.py` | `handle_feedback` 同步写库 |
| `backend/tests/test_feedback.py` | 幂等、成员解析、任务 topics |
| `frontend/src/pages/FeedbackPage.tsx` | 反馈列表 + 统计 |

### 修改

| 文件 | 改动 |
|---|---|
| `backend/app/db/models.py` | `MemberFeedback`；`MemberRecommendation.feedback` |
| `backend/app/services/cards.py` | 每篇推荐下 action 按钮 |
| `backend/tests/test_cards.py` | 断言按钮 value |
| `backend/app/workers/feishu_worker.py` | 注册 `card.action.trigger` |
| `backend/app/workers/tasks.py` | `process_feedback` + enqueue helper |
| `backend/app/api/routes/admin_management.py` | `/feedback`、`/feedback/stats` |
| `frontend/src/App.tsx` / `Shell.tsx` / `types.ts` | 路由与导航 |
| `AGENTS.md` / `README.md` | 能力说明 |

---

## 2. 数据模型

```python
# member_feedback
id: BigInteger PK
member_profile_id: BigInteger FK member_profiles.id CASCADE
paper_id: BigInteger FK papers.id CASCADE
action: String(20)  # interested | not_relevant | read_later | deep_dive
source_job_id: String(36) FK job_runs.id SET NULL  # 与 JobRun.id 类型一致
card_message_id: String(128) nullable
payload: JSONB nullable
created_at: timestamptz
UniqueConstraint(member_profile_id, paper_id, action)

# member_recommendations.feedback: String(20) nullable
```

revision parent: **`f6c3d9e0a2b1`**.

---

## 3. 任务拆解

### Task 1: Migration + Model

- [ ] 新建 Alembic revision + `MemberFeedback` + `MemberRecommendation.feedback`
- [ ] Commit: `✨ feat: add member feedback schema`

### Task 2: 卡片按钮

**`cards.py`**

- [ ] `build_digest_card` 在每篇 markdown 后插入 `action` 行：
  - 感兴趣 `type=primary` value: `{action:"feedback", type:"interested", paper_id: <int>}`
  - 不相关 `type=default`
  - 稍后阅读
  - 深度解读
- [ ] 按钮 `value` 必须是 **dict of strings** 时（飞书要求）用字符串：`str(paper_id)`
- [ ] 更新 `test_cards.py`：序列化含 `interested` / `paper_id`

- [ ] Commit: `✨ feat: add feedback buttons to digest cards`

### Task 3: `feedback.py` + 单元测试

```python
ALLOWED = {"interested", "not_relevant", "read_later", "deep_dive"}

def handle_feedback(
    open_id: str,
    action_type: str,
    paper_id: int,
    card_message_id: str | None = None,
    source_job_id: str | None = None,
) -> dict[str, object]:
    # 1. validate action
    # 2. resolve member: join MemberRecommendation on paper_id + open_id; else first enabled by open_id
    # 3. get Paper by id
    # 4. insert MemberFeedback on_conflict do nothing / select existing
    # 5. update MemberRecommendation.feedback (latest action wins or only set if null — 用最新覆盖)
    # 6. commit
    # 7. enqueue process_feedback
    # 8. optional Feishu reply if card_message_id
```

幂等：唯一约束冲突 → `{"ok": True, "duplicate": True}`。

`source_job_id`：从该成员该论文最新 `MemberRecommendation.job_id` 或 `PushLog` 取。

- [ ] Commit: `✨ feat: add feedback handle service`

### Task 4: feishu_worker 注册卡片回调

```python
def on_card_action(data) -> None:  # 类型以 lark-oapi 实际签名为准
    # 解析 operator.open_id、action.value、context.message_id
    # value["action"] == "feedback"
    # paper_id = int(value["paper_id"])
    # handle_feedback(...)
```

注册：

```python
event_handler = (
    lark.EventDispatcherHandler.builder("", "")
    .register_p2_im_message_receive_v1(on_message)
    .register_p2_card_action_trigger(on_card_action)  # 若 API 名不同，在实现时查 lark 包
    .build()
)
```

实现时用 `python -c` 或读 site-packages 确认方法名（`register_p2_card_action_trigger` vs `register_p2_card_action_trigger_v2`）。

解析失败只打日志，不抛到 WS 循环。

- [ ] Commit: `✨ feat: handle Feishu card action feedback`

### Task 5: `process_feedback` 联动画像

```python
@celery_app.task(name="research_radar.process_feedback")
def process_feedback(member_profile_id: int, paper_id: int, action: str) -> dict:
    with SessionLocal() as session:
        paper = session.get(Paper, paper_id)
        topics = list(paper.categories or []) if paper else []
        summary = session.scalar(select(PaperSummary).where(PaperSummary.paper_id == paper_id))
        if summary and summary.keywords:
            topics = list(dict.fromkeys([*topics, *summary.keywords]))
        # read_later: 可选仍记 search 级弱信号，或只写 feedback 表不进 inferred
        # 本计划：interested/deep_dive/not_relevant 调 record_feedback_event；
        # read_later 只落库，不更新 inferred（或 weight 用 0.05 弱信号 — 选不更新更清晰）
        if action in {"interested", "deep_dive", "not_relevant"}:
            record_feedback_event(session, member_profile_id, paper_id, action, topics=topics)
            update_inferred_profile(session, member_profile_id)
            session.commit()
        return {"ok": True}
```

注意：`record_feedback_event` 的 action map 已支持三键；`deep_dive` 权重 0.5。

- [ ] 单测：mock session，验证 process 调用 topics 组装逻辑（或纯函数抽 `topics_for_paper`）

- [ ] Commit: `✨ feat: process feedback into profile learning`

### Task 6: 管理后台

**API**

- `GET /api/admin/feedback?page=&page_size=&action=&member_id=&paper_id=`
  - join member name、paper title
- `GET /api/admin/feedback/stats` → `{ total, by_action: {interested: n, ...} }`

**前端**

- `FeedbackPage.tsx`：统计卡片 + 表格 + action 筛选
- `Shell` 菜单「反馈」；`App` 路由 `/feedback`
- `types.ts`：`MemberFeedback` 接口

- [ ] Commit: `✨ feat: add admin feedback stats page`

### Task 7: 文档 + 验收

- [ ] `AGENTS.md` / `README`：卡片反馈 + 飞书后台需订阅 `card.action.trigger`
- [ ] 测试：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_feedback.py tests/test_cards.py tests/test_profile_learning.py -q
.\.venv\Scripts\python.exe -m pytest -q -m "not integration"
.\.venv\Scripts\python.exe -m ruff check app
.\.venv\Scripts\python.exe -m mypy app
pnpm exec tsc -b
```

- [ ] Docker rebuild + migrate；README 说明飞书控制台补订阅（用户手工操作）
- [ ] Commit: `📝 docs: document card feedback loop`

---

## 4. 飞书控制台（人工步骤，代码外）

1. 事件与回调 → 长连接  
2. 添加事件/回调：`card.action.trigger`  
3. 发布应用版本  

代码无法代替此步；文档写清楚。

---

## 5. 风险

| 风险 | 应对 |
|---|---|
| lark 注册 API 名差异 | 实现时查 SDK；找不到则降级记 TODO 并保留 HTTP 扩展点 |
| 同 open_id 多 profile | 用推荐记录消歧 |
| 卡片 value 全变 string | `int(value["paper_id"])` |
| 回调重入 | DB 唯一约束 |
| 画像任务失败 | 反馈已落库；任务可重试 |

---

## 6. Spec 覆盖

| 章节 | 任务 |
|---|---|
| 反馈闭环.md §3 DB | Task 1 |
| §4 卡片按钮 | Task 2 |
| §5 回调 + handle_feedback | Task 3–4 |
| §6 process_feedback | Task 5 |
| §7 管理后台 | Task 6 |
| 与画像学习联动 | Task 5（已有 profile_learning） |

---

## 7. 执行顺序

```text
Task1 schema → Task2 cards → Task3 feedback service
  → Task4 feishu_worker → Task5 process_feedback + profile
  → Task6 admin UI → Task7 docs/verify
```

完成后：`feature/profile-learning` 同时含画像学习 + 反馈闭环，可一并合 main。
