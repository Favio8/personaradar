# AIHOT F1–F7 实现与验收记录（2026-09-29）

**原始 PRD 的 F5 质量验收仍未完成；用户随后取消人工标注与复核数据作为本次交付阻塞项。** 未修改 PRD，也没有编造人工样本。下表保留最初模拟验收记录。用户随后授权真实 AIHOT、现有模型和飞书私信验证，限定单一验收账号、最多三张卡片；实际结果及仍存在的运行限制见 [真实验证记录](aihot-live-validation.zh.md)。真实模型功能调用不等同于正式基线、开发/留出集质量达标。

## F1–F7 对照

| 功能 | 实现路径、接口和配置 | 实际验证 | 状态与未完成项 |
|---|---|---|---|
| F1 资讯 | `services/aihot.py`、`news_rss.py`、`news_pipeline.py`、`news_feeds.py`、`source_notices.py`；`POST /api/admin/news-source-notices`；管理台来源健康/更正弹窗，门户双链接及订阅。`AIHOT_RSS_MIN_INTERVAL_MINUTES=30` | RSS 试抓/摄取共用 Redis 缓存、304、429/404 退避；试抓后首次入库；北京时间昨日三日夹具；总源/paper 同条目只发一次；双链接；不增加 Paper/MemberRecommendation；个人偏好和通知确认浏览器测试 | 代码和模拟路径通过。保留负向词预筛、按分数取 `NEWS_MAX_ITEMS`，没有恢复 `NEWS_THRESHOLD` 淘汰。新内容版本优先，同时间取较小条目 ID |
| F2 近期 AI 资讯 | `aihot.collect_aihot_topic_sources` → `topic_tasks._report`；独立第五类 `ai_news`；items、hot-topics、最多 3 个 stories；`TOPIC_AIHOT_ENABLED` | Redis 可用时真实采集器调用 mock HTTP；5 次 GET 包含 items/hot-topics/3 stories；三种模式各测试 AI 资讯单独和混合查询；无 Tavily 调用也能完成；保留覆盖失败诊断 | 代码和模拟路径通过。空 digest 不拼造综述，独立报道分别进入 F3；来源快照保留双链接及实际内容获取时间 |
| F3 双评分 | `topic_quality.py`、`LlmService.score_topic_sources`、`schemas/topics.py`、`topics.py`；`TOPIC_QUALITY_ENABLED=true`、门槛 70 | 真实 LlmService 方法两次调用模拟 `_json_completion`；批次、平均分/双标志、失败不放行、缓存规则/模型/轮次身份、截止时间、非法引用/URL；真实 report worker 中拒绝资料不进入写作上下文 | 代码和失败路径通过；实际研究领域质量仍待 F5。没有真实模型质量达标证据 |
| F4 事件与事实 | `content_events.group_with_llm/persist_fact_groups` 同时接入资讯、主题和热点准备；近 7 天、每条最多 5 个候选、合计最多 20 对、置信度至少 0.9 | 正常实体抽取/判定模拟路径；三家同事实合并、v2 新进展保留；共享数据库事实 ID；只见订阅内来源；撤回传播；事件重新归并保留出版来源首次出现历史 | 两条代码链路和模拟路径通过；语义误合并率、领域召回仍待 F5 |
| F5 质量回归 | `backend/scripts/evaluate_recommendation_quality.py`；标注契约见 `recommendation-quality.zh.md`；输出限定仓外 `.tmp-quality`，默认离线 replay，模型运行须显式选择 | 脚本测试包含指标分母、nDCG@3、Precision@3、负向 Top3、误合并、拆分泄漏检查、缓存和来源哈希；合成数据明确 `complete=false`，费用未知不填 0 | **未完成：缺 160 条人工确认/复核样本、正式基线、开发/留出评测与真实模型成本记录。工具不等于 F5 交付** |
| F6 Tavily 费用 | `paid_search.py`；gptr 的 CappedTavily 与 legacy `search_web` 均调用同一回执服务；`GET /api/admin/paid-search-budget`；日预算默认 0 | 隔离 PostgreSQL 40 并发争 7 credits，恰好 7 次 mock HTTP；预占在 HTTP 前提交；两入口真实函数、成功复用、0 预算无新请求、未知不重发、北京时间日期；部署预算接口 HTTP 200 | 代码和正/零预算模拟路径通过。部署保持 0 credits，无真实扣费 |
| F7 本地热点 | `hot_rankings.py`、`hot_projection.py`、`hot_deliveries.py`、`workers/hot_tasks.py`；`/api/admin/hot`、`/api/member/hot` 及事件/预览/收据；两角色榜单/详情/小时图组件 | 热度 15.0、48 小时边界、24 小时半衰期、54 小时趋势基准、PSL/别名、缺档 null；检查点与小时记录实际落 PostgreSQL；205 条准备、103+ scope、并发唯一快照；撤权、更正、幂等、unknown 禁重发、静默延期/恢复、清理保留在途收据；桌面/390px；固定性能夹具 | 代码与本地模拟验收通过；所依赖的实际语义质量仍待 F5。线上 Beat/飞书监听器保持原停止状态，未开展真实平台验收 |

## 迁移、运行镜像与只读核对

- 沿用已有追加 revision `a8c3e1f4b2d9`，没有改写历史 revision。隔离 PostgreSQL 执行了 upgrade、降级到 `f2a7b3c4d5e6`、再次 upgrade；`alembic check` 返回 `No new upgrade operations detected`。
- 当前数据库 `alembic_version=a8c3e1f4b2d9`。API 内可导入 `app.services.aihot` 和 `app.workers.hot_tasks`。两个热点路由和预算路由均在 OpenAPI 中；未登录热点请求均为 401，带现有管理凭据的预算读取为 200，`/ready` 为 200。
- API、前端、core/llm/topic worker 均已替换成新镜像并健康。后台源码 95 个文件逐项 SHA-256 与工作区一致。完整镜像标识和核对时间在仓外 `deployment-check.json`。
- 真实验证修复后的后端镜像：`sha256:a7f436a582306ba1305c7525384744f9ba8580e55aaa7c746a4b9f49de9d7fd2`；前端镜像：`sha256:5dd558e538b12777d1b6218b6f8b403946260e9860cd0e00c023baf75291a6a3`。
- 沿用现有容器运行配置，没有查看或提交 `backend/.env` 内容。没有提交 Git，没有修改仓外 PRD 或 Cursor plan。
- Beat 和飞书监听器原先未运行，模拟验收阶段保持停止；后续真实验证也没有启用全局调度，以限制收件范围。正常持续采集和定时计算需按自部署文档运行 Beat；本次通过直接执行生产任务入口验证任务逻辑。

## 检查结果与边界

| 检查 | 结果 |
|---|---|
| 全量默认后端 pytest | **416 passed，38 deselected**；默认排除 integration。日志/XML 为 `full-pytest.xml` |
| 最终新后端镜像，AIHOT 专项单元与隔离 PostgreSQL/Redis 集成 | **54 passed**，包含固定数据性能测量；XML 为 `image-pytest.xml`。这与默认套件存在重叠，不相加 |
| 最终新后端镜像，现有主题全链路改用隔离 PostgreSQL | **17 passed**，包括权限、40 个报告、generation 隔离、任务重跑和发送失败；XML 为 `topics-postgres.xml` |
| Ruff | app、评测脚本及新增专项测试检查通过 |
| mypy | `app` 的 88 个文件通过 |
| 前端单元测试 | 5 passed |
| 前端 lint/build | 无 lint 错误，TypeScript/Vite 构建通过；已有 Common.tsx Fast Refresh 提示和 >500 kB chunk 提示仍存在 |
| Playwright | **18 passed**；`hot.spec.ts`、`topics.spec.ts`、`aihot.spec.ts`，桌面与 390px 两视口，针对新前端 :3000，API 使用合成 mock，未访问真实平台 |
| Git diff 空白检查 | 通过 |

本节最初验收的 HTTP/模型/飞书业务外部响应均使用合成 mock。PostgreSQL/Redis 及 API 处理、worker 内编排、事务、锁、唯一约束、卡片生成和收据逻辑使用真实实现。前端 mock 测试与后端集成测试分别记录，不能解释为真实飞书投递或真实模型验证。后续真实调用另见真实验证记录。

固定性能数据为 **10,000 条观察、500 个事件、50 个源**，已生成投影，热榜与事件详情各 100 次本地 HTTP 请求。Linux/WSL2、Python 3.11.15、Docker PostgreSQL16/Redis7；最终 P95：**热榜 0.733 秒、详情 0.384 秒**，均低于 1 秒。测试固定业务时钟，实际耗时使用 `perf_counter`，不会因整轮跑过缓存有效期误入补算路径。完整环境与最大值见 `hot-performance.json`。

此前发现的测试失败均已定位并修复，包括空来源不应读取空模型实例、评测脚本容器路径兼容、UI 按钮图标定位以及性能测试业务时钟。最终结果以上述产物为准。

## 三端与跨功能证据

产物目录为仓外 `research-radar-all/.tmp-quality/acceptance/`：

- `e2e-final/`：管理台/学生门户的榜单、详情、预览、来源通知、预算和订阅截图；`e2e-results.xml` 为 18 项浏览器结果。
- `mock-news-card.json`、`mock-feishu-card.json`：真实后端测试捕获的模拟发送负载，分别验证昨日双链接资讯与热点卡片，同一发送操作只调用一次模拟客户端。
- `mock-feishu.html`、`mock-feishu.png`：上述实际负载的本地可视化，明确标注模拟，不冒称飞书客户端截图。
- `test_aihot_acceptance.py` 使用同一组合成来源验证资讯/主题共享事实、v2 保留、热点归组、个人来源过滤以及撤回传播；另外覆盖三个检索模式、资讯窗口/去重/双链接及论文配额不变。
- `test_hot_api.py` 验证取消订阅后快照重算、详情只剩授权来源、旧曲线不复用；`test_hot_deliveries.py` 验证预览撤权、版本变更、未知发送状态和群静默；`test_paid_search.py` 验证付费入口及并发账本。

## 当前必须补齐的输入

若按原始 PRD 验收 F5，仍须提供四类各 40 条、每类开发集 30 / 留出集 10 的人工数据，并有不同标注者与复核者、依据、使用权和无泄漏分组，再运行正式基线/校准/留出评测并记录成本。没有生成伪造的人工样本，也没有用合成夹具替代这 160 条样本。用户已明确取消人工数据作为本次交付要求；这不等于原始 F5 指标已经达标。
