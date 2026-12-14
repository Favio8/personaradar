# 工作台可靠性复核

本轮保留现有 FastAPI、PostgreSQL、Redis、Celery、React 和 Windows 管理进程。没有新增表、迁移或外部服务。重点检查同一操作被重复执行、乱序执行、取消或中途失败时，工作台能否给出与用户最后一次选择一致的结果。

## 从用户操作复现

| 操作 | 应观察到的结果 | 回归测试 |
| --- | --- | --- |
| 连续选择感兴趣、不相关、感兴趣，随后重放旧任务 | 最后一次选择生效，正向权重 0.30，旧负向事件不再参与该论文的评分 | [任务乱序与重复投递](../backend/tests/test_job_lifecycle.py) |
| 两个会话先后修改画像，旧会话再发起检索 | 第二次检索保留已提交的显式方向和第一次检索的临时方向。20 项上限按最近使用顺序淘汰 | [双会话写入](../backend/tests/test_workspace_recovery.py) · [临时关注](../backend/tests/test_profile_learning.py) |
| 在论文已经准备好时关闭定时推送，再启用同一时段 | 原任务及其活动子任务取消，历史保留原定时间，新的扫描可以占用这一时段 | [PostgreSQL 唯一约束](../backend/tests/test_workspace_recovery.py) |
| 将推送设在 00:05，前一天 23:37 准备失败 | 若符合重试条件，页面显示 23:52。不会把重试推迟到再下一天 | [跨日重试](../backend/tests/test_desktop_daily_and_abstract.py) |
| 父条目已写入，阅读笔记写入失败，使用同一请求标识重试 | 复用原回执和父条目，补齐缺失笔记。相同请求标识显式改投其他目录返回 409 | [Zotero 服务](../backend/tests/test_zotero_service.py) · [HTTP 接口](../backend/tests/test_zotero_api.py) |
| 切换账号后，旧请求返回 401 | 清除旧会话缓存，保留工作台模式。过期响应不会让新会话退出 | [会话缓存](../frontend/src/sessionCache.test.ts) · [API](../frontend/src/api.test.ts) |
| 生成飞书预览时更换接收人，先前的请求最后返回 | 旧预览失效，确认发送使用当前预览绑定的令牌及请求标识 | [投递预览](../frontend/src/components/hotDeliveryGuard.test.ts) · [浏览器回归](../frontend/tests/e2e/hot.spec.ts) |
| 同时给多个目标发送热点 | 每轮只发一次回执查询，按原顺序展示目标和状态。跨账号混查整批返回 404，超过 10 条返回 422 | [批量回执](../backend/tests/test_hot_deliveries.py) |
| 取消账号 A 的密码重置后打开账号 B，或在保存期间切换成员 | B 的密码框为空，保存目标来自提交时的成员编号 | [编辑目标](../frontend/src/components/memberEditorGuard.test.ts) · [桌面及手机视口](../frontend/tests/e2e/account-switch.spec.ts) |

## 写入与恢复

**Zotero** 的自动归档先对整批候选核对资料库及目录，随后锁定成员行写入回执。任务领取成功后立即提交运行状态。不同目录的导出按模式、资料库及论文使用 PostgreSQL 事务级咨询锁协调父条目和笔记写入。模型起草前释放该锁。每个远端步骤单独保存进度，回读确认后在同一事务中写入最终状态和主动保存事件。自动保存不增加兴趣权重。

[并发测试](../backend/tests/test_workspace_recovery.py)在模拟 Zotero 的每次 POST 内打开第二条 PostgreSQL 连接，以 `FOR UPDATE NOWAIT` 取得论文和回执行。该测试能发现跨网络调用持有行锁的回归。远端接口超时后仍需按原回执核对实际写入结果，本地事务无法撤回已发生的远端写入。

**Windows 管理进程** 在 `pg_ctl` 启动中断时检查进程、端口和启动前已有的 PID。Redis 尚未建立客户端连接、Ollama 启动超时、后台工作进程延迟就绪均有独立恢复测试。[桌面测试](../desktop/distribution/test_supervisor.py)在设置 `PERSONARADAR_PG_BIN` 后还会运行真实数据库备份、中文路径和托管启停检查。

## 论文证据

[合成 PDF 与文本样本](../backend/tests/test_evidence_grounding_regressions.py)覆盖千分位、句末小数、指标方向、英文缩写、表题页、双栏表格、基线选择和页码区间。核验时应分别检查来源原文、表格单元格和最终摘要。例如，1,200 个样本不能支撑提升 200% 的表述，0.86 与 0.84 的差值应显示 +0.02，800 ms 与 1.2 s 不直接相减。相同读数去重后仍须满足证据和关键结果的数量上限。

## 本地验证记录

2026 年 12 月 14 日，Windows x64。各套件有重叠，用例数分列记录。

| 检查 | 本地结果 | 覆盖范围 |
| --- | --- | --- |
| 后端默认套件 | 1,236 项通过 | 默认配置排除集成标记。另有一条来自 GPT Researcher 依赖的弃用警告 |
| 后端集成测试 | 分批覆盖 272 项 | 首轮 270 项中 269 项通过，修复绕过构造器的旧测试后该项复跑通过。另补测 Zotero 旧任务迟到的成功与失败两条路径 |
| 论文推送、相关性和热点投递 | 23 项通过 | 原始分门槛、按成员发布、发送去重、未知回执与重试 |
| 前端单元测试与构建 | 114 项通过，生产构建成功 | 同时检查 ESLint 和 TypeScript |
| Playwright | 22 项通过 | Chromium 桌面和手机视口，使用合成账号与模拟 API |
| Windows 管理进程 | 32 项通过 | 其中三项使用真实 PostgreSQL，其余包含进程替身及本地子进程 |

## 复现与限制

- 后端默认测试从 `backend/` 运行。数据库测试使用一次性 PostgreSQL 和 Redis，环境变量与选定用例见 [CI 工作流](../.github/workflows/ci.yml)。不要将测试连接指向个人工作台。
- 前端执行 `pnpm test`、`pnpm exec eslint . --max-warnings=0` 和 `pnpm build`。启动本地前端后，在 `frontend/` 中运行 `pnpm exec playwright test account-switch.spec.ts aihot.spec.ts hot.spec.ts`。若端口不是 3000，通过 `RR_E2E_BASE_URL` 指定地址。用例拦截 API 请求，不发送真实消息。
- 本机缺少 MSVC 的 `link.exe` 和 Windows SDK 的 `rc.exe`。GitHub Actions 的 Windows 环境已通过 [Rust 默认及独立模式、管理进程检查](https://github.com/Favio8/personaradar/actions/runs/49218189047)。
- 模型、资料库与通知通道的复现步骤见[演示指南](demo-guide.zh.md)。发布流程在独立 Windows 环境核对 0.2.50 安装包摘要、创建测试方向、覆盖升级并回读旧方向，另用空工作区检查两次启动。

## 0.2.51 发布前实测

- 本机 CPU 推理使用 MiniCPM5-2B 和 MiniCPM-V 4.7 1B。在公开论文 arXiv:1706.03762v7 第 8 页表 2 中，两次指定列核查分别读出基础模型的 EN-DE 27.3 和 EN-FR 38.1。遮挡数据行后两次均降为速览。使用论文标准摘要和 15 页 PDF 时，精读笔记生成与重生成通过。摘要混入作者脚注时出现过降级。仅用 1B 模型时，两列都在初筛环节被丢弃，未通过该对照。
- 在 32 GB Windows 主机上，使用 Windows Job Object 将后台进程组合计提交内存限制在 8 GiB 和 16 GiB。两轮均启动数据库、队列、工作进程、API 和内置 Ollama，验证资料保留、文本应答与合成表格读数。进程组峰值分别为 3,347 和 3,367 MiB。两轮使用不同的冷启动条件，未计入 Tauri 界面与操作系统，不能推断相同容量物理设备上的全量扫描性能。
- Zotero 10.0.10 在临时资料库上先通过了本地连接、读取与未授权写入拦截检查；在 0.2.51 发布后补测的真实桌面写入验收中，用户对临时资料库授予「始终允许」后，依次通过了直接客户端写入（父条目、2 份子笔记与 431 字节 PDF 精确字节及 SHA-256 回读、重复提交去重）、PostgreSQL 16 完整导出链路（`enqueue_paper_export` / `execute_zotero_export`、`zotero_saved` 画像事件、跨会话回读与幂等去重）、FastAPI 路由实测（`/status`、`/collections`、`/settings`、`POST /papers/{id}/zotero`、`GET /exports/{id}`、`GET /exports/{id}/open` 307 跳转、同幂等键改投其他目录返回 409）以及 `trigger="auto"` 自动归档不写入兴趣事件检查。验收结束后临时数据库与临时资料库已全部清理。飞书应用真实鉴权和机器人查询通过；通知关闭时仅用模拟接收端检查发送和去重。

## 0.2.52 飞书扫码连接与移动端双向闭环验收

- **自动化回归**：后端默认套件 1,295 项通过（含新增 [扫码建绑与轮询状态机](../backend/tests/test_feishu_qr_connect.py) 27 项、[长连接生命周期与回调修复](../backend/tests/test_feishu_worker_lifecycle.py) 7 项及 [单人资讯卡片投递与跨进程去重](../backend/tests/test_single_user_feishu_news.py)），`ruff` 与 `mypy` 零报错；桌面管理进程 [test_supervisor.py](../desktop/distribution/test_supervisor.py) 34 项通过（含 3 项真实 PostgreSQL 16 用例与按需启停/热重载 `feishu_worker` 检查）；前端 `vitest` 128 项通过（含 [FeishuConnectionCard.test.tsx](../frontend/src/components/FeishuConnectionCard.test.tsx) 14 项），`eslint --max-warnings=0` 与生产构建通过。
- **真机移动端飞书端到端实测**：在隔离的临时工作区（独立 PostgreSQL 16、Redis、同源 FastAPI + 前端构建产物及按需拉起的 `feishu_worker`，完全隔离个人资料与 `backend/.env`）完成真机验收：
  1. 手机飞书扫描工作台内联 SVG 二维码，完成官方 `/oauth/v1/app/registration` 建绑并自动拉取机器人信息、投递欢迎卡片。
  2. `feishu_worker` 按需自动启动并连上真实飞书 WebSocket（在线心跳为真）。
  3. 向手机真实投递 1 张每日研究资讯卡片与 1 张通过完整资格门校验的精读论文交互卡片。
  4. 用户在手机飞书点击卡片上的「感兴趣」，`feishu_worker` 实时接收回调并更新隔离 PostgreSQL：`MemberRecommendation.feedback = "interested"`、写入 `ProfileEvent(feedback_interested, weight_delta=0.3)` 并更新 `MemberProfile.profile_data["inferred"]["directions"]`。
  5. 验收结束后临时进程全部优雅停止，临时工作区及测试凭据已彻底删除。
- **范围说明**：飞书中国版（`feishu`）已完成上述真机全链路实测；国际版 Lark（`accounts.larksuite.com`）跨区切换、`slow_down` 退避及异常边界由模拟 HTTP 单元测试覆盖，未使用真实海外 Lark 租户实测。
