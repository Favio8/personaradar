# Changelog

All notable changes to **PersonaRadar** are documented in this file.

## [0.2.40] - 2026-12-10

### 修复
- 推荐理由丢弃模型以“d1方向关注…”开头的方向描述句，以及在方向编号处被截断的残句（如“直接对应d”）。
- 推荐理由里“方向中的…”只列出方向自身的关键词、方法和任务，不再把论文自己的组件名当成方向匹配点。

## [0.2.39] - 2026-12-10

### 修复
- Zotero Web 模式上传 PDF 附件时，在连接关闭前完成对端地址校验；此前关闭后再读取套接字会抛出 WinError 10038，导致每次真实上传都被中断。
- Zotero 请求连接失败时记录异常类型和主机（不含密钥），便于排查。

## [0.2.38] - 2026-12-10

### 修复
- 开启系统代理时，只能经代理访问的出版社 PDF 不再因本机 DNS 解析失败被拒；字面内网地址、localhost、单标签主机仍在每一跳重定向时拦截，Clash fake-ip 网段（198.18.0.0/15）仅在走代理时放行。
- Crossref 论文补全开放全文查找：读取 Crossref link、落地页 `citation_pdf_url`，并以 OpenAlex / Unpaywall 兜底。
- Zotero Web 模式上传 PDF 附件时接受官方附件代理域（files.zotero.net），并走系统代理。
- 多模态取证原图恢复显示：证据图接口不再把 UUID 文档 ID 当作整数校验而一律 404。
- 推荐理由改为“论文做了什么 → 和你的方向哪里匹配”，隔离画像示例文字串入单篇论文，并在句子边界截断。
- 取证面板按真实状态区分“未下载 PDF / 视觉服务不可用 / 已核查但未读出可核对读数”，普通扫描也记录视觉核查过程。

## [0.2.37] - 2026-12-09

### 修复
- 澄明阅读区遇到很长的期刊名或不可断行的英文时不再横向溢出，右侧匹配分和正文不再被裁切。
- 研究晨报正文只在每栏足够宽时分为两栏；1000px 左右的窗口改为单栏，避免两端对齐产生大片字距空隙。

## [0.2.36] - 2026-12-09

### 修复
- 澄明在 1000px 左右的桌面窗口（实际视口不足 1000px）不再退回为带边框的内嵌卡片、阅读区被窗口右边裁掉；761px 以上都保持侧栏、列表、阅读区三栏满屏布局。

## [0.2.35] - 2026-12-09

### 修复
- 澄明列表在窄列宽下，“精读 / 原文已核验 / 已归档”等标签不再被挤成多行或竖排；只有来源名称截断为省略号。

## [0.2.34] - 2026-12-09

### 修复
- 本地小模型把匹配标签（如 `direct`、`semantic_match`）写进“关键方法”时，研究晨报正文与经典卡片不再把它当作方法段落展示。
- 研究晨报正文首字下沉只用于中文或大写字母开头的段落，避免英文小写开头被拆成单独一行。

## [0.2.33] - 2026-12-09

### 界面
- **澄明与研究晨报的独立对抗性审查与对齐**（Gemini 4 Neon 逐元素量尺对照两份设计稿）：
  - 研究晨报：修复首页、往期与资讯版仍残留侧栏的问题；报头、头版栅格（796 + 48 + 300）、标题与导语字号、页边匹配分、「本期其余」五栏与版末按钮按设计稿对齐；往期新增日期筛选；点「不必再荐」后自动换到下一篇。
  - 澄明：证据卡、筛选间距、匹配分圆环配色阈值、已忽略条目透明度、底栏按钮边框与窄窗口阅读区工具栏按设计稿对齐。

### 修复
- 扫描进度条与筛选提示文字渲染为空；浏览器（非桌面）模式下不再请求桌面专用的已读接口。
- 通知链接打开单篇推荐时提供「查看全部推荐」退出；「补传 PDF / 重试续补」优先于已保存状态显示。
- 抽屉或弹窗打开时、以及中文输入法选字时，快捷键不再触发；翻页超过 100 条后不会停在空页。
- 研究晨报资讯版的通知链接与已读状态同步。

## [0.2.32] - 2026-12-09

### 界面
- **澄明按设计稿逐项量尺对齐**：以设计稿在 1600×1000 下的元素位置为基准，侧栏 216px、列表 400px、导航项、标题、扫描行、检索框、筛选行、列表行、阅读区工具栏与底栏的位置和尺寸均对齐到 1px 以内。
  - 取消窄窗口下的侧栏图标折叠，始终保留设计稿的三栏与文字导航；窗口较窄时侧栏与列表按比例收窄（最小 184px / 296px），阅读区工具栏保持单行。
  - 扫描进行中不再在阅读区插入整块扫描过程，改为扫描状态行下方的进度条；点击状态行可查看完整过程并停止或重试。
  - 列表标题最多两行，悬停显示完整标题；今日推送不再按日期分组，推送历史与资讯仍按日期分组。
  - 桌面窗口顶部拖拽区不再挤压内容：品牌与工具栏按钮浮于拖拽区之上，空白处仍可拖动窗口。

## [0.2.31] - 2026-12-09

### 界面
- **澄明进一步贴合设计稿**：
  - 采用设计稿的暖中性配色与密度（纸白配色下），按钮改为常规字重，底栏更紧凑。
  - 移除列表底部的推送安排与「扫描记录 / 消息记录」按钮：扫描状态行可直接打开扫描过程，消息记录收为阅读区右上角的铃铛，推送安排与全部扫描记录移入 Ctrl/⌘ K 面板。
  - 筛选行简化为「全部 · 精读 · 已核验 · 降级 · 未读」。
  - 窗口宽度小于 1280 时，侧栏折叠为图标并显示未读角标，列表收窄，阅读区保持可读宽度。
  - 资讯阅读区的关注 / 屏蔽主题合并为一个「主题」菜单，「标为已读」移到顶部工具栏，底栏不再换行。

## [0.2.30] - 2026-12-09

### 界面
- **澄明与研究晨报按设计稿完整对齐**：
  - 侧栏改为浅色导航（今日推送、推送历史、研究资讯带未读数，「我的研究」分组）；研究晨报在首页隐藏侧栏，改用报头导航（今日 / 往期 / 资讯 / 画像 / 检索 / 设置）。
  - 「推送历史」与「研究资讯」不再回落到经典卡片：澄明使用同一套列表与阅读双栏，研究晨报提供「往期目录」与「资讯版」；日期归档与主题规则仍可从「主题与日期归档」打开完整视图。
  - 列表默认显示全部推送并按日期分组，已读条目变浅；近期窗口没有推送时自动显示最近的推送，首页不再空白。
  - 研究晨报改为标准文章排版：首句作导语、正文首字下沉、页边注角标联动取证记录、降级条目以编者按说明，长标题自动缩小字号。

### 修复
- 推送历史的日期筛选、筛选结果的「全部标为已读」与超过 100 条时的翻页；资讯只在用户选中时标为已读，通知链接直接打开对应资讯。

## [0.2.29] - 2026-12-09

### 界面
- **论文推送新增两种布局，可在「设置 → 外观 → 论文推送布局」切换**，默认改为「澄明」，原卡片保留为「经典卡片」：
  - **澄明 · 列表与阅读**：左侧紧凑列表（匹配分圆环、两行摘要、精读与核验标记），右侧阅读一篇；研究目标、示例目标与跳转收进 Ctrl/⌘ K 面板；底栏固定喜欢、不感兴趣、阅读笔记与存入 Zotero，支持 J/K/L/X/Z/N 快捷键；侧栏新增「推送历史」「研究资讯」入口。
  - **研究晨报**：按报纸版面排列当天推荐，头版精读配原表裁剪插图，页边列出取证步骤、课题结合点、画像权重与资讯简讯，版末一句话设定下期目标并扫描。
- 两种布局沿用经典卡片的接口与缓存：反馈、已读状态、按筛选范围标为已读、Zotero 回执与续补、多模态取证核验、本地 PDF 与中英摘要行为一致；扫描进行中或失败时仍展示完整扫描过程。

### 测试
- 新增布局单元测试与 Playwright 端到端测试（模拟接口），覆盖快捷键、命令面板扫描、换头版、选中项在列表变化后的衔接、桌面窗口拖拽区遮挡与设置切换。

## [0.2.28] - 2026-12-08

### 修复与体验
- **修复「研究资讯 → 感兴趣」点击无效与列表为空问题**：
  - 将「感兴趣 / 不感兴趣」按钮拆分为可直点主按钮 + 下拉主题菜单（`Space.Compact`），点击按钮直接切换单条收藏/隐藏状态并同步详情抽屉，点击右侧箭头按主题关注或屏蔽。
  - `GET /api/member/radar/delivery/news?view=interested` 纳入单条收藏与命中「已关注主题」的可见资讯，新增 `全部感兴趣 / 单条收藏 / 关注主题`（`interest_scope`）细分切换与已关注主题快捷管理，同时确保「已隐藏」与「已屏蔽主题」条目不会误入。
- **「研究资讯 → 历史」升级为按日期归档浏览**：
  - 新增 `GET /api/member/radar/delivery/news/history-dates` 按本地时区分组返回每日归档卡片（含日期、星期、今天/昨天/前天标记、条目数、未读数、来源与标题预览），支持关键词检索。
  - 点击任一日期钻取当日完整资讯，提供「返回日期归档」、「较新一天 / 较早一天」切换与「当日标为已读」，并通过外层 SQL 去重窗口保证跨天重发资讯在日期桶计数与单日列表间严格一致；非法日期返回 HTTP 422。

### 测试与 CI
- 新增后端 `interested` 作用域筛选、时区日期归档校验及真实 PostgreSQL 跨天去重一致性测试，并将 `tests/test_desktop_reading.py` 纳入 CI `backend-postgres` 真库验证任务；补充前端日期归档与主题匹配单元测试。

## [0.2.27] - 2026-12-08

### 安全与发布
- **防 DNS 重绑定校验收紧至代理精确端口**：本机代理仅放行对当前协议生效且未被 `NO_PROXY` 绕过的精确 `(IP, 端口)`，防止经回环地址访问 Ollama、PostgreSQL 等无关本地端口；同步补全八进制/十六进制/缩写 IP 拦截、错误响应体大小上限，以及论文全文抓取（`paper_documents`）和主题网页抓取（`topic_free_sources`）的连接后 peer 校验。
- **发布流程防误覆盖与工具链锁定**：Windows 发布工作流移除 `--clobber` 并在构建与发布前校验标签尚未存在；锁定 `tauri-cli 2.11.2` 与 `nsis 3.13.0`。

### 修复与体验
- **定时推送准备期不再阻断手动扫描**：定时任务进入「已准备，待推送」窗口后，允许随时手动「立即扫描」（含带目标与无目标）或重试，且推送前自动跳过期间已被手动扫描推送过的论文，避免重复推送。
- **模型服务暂时不可用时保留论文摘要速览**：单篇论文决策或速览质检遭遇 `LlmUnavailableError` 时，在满足硬门禁与原文摘录校验的前提下保守降级为仅摘要 `daily_digest`，不再直接跳过。
- **单次扫描全链路时间上限**：将 25 分钟扫描预算贯通至单次 Ollama / OpenAI 请求超时、信号量等待与重试退避，适配 Windows Celery solo 模式。
- **资讯页搜索时支持批量标为已读**：`POST /api/member/radar/delivery/news/read-all` 支持按当前视图与关键词范围标记，界面显示「当前结果标为已读」。
- **Windows 启动器稳定性加固**：自动清理历史 `launch-*.json` 与残留临时文件，状态写入遇到 `WinError 5` 时增加重试并支持安全覆写，Tauri 端缓存最近有效状态防界面闪烁；PostgreSQL/Redis/API 启动前即时分配端口并在端口冲突时自动重试；内置 PostgreSQL 改用相对数据目录、8.3 短路径与固定 `LC_ALL=C`/`PGCLIENTENCODING=UTF8` 以兼容非 ASCII 用户名路径。

### 代码质量与 CI
- 后端 `mypy app` 全部清零并在 CI 中强制检查；前端清除全部 ESLint 快速刷新警告、独立拆分 `vendor-markdown` 并校验管理端论文外链；移除桌面端未使用的 `tempfile` 依赖；CI 新增真实 PostgreSQL + Redis 迁移与 AIHOT 集成测试任务。

## [0.2.26] - 2026-12-08

### 修复
- **「喜欢」「不感兴趣」不再卡住**：存入 Zotero 时生成阅读笔记期间，论文反馈会被数据库锁阻塞直到笔记写完。现在归档改用不阻塞反馈的锁，并在调用本地模型写笔记前释放锁。
- **「推送历史」不再与「论文推荐」重复**：推送历史默认只显示首页窗口（「首页显示最近 N 天」）之前的论文，可勾选「包含最近 N 天」一起检索；「筛选结果标为已读」使用相同范围。

## [0.2.25] - 2026-12-08

### 修复
- **消息记录不再重复显示标题**：资讯即时提醒只含一篇文章时，标题只显示一次并可直接点击打开；过长的标题改为左对齐换行。

## [0.2.24] - 2026-12-08

### 修复：论文推荐筛选
- **核验分级筛选改为服务端执行**：「精读 / 含图表核验 / 防幻觉降级」此前只在当前页的 20 条里过滤，计数也只统计当前页，导致第二页之后的精读论文被漏掉、分页总数与列表不一致。现在 `GET /api/member/recommendations` 接受 `tier` 参数并返回覆盖全部分页的 `facets` 计数，切换分级会回到第一页。
- **「全部标为已读」只作用于当前筛选结果**：批量标记会带上关键词、研究方向、日期范围和核验分级，不再把筛选范围之外的论文一起标为已读；有筛选条件时按钮显示为「筛选结果标为已读」。
- **关键词搜索的边界条件**：转义 `%` 和 `_`，`F1_score` 这类关键词不再误配 `F1xscore`；搜索范围增加中文摘要；纯空白关键词按未填写处理。
- **日期范围校验**：开始日期晚于结束日期时返回 422，而不是静默返回空列表。

### 修复：阅读与扫描
- 从通知打开单篇论文时，不再沿用之前的搜索条件，也不再显示会标记全部论文的「全部标为已读」。
- 列表刷新后变空时，正在阅读的 PDF 和证据面板不会被关闭；标为已读后其他列表和计数会及时更新。
- 论文标题、原文和 PDF 链接只放行 http(s) 地址；资讯搜索时隐藏只作用于全部资讯的批量已读。
- 定时推送准备期间修改研究方向时，会按新方向重新准备，不再导致当次推送失败；推送成功后通知或归档失败只记为部分完成，不会重复推送。
- 推送时间早于 00:30 时，也会提前 30 分钟开始准备。
- 只有年份或月份的论文按该时间段的结束日期判断是否在回溯窗口内。
- 所有模型模式下，摘要证据都必须是摘要原文；没有可核对摘录的速览会被丢弃。
- PDF 缓存遇到文件锁或磁盘写入失败时，论文降级为摘要证据，不再丢失。

### 安全与分发
- **应用内更新校验发布签名**：每个版本的 `SHA256SUMS.txt` 由离线 Ed25519 私钥签名，缺少签名、签名不符或摘要不一致时拒绝安装。安装前会在写锁下重新核对安装包。0.2.24 起的版本都会检查签名。
- 抓取外部网址时限制响应大小和总时长，并拒绝被 DNS 重绑定到本机或内网的连接。
- 内置 Ollama 进程不再获得数据库、Redis 和管理凭据。
- 覆盖安装和卸载会等待本地数据库与后台服务完全退出；回滚改名失败时会重试，升级后保留上一版程序于 `app.previous`（约 500 MB）供恢复使用。
- 缺少 `PG_VERSION` 的数据库目录会被改名保留，不再删除。
- 升级前备份：降级打开时不再反复备份，迁移失败重试时复用备份，只保留最近 3 份；迁移时限放宽到 30 分钟。
- 发布流程先运行全部测试，校验标签与版本号一致，所有 Actions 固定到 commit SHA。

## [0.2.23] - 2026-12-07

### 修复与检索稳定性提升
- **修复「论文推荐」默认「未读」视图加载报错（`Failed to fetch`）**：修正 `list_recommendations` 过滤阅读状态时误引用不存在列 `DesktopReadingState.id` 的 SQL 异常，改为复用复合主键字段 `DesktopReadingState.identity`（同时优化「全部已读」仅标记未读论文并准确统计数量），并补齐基于真实 SQLAlchemy 数据表的回归测试。
- **显著提升文献扫描多源获取成功率**：
  - 为 `Crossref` 时间窗检索补齐精简字段选择（`select`）、将超时由 10s 提升至 20s 并加入瞬时超时/限流自动重试，大幅降低扫描超时导致的「部分完成」；
  - 为 `Semantic Scholar` 加入 429 限流退避重试与匿名请求间隔保护；当 `Semantic Scholar` 触发限流失败时自动改查 `arXiv`（短语严格匹配为空时自动降级为词项宽松检索）与 `Crossref`，不再受其他来源零星命中阻断；
  - 优化检索规划提示词，引导端侧小模型为 AI/CS/LLM 主题优先选择 `arXiv`、仅在生物医学主题使用 `PubMed`。
- **将全部原生黑色展开三角替换为矢量 SVG 图标**：统一替换「计划理由」「查看已发现候选」「图表核查过程」「其他可启用来源」「安装包 SHA-256」的浏览器默认黑色三角为随展开平滑旋转的矢量 SVG 折叠箭头。

## [0.2.22] - 2026-12-07

### 核心体验升级
- **论文与资讯默认「未读优先」清爽分流**：
  - 「论文推荐」与「研究资讯」默认展示 **未读** 内容，已读条目自然沉淀至「推送历史 / 历史」，不再与新推荐混杂；
  - 论文与资讯均新增 **「未读 / 全部 / 已读」切换**、单卡 **「标为已读 / 标为未读」** 以及 **「全部标为已读」** 快捷操作；点开阅读抽屉时原地标记已读不跳动，全部读完时提供一键回看历史入口。
- **修复端侧 MiniCPM5-2B 摘要翻译频繁失败的问题**：改用纯中文直译指令并移除包裹 LaTeX 公式的脆弱 JSON Schema 转义约束，彻底解决 `\mathcal{L}` / 引号触发 `ValueError` 的问题；实机测试 `openbmb/minicpm5-2b:2b` 完整保留公式与数值且稳定输出流畅简体中文。
- **资讯升级为「抓取整篇原文 + 结构化中文全文速览」**：生成资讯 AI 摘要时自动安全抓取原文网页正文（`trafilatura` 正文抽取 + 付费墙优雅回退），由本地 MiniCPM 输出高信息密度的简体中文要点速览，并清晰标注「已抓取原文全文 / 基于订阅源摘录」及支持一键「重新生成全文速览」刷新旧版简摘。

## [0.2.21] - 2026-12-07

### 修复与体验升级
- **修复点击「立即重启并安装」后窗口消失且未执行升级的根因**：移除了在 Windows 上与 `CREATE_NO_WINDOW` 冲突的 `DETACHED_PROCESS` 进程标志（该组合会导致 `powershell.exe` 静默立即退出 0 而不执行安装脚本），改用 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 并增加启动存活检测。
- **新增桌面原生更新安装进度窗口**：点击「立即重启并安装」后立即弹出墨朱风格的 Windows 原生安装进度窗口，实时展示「安全退出本地服务 → 解压覆盖安装（含进度条、百分比与已用时） → 安装完成并自动重启 PersonaRadar」全过程；若静默安装返回异常码则自动回退弹出图形安装向导并保留诊断日志。

## [0.2.20] - 2026-12-07

### 核心稳定性与边界条件全面加固
- **后端多模态 PDF 取证与防崩溃加固**：为 `pypdfium2` 增加全局线程安全锁（`PDFIUM_LOCK`）与有界 LRU 证据图缓存，根除并发请求 `evidence-image` 引发原生段错误的风险；修复极端宽高比裁剪图的放大 OOM / `ZeroDivisionError`；强化独立质检（Critic）异常处理与围绕表格锚点的窗口截取，避免长页截断导致误降级。
- **后端 Agent 调度与三层画像一致性修复**：修复无匹配方向时的 `UnboundLocalError`、取消扫描时 `ThreadPoolExecutor` 阻塞、`LockNotOwnedError`、多源异常传播与 `recover_primary_model` 探测备用模型导致的无限抖动；将 `FOR KEY SHARE` 替换为排他行锁并补齐 `tokenize_profile` 对已确认方向的支持、Ollama 信号量 TTL 对齐与配置文件损坏降级恢复。
- **桌面端运行环境与热更新抗并发加固**：为 `supervisor.py` 增加 Windows 抗冲突原子写（`atomic_json` 唯一临时文件 + `fsync` + 重试）、完全隔离的优雅退出流程（确保 `pg_ctl stop -m fast` 必达）、`alembic_version` 空表与提前父进程监控；收敛 Rust `UpdateManager` 单锁原子状态机，通过环境变量安全传递安装路径并支持自定义安装目录（`InstallDirRegKey` + `/D=`）及 NSIS 锁文件重试与旧版清理。
- **前端体验、安全与评审演示增强**：新增「全部 / 精读 / 含图表核验 / 防幻觉降级」快捷筛选胶囊、多模态取证抽屉「放大原图」与「一键复制审计记录（Markdown）」、侧边栏端侧文本 + 视觉双模型真实就绪态展示、临时兴趣层剩余天数标签与全局 `ErrorBoundary`；修复 Tauri 独立模式下导出/预览链接绕过 `resolveApiUrl`、未通过质检卡片误显绿色核验徽章与摘要外链劫持无边框窗口等问题。

## [0.2.19] - 2026-12-07

### 更新亮点
- **应用内一键更新与实时进度条**：在设置弹窗与系统托盘「检查更新」中新增应用内直连下载，实时显示下载进度百分比、已下载大小与当前网速（支持随时取消下载并自动复用已校验缓存）；下载完成后自动进行 SHA-256 完整性校验，点击「立即重启并安装」即可自动优雅关闭本地服务、静默覆盖升级并重新启动 PersonaRadar。
- **更新公告 Markdown 渲染修复**：将更新说明从原始纯文本 `<pre>` 升级为完整 Markdown 渲染，正确展示标题、加粗、列表与行内代码样式，统一适配主窗口弹窗与托盘面板。
- **安装程序平滑等待**：增强 Windows NSIS 安装器的退出检测等待逻辑，避免升级交接期间因单实例互斥锁短暂未释放而中断。

## [0.2.18] - 2026-12-06

### Added
- **Multimodal Evidence Workbench**: Added `GET /api/member/radar/readings/{rec_id}/evidence-image` to serve cropped PDF table evidence and full-page views directly from verified local PDFs, paired with an above-the-fold MiniCPM grounding strip and split-pane **Multimodal Evidence Audit Drawer** (`EvidenceShowcase`).
- **Autonomous Agent Action Trace**: Upgraded the scan task panel with structured multi-step action cards (initial source selection, automatic replanning, and reference lookup) plus quick research goal presets.
- **Open-Source Governance & CI**: Added Apache-2.0 `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `CITATION.cff`, GitHub Actions CI workflow, and Issue/PR templates.

### Changed
- **Desktop Visual Polish**: Unified the Windows startup screen, cached startup preview, and system tray panel onto the *Ink & Vermilion* visual system; added a sidebar local-model readiness badge.
- **Frameless Desktop Chrome**: Increased the top frosted scroll fade height (`48px` → `76px`) and drag strip (`19px` → `28px`) for cleaner visual separation under floating window controls.

### Fixed
- Fixed right/top Ant Design drawer headers (including the「消息记录」"全部已读" action and report export buttons) overlapping with the floating desktop window controls (`- □ ×`).

## [0.2.17] - 2026-12-05
- Verified explicitly requested PDF table cells (row, column, metric, value) and recovered empty paper searches via fallback queries.

## [0.2.16] - 2026-12-05
- Bound visual PDF table readings to visible PDF text-layer coordinates and enabled reference-ID replanning when initial source searches miss a named paper.

## [0.2.15] - 2026-12-04
- Added grounded single-model `MiniCPM-V 4.7` multi-step visual follow-up (`overview` page selection → `followup` cropped inspection → critic check).

## [0.2.14] - 2026-12-04
- Added scan history drawer, active scan cancellation, and targeted retry for failed sources or incomplete phases.
- Attached verified Zotero PDFs before drafting structured reading and recommendation child notes.
- Confirmed desktop reminders only after delivery and added cached papers/news startup previews.

## [0.2.12] - 2026-12-03
- Shortened Windows standalone desktop startup with phased background service initialization and independent paper/news schedules.
