# 免费主题检索运行说明

## 产品行为

默认 `TOPIC_SEARCH_MODE=free`，不调用 Tavily。SearXNG 的 DuckDuckGo 引擎访问公开搜索端点，无积分扣费 API，但仍受验证码、限流和网络影响。模型生成沿用已有模型配置，不等于模型本身免费。

报告允许部分资料类型缺失；没有可引用内容则失败，不生成空报告。行业报告须经过正文结构与发布机构线索核查；商业目录、论文 PDF 不作为行业报告。资料类型判断仍需通过实测抽样持续校正。

可见范围、评论、回复、AI 追问和发送权限沿用主题查找 PRD。AI 只接收可引用资料；元数据发现记录可展示但不能作为事实证据。旧报告无新增字段时仍可读取。

## 部署配置

默认参数见 `backend/.env.example`。来源请求并发 2；DuckDuckGo 网页和新闻共用 10 秒间隔，Brave 30 秒，Crossref 2 秒，新闻 RSS 10 秒。每份报告最多 4 个检索词、16 次来源请求、24 条去重资料；搜索和正文整理共用 240 秒预算。

在根目录使用：

```sh
docker compose --env-file backend/.env -f docker-compose.yml -f deploy/searxng/compose.app.yml config --quiet
docker compose --env-file backend/.env -f docker-compose.yml -f deploy/searxng/compose.app.yml up -d searxng search-valkey
docker compose --env-file backend/.env -f docker-compose.yml -f deploy/searxng/compose.app.yml run --rm migrate
docker compose --env-file backend/.env -f docker-compose.yml -f deploy/searxng/compose.app.yml up -d --build backend frontend celery-worker celery-beat
```

运行前按本目录 README 生成 `deploy/searxng/.env` 会话密钥。API/worker 通过同一 Docker 网络的 `http://searxng:8080` 访问服务，不开放搜索端口。镜像默认固定 digest；离线上传时可以使用 `TOPIC_SEARXNG_IMAGE` / `TOPIC_VALKEY_IMAGE` 指定已加载的完整 image ID。不要在未验证出口的中国服务器上直接使用无代理配置替换业务。

中国服务器独立验收项目为 `~/research-radar-search-acceptance`，配置 `compose.acceptance.yml`：

- 在本地 `.env` 设置 `ACCEPTANCE_SUBNET`、`ACCEPTANCE_GATEWAY`、`ACCEPTANCE_EVAL_IP`、`ACCEPTANCE_SEARXNG_IP`、`ACCEPTANCE_REDIS_IP`。选择空闲私有网段和各不相同的子网地址。
- 代理转接绑定所配置的网关端口 17897，仅接受验收程序和 SearXNG 的子网地址，仅允许经公网 DNS 校验的 HTTPS CONNECT，转发至现有 `127.0.0.1:7897`。
- SearXNG 测试端口仅绑定服务器 `127.0.0.1:18889`。已有 `18888` 独立初测环境保留。
- 测试环境不挂载生产数据库、不运行飞书接收或推送任务。`backend.env` 只保存模型/文献所需配置，权限 0600，不提交。
- SearXNG 与 Valkey 镜像按已加载完整 image ID 固定；验收后端最终镜像以实测记录为准。日志每文件 10 MiB、最多 3 个。

当前本地门户连接服务器测试搜索，需部署网络所需 VPN 和本机 SSH 转发保持运行；不是生产部署依赖个人电脑。

```sh
ssh -N -L 127.0.0.1:18889:127.0.0.1:18889 -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 user@search-host.example
```

## 队列和恢复

报告进入 `topic_research` 队列，默认 4 个 worker 进程；模型调用继续使用现有全局模型限流。报告可排队 120 分钟，运行最多 10 分钟；每 30 秒保存心跳。心跳中断 3 分钟或达到运行上限后，由五分钟一次的 reconcile 标记失败；generation 拦截旧任务的迟到结果。

Redis 命名空间为 `topic-search:v2:`，不能与生产任务 broker 混用清库操作。缓存键包含来源、查询、类型和语言；只保存公共证据，不保存报告提示词、私有讨论或 AI 对话。普通结果新鲜期 24 小时，新闻 30 分钟，空结果 5 分钟；非空结果保留七天用于故障降级。重复查询合并租约 300 秒；来源请求租约可在进程崩溃后自动过期。

429 遵循 Retry-After，否则按 5/15/60 分钟增加冷却；验证码至少 1 小时。冷却到期仅允许单个来源请求先探测。Redis 故障不放开源请求，不把网络失败写成正常空结果。

## 验收与观察

后端脚本 `scripts/evaluate_topic_search.py` 使用固定十主题语料。`--write-report` 才调用模型，脚本不会发送飞书消息。

```sh
cd ~/research-radar-search-acceptance
docker compose -f compose.acceptance.yml exec -T evaluator python scripts/evaluate_topic_search.py --output /evaluation/benchmark-new.jsonl
docker compose -f compose.acceptance.yml exec -T evaluator python scripts/evaluate_topic_search.py --case 0 --write-report --output /evaluation/sensor-new.jsonl
# 完成短时验收后，切换该测试容器的主进程为有限时长观察：
docker compose -f compose.acceptance.yml -f compose.observe.yml up -d evaluator
```

观察每小时串行检查两个主题，共 48 小时、96 个样本。记录实时请求、缓存命中、旧缓存、来源错误、证据数和时间。中断后从输出记录恢复进度，完成后输出 `observe-48h.summary.json` 并退出，失败最多重启三次。证据数门槛自动统计，人工相关性评审另行记录，不能把样本非空率当作相关率。

短时复测请使用新的输出文件名，避免与历史样本混合。观察期间查看 `docker compose -f compose.acceptance.yml -f compose.observe.yml logs --tail 20 evaluator`，或读取服务器 `evaluation/observe-48h.jsonl`；全部完成后读取同目录的 `observe-48h.summary.json`。该容器独立运行，不依赖本机 SSH 会话存活，也不会自动发飞书消息或更新生产业务。当前环境没有配置聊天自动通知。

真实 Redis 集成测试（使用独立随机 key 前缀，不清库）：

```sh
cd backend
uv run pytest tests/test_topic_free_search.py -m 'integration or not integration'
```

包含两个独立 Celery worker 进程处理 40 个相同查询与 40 个不同查询；另有报告任务重复投递、权限和超时测试。源接口由模拟替代，不对免费上游实施 40 并发压测。

## 回滚和排查

- 只停测试环境：在测试目录执行 `docker compose -f compose.acceptance.yml -f compose.observe.yml stop`，保留 Redis 和评估文件。
- 业务来源回滚：设置 `TOPIC_SEARCH_MODE=legacy` 后重新创建 API 和 topic worker，保留新数据库字段与队列结构。旧模式可能调用配置过的 Tavily，严格免费环境应保持其密钥为空；Bing RSS 原有质量问题仍存在。
- 报告一直排队：检查 `celery-worker` 是否消费 `topic_research`，以及与 API 的 broker 是否一致。
- 来源均不可用：先检查 SearXNG 的 JSON 结果及引擎诊断，再检查容器代理路径。不要仅看 HTTP 200 或宿主机浏览器。
- 全文失败但搜索成功：检查正文获取状态和公网 DNS。不得通过关闭 TLS 校验、允许内网 URL 或将验证页面当正文解决。

尚未完成长期观察之前，不应根据短时测试宣称满足全部上线条件。
