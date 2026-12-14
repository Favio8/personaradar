# PersonaRadar 参赛演示复现

[当前验收记录](spark-s2-acceptance.zh.md)


## 首次体验

Windows 接收者直接运行安装包，在「下载官方模型」准备模型、填写科研画像，然后从「论文推送」开始。个人资料、模型位置与升级说明见[桌面版使用指南](../desktop/distribution/README.zh.md)。下方命令用于开发与复现。

## 离线复现

在 Windows 安装 Python 3.11 与 uv，从仓库根目录执行以下命令。保留仓库中的 `backend/tests`，演示会运行其中的故障、归档和投递用例。

```powershell
cd backend
uv sync --frozen --group dev
.venv/Scripts/python.exe scripts/run_demo_repro.py --mode mock --output demo-evidence.json
```

成功退出码为 0。标准输出与文件都是 UTF-8 JSON。设备、耗时和峰值内存对应演示 Python 进程，模型服务另行计量。五个阶段按录屏顺序排列。

| 阶段 | 核对报告与工作台 |
| --- | --- |
| 研究目标 | 临床 PET 成像调用 PubMed 适配器，事件相机 AI 目标调用 arXiv 适配器。mock 用可记录调用的替身代替外部检索。 |
| 图表核查 | 脚本生成两份八页 PDF。完整版本在第 8 页的 Table 2 显示 16 ms 与 8 ms，判为“值得精读”。另一份该页为空，降为“每日速览”。 |
| 资格门 | 查看负向词、越界引用、质检拒绝和模型离线用例的执行结果。 |
| 指定文件夹归档 | 笔记首次写入失败后续补，父条目和子笔记均回读成功。首次手动保存产生一条 `zotero_saved` 事件，推断主题权重增加 0.40。 |
| 飞书 | 查看关闭时的调用数、Webhook 签名验证、应用私聊的稳定请求 ID 和送达、拒绝、回执未知三类记录。 |

## 启动可录屏的工作台

1. 在开发机安装 Docker、Ollama、Node.js 和 pnpm。复制 `backend/.env.example` 至 `backend/.env`，已有文件直接编辑。从仓库根目录运行 `docker compose -f docker-compose.yml up -d postgres redis`。宿主机后端使用模板的本地 PostgreSQL 和 Redis 地址。
2. 在宿主机拉取模型并启动 Ollama。

```powershell
ollama pull openbmb/minicpm5-2b:2b
ollama pull openbmb/minicpm-v4.7:1b
```

3. 在 `backend/.env` 设置以下字段。在 `backend/` 运行 `.venv/Scripts/alembic.exe upgrade head`，然后用两个终端分别启动 API 和任务进程。

```dotenv
SINGLE_USER_MODE=true
LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
MINICPM_TEXT_MODEL=openbmb/minicpm5-2b:2b
MINICPM_VISION_MODEL=openbmb/minicpm-v4.7:1b
ZOTERO_MODE=local
ZOTERO_LOCAL_BASE_URL=http://127.0.0.1:23119
FEISHU_NOTIFICATION_MODE=off
```

```powershell
.venv/Scripts/uvicorn.exe app.main:app --host 127.0.0.1 --port 8000
# 第二个终端，仍在 backend/
.venv/Scripts/celery.exe -A app.workers.celery_app:celery_app worker --pool=solo --queues=core,llm,topic_research --loglevel=INFO
```

4. 在 `frontend/` 执行 `pnpm install --frozen-lockfile` 和 `pnpm dev --host 127.0.0.1 --strictPort`。打开 [本机工作台](http://127.0.0.1:3000)，输入研究目标并启动扫描。扫描详情显示规划与执行来源，论文卡片显示精读依据。
5. Windows 桌面版需要 Rust、MSVC、WebView2 和 Tauri v2 CLI。保持前端开发服务运行，在 `desktop/src-tauri/` 执行 `cargo tauri dev`。[桌面端说明](../desktop/README.md)

## 个人画像与公开论文对照

打开「科研画像」，新建方向，填写研究问题，按需添加代表论文或方向参考论文。核对材料后让模型整理，检查描述、方法、中英文关键词与范围，点击「确认方向」。下一次扫描使用确认的版本，新的草稿可以继续编辑。

在「论文推送」填写研究目标。精读候选在视觉核查阶段获取公开 PDF，首次获取验证论文身份并按内容哈希保存在本地。论文卡上的「阅读笔记」和「本地 PDF」打开归档材料，证据按钮定位到核查时的 PDF 页码。笔记保存在该次推荐的证据快照里，Zotero 归档保留同一份笔记。

公开样例使用 Vaswani 等人的 *Attention Is All You Need*（arXiv:1706.03762，第 8 页表 2）。下载该论文 PDF 后，在 `backend/` 运行：

```powershell
.venv/Scripts/python.exe scripts/verify_public_reading.py C:/path/to/1706.03762.pdf
.venv/Scripts/python.exe scripts/verify_public_reading.py C:/path/to/1706.03762.pdf --column EN-DE
.venv/Scripts/python.exe scripts/verify_public_reading.py C:/path/to/1706.03762.pdf --column EN-FR
```

脚本向当前本机 Ollama 模型提供两个视图，一个含数据行，另一个只含表头。输出包含实际模型标签、视觉读数、核查结论与分级。两次使用同一公开摘要、画像和候选相关分，验证从候选复核到归档资格的步骤。脚本不发消息或写入真实资料库。

在文本和视觉模型均为本机 MiniCPM-V 4.7 的工作台，可以用下面的研究目标复现参考论文任务。科研画像可填写 Transformer 机器翻译与 BLEU 评测：

```text
Start with a recent Crossref search. Inspect arXiv:1706.03762 Attention Is All You Need. Table 2, Transformer (base model), EN-DE BLEU.
```

从「论文推送」提交目标。工作台先检索目标明确指定的 Crossref，未找到指定论文时按 arXiv 编号补查。表格可以按「表号、原文行名、指标和列名」指定。目标唯一时，视觉模型读取该单元格的图像，工作台再核查原文数值与用户指定的行列。表 2 中 Transformer 基础模型的 BLEU / EN-DE 为 27.3，BLEU / EN-FR 为 38.1。

一般目标首轮无匹配时，模型根据命中数、来源失败和备选短语提出一次补查，也可说明停止原因。arXiv 补查支持拆开短语匹配各检索词。扫描详情展示实际执行的来源、检索词和符合范围的论文数。显式研究目标始终没有候选时，论文阶段显示部分完成及原因。

部署到已运行本机 HTTP 代理的 Windows 机器时，可在启动 PersonaRadar 的终端通过 `PERSONARADAR_PUBLIC_PROXY` 指定例如 `http://127.0.0.1:7890`。此项仅接受带端口的回环地址，用于公开资料获取。

## Zotero 与 live 模式

在 Zotero 的「设置 → 高级」中允许本机上的其他应用与 Zotero 通信。打开工作台「设置 → 连接 → Zotero」，选择本地桌面端，点击「重新检测」查看可读文件夹。Zotero 9 支持本地读取。需要写入时，可在此页显式选择 Web 模式并配置个人库 ID 与写入密钥，或在支持本地写入的 Zotero 10+ 上点击「授权本地写入」。在「设置 → 通用 → 精读归档位置」选择可写分类或子分类，后续精读自动入库。也可在论文页手动归档，检查父条目和子笔记，并在画像中查看归档事件。

live 模式默认执行本地模型与模拟入库检查。需要真实回读时，可在 Zotero 新建专用验证目录，传入 `--zotero-test-collection <collection-key>`。该选项会保存一条合成论文和子笔记。验收后可在专用目录清理这条合成记录。

```powershell
# 在 backend/ 执行，保持本机 Ollama、Redis、Zotero 在线
.venv/Scripts/python.exe scripts/run_demo_repro.py --mode live --output live-evidence.json
```

`live_model` 记录本机模型决策。检索阶段使用真实文献源，要求执行指定的首选来源并留下匹配候选。图表对照使用固定候选分数以单独检验视觉取证。`desktop_readback` 表示桌面端实际回读成功。`unit_mock` 覆盖固定规划替身、故障注入、画像事件与飞书模拟投递。检查退出码和各阶段的 `passed` 字段。内存统计只覆盖脚本进程。

进阶挑战的模型资格以[主办方页面](https://openbmb.cn/spark-program)及赛道确认结果为准。记录各阶段实际模型标签。可在独立验收配置中将文本和视觉分别设置为获准的模型标签，再复跑完整任务链。

默认推荐 MiniCPM5-2B 负责文本、MiniCPM-V 4.7 1B 负责视觉。0.2.51 的公开论文对照中，仅使用 1B 时两次均在文本初筛阶段丢弃了论文，未进入图表补查。若要复测这一实验配置，可在验收终端设置以下环境变量。它们适用于 live 脚本和公开论文对照脚本。

```powershell
$env:LLM_PROVIDER = 'ollama'
$env:MINICPM_TEXT_MODEL = 'openbmb/minicpm-v4.7:1b'
$env:MINICPM_VISION_MODEL = 'openbmb/minicpm-v4.7:1b'
```

当两项模型都指向本机 Ollama 的 MiniCPM-V 4.7 时，高相关候选可在速览初判后继续检查 PDF。模型从页面概览选择一页补查，或在证据不足时停止。补查读取所选页的清晰图像，交付内容采用原文摘录和经交叉校验的读数，模型基于对应原文核对这些证据。论文详情和验收输出会记录概览决定、目标页和补查结果。

## 单人飞书通知

桌面版与单人工作台支持直接在 **「设置 → 连接 → 飞书手机通知」** 点击生成二维码，使用手机飞书（支持国际版 Lark 自动切换）扫码一键创建并绑定个人机器人，无需手动在开放平台建应用或复制密钥。扫码完成后：

- 工作台会自动写入应用凭据、向手机发送欢迎卡片，并初始化资讯投递水位线（避免首次绑定刷屏历史资讯）。
- 默认开启 **定时论文推送** 与 **每日资讯汇总**，默认关闭 **手动扫描推送** 与 **实时资讯推送**；四项通道开关均可在「设置 → 推送与资讯源」独立调整。
- Windows 桌面版由 `supervisor.py` 按需自动拉起、配置热重载及断开回收 `feishu_worker` 长连接进程；移动端点击论文卡片上的「感兴趣 / 不相关 / 稍后阅读」会直接弹出 Toast 并将反馈回写本地科研画像。未配置飞书时不启动该进程。

如需手动配置或通过环境变量覆盖，可参考下表：

| 模式 | 配置与验收 |
| --- | --- |
| `off`（默认） | Web 发布和反馈照常运行，扫描与资讯跳过外发。 |
| `webhook` | 在「设置 → 连接 → 手动配置」或环境变量设置群机器人的 `FEISHU_WEBHOOK_URL`（仅允许官方飞书 / Lark Webhook 地址）。机器人开启签名校验时填写 `FEISHU_WEBHOOK_SIGNING_SECRET`。用 `ADMIN_FRONTEND_URL` 配置接收端可访问的工作台地址，默认回环地址在桌面版外发时自动省略。 |
| `app` | 推荐使用界面扫码绑定；也可手动填写 `FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_DOMAIN`（`feishu` / `lark`）及接收人 `FEISHU_RECIPIENT_OPEN_ID`，授予发消息权限并将接收人加入应用可见范围，订阅长连接事件 `card.action.trigger`。开发模式下另开终端运行 `.venv/Scripts/python.exe -m app.workers.feishu_worker`（桌面版自动托管），点击卡片反馈后刷新工作台即可看到画像更新。 |

通过界面保存或断开飞书配置时，桌面版会自动热重载 `feishu_worker`；直接修改 `backend/.env` 时需重启 API、Celery 和飞书监听进程。扫描的论文阶段显示发送、跳过、失败和未知数，资讯推送通过本地文件锁去重并保留稳定请求标识，重复运行跳过成功投递及待核对的未知投递。

## 参赛材料许可

合成 PDF、演示身份及回执均可在本机重新生成。仓库源码采用根目录 [LICENSE](../LICENSE) 中的 Apache-2.0 许可；提交参赛材料时请一并标注使用的模型标签、模型许可证、软件依赖及公开论文的来源和授权范围。导出报告与录屏前移除私有资料、Webhook 地址及凭据。
