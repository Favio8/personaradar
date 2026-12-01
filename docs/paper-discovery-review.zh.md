# 论文扩源、全文评审与方向入库

2026-11-08 增量基于 `f7d8a6c`。产品规格位于仓外 `docs-planning/20261108-论文扩源经典回溯与质量评审及方向入库PRD.md`。功能代码、部署和人工质量验收分别记录在该 PRD 与《项目状态与演进路线》中。

## 使用入口

- 门户 `/portal/paper-discovery` 提供近一年重点会议论文与经典回顾。可按本人方向、进行中课题组方向、关键词、年份、评审状态筛选，并按相关性与质量或发表时间排序。
- 管理台 `/paper-discovery` 展示发现开关、评审状态、请求账本及分用途搜索消耗，可手动创建发现任务。
- 推荐历史、发现列表和方向资料中的论文均可打开全文评审。分项显示创新性、方法、实验与论证、局限性、可复现性，保留正文页码或段落、资源出处、模型和规则版本。
- 飞书卡片的“加入方向资料库”打开门户的指定论文面板。登录后保留论文定位，用户确认目标方向后才提交贡献。
- 入库面板支持多个进行中方向，分别展示已加入、已存在和失败，重试按钮仅处理失败项。成员可向所有进行中方向贡献。
- 个人推荐偏好中的“接收每周经典回顾”控制账号在各群的周一栏目，主动浏览仍可使用。

## 发现与身份

OpenAlex、Semantic Scholar、Crossref 与 arXiv 共用论文身份。DOI、带版本 arXiv 标识和来源标识登记在 `paper_identifiers`，并发写入采用数据库事务锁。历史论文保留已有 ID，身份冲突保留为诊断信息，arXiv 旧版本无法覆盖新版本。

方向检索复用现有英文短语生成与聚类，计划缓存 24 小时，各方向轮转分配查询。近期与经典分别按分方向相关性筛选后交替合并，最后应用候选上限。

近一年采用滚动 12 个日历月，重点会议清单与 venue 别名共同核实出处。工作坊、Findings、仅作者自述和缺少精确日期的记录保留待核实状态。引用数按提供方和统计时间展示，缺失值与零引用分别保存。

未配置 OpenAlex key 时，每个查询读取匿名第一页，最多 50 条。配置激活的免费 key 后使用游标分页，默认两页。`OPENALEX_DAILY_REQUESTS` 和 `OPENALEX_ANONYMOUS_DAILY_REQUESTS` 默认 0，表示不设置本地日调用上限。来源实际返回 401、403 或 429 时，依据真实认证或限流回执暂停。

元宝搜索仅在明确开启后补充会议、原文和资源线索，实际论文通过 arXiv/DOI 与学术元数据核实。调用与既有主题报告共享 provider 总预算，另外记录论文用途、实际消耗和任务作用域。

## 全文评审

自动评审先复查原始相关性。至少一名启用成员的当前有效个人画像或已加入方向达到 65 分后安排全文任务，主动补评记录请求者与实际用量，本课题组不设本地调用预算上限。

全文按安全 URL 规则获取并保留内容 hash、分页文本、完整度与实际链接。提取器产生的 NUL 字符替换为 Unicode 替代字符后保存，原始文件和 hash 保留。PDF 图表通过现有模型的视觉输入读取，扫描页缺少可核实文字、截断、加密或超出完整处理上限时进入等待状态。

评审分为全文分段取证、五项综合评审和结果复核。模型选择原文片段编号，程序恢复原文摘录并再次核对原始位置。资源提取保留真实 URL、用途、作者或第三方归属与访问状态，无法核实的内容保持未知。

`PAPER_REVIEW_GATE_ENABLED=true` 时，摘要分析完成与全文评审 ready 共同决定发送资格。每日、即时、手动强制、补发、私信及群卡发送前均复查当前版本。待补全文、失败、过期和等待相关性达标的论文保留在候选池，门户可查看原因并重试。

评审版本由正文 hash、论文元数据、主备模型配置、评审规则和资源证据共同确定。相同版本复用结果，模型或规则变更后失效。任务通过 generation 与条件更新发布结果，旧 worker 无法覆盖新结果。历史已匹配候选在再次分配时补入评审队列。

## 自动论文推送的原始相关性

2026-11-09 用户确认全体成员统一执行高相关门槛。日报和周一经典的原始相关性至少 65，即时推送至少 80，配置较高阈值时采用较高值。有效个人画像、本人确认方向和主动加入方向独立提供依据，按有效分支最高原始分判断资格。关注作者／会议用于召回及合格池排序，日报至多三篇，允许少推或空缺。

新匹配的 JSONB 证据保存原始个人／方向分、上下文指纹、`high-relevance-v1` 策略版本和排序加成。分配与发送共同检查画像／方向版本、加入关系、排除、订阅与来源偏好，发送原始相关性检查独立于全文评审开关。群卡和合并卡片逐成员复核，低相关成员被移出收件人，空批次按零投递记录。

缺少或过期原始依据的待发候选记录 `relevance_recheck_pending`，由既有每小时持续入库任务优先重评，完成后记录重评策略。已发送记录用于历史审计。主动搜索通过原请求任务与请求者校验保留搜索语义。

高相关整改已于北京时间 2026-11-09 13:49 发布 `20261109-high-relevance`，功能提交 `43ae4ae`，主动搜索兼容修补 `41288a8`。全量后端 937 项通过，应用与新增回归 Ruff、mypy 140 和 Alembic 检查通过，全库 Ruff 的 7 条基线问题另行登记。生产 440 个源文件、141 个应用文件、103 个前端 HTTP 资源和 9 个健康服务核对通过。

生产原始 10／30 分样本被过滤，同篇 85／95 分样本可入选。53 条旧待发经回执与原始相关性复核，52 条标记 skipped，1 条原始相关性合格。逐行变更前快照与完整回滚资料在仓外 `artifacts/release-20261109-high-relevance/`，本轮交付依据 937 项回归、生产即时正负样本和待发审计，用户已结束后续跟踪。

## 经典回顾与配额

经典候选取 12 个月窗口之前的相关论文。方向资料中标为“经典”或“代表论文”的记录可作为人工种子，其他候选结合来源引用数据。先满足当前有效原始相关性至少 65 分，同相关性五分档内参考质量与年均引用。

周一随该群配置的早间论文清单发送，每个人在每个群每周一篇。`paper_classic_slots` 的人、群、周唯一键记录预留、释放与使用，经典栏目独立于日常新论文额度，继续沿用人群论文历史去重与群卡或私信规则。

## 配置与部署

本轮新增功能开关默认关闭。既有 `LAB_DIRECTIONS_ENABLED` 与成员来源偏好开关继续控制对应能力。

```dotenv
PAPER_DISCOVERY_ENABLED=false
PAPER_REVIEW_ENABLED=false
PAPER_REVIEW_GATE_ENABLED=false
PAPER_CLASSICS_ENABLED=false
PAPER_SEARCH_TENCENT_ENABLED=false
OPENALEX_API_KEY=
OPENALEX_DAILY_REQUESTS=0
OPENALEX_ANONYMOUS_DAILY_REQUESTS=0
OPENALEX_MAX_PAGES=2
PAPER_SEARCH_CACHE_HOURS=24
TOPIC_TENCENT_DAILY_CALLS=0
PAPER_SEARCH_TENCENT_DAILY_CALLS=0
PAPER_SEARCH_TENCENT_TASK_CALLS=0
PAPER_REVIEW_DIR=data/paper_reviews
PAPER_REVIEW_RULE_VERSION=paper-review-v1
PAPER_REVIEW_DAILY_ATTEMPTS=0
PAPER_REVIEW_MAX_CALLS=0
PAPER_REVIEW_CONCURRENCY=2
PAPER_REVIEW_TIMEOUT_SECONDS=600
PAPER_REVIEW_CHUNK_CHARS=24000
PAPER_REVIEW_VISION_ENABLED=false
PAPER_REVIEW_RETRY_PER_MINUTE=3
NEWS_PREPARE_MAX_CALLS=40
NEWS_PREPARE_TIMEOUT_SECONDS=600
```

迁移 `c3d5e7f9a1b2` 接在 `b2d4e6f8a0c1` 后，新增身份、正文、评审、任务、请求账本、查询缓存和经典槽位七张表，以及账号经典偏好、推荐评审版本和搜索回执作用域。

```powershell
docker compose --env-file backend/.env config --quiet
docker compose --env-file backend/.env build
docker compose --env-file backend/.env run --rm migrate
docker compose --env-file backend/.env up -d
docker compose --env-file backend/.env --profile optional logs -f celery-paper-review-worker celery-worker
```

新增 `celery_paper_review_worker` 消费 `paper_review` 队列，默认并发 2。API 与 worker 共享 `paper_review_documents` 命名卷。每日发现任务与两分钟评审恢复任务由 beat 加载。修改开关后需同步重建相关 worker 与 beat。

人工质量验收采用 PRD §10.2 的 20 篇、两名评阅者标准，核对证据与资源归属、ready 候选和视觉能力。本课题组于 2026-11-09 经用户明确授权先部署并开启全文发送门，双人质量验收转为上线后开放项。部署后检查待处理数量、调用耗时和实际发送量，工程测试、模型自审与人工验收分别保留证据。

发布前备份数据库、现有资料卷和匹配应用镜像。新评审、论文用途回执或 OpenAlex 偏好已落库时，迁移拒绝自动降级，数据库回滚需恢复匹配备份。

## 资讯故障诊断

2026-11-08 线上只读核查确认受影响群启用 Asia/Shanghai 时区、论文 09 点、资讯 10 点，资讯采用私信。11 月 3–7 日的准备任务多次因运行超时被回收，11 月 8 日记录为 3 条候选、116 个准备组合和 5 个成功私信接收者。

修复将共享候选的事件合并与事实提取集中执行一次，再投影到各成员可见来源，按最多 8 人的上下文批次匹配。准备阶段排除零分与失效资格，记录候选数、归并数、合格组合、模型调用、心跳及空结果原因。私有来源继续按成员隔离，成功接收者在失败重试中保留。

管理台任务中心显示处理阶段和归零原因，完整结构保留在任务详情。`qualified_pairs` 表示合格论文或资讯与接收者组合，实际成功人数与消息数按投递回执核对。定时 10 点真实发送应在发布后单独记录。

## 主要实现位置

| 能力 | 入口 |
|---|---|
| 学术发现与身份 | `paper_discovery.py`、`paper_ingestion.py`、`sources/openalex.py` |
| 正文与评审 | `paper_documents.py`、`paper_reviews.py`、`llm_service.py` |
| 任务与预算 | `workers/paper_tasks.py`、`paper_budgets.py`、`paid_search.py` |
| 投递与经典 | `recommendations.py`、`paper_classics.py`、`direction_evidence.py`、`pipeline.py` |
| 门户与管理 API | `api/routes/paper_insights.py`、`paper_views.py` |
| 快捷入库 | `lab_materials.create_from_library`、`PaperInsight.tsx` |
| 页面与深链登录 | `PaperDiscoveryPage.tsx`、`PortalPapersPage.tsx`、`PortalLoginPage.tsx` |
| 资讯诊断 | `news_pipeline.py`、`workers/tasks.py`、`JobsPage.tsx` |

自动化覆盖见 `tests/test_paper_upgrade.py`、资讯与既有集成测试、`frontend/tests/e2e/paper-upgrade.spec.ts`。人工质量、外部来源实际可用性与生产发送分别登记在仓外 PRD 的交付记录中。


## 本地最终验收（2026-11-09）

全量后端 826 项、最终修正专项 104 项、mypy 140/Ruff、前端 TS/build/5 单测、桌面与手机 6 项浏览器通过。两个 Linux 镜像构建成功，UID 10001 共享正文卷写入与 PNG 渲染、API 五项 HTTP 200/未认证 401 通过。迁移往返保留 69 张旧表和 16 条样本既有列值哈希，新评审数据的降级保护已验证。

真实经典样本为 arXiv `1406.2661v1`，9 页正文及图表页 3/6/7，分段取证、综合评审和复核共 4 次调用、61.11 秒、21,448 token，结果 ready，重复版本新增调用 0。本机 DNS 把 arXiv 映射到保留网段，公开 PDF 经内网服务器只读下载后验证，代码链接访问状态保留 unavailable。

OpenAlex 无 key 的真实请求返回共享 IP 日预算耗尽的 HTTP 429，按 Retry-After 暂停至 2026-11-09 08 点左右。首批会议名单位于 `paper_discovery.CONFERENCES`，声明年份冲突与未识别出处保留待核实。以上为发布前本机证据。服务器的匿名 OpenAlex 已取得候选，当前生产状态见下节，20 篇双人质量及实际定时回执继续验收。


## 当前内网发布与调用政策（2026-11-09）

当前后端发布为 `20261109-digest-delivery-1`，main 发布源码 `d524cde`（含 `4e8b750`），后端应用镜像 `research-radar-backend:20261109-digest-delivery-1`，前端镜像 `research-radar-frontend:20261109-main-access-restore`，迁移仍为 `c3d5e7f9a1b2`。九个应用服务健康。

用户明确本课题组不设置调用预算上限。上方七项预算/调用配置采用 0，表示不设本地上限，实际次数、provider 回执和消耗继续持久化。系统页显示“不设上限”。本机与生产私有配置也显式设为 0，后续配置与发布沿用该政策。

旧日额度及单篇调用数暂停任务在解除限制后同日恢复。恢复时复查自动相关性，未达到原资格的任务显示“等待相关性达标”，资格更新后继续。成员主动补评记录请求者并按主动请求处理。单次执行超时显示执行失败及重试入口，来源 429/认证/账户受限使用实际回执。

现场核对本地预算暂停数为 0，真实日评审计数已超过原 50 次上限，并已有新增 ready 与鉴权全文下载成功。修复覆盖原用量已超限、并发记账、共享腾讯账本、同日恢复、低相关与主动请求、单篇超过 12 次调用后完成评审。

全量后端 856 项与最新专项 123 项通过，Ruff/mypy 140、前端 TS/build/5 单测和修改范围 lint 通过。最终全量回归、镜像与运行证据见仓外 `artifacts/release-20261109-unlimited-calls/`。初版发布与保留数据记录仍在 `artifacts/release-20261109-paper-review/`。

20 篇双人质量验收按用户此前决定延后，11 月 9 日 10 点资讯任务已完成并产生成功发送回执。周一经典已随当天日报恢复投递两篇，对应独立槽位为 sent。回滚资料保存在服务器本次发布目录的 `rollback/`，包含旧配置、源码、容器快照与数据库备份。


## 本次发布摘要与用量记录

本轮功能为方向驱动的会议/经典发现、五项全文评审与公开资源检测、周一经典独立推荐、推荐侧多方向贡献、资讯准备优化及调用预算解除。组员可以从飞书卡片或门户论文列表将论文贡献到一个或多个进行中方向，并在门户查看评审依据、处理状态与重试入口。新版组员通知在工作区外层 `docs-planning/20261109-科研雷达更新通知.md` 维护。

元宝消耗来自方向补充查询、直接获取全文失败后的补充检索，以及主动主题调研。全文评审使用既有模型，已知资源链接通过直接 HTTP 访问。09:00 前现场计数为 23 次成功元宝请求。当前一个群的初步容量估算为常态 20–80 次/日，批量补评 50–150 次/日，主动主题调研每份另计最多约 8 次，详细公式与实际余额边界见 `docs/tencent-search.zh.md`。

修补 `e2ca615` 解决发现入口把 0 解释为空查询切片的遗漏，0 会执行现有规划查询。0、正数和开关关闭三项新回归已加入，论文/腾讯/回执专项 123 项及全量后端 856 项通过。源码提交、生产镜像与文档提交分别登记，完整功能分支为 `feat/paper-discovery-review`。


## 前端访问与 main 发布检查

本周功能已合入 main。2026-11-09 白屏由静态 assets 目录 0700 导致，Nginx 工作用户缺少读取路径的权限，入口 JS/CSS 返回 404。现场修复与新镜像均将目录规范为 0755、文件 0644。

前端 Dockerfile 会在复制静态资源后统一权限，`/usr/local/bin/check-frontend` 通过 HTTP 检查入口 JS 和 CSS。手动打包或镜像覆盖同样需要执行权限规范。发布验收包含 Nginx 用户检查、全部静态文件 HTTP 请求和双入口实际登录表单渲染。

```sh
docker compose exec -T frontend /usr/local/bin/check-frontend
docker compose exec -T --user nginx frontend /usr/local/bin/check-frontend
```

浏览器生产冒烟由 `frontend/tests/e2e/frontend-assets.live.spec.ts` 提供，设置 `RR_PRODUCTION_SMOKE_URLS` 为逗号分隔的生产入口后执行。测试覆盖管理员/组员登录、桌面/手机、脚本错误、资源状态和 MIME。发布与回滚材料见仓外 `artifacts/release-20261109-main-access-restore/`。

前端回退及手动静态覆盖也需执行目录 0755、文件 0644 与入口资源 HTTP 校验。当前恢复镜像已通过目录 0700、脚本 0600 两项故障注入检查，发布后双入口桌面/手机共 14 项浏览器检查通过。

## 9 点日报投递修复与回执核对

2026-11-09 日报在北京时间 09:00:14 完成，最初实际投递五名成员。新全文发送门把探索候选的调整分门槛用于原始相关性证据，过滤了部分原已入选论文，空批次随后又被计为成功成员。

- 精准、关注、探索及组内热门继续使用原有各类型的资格。发送前仍检查全文 ready、排除词、来源偏好、群订阅和画像/方向版本。零个人证据仍须满足既有方向资格。
- 私信按收件人完成复核后再做相似主题展示合并。经典预留清理仅作用于该批次原收件人。
- 空批次记录过滤原因，成功成员和论文按实际投递收件人计算。已有成功收件人和消息 ID 在部分失败重试、频控延后时累计保留。
- 生产 Session 的 `autoflush=False` 要求在已发送推荐更新后显式 flush，再查询剩余 selected 行并标记跳过。投递集成夹具使用相同设置。

原任务备份后按真实回执校正，补发仍合格的原入选论文。最终实际覆盖九名成员、16 个成员论文组合，两篇经典槽位为 sent，另一个当前不合格组合为 skipped。反馈成员的两篇论文在 11:13 合为一张私信卡片，飞书返回成功回执，随后通过消息读取接口确认卡片存在。

后端修复提交 `4e8b750` / `d524cde` 已在 main，发布 `20261109-digest-delivery-1`。后端全量 866 项通过，最终事务修补另跑十项投递回归、Ruff/mypy 140 通过。九个应用服务健康，439 个源码文件及 191 个运行文件完成核对，六个既有脚本/迁移仅换行形式不同。103 个前端资源哈希与 HTTP 校验通过，七项本地调用上限仍为 0。发布、备份与验证材料在仓外 `artifacts/release-20261109-digest-delivery-1/`。
