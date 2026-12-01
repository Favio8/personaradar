# 主题查找本地验证记录

> 本文是主题功能初次实现的验证快照。后续免费检索优化、最新测试数、真实报告及长期观察状态见 [免费检索优化验证记录](../../deploy/searxng/OPTIMIZATION-VALIDATION.md)。

日期：2026-09-14。代码保留在工作区，未提交、未发布。用户原有 5 个文件的未提交改动已保留。

## 已交付

- 管理端 `/topics` 与学生端 `/portal/topics`：主题、提示词、四类资料、后台生成、历史筛选、报告预览、来源引用、进度和失败重试。
- 导师可选择多个群或多个成员投递；学生仅能私发给自己。成功目标去重，失败可重试，无私信失败回退群发。
- 导师查看全部；学生查看本人创建、成功私发给本人、成功发到当前所在群的报告。列表、详情、发送、评论、回复、AI 追问均校验权限。
- 评论、回复、共享 AI 追问历史；回复问答可以继续对话。AI 使用已检索资料，按实际来源编号验证引用。
- 飞书报告链接在学生登录后恢复到原报告；桌面与移动端均可操作。
- 新迁移 `e1f6a2b3c4d5`：报告、发送记录、讨论三张表。继承现有鉴权、CSRF、模型并发限制和降级配置。

## 通过的验证

| 检查 | 结果 |
| --- | --- |
| 后端全量默认测试 `python -m pytest -q --tb=short` | **345 passed**，5 个原有 integration 测试按默认配置未运行 |
| 新专题测试 `python -m pytest tests/test_topics.py -q` | **13 passed**；使用真实 SQL 的隔离 SQLite 存储适配测试 |
| 同一专题测试连接隔离 PGlite PostgreSQL 协议测试库 | **13 passed**；覆盖权限 SQL、写入、重试、投递和任务状态 |
| 后端 `python -m mypy app` | **73 个模块通过** |
| 本次新增/修改的后端功能文件 Ruff | **通过** |
| 前端 `pnpm test` | **5 passed** |
| 前端 `pnpm build` | **通过**；存在原有大 chunk 提示 |
| 本次前端页面、路由、导航、登录修改及 e2e 文件 ESLint | **通过** |
| `pnpm exec playwright test tests/e2e/topics.spec.ts --workers=2` | **6 passed**：桌面/移动端分别覆盖学生完整流程、导师多目标发送、登录后恢复报告 |
| 全迁移链 `alembic upgrade head` | 在空的隔离 PGlite 测试库上成功执行 |
| 新迁移回滚至 `d0e5a1b2c3f4` 再升级 | **通过** |
| 新增三个表的 Alembic 元数据比对 | **无差异** |
| `git diff --check` | **通过** |

已查看浏览器生成的桌面和移动端截图，报告正文、来源、评论与 AI 输入区可正常阅读，移动端没有页面横向溢出。

## 原有检查问题（未扩大本次修改范围）

以下检查不能标记为全仓库通过；相关文件/差异在本次实现前已存在：

1. 后端全量 `ruff check .` 有 **17 个问题**，涉及旧迁移、`admin_management.py`、`cards.py`、`news_rss.py`、`make_prod_env.py` 以及原有资讯等测试文件，包含原先尚未提交的改动。本次功能文件单独检查通过。
2. 全量前端 `pnpm lint` 有 **1 个 error、1 个 warning**：`PortalProfilePage.tsx` 中 effect 同步调用 `setEnabled`；`Common.tsx` 的组件外导出 Fast Refresh 提示。本次前端文件单独检查通过。
3. 全库 `alembic check` 发现旧 `paper_comments` 表的 `ix_paper_comments_created_at` 索引在历史迁移中存在，但 ORM 模型未声明。专题三张表无差异。

## 首轮验证环境及范围（Docker 启动前）

本机 Docker daemon 未运行，因此采用 `@electric-sql/pglite-socket` 启动的临时内存数据库，仅监听 `127.0.0.1:55432`。没有启动部署栈或真实飞书 worker，没有连接或修改现有业务数据库。PGlite 为嵌入式 PostgreSQL 测试环境，不能代替部署所用 PostgreSQL 16 的多进程压测。

PGlite 的多连接实现不同于常规 PostgreSQL，本次校验连接关闭 psycopg 自动 prepare，并使用 NullPool。相关调整仅在测试环境，产品运行配置未改变。专题数据库测试可复现：

```powershell
# Terminal 1：任意目录启动临时数据库
pnpm dlx @electric-sql/pglite-socket --port=55432 --host=127.0.0.1

# Terminal 2：backend/，仅指向自己创建的测试库
$env:TOPIC_TEST_DATABASE_URL = 'postgresql+psycopg://postgres:postgres@127.0.0.1:55432/postgres?sslmode=disable'
.\.venv\Scripts\python.exe -m pytest tests/test_topics.py -q
```

测试每次使用独立随机 schema 并在正常结束时清理。搜索、模型和飞书在自动测试中均使用 mock；验证了请求契约及成功/失败处理，**没有真实发送消息或消耗模型调用**。真实搜索覆盖率、配置模型的报告质量和飞书到达率留待用户后续安排联调。

## 后续发布时的配置事项

- 可选 `TOPIC_TAVILY_API_KEY`：使用 Tavily 搜索网页、新闻和行业报告；不配置时使用公开 Bing RSS，报告显示覆盖限制。Tavily 接口按其 [官方 Search API 文档](https://docs.tavily.com/documentation/api-reference/endpoint/search) 使用 Bearer 鉴权。
- `ADMIN_FRONTEND_URL` 应为组员能打开的站点地址，用于飞书报告链接。
- API、`celery_worker`、`celery_llm_worker` 和 Beat 需要更新到本次代码；执行新迁移后再开放页面。专题任务使用现有 `llm` 队列。
- PDF/付费行业报告没有全文时只引用公开摘要，页面会标注。AI 追问不做新联网检索，需要新资料时创建新的主题查找。

本次交付停在本地验证，等待用户安排发布或进一步联调。

## Docker 启动后的真实检索联调与修复

用户启动 Docker 后，已启动本地 PostgreSQL、Redis、API、前端及主题任务 LLM worker，数据库迁移至 `e1f6a2b3c4d5`。本地验收使用独立 Redis 队列；定时推送和飞书接收 worker 未启动。

用户反馈真实调研大量「不可用」后，在 LLM worker 容器内复现：Bing 302 跳转被旧代码拒绝；Semantic Scholar 429；arXiv 网络/TLS 失败。进一步发现 Bing RSS 返回无关字典结果，因此仅修复跳转不足以保证调研质量。

修复受限跳转、响应校验、错误分类、论文备用来源、超时、有限重试、限流冷却和明显不相关结果过滤；优化检索词提示。新增 `tests/test_topic_sources.py` 的 14 个测试场景，包含地区跳转、异常跳转拒绝、验证页、无关结果、Crossref 摘要回退、限流冷却、凭据不泄漏及重试边界。

- 后端默认测试：**359 passed，5 deselected**，4 个既有弃用警告。
- 主题相关测试总数：**27**；本次修改文件 Ruff 通过，`mypy app` 通过（73 个模块）。
- 容器真实模型生成了 `in-sensor computing materials`、`near-sensor computing architecture` 等检索词。
- 容器真实备用论文检索成功取得 3 条 near-sensor computing 相关论文摘要；其他请求仍出现间歇性网络失败，因此不能宣称外部网络已完全恢复。
- 未配置 Tavily；本主题的 Bing RSS 匹配不足仍被明确提示，网页/新闻/行业报告稳定覆盖尚未验证通过。需按 [排障文档](../topic-search-troubleshooting.zh.md) 配置搜索接口并复验。
- 本轮没有发送飞书消息，也没有改写用户已生成的报告；历史报告保留原始快照。
