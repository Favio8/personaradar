# 中国 Linux 服务器独立部署实测

> 本文记录优化前的独立部署基线。后续实现、实际报告、最终镜像与长期观察状态见 [优化验证记录](OPTIMIZATION-VALIDATION.md)；免费模式的启动与回滚见 [运行说明](FREE-SEARCH-OPERATIONS.md)。

测试日期：2026-09-14，北京时间约 19:31–19:36。结论：独立服务启动成功，免费网页与新闻检索具备可用性；尚不具备直接替换生产搜索的验收条件。

## 部署状态与边界

- 服务器：SSH 别名 `user@search-host.example`，Ubuntu 24.04；目录 `~/research-radar-search-test`。
- Compose 项目：`research-radar-search-test`；SearXNG 和 Valkey 均 healthy。
- SearXNG：`2026.9.13-d4ce87c23`，仅监听 `127.0.0.1:18888`。
- Valkey：9，仅映射 `127.0.0.1:16389`。
- SearXNG 使用 host 网络访问现有 `http://127.0.0.1:7897` 出站代理；未改动 Squid ACL、系统 DNS 或生产容器。
- `GRANIAN_HOST=127.0.0.1` 已通过监听端口检查验证。关闭请求 limiter 仅适用于这个本机访问的测试实例，不应直接开放公网。
- 镜像从本地 `docker save` 后上传并 `docker load`，不依赖服务器拉取镜像；Compose 使用 `pull_policy: never`。测试标签仍是 latest/9-alpine，正式部署前应固定不可变镜像引用。
- 实际 SearXNG image ID：`sha256:e7db3f37b82dd1a8f28c21be5db52a5a7c2329bcb76694a4cb10a276fb98ad74`。
- 实际 Valkey image ID：`sha256:3441308844bf0ce1382eadcde891fbb3f97db691b30d2e0402af3c99acc603ea`。
- 测后生产入口 `的 `/ready`` 返回 ready，Postgres/Redis 均 ok；生产容器仍保持原先运行时长。
- 一次资源快照：SearXNG 约 109 MiB、Valkey 约 15 MiB；这不是容量测试。

## 搜索实测

共 24 次串行搜索，轮内间隔分别为 5、8、15 秒，无付费搜索 API。全部 API 返回 HTTP 200，其中 19 次非空、5 次为空；9 次包含引擎错误（部分仍有其他引擎结果）。请求耗时中位数约 1.00 秒，最大 3.42 秒，包含 SSH 转发耗时。非空率不代表相关性、完整性或生产可用率。

| 来源/场景 | 本次结果 | 判断 |
|---|---|---|
| DuckDuckGo 网页 | 单引擎首测及三次复测均 10 条；聚合检索中也持续返回 | 当前最可用的网页来源，但只做了短时低频测试 |
| Brave | 首测 18 条，材料/系统聚合查询成功；后续行业查询触发 429，随后暂停 | 只能作带冷却的补充，不能单独依赖 |
| Bing 网页/新闻 | 各 0 条，未报告显式错误 | 不纳入可用来源 |
| Google 网页/新闻 | CAPTCHA，随后暂停 | 当前出口下不可用 |
| DuckDuckGo 新闻 | 英文首测/复测各 4 条；中文聚合查询 24 条 | 有科研新闻，也有无关的算力新闻，需过滤 |
| Crossref | 首测 20 条、材料 17 条、系统 6 条 | 系统查询同时出现解析错误；文献类型含书章和审稿记录，不能全部按论文计数 |
| arXiv | 429、0 条 | 当前不可用 |
| 中文材料查询 | 29 条原始结果 | 包含复旦感存算视觉、光电忆阻器综述等相关内容 |
| 中文系统查询 | 30 条原始结果 | 包含清华全光机器视觉、复旦感存算芯片等相关内容 |
| 英文材料/系统 | 23 / 24 条原始结果 | 包含二维材料、near-sensor/in-sensor architecture 相关内容，有重复论文链接 |
| 中英文行业 PDF 查询 | 各 10 条原始结果 | 中文混入通感算、存算一体和商业目录；英文主要为论文。未确认主题直接相关的免费完整行业报告 |

Crossref 日志定位：`searx/search/processors/abstract.py:210` 扩展结果时出现 `TypeError: expected string or bytes-like object, got 'NoneType'`。本次未修改第三方引擎；后续可优先沿用项目直接调用 Crossref 的适配层并验证缺失字段处理。

原始记录：

- [单来源 9 次](evaluation/server-individual.json)
- [主题与对照 9 次](evaluation/server-topic.json)
- [复测 6 次](evaluation/server-repeat.json)

## 页面获取补充测试

在服务器 Python 中显式经同一代理访问，正常校验 TLS，无模型调用：

- 复旦、清华、Nature：均 HTTP 200，页面标题与目标一致；这次仅验证 HTML 获取，没有完成正文抽取质量验收。
- PubMed：HTTP 203、小型页面，不能作为有效摘要获取成功。记录中的简单 `challenge=false` 仅表示未匹配几个固定关键词，不能证明没有验证页面。
- Google News RSS：HTTP 200、可解析 100 个 item。它与 SearXNG 的 Google News 网页引擎是不同路径，可作为后续新闻补充；尚未逐条审核相关性或接入主系统。

[页面与 RSS 记录](evaluation/server-content-fetch.json)。上述探测显式使用代理，并不代表现有业务 worker 已具备同样的正文抓取能力。

## 访问和启停

本机已建立 SSH 转发，在部署网络所需 VPN 和转发进程保持运行时访问：

http://localhost:18888

它是服务器上的 SearXNG 独立测试页；`localhost:8888` 是此前本地 Docker 测试页。导师/学生门户尚未切换搜索来源。

转发失效后，在终端运行并保持窗口：

```sh
ssh -N -L 127.0.0.1:18888:127.0.0.1:18888 -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 user@search-host.example
```

服务器已有配置、镜像和权限为 0600 的 `.env`。重新启动已有实例：

```sh
cd ~/research-radar-search-test
docker compose -f compose.server-test.yml config --quiet
docker compose -f compose.server-test.yml up -d
docker compose -f compose.server-test.yml ps
```

停止本测试环境、保留数据：

```sh
cd ~/research-radar-search-test
docker compose -f compose.server-test.yml stop
```

本地重现搜索（需先建立转发）：

```powershell
$env:PYTHONIOENCODING='utf-8'
backend/.venv/Scripts/python.exe deploy/searxng/evaluate.py --base-url http://127.0.0.1:18888 --delay 15 --cases deploy/searxng/evaluation/server-repeat-cases.json --output backend/.pytest_cache/searxng-server/retest.json
```

## 正式替换前需要完成

1. 主系统增加 SearXNG 适配和可切换配置；只使用本次验证过的来源，保留直接 Crossref 和新闻 RSS 补充路径。
2. 在业务层实现共享缓存、重复查询合并、全局排队与分来源限速；遇到 429/验证码延长冷却。40 人提交任务应排队处理，不能直接放大为 40 人同时请求各个免费引擎。具体并发值需要压测后确定。
3. 完成来源类型、主题相关性和重复文献过滤；将失败、部分覆盖和无全文分别展示。行业报告没有合适证据时明确缺失。
4. 固定镜像、处理缺失字段、验证正文抓取代理与 SSRF 防护兼容，并增加可用率/限流/队列指标。
5. 在部署出口完成至少 24–48 小时低频观察，再通过模拟来源进行 40 人任务排队测试和少量真实端到端验收。此次没有做长期观察或 40 人并发验收。

本轮仅完成独立部署与短时免费来源实测，没有发布主系统功能或执行报告生成/飞书发送。免费指无需付费搜索 API；仍依赖现有服务器和可用网络出口。
