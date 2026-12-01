# AIHOT 真实验证记录：2026-09-29

> 本文保留 9 月 29 日的历史验证状态。9 月 30 日已修复默认采集网络、启用仅采集调度，并完成真实热点私发；最新结果见 [热点修复验收](hot-fix-validation.zh.md)，运行说明见 [热点采集与空榜排查](hot-collection.zh.md)。

用户授权真实 AIHOT、现有模型及飞书调用，仅向指定验收账号 绑定的飞书用户私发，最多三张卡片。本轮实际发送 **两张**，均取得飞书消息 ID；没有向群或其他成员发送，没有调用 Tavily。回执证明平台接受消息，不表示用户已经阅读。

## F1–F7 实测

| 功能 | 实现入口与真实检查 | 结果、限制 |
|---|---|---|
| F1 资讯 | `NewsRssService.fetch_feed_result`、`NewsPipelineService._upsert_item/_prepare_direct/push`；真实 RSS 返回 50 条，近期入库 32 条；北京时间昨日 13 条经真实模型摘要和评分，按现有 Top-N 选出 8 条 | 私信成功，门户 `/api/member/news` 200。仅构造目标成员的准备任务，没有改群推送设置或其他成员订阅。负向预筛和 `NEWS_MAX_ITEMS` 保留 |
| F2 主题来源 | `collect_aihot_topic_sources` → `topic_tasks.run_topic`；真实请求 items、hot-topics、最多三个 stories | 修复上游 `links.story` 使用 `aihot.virxact.com/story/{id}` 导致事件被跳过的问题。仅提取合法 ID，HTTP 始终请求 `https://aihot.news/api/v1/stories/{id}`，没有访问事件 HTML 或微信公众号 |
| F3 双评分 | `LlmService.score_topic_sources` 两次真实模型调用、报告生成、真实追问 | `qwen3.8-27b-fp8` 对五条候选两轮评分，接受四条、拒绝一条。初次格式错误时全部 `citable=false`，没有发送失败报告；修复明确 JSON 对象结构后重跑成功。正文和追问引用均属于接受集合 |
| F4 事件去重 | 资讯、主题、热点准备均使用 `group_with_llm`；本轮明确事实抽取/成对判定的 JSON 输出结构 | 真实模型和数据库路径已运行；事件详情返回本账号可见的一条报道。该小样本不构成人工语义误合并率或召回率验收 |
| F5 质量回归 | 已有评测工具及模拟回归；本轮进行了真实模型功能调用 | **原始 F5 未完成**：没有 160 条人工标注/复核数据，也没有正式留出集指标。用户已取消人工数据作为本次交付阻塞项；未伪造数据，未改 PRD |
| F6 费用 | 已部署预算接口真实读取 | HTTP 200；limit、reserved、settled、unknown、request_count 全部为 0。正预算并发路径沿用此前隔离 PostgreSQL 验证，本轮不真实调用 Tavily |
| F7 热点 | `prepare_observations`、`record_checkpoints`、`build_hot_ranking`；真实 PostgreSQL 落 32 条观察、8 个检查点、775 条小时记录；门户榜单/详情 HTTP 200 | 当前没有达到两个独立发布来源的事件，榜单为空，非榜单事件预览 409，第三张卡片未发送。详情的 25 个历史点均为 null，没有补造历史。**真实热点成功投递和持续历史趋势尚未验证**；此前合成集成测试通过不能替代该结果 |

## 飞书回执与门户

- 资讯任务已取得飞书消息回执。
- 主题报告已取得飞书消息回执。
- 重复执行该主题发送任务，新增发送次数为 0。
- 真实追问已完成；只引用通过双评分的来源 1、2、3、4。
- 使用目标账号的临时内存会话验证真实门户，没有修改密码或导出登录凭据。`/portal/news`、`/portal/topics`、`/portal/hot` 实际浏览器打开成功，无 JavaScript 异常，无 API mock。

## 仍存在的运行限制

容器默认 DNS 受本机代理 Fake-IP 影响，把 `aihot.news` 解析为非公网地址，现有 SSRF 校验已拒绝。本轮通过 Cloudflare、Google 的 DNS-over-HTTPS 交叉核对公网解析，只在验证进程中修正该域名解析。TLS、公网地址和重定向安全校验保持启用。

**默认运行网络问题未修复**：新的普通采集/主题任务仍可能被 Fake-IP 拦截，不能据此宣称无人值守运行已经全部通过。需让本机代理对 `aihot.news` 返回真实 DNS，例如添加该域名的 Fake-IP 排除规则，再验证默认进程。公网 IP 不是持久配置，不能长期硬编码。

当前只对 AIHOT 源进行了真实采集，其他七个可见源尚无成功采集时间；因此热点显示一个健康源、七个落后源。没有为了构造热点而临时新增来源、更改个人订阅或制造多源报道。Beat 与飞书监听器继续保持停止，避免验证期间出现额外收件人或全局推送。

## 代码修复、新镜像与证据

- 修复文件：`backend/app/services/aihot.py`、`backend/app/services/llm_service.py`；补充旧域名 ID 提取、恶意域名/端口/凭据/路径拒绝回归测试 `backend/tests/test_aihot.py`。
- 相关本地 pytest：37 passed；ruff 通过；按后端项目配置执行 mypy，88 个文件通过。
- 最终新镜像内相关 pytest：41 passed、1 skipped。跳过的是需要隔离 PostgreSQL 的 RSS 试抓入库测试；本轮该测试容器仅配置隔离 Redis。此前 PostgreSQL 验收记录仍单独保留，没有把跳过计为通过。
- 后端镜像 `sha256:a7f436a582306ba1305c7525384744f9ba8580e55aaa7c746a4b9f49de9d7fd2`，API 与三个 worker 均已更新且健康；前端沿用当前构建。只读核对 95 个源码文件与工作区一致、迁移 head `a8c3e1f4b2d9`、模块可导入、路由存在、`/ready` 200、预算接口 200。
- 仓外 `.tmp-quality/acceptance/live-account.json` 保存真实请求诊断、模型结果、卡片及回执；`live-image-pytest.xml` 保存新镜像测试结果；`live-portal-{news,topics,hot}.png` 为真实页面截图；`deployment-check.json` 为最后部署核对。
- 没有读取 `backend/.env`，没有提交 Git，没有修改 PRD、Cursor plan 或已有迁移。
