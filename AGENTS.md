# Research Radar agent guide

本文件适用于整个 `research-radar/` 仓库。开始修改前先阅读本文件和 `README.md`；若实现与文档冲突，以代码、迁移和可复现的测试结果为准，并在同一改动中修正文档。

## 项目概况

Research Radar 是面向飞书科研群的论文推荐系统。它通过飞书长连接接收群消息与卡片回调，维护成员研究画像，从 arXiv（RSS 优先 + Search 回退）及可选多源（Semantic Scholar / PubMed / Crossref）获取候选，调用 OpenAI 兼容模型做中文摘要与成员匹配，再经成员级原始相关性复核与去重后把推荐卡片发回群。推送路径支持群级频控与夜间静默延后，管理台提供中文运维与导师看板。

当前 `main` 已是可运行的端到端系统，而不是脚手架：飞书命令、多源发现、画像学习、卡片反馈、探索推荐、推送节流、导师看板、Celery 调度、Docker Compose 均已落地。

## 当前 main 与内网发布（2026-11-22 资讯资格、检索与人工供稿）

本轮已实现 RR-001–004 的资讯资格一致性、RR-015 关键词检索与七天当前关注、RR-018 方向人工供稿。迁移 `b5d7f9a1c3e6`，前置 `a4c6e8f0b2d5`，新增当前关注及资料候选来源表。入口 `/portal/paper-search` 和课题组方向资料状态栏；说明见 `docs/research-updates.zh.md`。

`MEMBER_PAPER_SEARCH_ENABLED`、`MATERIAL_CANDIDATES_ENABLED` 默认 false；启用时复用 `topic_research`/`llm` 队列和每两分钟持久化补派。资讯资格使用当前有效原始分，阈值沿用部署的 60；关注加成只排序，旧证据先重评，历史保留当次发送快照。人工资料推荐仅面向所属方向负责人和有效加入成员，发送前重查；原文及评审沿用资料读取权限。

已于 23:15 发布 `20261122-research-updates`，运行源码 `bdb62cb`，迁移 `b5d7f9a1c3e6`，九个应用服务 healthy、零重启。备份与影子库预演、84 张旧表和 352 个旧文件哈希核对通过，影子库已清理；485 个源文件、203 个运行文件及 64 个 HTTP 静态资源核对通过，两个内网入口均为 200。成员/管理员实际前端代理只读验收通过，未写生产验收数据。回滚、迁移和运行证据在仓外 `artifacts/release-20261122-research-updates/`。

本地验证覆盖 996 个后端用例：全量首跑 989 通过、六个旧资讯预期失败；修正后六项复核与最终十八项专项通过，另有 103 项论文回归通过。mypy 159、改动 Ruff、前端 TS/build/八单测/lint、1440px 与 390px 真实 API/Celery 浏览器闭环通过。全库七条既有 Ruff、Common.tsx 一条 warning 与 vendor chunk 提示保留。实际网络下 arXiv、OpenAlex、PubMed 有返回，S2 当前 429，界面按来源保留其他结果与重试。长期人工推荐质量与此前双人样本验收继续作为开放项。

## 2026-11-15 收藏与完整性检查发布记录

用户确认 RR-005、RR-006、RR-020，本轮从 `main @ 59fb36c` 实施。门户 `/portal/bookmarks` 提供收藏、反馈记录和画像影响解释，后台 `/profile-checks` 提供完整性检查与管理员核查记录。新增迁移 `a4c6e8f0b2d5`，前置 `9c29ada3595b`，历史 read_later 回填 `member_bookmarks`，收藏状态与反馈记录独立保存。取消、旧卡恢复、跨群唯一与并发保存已覆盖。

完整性检查聚合有效已确认个人方向、进行中方向负责人和资料、推荐画像状态。核查沿用 `AdminAuditLog`，快照变化后重新标记待核查，个人方向草稿更新也纳入指纹。反馈解释读取真实 `ProfileEvent` 与现有规则，展示实际处理状态和主题。

本地八项 PostgreSQL 专项、mypy 152、应用及新增文件 Ruff、前端 TS/build/八单测、1440px 与 390px 门户和后台四组浏览器闭环已通过。迁移回填、数据降级保护、升降往返与 83 张旧表核对通过。本地全量共 978 项，977 项初跑通过，热点榜性能用例补齐容器验收输出目录后单项通过。该用例的耗时断言已通过，初跑异常为产物路径越界。已发布 `20261115-library-checks`，运行源码 `3c9e18f`。472 个源文件、195 个运行文件与 62 个前端 HTTP 资源 SHA256 核对通过，九个应用服务 healthy、零重启。生产迁移保留 83 张旧表和 272 个旧文件，7 条历史收藏回填通过。影子库已清理，回滚与证据在仓外 `artifacts/release-20261115-library-checks/`。前端入口的成员/管理员 API 已通过只读验收，首轮完整性检查检出 22 项。运行说明见 `docs/member-library.zh.md`，规格在仓外 `20261115-个人收藏反馈解释与完整性校准PRD.md`。

## 2026-11-09 问题与建议发布记录

2026-11-09 17:48 已发布 `20261109-support-tickets-3`，运行源码 `f00e964`，功能提交 `5160fa3`，历史快照修补 `720488a`。门户 `/portal/support` 为“问题与建议”，后台 `/support` 为“反馈工单”。公开与私密、讨论与内部记录、截图/PDF/TXT/MD/LOG、状态与优先级、通知配置及回执、Agent 范围令牌、上下文和导出、领取及处理回写均已落地。推荐兴趣反馈与工单分别存储。

- 迁移 `c3d5e7f9a1b2 → 9c29ada3595b`，新增七张反馈表与永久编号序列。影子库升降级往返、带数据降级保护、Alembic 一致性通过。首次升级保留 76 张旧表和 184 个旧文件，最终补丁部署核对 83 张表及同一批旧文件。
- 全量后端 970 项通过，包含 33 项反馈专项，生产相同 `autoflush=False`。mypy 149、应用/新增测试/迁移 Ruff、前端 TS/build/8 单测通过。桌面与 390px 工单闭环 4 项、既有页面回归 6 项、文件及提交失败恢复、三种反馈类型和正向 PDF/TXT/MD/LOG 验证通过。全库 Ruff 的 7 条既有问题、Common.tsx 一条既有 lint warning 和 vendor chunk 提示单列验收记录。
- 生产 464 个源码文件、191 个运行文件及 60 个前端 HTTP 资源 SHA256 核对通过，九个应用服务健康、零重启。`support_uploads` 卷由 UID 10001 读写，源码 `SUPPORT_TICKETS_ENABLED` 默认 false，当前部署已启用。`APP_RELEASE` 和前端构建标识均为运行提交。
- 首位飞书接收人已按用户选择配置为指定验收账号。公开合成验收工单 `FB-000001` 已解决，PNG/PDF/TXT/MD/LOG 五个真实附件及 Markdown/JSON/ZIP 通过，五张实际卡片已读取飞书回执，收件人一致，同人双角色合并，首尝试 0.034 秒。临时 Agent 令牌已撤销，测试记录保留。
- Agent 仅在四个处理阶段新写入，已结束工单支持授权读取和原请求幂等重试。私密公开需要原提交身份确认，内部附件移除留在内部记录，验收说明按事件保存历史快照。通知按当前接收人配置投递，未知结果保留原请求标识供核对。
- 发布经历 Compose 参数兼容与重复影子库清理两次自动应用回滚，数据库降级均未执行。最终发布已移除代码补丁的重复清理调用，备份和回滚记录保留。当前应用回滚保留新增表及附件，完整数据库恢复使用匹配备份并先归档发布后反馈数据。

使用与 Agent 接入见 `docs/support-tickets.zh.md`。规格、台账和能力状态在仓外 `docs-planning/`，最终发布、回执及验收后追加备份在 `artifacts/release-20261109-support-tickets-3/`。此前论文相关性跟踪已按用户要求结束，本次反馈验收完成后按用户指定工单启动 Agent。

## 2026-11-09 13:49 论文相关性整改发布记录

2026-11-09 用户确认全体成员统一高相关自动论文推送，13:49 已发布 `20261109-high-relevance`，功能 `43ae4ae`、主动搜索兼容修补 `41288a8`。日报和周一经典原始相关性至少 65，即时至少 80，关注作者／会议参与召回及合格池排序。入口为 `direction_evidence.relevance_check`、分配／经典／评审及实际发送，证据使用 `high-relevance-v1` 并绑定上下文与论文内容哈希，缺失／过期待发证据接入持续分析队列。探索与群内热门的低分晋级、探索槽位已退出自动推送。

最终全量 937 项、mypy 140、应用与新增回归 Ruff、Alembic 检查通过，全库 Ruff 的 7 条基线问题单独登记。生产核对 440 个源码文件、141 个应用文件、103 个前端 HTTP 资源和 9 个健康服务。原始 10／30 分样本被过滤，同篇 85／95 分样本可入选。53 条旧待发经回执与原始证据核对，52 条 skipped、1 条原始相关性合格，提交前已保存逐行快照。用户于 2026-11-09 确认完成后结束持续跟踪，本轮交付以 937 项回归、上线即时复核和旧候选审计为验收依据。规格、能力状态与发布证据分别在仓外整改方案、项目状态文档和 `artifacts/release-20261109-high-relevance/`。

论文升级分支 `feat/paper-discovery-review` 已快进合入 `main`，原论文升级功能为 `ce8ee52`，日报投递修复为 `4e8b750`／`d524cde`，前端修复为 `9c92c79`。从 `f7d8a6c` 起实现论文扩源、经典回溯、全文质量与资源评审、推荐侧多方向入库及资讯准备修复。召回修补为 `de1fbf4`，正文持久化为 `4800020`，恢复资格为 `33c9f0f`。原需求入口为仓外 `20261108-论文扩源经典回溯与质量评审及方向入库PRD.md`，高相关整改按上文独立规格继续增量。

- 该时点后端发布为 `20261109-high-relevance`，应用源码为 `41288a8`，前端镜像为 `20261109-main-access-restore`。九个应用服务及 PostgreSQL/Redis 健康，扩源、评审、全文发送门、经典、元宝补充和视觉均启用。
- 论文升级后的迁移 head 为 `c3d5e7f9a1b2`，新增身份、正文、评审、任务、账本、缓存和周槽位七表。影子库预演及生产升级保留 69 张旧表既有列值和 123 个旧文件哈希，影子库已清理。新增数据的自动 downgrade 有保护，回滚恢复匹配备份。
- 英文查询计划按方向轮转，近期／经典分别筛选后交替合并，再应用候选上限。自动评审先检查成员有效原始相关性，主动搜索与补评记录请求者。正文 NUL 字符替换后可写 JSONB，原始文件／hash 用于核验。
- 主要入口为 `paper_discovery.py`、`paper_ingestion.py`、`paper_documents.py`、`paper_reviews.py`、`paper_classics.py`、`workers/paper_tasks.py`、`PaperInsight.tsx` 与 `PaperDiscoveryPage.tsx`，运行说明见 `docs/paper-discovery-review.zh.md`。源码新开关默认关闭，账号经典偏好独立，周额度按人、群、周唯一。
- 用户于 2026-11-09 明确本课题组不设置调用预算上限。论文评审日尝试/单篇调用、OpenAlex 日请求/匿名日请求、论文元宝日调用/单任务调用及共享腾讯日调用七项均为 0（不设上限），实际用量继续统计。并发 2，来源实际限流与单次执行超时分别处理。后续不得擅自恢复本地调用预算上限。
- 已有后端全量 856 项、mypy 140/Ruff、前端 TS/build/5 单测、桌面/手机六项浏览器和 Linux 正文卷/HTTP 记录。正文空字符另补 PDF/HTML 两项数据库到评审回归，调用上限修复另有 120 项论文/腾讯/回执专项通过，Ruff/mypy 140 和前端 TS/build/5 单测通过。
- 线上近期与经典全文评审及鉴权下载通过。资讯真实准备为 2 条候选、12 个合格组合、9 名成员、15 次模型调用、0 次分析失败，发送前复核仍为 12。用户授权先上线并开启发送门，20 篇双人质量验收延后。11 月 9 日 10 点资讯已完成真实投递，周一经典已在日报漏送恢复中投递 2 篇，槽位为 sent。

11 月 9 日 09:00 日报正常执行，但新发送门混用了探索调整分和原始证据门槛，部分入选论文被过滤，空批次又误记为已发送。`4e8b750` 复用原推荐类型的资格，修复空批次、经典收件人范围、私信分人合并及部分失败的收件人与回执累计。`d524cde` 在发送后清理前显式 flush，回归夹具采用生产 `autoflush=False`。后端全量 866 项通过，最终事务修补再跑 10 项投递回归、Ruff/mypy 140 通过。原任务已按真实回执修正并补齐，最终 9 名接收者、16 个成员论文组合，反馈成员的两篇合为一张卡片，飞书消息读取复核通过。证据见仓外 `artifacts/release-20261109-digest-delivery-1/`。

白屏修复 `9c92c79` 规范静态目录 0755、文件 0644，并以 HTTP 入口 JS/CSS 作为前端健康条件。部署必须验证 Nginx 用户和真实浏览器，文件哈希与 HTML 返回状态分别记录。当前恢复证据见 `artifacts/release-20261109-main-access-restore/`，目录 0700 与脚本 0600 故障注入均已被新健康检查检出。

此前扩源入口修补验证为全量 856 项、专项 123 项与 mypy 140/Ruff 通过，对应发布与备份在 `artifacts/release-20261109-unlimited-calls-1/`。用量测算、通知稿与远端整理记录见外层论文升级 PRD §17，当前日报修复按 §19 继续。

本次调用上限修复与恢复证据在仓外 `artifacts/release-20261109-unlimited-calls/`，服务器回滚备份为 `~/research-radar-deployments/20261109-unlimited-calls/rollback/`。原论文升级发布证据保留在 `artifacts/release-20261109-paper-review/`。以下按原日期保留历史发布记录。

发现入口的 0 查询切片遗漏以 `e2ca615` 修补，0 会执行规划中的补充查询，正数和开关关闭另有回归。元宝实际用量与估算见 `docs/tencent-search.zh.md`，资源包余额仍待账户核对，容量估算不得写回成本上限。

旧本地预算暂停数已降为 0，合格任务同日恢复，真实评审计数已超过旧 50 次上限。低相关自动任务采用 `waiting_relevance`，资格更新后继续，主动补评保存请求者。

## 已部署基线（2026-11-03）

- 分支：`main` / `origin/main`；发布 tag `v20261103-profile-follows` 指向 `ddb603f`
- 功能提交：`1b6621e`（统一账号画像与个人/群级关注）
- 发布记录提交：`ddb603f`
- Tag：`v20261103-profile-follows`（annotated，已推远端）
- 内网部署：`20261103-profile-follows`
- Alembic head：`b2d4e6f8a0c1`
- 回滚：`~/research-radar-deployments/20261103-profile-follows/rollback/`；数据库回滚必须恢复 dump

## 2026-11-03 个人关注来源与账号级画像 P0/P1/P2（已部署内网）

按外层《20261103-个人关注来源与账号级画像统一PRD.md》实现 P0/P1/P2：

1. **一人一画像**：`member_profiles` 改为 `open_id` 唯一；新增 `member_chat_subscriptions` 承载人群订阅与群内启停。迁移链 `b4e7c1a9d2f3`（schema）→ `c5f8a2d3e4b6`（回填订阅/评论/反馈）→ `d6a9b3c4e5f7`（合并同 open_id、归档快照、推荐/反馈/点评改指向、唯一 open_id、评论 chat_id NOT NULL）。M3 有合并数据时拒绝自动 downgrade，生产回滚必须恢复迁移前 DB。
2. **群内独立**：推荐唯一键含 `chat_id`；实时/每日配额、群卡、推送记录按群；反馈写 `chat_id` 并同步同人同论文各群推荐行；点评按 `paper_comments.chat_id` 同群可见；导师看板/主题可见性/私聊命令改走订阅表。
3. **个人关注来源**：`FollowedEntity` / `MemberFollow`；作者/会议期刊规范化、匹配加分（作者 +15/仅姓名 +6、会议 +12、封顶 +20，`match_type=follow` 兜底 55）、发送前复核；关注作者有界主动抓取（arXiv `au:`，限作者/结果/日预算）；个人 RSS 复用 `NewsFeed`/`MemberNewsFeedPref`，新增 `visibility/owner_open_id`，群发仍只用官方源；无 RSS 来源创建 `member_web` 私有 feed + `web_source_watches`，由 `check_web_sources` 周期抓取、文本 hash 变化才落 `news_items`。
4. **P1/P2**：迁移 `f8c2d6e1a3b5` 群级关注提交/绑定、`a1b3c5d7e9f2` 论文源偏好、`b2d4e6f8a0c1` 网页监控；Crossref 按关注 venue 主动检索；资讯侧关注加成；管理台 `/follow-submissions` 审核、`/follow-bindings` 群级关注卡片与移除、`/follow-stats` 命中/反馈/取消率。S2 authorId 参与匹配，ORCID/机构仅存元数据。
5. **门户/管理台**：`GET/PUT /api/member/profile`、`/api/member/follows` CRUD 与命中列表、群级提交、论文源偏好；门户一份画像 + 所在群只读 + 关注来源页；管理台成员一人一行 + 群标签；课题组方向 tab 改为 全部/待审批/进行中/已归档，默认全部。
6. **开关**：`MEMBER_FOLLOWS_ENABLED`、`MEMBER_SOURCE_PREFS_ENABLED` 默认 false；画像统一不设开关。

验证：临时 PostgreSQL 16 上 `alembic upgrade head`（`b2d4e6f8a0c1`）、`alembic check`、最新迁移 downgrade/upgrade 往返、M2/M3 合成多群样本合并通过；M3 有归档时 downgrade 拒绝执行。后端全量 `630 passed`（129 integration deselected）、Ruff、mypy 128 模块；前端 `pnpm build`、`pnpm lint`（仅既有 Common warning）、`pnpm test` 5 项通过。ego-browser 全链路 E2E 验证管理员登录、方向页 4 tab 默认全部与筛选、成员一人一行双群标签、门户一份画像/两个所在群、作者/会议/RSS/网页监控关注、关注开关、群级提交审批与移除、论文源与资讯源偏好持久化、画像修改跨群生效；E2E 修复资讯源偏好删除未 flush 的唯一冲突与审批后群级关注卡片未刷新，并补回归测试。网页真实抓取受本机 DNS 限制，变更检测由 `test_web_source_monitor.py` 的假抓取集成测试覆盖。

**内网发布 `20261103-profile-follows`（2026-11-03，tag `v20261103-profile-follows`）**：功能提交 `1b6621e`、发布记录提交 `ddb603f` 已推 `origin/main`；镜像 `research-radar-backend:20261103-profile-follows` / `research-radar-frontend:20261103-profile-follows`。发布前在影子库预演迁移，生产 `6036d5523a3c → b2d4e6f8a0c1`；画像 47→41（5 个 open_id、6 条 donor），订阅 47、归档 5、映射 6；18 张关键表逐行哈希不变，所有 `member_profile_id` orphan 为 0，8 服务 healthy，`/`、`/follow-reviews`、`/portal/profile`、`/health` 200，两个新开关已启用，beat 已加载 `check-web-sources`。备份与回滚在服务器 `~/research-radar-deployments/20261103-profile-follows/rollback/`，数据库回滚必须恢复 dump，不能只回退应用。证据见仓外 `artifacts/release-20261103-profile-follows/deployment-verification.md`。

**未完成/未验收**：未试发飞书；未用真实模型验证关注加分/作者抓取质量；ORCID/机构未接外部消歧源。`authors_norm/venue_key` 历史数据需运行 `backend/scripts/backfill_paper_follow_keys.py`。

## 2026-10-27 主题报告导出（已推 main 并部署内网）

管理台/门户报告详情新增 PDF / 可编辑 Word(.docx)，覆盖新旧 web/academic/hybrid 报告。服务 `topic_export.py` 共用规范化快照与 Markdown 解析，原生 Word 标题/表格/列表/超链接，PDF 为 A4 中文分页模板与嵌入字体。沿用报告权限、完成状态、来源更正校验，生成前后重新校验；限流10次/人/分钟、进程并发2，不联网取图片或重做模型报告。无业务迁移/新开关。

747 项全量后端回归通过；最终 Word XML 合规修正后专项9项复核。mypy122 / Ruff / 前端 TS/build/5单测/lint（原有warning）通过。8页中文长文/75行表格样张，PDF 与 Word(另经LibreOffice转PDF)逐页视觉检查；Word schema 校验通过，PDF全部5组字体嵌入，浏览器生产镜像双格式真实下载与手机按钮可见。依赖声明显式复用锁定的 python-docx1.2 / markdown-it-py4.2 / WeasyPrint70，容器补 Pango/HarfBuzz 与 Noto CJK。使用/部署说明见 `docs/topic-report-export.zh.md`，证据仓外 `_workspace/.tmp-quality/topic-export-20261027/`。功能提交 `20debc2` 已推 main，已部署 `20261027-topic-export`（只更新 API/前端，其余6个容器未重启）。399个服务器源文件/164个后端文件SHA核对通过；8服务healthy、0重启，head仍6036d5523a3c。原5份已完成报告、26账号、1条加入关系、13方向统计字段与82个旧上传文件哈希保留。用真实既有报告鉴权导出PDF512709字节/7页、Word46896字节，标题内容核对通过；未创建生产测试账号或报告。回滚及验收见仓外 `artifacts/release-20261027-topic-export/`。

## 2026-10-27 门户方向卡片与成员人数修正（已推 main 并更新内网）

门户方向筛选栏改用页面专属样式，卡片前保留 24px 间距，窄屏自动换行；不改变其他表格工具栏。成员展示统一取当前负责人 + 启用的有效加入成员，按账号去重并标识负责人；不回填加入关系，推荐偏好保持自主加入语义。列表、详情、成员分页、管理台共用 `membership_summaries`。

无迁移/依赖/开关变更。23 项隔离 PostgreSQL/Redis 集成测试（含 4 项新增角色去重/变更/权限/统计用例）、mypy 121、修改范围 Ruff，前端 TS/build/5 单测/lint 通过（仅 Common.tsx 既有 warning）。浏览器真实登录、加入/退出及 1440/2048/390 三宽度验证：24px 间距、零横向溢出、负责人加入/退出人数不重复。功能提交 `20a2118` 已推 main，内网已部署 `20261027-roster-spacing`，只更新 API/前端（其他 6 个服务容器 ID 保持）。8 服务健康、0 重启；12 个进行中方向的 API 人数/完整名单均验证包含负责人一次。26 账号、0 条加入关系、13 个方向的统计相关字段与 80 个旧文件哈希保持；394 个源文件与清单一致，数据库 head 仍 `6036d5523a3c`。发布证据与独立回滚脚本见仓外 `artifacts/release-20261027-roster-spacing/`。

## 2026-10-27 主题知识库与方向综合推荐（已合并并部署内网）

在已合并的管理台学术画像基线上，合入 `0355cd7` 原型并完成本轮两份 PRD 的用户确认增量。通用主题知识库支持 web/academic/hybrid 的报告绑定、版本化多类型资料、真实 PDF / Markdown 下载、报告权限下的原证据问答；旧报告显式建库。方向成员支持自主多选加入/退出与名单；名称/简介/已有资料提炼画像，自动生效、负责人修正保留；论文与资讯独立 P/L 打分、OR 资格、双命中优先，发送前重查退出/版本/排除。

新迁移 `6036d5523a3c`（前置原型 `a9e1c3d5f7b2`），增加成员/画像/知识库资源版本/答案/导入批次和依据列，不迁走旧方向资料。四个新开关默认 false：`LAB_MEMBERSHIPS_ENABLED`、`LAB_RECOMMENDATIONS_ENABLED`、`TOPIC_KNOWLEDGE_ENABLED`、`ACADEMIC_RESEARCH_ENABLED`。Compose 新增 `celery_knowledge_worker`、共享 `topic_knowledge_uploads` 与 fetch 网络。运行说明见 `docs/topic-knowledge.zh.md`、`docs/lab-directions.zh.md`；发布与回滚脚本在仓外 `artifacts/release-20261027-topic-lab/`。

本地已通过 28 项专项业务/隔离 PostgreSQL/Redis 验证、mypy 121 模块、修改范围 Ruff、前端构建/5 单测/lint（1 条既有 warning），迁移从 `f1a2b3c4d5e6` 升降再升级且 52 张旧表 20 条样本记录保持一致。浏览器覆盖多方向加入/退出、真实中文 PDF 预览下载、选定自拟笔记的真实模型回答与引用位置、自动画像/负责人修正及移动端。完整后端回归 **734 passed**（含真实隔离 PostgreSQL/Redis，421.25 秒）；生产镜像登录、资料列表、中文 PDF 预览/下载及新增命名卷 appuser 写入验收通过。未做飞书试发；未接入自动 CNKI，系统性学术覆盖与教师质量验收仍待试点。

内网发布 **`20261027-topic-lab`**（功能提交 `2484e4b`，已推 `origin/main`）：8 服务 healthy、0 重启，调度/监听恢复，四开关开启。迁移前后 52 张旧表既有列值哈希一致、80 个旧上传文件 SHA256 一致；保留 26 账号、47 画像、2950 论文、13 方向、84 资料/76 文件记录。393 个服务器源文件与发布清单一致；带权限的主题/方向接口及知识库卷实际写入通过。既有端口、密钥、Firecrawl/search 网络与其他设置保留。首次目录画像有界自动构建中，新增加入不会立刻触发推送。详情与回滚见仓外 `artifacts/release-20261027-topic-lab/deployment-verification.md`。

首次发布后发现多资料画像的 1800 token 输出被截断，已以 `ccd05d9` 修补为 3500 并约束字段长度；针对性 25 项测试、Ruff/mypy、镜像 162 个源文件核对通过，已部署 **`20261027-topic-lab-1`**（前端沿用同内容原镜像，无迁移）。5 个失败方向只重置派生状态后重试，资料与人工修正保留；复核时 8 个活动方向已 ready、6 个含真实资料来源映射、其余后台排队，失败数为 0。最终 8 服务 healthy、0 重启，393 个服务器源文件核对通过；本轮功能运行提交为 `ccd05d9`，后续 main 文档提交只记录发布结果。补丁/回滚见仓外 `artifacts/release-20261027-topic-lab-1/`。

## 2026-10-27 管理台学术画像合并

功能提交 `72afbb4`（`feat/admin-academic-profile`）已快进合入 `main`。成员列表新增「学术画像」状态列（已确认 vN / 生成中 / 生成失败 / 草稿 / 未提交 / 未绑定账号）；成员详情新增「学术画像（只读）」页签，展示生效版本、确认时间、方向说明、排除词、代表论文、草稿和最近生成任务/失败原因。

后端入口为 `GET /api/admin/members/{member_id}/academic-profile` 与 `app/services/direction_admin_view.py`，按绑定账号只读聚合既有方向、版本、任务和论文引用表；列表批量查询，不回写旧 `research_direction`。**无新迁移、无依赖或配置变更，Alembic head 仍为 `f1a2b3c4d5e6`**。

本轮复核：后端全量非集成 **594 passed**（102 项集成用例排除，含本功能 10 项）、修改范围 Ruff、mypy 112 模块；前端 5 单测、生产构建和 lint（0 error，1 条已有警告）通过。前端 `pnpm` 在本机无法找到已安装的 `vitest`，本轮使用同一 `node_modules` 内的 CLI 直接执行等价脚本，未改依赖或锁文件。

后端常规全量运行因可选缓存 `localhost:6379` 不可达而长时间等待，停止后在临时 pytest 进程内将 `app.core.redis._pool(False/True).connection_kwargs` 的连接/读写超时设为 0.1 秒、`retry=Retry(NoBackoff(), 0)` 再复核；不修改应用配置或源码。PostgreSQL/Redis 集成及浏览器验收本轮未重跑。

学术综述与问答知识库 `0355cd7` 保留在 `feat/academic-research`，本次未合入。内网仍运行 `20261023-lab-names-upload`；本次只做 Git 合并，未部署。

## 2026-10-23 姓名口径补齐、取消投稿配额、多文件上传

代码提交 `4430c9c`（已推 `origin/main`），三件事，**无迁移、无新配置、不改 compose**（head 仍 `f1a2b3c4d5e6`，`migrate` no-op）：

1. **姓名解析统一到 5 个残留读点**。`app/services/member_names.py` 新增 `resolve_display_names` / `resolve_account_names`（口径：管理员显示姓名 > 同 open_id 飞书同步名 > 学号；只有存值为空的 open_id 触发档案查询，整批一条 SELECT）。改走它的有：登录响应 `member_auth._issue_session`（10-22 只补了 `/me`）、方向负责人与创建者 `lab_directions.serialize_direction/_account_item`（新增必填 `names` 关键字参数）、方向事件 `actor_name`、资料贡献人 `lab_materials.serialize_material`（新增可选 `names`，仅列表批量点传入）、主题查找作者 `services/topics.actor_name`。前端负责人下拉补 `member_name` 兜底。**因此 `display_name` 为 NULL 的存量账号不需要数据迁移就显示真名，并继续跟随飞书改名**；管理台列表仍返回裸 `display_name` + `member_name` 两列，那是有意的。
2. **取消每人每日投稿配额**：删 `lab_daily_material_limit` 配置、`_ensure_daily_quota` 与 4 个调用点、`_limits()` 的 `daily_material_limit`、`.env.example` 与 `docs/lab-directions.zh.md` 对应行、`types.ts` 字段。保留 `_ensure_capacity`（每方向 2000 条 + 归档/非活跃拦截）。`Settings` 是 `extra="ignore"`，删字段不会因残留环境变量而启动失败。
3. **添加资料支持一次最多 50 个 PDF**：`MaterialAddModal.tsx` 多选、逐个**串行**上传、「第 i/N 个 · 文件名」进度、失败文件留在列表可重试、同批次重复计为跳过。**API 契约不变（一个文件一个请求）**，因为 `create_upload` 冲突时 `session.rollback()` 会毁掉整批，所以刻意不做后端批量端点。

验证：后端全量非集成 `584 passed`（新增 16：`tests/test_member_names.py` 9 项、lab 序列化 5 项、登录姓名 2 项）、mypy 111 模块、Ruff 改动面干净；前端 build/lint（0 error）/5 单测。本机一次性 PostgreSQL+Redis 上真实 HTTP：登录响应与 `/me` 都返回真名、同一组员一天连传 22 个全部 201 零 429；浏览器实操覆盖 4 文件一批（3×201 + 1×422 失败列表 + 重试只剩 1/1 + 批次内重复计为跳过）。

内网部署 `20261023-lab-names-upload`：7 服务 healthy、0 重启，迁移未变，升级前后 8 张表逐条一致（25 账号 / 47 画像 / 1743 推荐 / 2784 论文 / 10 方向 / 52 资料 / 47 文件 / 89 事件）。只读核对：25 个启用账号中 3 个取管理员显示姓名、22 个取飞书同步名、**0 个仍只有学号**；方向负责人/创建者 18 个真名 0 个学号，事件 27 个真名 0 个学号。**停机窗口约 5–6 分钟，期间 `analyze_personalized_paper`（持续入库）暂停并在重启后自动续跑，无任务丢失**——但部署前的空闲核查漏看了 worker 内已在跑的异步任务（只看队列长度与 HTTP 活动会误判），下次要加 `inspect active()` 与实时日志。真实组员观感、50 个满批耗时、中途关窗、`core` 队列被满批挤占仍待观察。详见仓外 `artifacts/release-20261023-lab-names-upload/deployment-verification.md`。

## 2026-10-22 门户姓名口径

组员门户右上角此前只显示学号：`/api/member/auth/me` 只返回 `member_accounts.display_name`，而管理台「组员账号」姓名列是 `display_name || 飞书同步名`；批量创建又只提交学号/密码/open_id，姓名列仅用于反查绑定人，因此批量建的账号 `display_name` 全为空。现改为 `me()` 按「管理员显示姓名 > 同 open_id 飞书画像姓名 > 学号」解析（复用 `services/member_names.resolve_member_names`），批量创建把姓名列写入 `display_name`。无新迁移、无新配置、compose 不变，只影响 `api` 与 `frontend`。

验证：后端 `test_member_auth`/`test_admin_member_accounts`/`test_member_portal` 40 项（含 4 个新用例：管理员名优先且不触发兜底查询、回退飞书名、两者皆空返回 null、批量写入 display_name）、方向相关 31 项、全量非集成 `568 passed`；`alembic check` 无新迁移；mypy 111 模块、Ruff、前端构建与 lint 通过。ego-browser 本机实测三种口径与「管理台改名后门户刷新同步」「清空后回退飞书名」全部正确。

已提交（`758f48b` 代码 + `e9ee01b` 文档）并推送 `origin/main`，内网部署 `20261022-portal-name`：7 服务 healthy、0 重启，迁移未变，升级前后账号/画像/推荐/论文/四张 lab 表逐条一致。只读核对显示 22 个启用账号中 1 个取管理员显示姓名、21 个取飞书同步名、**0 个仍只有学号**，接口返回值与进程内解析一致。部署中断点及判断见仓外 `artifacts/release-20261022-portal-name/deployment-verification.md`：`celery_llm_worker` 等四个容器的 `LAB_URL_FETCH_MODE` 由 `direct` 收敛为 `auto`，是 10-20 切换脚本只重建了 `api`/`celery_worker` 留下的漂移，override 本身未改。

## 2026-10-20 课题组方向与学术资料库（本地实现）

分支 `feat/lab-directions`（从 `main` @ `25d9a95` 开出）已本地验收、合并推送，并已部署实验室内网 `20261020-lab-directions-2`；同日另以离线镜像导入方式起好内网 Firecrawl 栈，主栈 `api`/`celery_worker` 已切 `LAB_URL_FETCH_MODE=auto`。内网实操又暴露并修掉两处缺陷：前端 nginx 缺 `client_max_body_size`，>1MB 的 PDF 上传被 413 拦下（`8993022`，已热替换 frontend）；链接入库不解析 arXiv/DOI 身份且 AI 越级覆盖规则类型（`70f000f`，已发布 `-2`）。三个提交已推送 `origin/main` @ `c56c065`。新增迁移 `f1a2b3c4d5e6`（在 `c2d5e8f3a4b6` 后）：`lab_directions`、`lab_direction_materials`、`lab_material_files`、`lab_direction_events` 四张表。与个人研究方向完全独立，推荐链路不变。

功能：管理台 `/lab-directions` 与门户 `/portal/lab-directions`；成员提交方向（待审批）、管理员审批并指派博士负责人、归档/恢复/删除；四类入库（PDF 上传、公网链接抓取、手动录入、论文库导入），入库时显式选择资料类型，未选择时按“用户选择 > URL/HTML/PDF 规则 > AI 判断 > 默认”自动判断并记录类型来源；链接抓取支持 `LAB_URL_FETCH_MODE=direct|firecrawl|auto`，默认直接抓取，`auto` 在直接抓取失败或正文过短时回退到内网 Firecrawl；AI 元数据/中文摘要/标签（失败不阻塞入库）；方向内多键去重；鉴权下载；事件与管理员审计。开关 `LAB_DIRECTIONS_ENABLED` 默认 `false`，Compose 新增命名卷 `lab_direction_uploads` 与网络 `research-radar-fetch`；Firecrawl 独立 compose 见 `deploy/firecrawl/`。

验证：后端全量非集成 `564 passed`；方向与抓取单元 69 项、PostgreSQL 集成 21 项；迁移 `upgrade head`、`alembic check`、降级再升级通过；前端构建与 lint 通过（仅原有 Common.tsx 警告）；本地 HTTP 冒烟覆盖登录、审批、投稿、去重、上传/下载、归档恢复；浏览器覆盖门户提交→管理员审批→详情页添加资料、PDF 选择“报告”类型、手动链接自动判断为“博客”；Firecrawl 自部署完成 readiness、`/v2/scrape`、真实博客链接入库（`fetch_provider=firecrawl`、兜底原因与正文摘录、AI 摘要）与展开行展示验证。对抗性审查修复了软删后重复入库唯一约束、成员详情泄露管理员事件、负责人无法编辑进行中方向、AI 覆盖人工摘要/标签、URL citation 元数据缺失及 AI 队列不可用后无法重试等问题；另外区分了“URL 形状不安全”和“公网域名在本地解析到内网”，后者允许 Firecrawl 兜底，字面内网地址仍永不外发。内网实操已验证：arXiv 链接直接抓取 + AI 摘要、2.2MB PDF 上传与逐字节一致下载、跨来源去重命中、论文库导入（类型来源「论文库」、AI 跳过）、成员详情不含事件轨迹、成员 cookie 访问管理端 401。组员门户页面点击与归档/删除流程由用户验收；真实模型质量与飞书通知仍未验收。运行说明见 `docs/lab-directions.zh.md`、`deploy/firecrawl/README.zh.md`。

## 2026-10-18 研究方向整改与内网上线

用户已授权发布，实验室主系统已更新 `20261018-directions`：7 个应用服务 healthy、0 重启，调度/监听恢复；迁移 head `c2d5e8f3a4b6`。两个方向开关启用，代表论文下限 0，门户 `部署实例的 /portal/profile`（管理台 `/members` 为成员画像页）。升级前后 22 个账号、47 份旧画像完整记录一致，1631 条推荐、2561 篇论文保留；既有凭据和端口保持。服务器 `~/research-radar-deployments/20261018-directions/` 保存备份和回滚脚本，不自动恢复数据库。真实模型质量、推荐效果和学生试点待验收。详见仓外 `artifacts/release-20261018-directions/deployment-verification.md`。

同日用户确认流程调整：允许名称和描述直接“确认方向”，AI 整理和代表论文选填；基础信息与 AI 说明同页编辑，固定三按钮（保存草稿 / AI 整理说明 / 确认方向），取消三步确认。默认 `RD_CONFIRM_MIN_PAPERS=0`，无新迁移；复用后台结构化版本，已有草稿、论文、历史与推荐继续保留。最新规则优先于早期 PRD 的两篇论文门槛，详见仓外《研究方向确认流程简化PRD.md》。

**2026-10-20：研究方向整改已提交并快进合并 `main`**（分支 `feat/research-directions` 保留）。合并前的快速验证：后端方向相关 57 项、修改范围 Ruff、mypy 101 模块通过；前端 5 单测、生产构建、lint（0 error，1 条原有警告）通过。方向集成测试依赖本地 PostgreSQL/Redis，本轮未重跑，沿用 10-18 记录（22 项方向 PostgreSQL 集成、38 项浏览器回归）。新增迁移 `c2d5e8f3a4b6`（在 `b1c4d7e2f3a5` 后，为成员推荐增加不可变方向依据 JSONB 快照）。门户改为“我的研究方向 / 推荐偏好”两个页签，生效画像从按钮展开；旧 URL、旧画像、旧推荐与开关关闭路径保留。修复过期候选发布、重复论文、草稿种子提前生效、发送前排除、迟到任务覆盖与未保存离开保护等问题。运行方法及自动化边界见 `docs/research-directions.zh.md`。本机与内网旧库均已备份后增量升级并核对记录数、账号完整性。真实模型/外部材料/飞书投递和 3～5 人试点仍待验收，不能把适配器隔离 E2E 写成真实外部服务验收。

## 2026-10-14 质量升级与主系统发布

本轮开发基线为 `3586ecb`；质量升级、回归测试与发布说明随本次功能提交纳入 `feature/aihot-hot-ranking`。服务器发布包按逐文件SHA256记录，不将开发基线当作功能提交。主题证据用途、任务结构、维度均衡、生成后审阅/最多一次修订、页面提示及否定格式处理已按用户授权发布到实验室主系统 `20261014-quality-1`。无新增迁移，运行配置/密钥/端口保持，7应用服务healthy、0重启。530后端全量（含真实隔离PostgreSQL/Redis）、前端构建/5单测/28页面E2E及生产镜像实际登录和桌面/移动报告展示通过；格式补丁14项、修改范围Ruff与mypy91模块通过。首轮真实普通调研被“无需时间轴”误判拦截；修补后的正常接口重试已完成（两节、10条可引用资料、模型审阅通过、0投递）。该样本以二手资料为主，不代表全主题学术质量或长期稳定性验收通过。完整结果看仓外《项目状态与演进路线.md》和 `artifacts/release-20261014-quality-1/deployment-verification.md`。

下面10月12日状态仅作为历史已部署版本背景；发布目录有回滚脚本、旧镜像、源码、数据库与Redis备份。不得下载/公开含生产凭据的回滚环境文件。

## 2026-10-12 状态快照

本地 `main` @ `a32b0b7`；当前分支 `feature/aihot-hot-ranking` @ `8bddeb0`，未合并 main、未 push。腾讯 WSA 接入已提交，工作区无功能改动（仅 `backend/pyproject.toml` 行尾差异）。

当前分支已提交迁移 `a8c3e1f4b2d9`（AIHOT、来源通知、事件去重、付费日预算和热点榜），主题迁移也已提交。腾讯接入与后续的消耗统计 / Markdown 渲染复用既有表、没有新迁移。2026-10-12 用户已购资源包并授权替换来源，做过一次真实认证联通（9 条记录）与一次组内调研（8 次调用）；发布包在仓外 `artifacts/release-20261012-{tencent,usage}/`，均已部署到既有部署实例。报告质量、引用与扣费仍未验收；AIHOT 数据只供本课题组内部使用，不公开镜像或转售。160 条人工质量样本尚未齐，不能把质量回归标成已验收。

| 能力 | 关键 migration / 入口 |
|------|----------------------|
| 多论文源 + DOI 索引 | `e5b2c8d4a1f6`；`app/services/sources/` |
| 画像学习 | `f6c3d9e0a2b1`；`profile_learning.py`；日衰减 Beat |
| 卡片反馈闭环 | `a7d4e1f2b3c5`；`feedback.py`；WS `card.action.trigger` |
| 探索推荐 | `b8e5f2a3c4d6`；`exploration.py`；`match_type` + 分配 slot |
| 推送节流 | `c9f6a3b4d5e7`；`rate_limiter.py` / `night_queue.py`；**无成员暂停** |
| 导师看板 | `d1a7b4c5e6f8`；`supervisor.py`；管理台 `/supervisor`；周报统计上一完整自然周 |
| LLM 排队保护 | `f8a1b2c3d4e5`；`llm_concurrency.RedisSemaphore`；持有键自愈重数 |
| 效果告警通道 | `f8a1b2c3d4e5`；`alerting.py`；Beat 每 10 分钟 `check_digest_alerts` |
| 周报卡片自动推 | `weekly_report_card.py`；Beat 周一 9:00 `push_weekly_reports` |
| 模型降级预案 | `2f04aa08d77a`；`llm_fallback.py` / `llm_service.py`；Beat 每 5 分钟 `recover_primary_model` |
| 组员门户与账号 | `a9c4e7f2d1b3`；`member_auth.py` / `member_portal.py`；前端 `/portal/*`；账号可粘贴名单批量创建 |
| 私信推送模式 | 群 `push_config.push_mode`；`pipeline.py` DM 分发，失败回退群卡 |
| 私聊命令 | `message_handler.py`：open_id 反查画像、多群同步、个人推荐；`@全体` 不触发机器人 |
| 持续入库 + 白天即时推 | `d4b8e2f1a0c9`；`dispatch_continuous_ingest` / `route_realtime`；群 `realtime_enabled=false` 时只走每日 digest |
| 论文点评 | `a3f9c7d2e8b5`；`process_comment`；管理台 `/comments`、门户 `/portal/comments`；周报含点评区 |
| 资讯摘要 | `b7e4c1a9d2f0` → `c8f2a1b0d3e4` → `d0e5a1b2c3f4`；`news_pipeline.py`；官方 RSS；门户偏好；SSRF 防护 |

`main` 上的管理台侧栏：总览、飞书群、成员画像、组员账号、论文库、资讯源、匹配、成员推荐、反馈、历史点评、导师看板、告警、推送、任务、命令、审计、系统。主题查找与腾讯接入均已提交。

飞书控制台需订阅：`im.message.receive_v1`、`card.action.trigger`（长连接），改权限后要发布应用版本。私信模式额外要求应用对目标成员可见（飞书后台可用范围）。

所有 9 个服务（postgres / redis / api / celery_worker / celery_llm_worker / celery_beat / feishu_worker）均有 Docker healthcheck，进程崩溃后自动重启（`unless-stopped`）。主题查找使用 `celery_topic_worker`；腾讯默认模式无需 SearXNG，配置见 `docs/tencent-search.zh.md`。SearXNG 仅作显式 `free` 回滚，尚未通过长期来源验收。
Docker 改源码后必须 `--build`；新环境 `alembic upgrade head`（compose 的 `migrate` 服务会做）。

飞书控制台需订阅：`im.message.receive_v1`、`card.action.trigger`（长连接），改权限后要发布应用版本。私信模式额外要求应用对目标成员可见（飞书后台可用范围）。

所有 9 个服务（postgres / redis / api / celery_worker / celery_llm_worker / celery_beat / feishu_worker）均有 Docker healthcheck，进程崩溃后自动重启（`unless-stopped`）。
Docker 改源码后必须 `--build`；新环境 `alembic upgrade head`（compose 的 `migrate` 服务会做）。

## 代码结构

```text
research-radar/
  backend/
    app/api/               FastAPI；admin_auth / admin_jobs / admin_management / admin_supervisor /
                           admin_member_accounts / admin_alerts / member_auth / member_portal
    app/core/              配置、日志、Redis 连接池
    app/db/                模型、会话
    app/schemas/           API / LLM 结构
    app/services/
      pipeline.py          发现 → 分析 → 分配 → 推送总编排
      recommendations.py   成员日配额分配（含 explore slot）
      exploration.py       探索规则与分池
      profile_learning.py  分层画像、事件、衰减
      feedback.py          卡片反馈落库 + 画像钩子
      rate_limiter.py      群级滑动窗口频控
      night_queue.py       夜间静默判断与延后队列
      supervisor.py        导师看板聚合
      alerting.py          效果告警（覆盖率/LLM 失败率）
      llm_concurrency.py   Redis 分布式信号量
      llm_fallback.py      Redis 模型降级状态管理
      llm_service.py       LLM 调用 + 排队保护注入 + 降级路由
      weekly_report_card.py 周报卡片构建
      news_pipeline.py     官方 RSS 资讯摘要（与论文 digest 分开）
      lab_directions.py    课题组方向生命周期/审批/权限（本地分支）
      lab_materials.py     共享资料、去重与文件存储（本地分支）
      lab_ingestion.py     PDF/链接/论文库入库（本地分支）
      lab_enrichment.py    AI 摘要与标签（本地分支）
      sources/             S2 / PubMed / Crossref
      cards.py / commands.py / feishu_service.py / ...
      topic_*.py           主题查找与腾讯 WSA 适配均已提交，待真实报告验收
    app/workers/           飞书长连接、Celery app / tasks / Beat
    app/api/routes/        含 admin_alerts.py（告警列表/测试通道）
    scripts/               healthcheck.py（Docker 进程存活探测，零依赖）
    alembic/               迁移（head 见状态快照）
    tests/
  frontend/
    src/pages/             含 FeedbackPage、SupervisorPage、AlertsPage、MatchesPage、AccountsPage、
                           NewsFeedsPage、CommentsPage、
                           Portal*（登录/总览/论文/资讯/点评/画像）等
                           TopicsPage 已随主题查找提交
    src/components/        Shell 导航与共用组件（含 AlertOutlined 路由）
    src/api.ts             Cookie session + CSRF
    tests/e2e/
  docker-compose.yml
  README.md
  docs/superpowers/plans/  功能实现计划副本
```

仓库外层 `research-radar-all/` 下的规格 Markdown（探索推荐、推送节流、导师视角等）是规划材料，**不在**本 Git 仓库内。除非用户明确要求，不要把它们搬进 `research-radar/`。

## 核心数据流

1. **命令**：`feishu_worker` 收 `im.message.receive_v1` → `MessageHandler` 按 `message_id` 去重 → 画像命令同步写库；搜索/今日推荐/立即测试创建 `JobRun` 并投 Celery。
2. **发现**：`PipelineService` 按群画像选 arXiv 分类；日常优先 RSS + 初筛，失败回退 Search；可叠加多源（S2/PubMed 等）与 DOI 去重。
3. **分析阶段**的 LLM 摘要与成员 `PaperMatch` 保存独立原始相关分、上下文指纹、策略版本及排序加成。自动评审先通过 `has_relevant_member`，原始分达标后关注来源参与排序。
4. **分配阶段**由 `allocate_member_recommendations` 逐成员复核当前有效个人／方向证据，原始分至少 65，按双命中与质量排序选至多三篇。每次发送前独立复核原始分，原始证据缺失或过期的待发候选接入既有持续分析队列。
5. **推送**：`push()` 非 `force` 时先夜间静默（入 `night_queue`，只存 job_id）再群频控（Redis，默认间隔来自 `push_config.min_interval_minutes`）；通过后发卡片。Beat 每分钟 `process_night_queue`；超限 `retry_push`。
6. **反馈**：卡片按钮 → `card.action.trigger` → `handle_feedback` 快写 → Celery `process_feedback` → `record_feedback_event` + `update_inferred`（注意 SessionLocal `autoflush=False` 时先 flush 再重算）。
7. **画像上下文**：匹配前 `to_member_context` 合并 explicit/inferred 关键词；排除 negative。
8. **调度**：Beat 每分钟按群 `timezone` + `push_time` 提前 30 分钟 prepare、到点 push；另有 stuck 调和、日画像衰减、夜间队列。  
9. **持续入库 + 白天即时推（阶段 4）**：`dispatch_continuous_ingest` 按 `INGEST_INTERVAL_MINUTES` 触发 `continuous_ingest` job；只分析新文；白天 `route_realtime`（precise≥80）短卡 @ 命中成员；群 `push_config.realtime_enabled` 为 false 时跳过即时推。`MemberRecommendation.channel`/`PushLog.channel` 区分 `realtime`/`digest`；已 pushed 不进该成员早间 digest 槽；夜间 realtime 直接 skip。
10. **导师看板**：管理端按 `chat_id` 读聚合 API；Beat 周一 9:00 自动生成周报+飞书卡片推送到群；管理台可查历史。周报含论文点评区。
11. **LLM 排队保护**：`RedisSemaphore`（Lua acquire/release + holder TTL）控制并发上限；超时抛 `SemaphoreAcquireTimeout` 并计入 `llm_failures`。
12. **告警通道**：`AlertService` 每 10 分钟检查；覆盖率掉底→warning；LLM 失败率飙升→critical；飞书消息通知（best-effort）。
13. **模型降级**：`LlmService._call_api` 中 primary 全部重试失败后通过 Redis 计数器累计，达 `fallback_threshold`（默认 4）后切到 fallback client 重试一次；`recover_primary_model` Beat 每 5 分钟探测 primary 一次，成功自动切回；切换时写 `model_downgrade`/`model_recovery` 告警。
14. **组员门户**：管理台「账号」预分配 `member_accounts`（学号 + 初始密码，绑定飞书 open_id）；支持粘贴名单批量创建；`/portal/login` JWT Cookie + CSRF；门户聚合本人跨群推荐、反馈、资讯、点评与画像编辑。
15. **私信模式**：群配置投递模式为私信时，digest/realtime 按成员逐人 DM 个人卡片（无 @），发送失败回退群内卡片；周报与告警仍发群。资讯推送用独立的 `news_push_mode`。
16. **私聊命令**：成员私聊机器人可直接使用画像/搜索类命令（除「立即测试」），按 open_id 反查并同步其所在各群画像。群内 `@全体` 不触发机器人。
17. **论文点评**：成员在门户对论文写点评；`process_comment` 做情感提取；周报与管理台 `/comments`、门户 `/portal/comments` 聚合历史。
18. **资讯摘要**：`dispatch_news_ingest` / `run_news_digest` 拉取已启用的官方 RSS，按成员偏好匹配后单独发资讯卡，不占论文日配额。抓取要过 SSRF 防护。
19. **主题查找**：默认 `tencent` 使用服务 API KEY / HTTP Bearer 调用 SearchPro，免费 Crossref/arXiv 补充论文；按维度分配请求，复用持久化 provider 调用预算，保留相关性质量门。腾讯服务API KEY已填入并实测，主系统已发布；当前验证情况以顶部与外层状态文档为准。`gptr` / `free` / `legacy` 保留为显式旧模式，不能自动付费回退。

改唯一约束、级联、任务状态或 `match_type` 语义时必须补迁移与测试。

## 技术栈与约束

- 后端：Python 3.11、FastAPI、SQLAlchemy 2、PostgreSQL 16、Redis 7、Celery 5、Alembic、Pydantic、OpenAI SDK、飞书 `lark-oapi`。业务代码默认 **sync**（含 Redis / Celery 任务）。
- 前端：React 19、TypeScript、Vite、Ant Design、TanStack Query、ECharts、React Router。
- 依赖锁定：`uv.lock`、`pnpm-lock.yaml`。不要引入第二套包管理。
- 后端 Ruff 行宽 100、mypy 严格；前端 TS strict。
- 鉴权：`ADMIN_API_TOKEN` Bearer 或管理台 JWT Cookie；写请求保留 CSRF。
- `backend/.env` 已忽略；禁止输出、提交、硬编码其中密钥。

## 自部署文档

其他老师/课题组独立部署见仓库内 **`docs/self-deploy.zh.md`**（装完自检 `docs/checklist.zh.md`，方向配置示例 `docs/examples/`）。  
产品模型：**一部署 = 一课题组**；部署内多飞书方向群 + 成员细方向。

## 常用工作流

仓库根目录全栈：

```powershell
docker compose --env-file backend/.env up --build -d
docker compose --env-file backend/.env ps -a
docker compose --env-file backend/.env logs -f api feishu_worker celery_worker celery_llm_worker celery_beat
```

后端本地（`backend/`）：

```powershell
# 按本机环境激活 venv/conda 后
uv sync --active
uv run --active uvicorn app.main:app --reload
uv run --active pytest
```

前端本地（`frontend/`）：

```powershell
pnpm install --frozen-lockfile
pnpm dev
```

不要同时跑本地和 Docker 的 `feishu_worker`。容器内代码不挂载热更新，改后必须 rebuild。

## 验证要求

按改动范围跑最小相关测试；合 main 前尽量全量。

```powershell
# backend/
uv run --active pytest
# 或 .venv\Scripts\python.exe -m pytest
uv run --active ruff check .
uv run --active mypy app
uv run --active alembic upgrade head
uv run --active alembic check

# frontend/
pnpm test
pnpm build
pnpm lint
```

Integration / e2e 需要已迁移库与（e2e）已启动前端 `http://127.0.0.1:3000`；勿把真实密码写进测试。

## 修改原则

- 边界：路由 HTTP 契约、service 业务、worker 异步、model 持久化。
- 动推荐链路时同时检查：候选源、LLM 结构、事务/flush、进度、重试、空结果、去重、频控/静默、`force` 重推。
- 外部服务单元测试必须 mock；仅手工验收可打真实飞书/arXiv/模型。
- 结构变更只加新 Alembic revision，不改写已应用迁移。
- 管理台删除保留确认 + 审计；不在 UI 暴露密钥或容器控制。
- 用户文案中文，标识符/日志英文。
- 只改任务所需文件；破坏性 Git 须用户确认。
- **Commit 格式**采用工作区约定的英文 `emoji type: description`，例如 `✨ feat: add personalized recommendations`。type 常用 feat/fix/docs/chore 等。

## 当前优先事项

阶段 1–4 主线已在 `main`（方向配置、跨群导师视图、自部署文档、持续入库+白天即时推）。2026-09-06 又合入点评、资讯摘要和群级即时推开关。接下来：

1. **主题查找**：腾讯 WSA 接入与消耗统计 / AI 回答 Markdown 渲染均已提交（`8bddeb0`、`f65d7ed`）并部署到既有部署实例（主题查找 `tencent`，管理台列表有「消耗」列与今日/累计汇总，7 个服务 healthy、0 重启）；下一步是新建真实调研，验证报告质量、引用准确性与腾讯控制台扣费。回滚用发布目录内 `python3 deploy_remote.py rollback`。见仓外《项目状态与演进路线》第二节与 §2.1、`docs/tencent-search.zh.md`。
2. **真机验收**：两群 + 白天高分 / 跨夜 / 早间清单（见仓外《后续更新计划》§6）。
3. **推荐质量回归集**（《后续更新计划》阶段 5.1）。
4. **工程债**：调度补跑与 Chord 部分失败的更深集成测试；前端 >500 kB chunk 拆分。
5. **课题组方向与资料库**：内网已升级到 `20261109-paper-review`（迁移 `c3d5e7f9a1b2`），方向页 tab 默认「全部」，成员画像与群订阅统一；Firecrawl 栈继续跑 `auto`，组员门户与越权检查已通过（非负责人成员的归档/编辑/删除均 403 且数据未变）。发布与回滚记录见仓外 `artifacts/release-20261109-paper-review/`，历史方向发布记录保留在 `artifacts/release-20261020-lab-directions*/` 与 `artifacts/release-20261023-lab-names-upload/`。
6. 保持小范围、可回滚提交；合 main 后更新本节状态快照中的 commit / head。
