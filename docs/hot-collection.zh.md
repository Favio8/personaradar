# 热点采集与空榜排查

热点榜依据本系统已收集、当前用户可见的资讯计算。近 48 小时内至少有两家可识别的独立发布者报道，事件才会上榜；同一发布者的多篇报道只计一次。六小时历史不足只影响趋势比较，不阻止合格事件立即上榜。

## 仅采集与计算

`SCHEDULER_MODE` 默认 `full`，保持原部署调度行为。需要只持续采集资讯时，在 API、所有 Celery worker 和 Beat 使用一致的 `SCHEDULER_MODE=news_hot_only`，停止 `feishu_worker`。该模式允许：

- 资讯采集：沿用 `INGEST_INTERVAL_MINUTES`，当前开发机为 60 分钟。
- 榜单刷新：`HOT_RANKING_REFRESH_MINUTES`，默认 15 分钟。
- 检查点：每 15 分钟；小时快照：整点；历史清理：每日 03:30。
- 热点计算恢复：每 5 分钟，恢复待处理内容和超时计算。

论文推送、日报、周报、夜间队列、主题恢复、热点投递恢复不在该模式的 Beat 调度中。热点计算恢复和投递恢复是两个独立任务，后者在仅采集模式直接退出。手工确认的热点发送仍然可用。

切换模式之前必须检查 Celery active/reserved/scheduled、broker 队列及待投递回执；不要清空其他用户的队列。模式过滤不会撤回已经投递到 broker 的任务。

本次开发机通过已有容器环境在内存中生成 Compose 覆写并重建容器，没有读取或修改 `backend/.env`。另保存本机专用 `docker-compose.override.yml`，由 `.git/info/exclude` 排除：默认本地 Compose 重建也保留仅采集模式，飞书监听器放在需显式启用的 `manual-feishu` profile 中。覆写不包含密钥、代理或 IP，不复制到服务器；服务器基础 Compose 与 `SCHEDULER_MODE=full` 默认行为不变。检查覆写使用 `docker compose config --no-env-resolution`，未展开服务 env 文件。

## 采集诊断

热点接口兼容性增加 `coverage.diagnostics`：`recent_reports` 是可见订阅近 48 小时入库报道数，`events` 是可用于计算的已整理事件数，`qualified_events` 是满足两来源条件的事件数（筛选前）。`coverage.details` 仅含当前可见来源的状态、最近检查/成功时间及错误分类，不包含内部地址或上游原始错误。

空榜返回 `empty_code` 和中文 `empty_reason`，区分 `processing`、`collection_incomplete`、`filter_empty`、`no_recent_reports`、`insufficient_publishers`。有待整理或采集缺口时优先解释缺口。待整理为零仅表示已入库内容处理完成，不代表采集完整。

正式 `news_ingest` 任务结果含 `feed_results`：每源抓取结果、返回条数、新入库条数、过旧条数、最近成功时间及失败分类。304 更新成功检查时间；单源失败不阻塞其他来源；AIHOT 保留缓存、节流及退避。

## 归并及发布者

语义判定使用 `content-events-v2` 缓存。结构、关系、有限数值置信度和两侧逐字连续引文均合法后才写缓存；缓存命中也再次验证。非法回答最多纠正一次，纠正计入原有调用上限。失败保留独立记录并记录诊断，不降低置信度门槛。

候选由共同实体、标题相似度和版本筛选，每条最多 5 个、整体最多 20 对。明确的同事实判定可接受动作/对象的不同措辞，版本及日期冲突仍不能合并；新进展保持独立事实。重算保留条目身份、引用关系、发送回执和发布者首次观察历史。

`HOT_PUBLISHER_ALIASES_JSON` 同时支持域名与 `account:x:<小写账号>` 键。例如把 `account:x:artificialanlys` 映射到 `domain:artificialanalysis.ai`，就不会把该发布者的 X 账号和官网误算为两家。别名变更后，重算相关近期条目；已有历史沿用较早的首次观察时间，不把别名迁移标为新来源。

## 开发机网络与服务器

本机 Clash Fake-IP 会让公开资讯域名解析到非公网地址，被现有 SSRF 防护正确拒绝。本次仅在本机当前订阅的持久合并配置增加资讯域名 Fake-IP 例外和相应 DNS 策略，原配置备份保留在 Clash 配置目录。没有在 Python 中覆写 DNS、硬编码资讯服务器 IP、关闭 TLS 或放宽 SSRF/重定向校验。

服务器使用正常公网 DNS，不迁移开发机代理、IP 或 Clash 配置。手机卡片链接需在服务器部署时配置手机可访问的 `ADMIN_FRONTEND_URL`；本轮未临时公开本机服务。

自动周期和真实补采结果见仓外 `.tmp-quality/acceptance/hot-runtime-*.json`；每份记录包含任务时间、逐源结果、检查点/小时快照计数及发送回执数量。合成测试数据仅写入独立测试数据库，不用于生产热点或真实发送。
