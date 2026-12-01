# SearXNG 独立免费检索验收环境

> 本文记录早期本地独立搜索环境。现行免费主题检索、服务器独立验收及部署切换配置见 [运行说明](FREE-SEARCH-OPERATIONS.md)；最新验证与 48 小时观察状态见 [优化验证记录](OPTIMIZATION-VALIDATION.md)。

本目录为独立 Compose 项目 `research-radar-search-preview`。不修改主项目的搜索入口、数据库、任务队列或飞书服务。

- 当前入口：http://localhost:8888
- 配置：`settings.yml`（启用 HTML/JSON、免费引擎、12 秒搜索超时）
- 镜像：官方 SearXNG `2026.9.13+d4ce87c23` 和 Valkey 9，按本次拉取的 digest 固定。
- 无付费搜索 API Key；`.env` 中的随机值仅为 SearXNG 自身的会话密钥，不是搜索服务密钥。
- 仅绑定 `127.0.0.1`；Valkey 不映射宿主机端口。
- 使用独立网络、独立缓存卷；未加入主项目的 Docker 网络。

## 启停

从 research-radar 仓库根目录执行：

```powershell
docker compose -f deploy/searxng/compose.yml up -d
docker compose -f deploy/searxng/compose.yml ps
docker compose -f deploy/searxng/compose.yml logs --tail 50 searxng
# 暂停独立搜索服务，保留配置和缓存
docker compose -f deploy/searxng/compose.yml stop
```

本机 `.env` 已生成。复制本目录到新机器后，需要先生成自己的密钥（已有文件不应覆盖）：

```powershell
if (-not (Test-Path deploy/searxng/.env)) {
    $searchSecret = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    "SEARXNG_SECRET=$searchSecret" | Set-Content deploy/searxng/.env
}
```

更换端口时只改 Compose 左侧绑定端口；容器内部仍为 8080。变更配置后重启独立服务。用于服务器时应先在服务器网络上重新验收。

## 复现手工实测

脚本需要项目后端现有的 httpx 依赖，不会调用模型或发送飞书消息。依次执行测试，请勿并行反复运行以免触发上游限流。

```powershell
$env:PYTHONIOENCODING='utf-8'
backend/.venv/Scripts/python.exe deploy/searxng/evaluate.py --output deploy/searxng/evaluation/new-individual.json
backend/.venv/Scripts/python.exe deploy/searxng/evaluate.py --cases deploy/searxng/evaluation/topic-cases.json --output deploy/searxng/evaluation/new-topic.json
```

`engines` 指定实际请求的引擎；记录中的 `category` 仅为测试用途标签，脚本不同时传入 API 的 `categories`。初次探测发现同时传两者会加入类别下默认引擎，无法用于单引擎归因。`actual_engines` 记录结果真正来自哪些引擎。

`HTTP 200` 不等于检索成功。务必同时检查结果是否为空、`unresponsive_engines`、标题与摘要是否相关。结果只保存前 10 条，`count` 是 API 实际返回总条数；同一论文的期刊、PubMed、ResearchGate 链接可能重复。

详细结果及接入建议见 [EVALUATION.md](EVALUATION.md)。

## 中国 Linux 服务器测试实例

已使用 `compose.server-test.yml` 和 `settings.server-test.yml` 独立部署到服务器，搜索经服务器现有代理出站。本机通过 SSH 转发访问 http://localhost:18888 ，需保持部署网络所需 VPN 与转发进程运行。

部署路径、启停命令、24 次实测记录、已知问题及正式替换条件见 [SERVER-EVALUATION.md](SERVER-EVALUATION.md)。此实例尚未接入导师/学生门户。

官方参考：[容器部署](https://docs.searxng.org/admin/installation-docker.html)、[搜索 API](https://docs.searxng.org/dev/search_api.html)。
