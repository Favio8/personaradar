# PersonaRadar 工程经验与避坑手册

本文沉淀自 `v0.2.50` 全栈深度审计与 CI/发版实战中暴露的真实缺陷，按根因模式归类，供后续迭代开发与 Code Review 对照自查。配套简版硬性守则已写入仓库根目录 `AGENTS.md`，会在每次 AI 协作会话自动加载。

反馈更正、跨日调度、Zotero 重试、模型证据与桌面进程恢复的复现方法见[工作台可靠性复核](reliability-review.zh.md)。

---

## 1. 并发、锁与数据库事务边界

| 曾踩过的坑 | 根因 | 黄金守则 |
|---|---|---|
| `submit_feedback` / `save_bookmark` 高并发连接池自死锁 | 在已持有 `Depends(get_db)` 的路由内同步调用 `handle_feedback()` 再开第二个 `SessionLocal()` | 路由层已有 `Session` 时一律透传，禁止嵌套再开连接池会话。 |
| `enqueue_paper_export` 阻塞同一用户全部写操作 | 在 `member_profiles` `FOR UPDATE` 行锁内发起 15~30s 同步 Zotero/WebDAV HTTP 请求 | **外部网络 I/O 必须在获取行锁之前完成**，锁内仅保留毫秒级本地 DB 读写。 |
| `daily_decay_all` 覆写并发反馈、`offset` 跳行 | 无 `FOR UPDATE` 长事务批量写 JSONB `profile_data`，且用 `offset` 翻页 | JSONB 写路径统一加 `FOR UPDATE`；批处理用 keyset 分页（`id > last_id`）。 |
| `direction_papers.py` 调 `pypdfium2` 存在 C 层崩溃风险 | `libpdfium` 非线程安全，遗漏全局 `PDFIUM_LOCK` | 非线程安全 C 扩展的所有入口统一收口到同一把锁下，禁止绕过封装直调。 |
| `RedisSemaphore` 饱和期拖垮 Redis、崩溃扫描锁永不释放 | 饱和时轮询执行阻塞 `KEYS`；锁获取用随机 UUID 而释放比对 `job.id` | 并发控制改单键 ZSET + Lua 原子脚本；加锁与解锁（含超时回收器）共享同一 Token 协议。 |
| `paper_comments.chat_id` 删群报 `NotNullViolation` | 字段 `NOT NULL` 与外键 `ON DELETE SET NULL` 矛盾 | 改列可空性时同步检查外键 `ON DELETE` 动作，新增迁移同步更新链尾测试（`test_zotero_migration_head`）。 |

---

## 2. 安全边界：先校验、再建连、失败即关闭（Fail-Closed）

1. **SSRF 必须 Pre-Connect 校验 + Fail-Closed + 有界读取**：
   - 用户可控 URL（WebDAV、RSS、Webhook、本地探针）必须在建立连接**之前**执行 `assert_public_http_url(..., resolve=True)`，否则 Basic Auth 凭据与写请求会在 peer 检查前就已经发出。
   - `ClosedConnectionPeerError` 等校验异常必须**拒绝放行（fail-closed）**；所有外部响应禁止无上限 `response.read()`，必须流式限长。
   - IP 黑名单不仅要拦 IPv4/IPv6 私网，还要覆盖 IPv6 NAT64（`64:ff9b::/96`）内嵌私网 IPv4 及 URL 中的 `\` 控制字符绕过（校验前拦截，绝不在 `urlparse` 后再删字符）。
2. **「测试连接」与「保存配置」同等约束凭据绑定**：
   - 只要允许复用已保存密钥，**所有**消费该密钥的接口（`save` 与 `test`）都必须校验目标 URL 未发生变化，防止已存密码被重定向外泄。
3. **多用户按 ID 操作必带归属/可见性条件**：
   - 任何接受整数/字符串 ID 的接口（如 `PUT /api/member/news-feeds`、工单上下文预览、群关注审核），查询时必须在 SQL 条件中显式带 `visibility` / `owner_open_id` / `paper_readable` / 群成员归属，且无权与不存在返回相同错误文案防枚举。
4. **前端外链、Iframe 与桌面壳最小权限**：
   - 所有外部链接统一走 `safeHttpUrl()` + `rel="noopener noreferrer"`（React 不拦截 `data:`/`file://`/Windows 自定义协议）。
   - Tauri 与 Nginx 必须显式配置 CSP；移除前端不直接调用的 Tauri capability（如 `opener:default`）；特权 IPC 命令按 `window.label()` 鉴权；HTML 阅读笔记 `<iframe>` 必须加 `sandbox=""`。
5. **鉴权与限流原子化**：
   - 登出必须递增 `token_version` 吊销已签发 JWT；登录对不存在账号执行虚拟 Argon2 校验防计时枚举；`X-Forwarded-For` 仅在直连对端属于 `TRUSTED_PROXIES` 时采信；Redis `INCR` + `EXPIRE` 必须用单条 Lua 脚本原子执行防 `TTL=-1` 永久锁死。

---

## 3. 算法、状态机与 LLM 不可信输出

- **显式硬规则与隐式软推断隔离**：用户的显式负向词才允许走硬排除门禁；算法从单篇论文提取的宽泛关键词只能作为软偏好参与排序，绝不能混入硬黑名单。
- **校验数值边界与不动点**：衰减公式如 `round(w * 0.98, 2)` 在 `w <= 0.24` 会陷入不动点永不归零；每次引入舍入/阈值/半衰期，用单元测试跑 100 步收敛验证。
- **LLM 输出永远视为不可信**：
  - 未闭合 `<think>` 块必须直接报错（不能 `removeprefix` 把半截草稿当输出）；
  - JSON 提取只从顶层括号深度 0 解码，禁止外层断裂时滑入内部子对象；
  - 数值核验必须带数字边界正则（禁止 `bare in text` 导致 `20%` 命中 `2025`）；
  - 论文/网页/评论文本统一放进 JSON 载荷并声明数据隔离，禁止 f-string 裸拼接。
- **外部系统确定性写入 Key 谨防墓碑 `412`**：删除失败孤儿对象后，重试必须递增 attempt nonce 或在确认已删时回退服务端分配 Key，否则同一确定性 Key 会永久冲突。
- **持久化 Schema 与 API 响应 Schema 分清**：查询 JSONB 字段（如 `result["papers"]["candidates"]`）必须核对实际入库结构并用真实查询单测覆盖，防止 0% 命中的静默死代码。

---

## 4. 跨平台陷阱（Windows vs Linux、编码与子进程）

1. **绝不依赖目录遍历顺序（`v0.2.50` 第一次 CI 实战教训）**：
   - `Path.iterdir()` 在 Windows NTFS 与 Linux ext4 返回顺序完全不同。循环扫描子项时，对每个子项的 `stat()`/`is_file()` 必须单独 `try/except OSError`，禁止在外层套一个 `try` 导致单个坏文件中断全部扫描。
2. **永远显式 UTF-8，不假设终端或系统代码页（`v0.2.50` 第二次 CI 实战教训）**：
   - 英文 Windows 默认 `cp1252`，中文 Windows 默认 `gbk`。
   - 所有 `.read_text()` / `.write_text()` 显式传 `encoding="utf-8"`；
   - CLI / 验收脚本入口配置 `sys.stdout.reconfigure(encoding="utf-8", errors="replace")` 并用 `python -X utf8` 调用；
   - 安装包归档内使用 ASCII 文件名 + Unicode 原生解压（如 .NET `ZipFile::ExtractToDirectory`），不依赖受 ANSI 代码页限制的 `tar.exe`；
   - 调用 PostgreSQL/Redis CLI 工具时显式传 `LC_ALL=C` / `PGCLIENTENCODING=UTF8` 并对非 ASCII 路径应用 `pg_safe_path()`。
3. **Windows 进程生命周期与超时**：
   - Windows `proc.terminate()` 等价 `TerminateProcess`（硬杀），Postgres 停机必须先运行受检 `returncode` 的 `pg_ctl stop -m fast` -> `-m immediate` 再降级强杀，启动前校验清理陈旧 `postmaster.pid`；
   - **管理员令牌启动 PostgreSQL（`v0.2.50` 实机烟测捕获的真实生产缺陷）**：直接拉起 `postgres.exe` 在 Windows 管理员令牌（如内置 Administrator、“以管理员身份运行”或 GitHub Windows Runner）下会被 PostgreSQL 拒绝启动，而 `initdb.exe` 与 `pg_ctl.exe` 内部会自动创建 Restricted Token 降权；因此在检测到 `IsUserAnAdmin()` 时必须通过 `pg_ctl.exe start` 拉起（且重定向输出到文件而非 `PIPE` 防止子进程继承管道导致 `wait` 卡死），再通过 `postmaster.pid` 监控真实 `postgres.exe` 句柄；
   - Celery Windows `--pool=solo` 不触发 POSIX `time_limit`，所有 HTTP/SDK 客户端（如 `lark-oapi`、外部学术源）必须配置显式超时；`shelve` 调度文件损坏时支持自动重建。

---

## 5. 前端性能、异步竞态与桌面集成

- **消灭前端 N+1 轮询**：列表页禁止对每行单独 `Promise.all` 发请求，应由后端提供批量查询接口（如 `?paper_ids=...`），前端透传 `AbortSignal` 并只轮询仍活跃的条目，对超时卡死任务设退避上限与重试出口。
- **读/写竞态三件套**：自动触发 `POST` 前必须确认 `!query.isFetching && query.isFetchedAfterMount`，并在 `onMutate` 先 `cancelQueries` 防止旧 `GET` 覆盖新状态。
- **桌面端路由绝不硬重载**：Rust 端跳转页面应派发 `CustomEvent` 交由 React Router 处理，而非 `location.assign()`，以免绕过 `leaveGuard` 销毁未保存草稿与内存缓存；设置页 `<Tabs>` 慎用 `destroyOnHidden`。
- **全局序列化器慎用正则全文替换**：如 `BeijingJSONResponse` 必须防范非法日期字符串（`2026-02-30`、`9999-12-31`）触发全局 500 存储型 DoS，并避免篡改正文里的合法 UTC 时间文本。

---

## 6. 发版与 CI 门禁自检清单

发版前确认以下 5 项：
1. **CI 全矩阵覆盖**：后端单测、PG/Redis 集成与 Alembic 迁移、前端 lint/test/build、桌面 Rust 默认 + `--features standalone`、打包脚本 ruff + supervisor 测试全部纳入 CI。
2. **密钥最小暴露**：发版签名密钥（`RELEASE_SIGNING_KEY`）单独注入签名步骤，绝不与 `pip install` 同处一个 step。
3. **实机静默安装烟测**：发布 `--latest` 前，在 Runner 上实际静默安装 `Setup.exe /S` 并跑 `verify_install.py`，暴露打包、解压与首次冷启动问题。
4. **容器最小权限与隔离**：非 root 运行（Backend `appuser` / Frontend `nginx-unprivileged`），Dockerfile 显式创建并 `chown` 全部挂载卷目录；`docker-compose.yml` 中 DB/Redis 独立绑定回环地址且启用认证。
5. **版本一致性**：`CHANGELOG.md`、`CITATION.cff`、`desktop/distribution/tauri.release.json` 与 Git Tag `vX.Y.Z` 严格一致。
6. **GitHub Pages 双段式部署**：`actions/upload-pages-artifact` 与 `actions/deploy-pages` 必须拆分为独立的 `build` 与 `deploy`（`needs: build`）两个 job，切勿放在同一 job 内紧邻执行，否则会因 Actions artifact 元数据约 300ms 索引延迟偶发报 `Found 0 artifact(s)`。
7. **桌面更新器代理、多源校验与安全边界**：Windows 端 `reqwest` 必须显式启用 `system-proxy` 与 `http2` 才能复用系统代理；多源（魔搭镜像 + 官网清单 + GitHub Releases）均须独立执行内置 Ed25519 公钥验签、按源隔离的 HTTPS 重定向白名单与 HTTP `Range` 断点续传校验。
