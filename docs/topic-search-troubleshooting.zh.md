# 主题查找：免费检索排查

当前默认使用腾讯 WSA 搜索，密钥填写、启动和故障说明见 [腾讯搜索接入说明](tencent-search.zh.md)。免费 SearXNG 为显式 `free` 回滚，见 [免费检索运行说明](../deploy/searxng/FREE-SEARCH-OPERATIONS.md)。下文记录旧 Bing RSS 路径的历史问题，仅适用于显式配置 `TOPIC_SEARCH_MODE=legacy` 的环境。

# 主题查找：资料源不可用的排查

报告里的「检索暂不可用」属于资料检索阶段，与模型是否能生成文字是两条链路。容器能访问模型接口，不代表它能访问 Bing、Semantic Scholar 或 arXiv。

## 2026-09-14 本地实测原因与修复

- Bing 返回 `302 → https://cn.bing.com/...`，旧实现禁止跟随跳转，导致网页、新闻、行业报告全部被标记不可用。现允许最多 3 次跳转，且仅接受已知 Bing 主机的 HTTPS 地址；陌生主机、内网地址、凭据和非标准端口跳转仍被拒绝。
- 跟随跳转后，Bing RSS 对「感算一体」曾返回「感」字字典，对英文长检索词也出现关键词退化。现对摘要做保守的关键词匹配检查，排除明显不匹配的结果。这不是语义相关性或完整覆盖的保证。
- Semantic Scholar 实际返回 HTTP 429。论文检索现在串行限制同一 worker 进程内的请求，遇到限流暂缓访问该源，并依次尝试 Crossref 期刊摘要、arXiv。多 worker 部署仍需根据账号配额规划并发。
- arXiv 实际出现 TLS/连接中断。主题检索改为有明确超时的 HTTP 请求；瞬时网络错误、5xx 至多再试一次，429 不立即重试。API 密钥不能修复服务器无法连通资料源的问题。
- 模型生成检索词时要求使用领域通用术语与互补同义词，避免只用直译和「研究进展」等泛词。例如感算一体包含 `in-sensor computing materials`、`near-sensor computing architecture`。

## 旧模式配置（免费模式不使用）

在部署环境的 `backend/.env` 中填写已有配置项，勿提交密钥到 Git：

```dotenv
# 网页、新闻与行业报告的首选检索接口
TOPIC_TAVILY_API_KEY=你的密钥
# 论文来源的独立配额；不填写时仍可尝试公共接口和备用来源
SEMANTIC_SCHOLAR_API_KEY=你的密钥
```

Tavily 使用现有的 Bearer 认证和 Search API。参见 [Tavily 官方接口文档](https://docs.tavily.com/documentation/api-reference/endpoint/search)。Semantic Scholar 未认证请求共享配额，详情及密钥申请见 [官方 API 页面](https://www.semanticscholar.org/product/api)。Crossref 仅使用公开元数据中的摘要，不声称获取论文全文，参见 [Crossref REST API 文档](https://www.crossref.org/documentation/retrieve-metadata/rest-api/tips-for-using-the-crossref-rest-api/)。

修改配置后，用当前部署所用的 Compose 文件重建并重新创建 API 和 LLM worker。仅 `docker compose restart` 不会载入新环境变量；只更新 API 也不会更新负责实际检索的 worker。

本次本地验收使用了隔离队列的临时覆盖文件，继续验收时在仓库根目录运行：

```powershell
docker compose --env-file backend/.env -f docker-compose.yml -f backend/.pytest_cache/topic-preview.compose.yml up -d --build backend celery-worker
```

上述覆盖文件仅用于本机，不上传服务器。服务器使用其原有的部署文件、环境变量与启动流程。

## 如何判断已经恢复

1. 在容器内验证资料源，区分 HTTP 429、401/403、超时、TLS 错误；不要只在宿主机浏览器测试。
2. 新建一份相同主题的报告，检查资料标题、来源类型、日期、摘要和原文链接是否匹配要求。
3. 没找到的资料类型应继续显示覆盖不足，不能把不相关网页充当证据。行业报告也不保证能获取付费报告全文。
4. 历史报告是生成时的来源快照；修复配置不会改写它。已完成的旧报告需新建同主题报告，失败的报告可点重试。

本机代理不会自动成为 Docker 容器的代理。若仍报网络/TLS 错误，应检查服务器出站网络、DNS、代理的容器可达性；不要把本机 `127.0.0.1` 代理地址直接当作容器内地址，也不要关闭 TLS 验证。
