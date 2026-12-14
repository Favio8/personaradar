# PersonaRadar Windows 桌面版

运行安装程序后，从桌面或开始菜单打开「PersonaRadar」。适用于 Windows 10 22H2 或 Windows 11 x64。安装到当前用户，无需另装 Python、Node、PostgreSQL 或 Docker。若系统缺少 WebView2，首次安装会联网安装微软运行时。

启动时，资料库和阅读接口就绪后即可打开已有的论文和资讯。扫描、AI 简摘和 Zotero 写入会等各自的后台服务就绪后再开放。后台服务启动失败时，工作台会提示状态，已保存的资料仍可阅读。

再次打开 PersonaRadar 时，首页可先显示此工作台最近保存的论文和订阅资讯预览，包含标题、摘要节选和保存时间。资料库就绪后，预览会自动切换为实时列表。首次运行会在本地生成预览，超过 48 小时的预览会跳过。关闭窗口后，可以从托盘直接唤回已打开的工作台。

1. 在首页点击「下载官方模型」。文本和视觉权重合计约 3.4 GB。下载中可浏览界面或暂停，断网后可以继续。在「设置 → 连接」也可以配置已有模型。
2. 在「动态科研画像」填写研究方向与描述，可选填代表论文或参考论文。检查模型整理的描述和关键词，再确认方向。
3. 在「论文推送」输入研究目标并开始扫描。本地模型参与规划、筛选与精读证据核查。打开精读笔记或点击证据定位至 PDF。外部论文源暂不可用时，可以查看任务结果后重试。
4. 在论文卡片点击「存入 Zotero」，选择分类或子分类并确认。使用 Zotero 10 本地写入时，在「设置 → 连接」发起授权，并在 Zotero 确认窗口选择「始终允许」。自动归档位置在「设置 → 通用」配置。
5. 如需在手机端接收论文与资讯推送，在「设置 → 连接」点击生成二维码，用手机飞书 / Lark 扫码即可自动创建并绑定个人机器人；桌面版会按需自动托管飞书长连接，手机端点击卡片反馈（「感兴趣 / 不相关 / 稍后阅读」）会实时同步回本地科研画像。未绑定飞书时不会启动额外后台进程。

在「设置 → 推送与资讯源」分别设置论文和资讯的时间。论文预填 09:00，资讯预填 10:00。两条通路可独立启停。工作台留在托盘时仍会执行，恢复后只补做当天的计划。论文可提前准备，满足推送时间后交付。点击论文卡片的「查看中英文摘要」可以阅读来源摘要和按需生成的中文译文。

「研究资讯」独立刷新已启用的来源。AIHOT 精选按来源节奏检查，AI 日报以新一期为一条更新。首次采集建立提醒基线，已有资讯可直接阅读。可选的「AI 简摘」在后台生成。打开资讯后会标为已读，单条反馈和主题规则可撤销。「推送与资讯源」可停用单个源、添加 RSS / Atom，并分别启用即时提醒和定时汇总。提醒范围可选所有订阅或已关注主题。默认使用 PersonaRadar 右下角提醒，也可切换为 Windows 系统通知。主界面和托盘的「消息记录」保留推送记录。

桌面提醒在界面显示或交给系统通知后确认。交付中断时，工作台可重新领取有效期内的未确认提醒。「消息记录」保留未读消息。

点击资讯卡片的「查看完整摘要」，可以阅读订阅源提供的全部摘要。没有摘要的资讯可打开「查看详情」，再按需「读取原文简介」。页面提供原文链接时，也可直接打开原文。

论文在检索后展示候选，再逐步更新匹配与核查进度。通过原有证据质检的论文才能进入精读。「今日推送」默认聚焦当日新推送（当日暂无新论文时自动回退展示最近一次推送并提示）；「推送历史」归档全部历史推送并按实际推送日期分组，支持按方向、日期、标题筛选。两个视图共用固定「全部 / 感兴趣 / 已归档」分类与未读开关，阅读产生的已读状态保存在工作台。

「扫描记录」可回看任务和来源。扫描在发布前可请求停止，当前步骤结束后会停止交付。任务记录了失败来源时，可以只重试这些来源；其他失败可重试未完成的阶段。

「主题检索与探索」默认结合已确认的研究方向、方法和排除项。填写本次要查的关键词，结果会显示可核对的画像匹配理由。也可以切换到「严格关键词」。

Zotero 新归档包含「阅读笔记」和「推荐理由」两份子笔记。阅读笔记采用 5 段式纯净中文精读结构（`reading-v3`，含 1B 视觉核验主角 vs 基线对照表），基于完整 PDF 章节生成并支持按需一键重新生成。推荐理由对应保存的那条推荐。遇到部分入库失败时，可从同一张卡片点击「重试续补」。

早期版本只保存了一份合并笔记。再次保存到原分类时会补齐两份笔记。原合并笔记有手动修改时会保留。

取得可核验全文时，同一 Zotero 条目还会保存 PDF 附件。已有完整附件时会复用它。公开 PDF 暂不可用时，卡片会说明文件状态，已入库的条目和笔记仍可查看。

归档会先保存条目和可取得的 PDF，再生成两份笔记。论文卡片分别显示附件与笔记进度，保存过的条目可点击「打开 Zotero 条目」查看。

可在推送设置中授权一个已确认的科研方向自动归档到可写的 Zotero 分类。符合该方向且经过精读质检的论文会使用此规则；启用方向规则时它优先于旧有的全局自动归档。更换 Zotero 库或失去目标权限时需要重选目录。

## 数据与退出

程序和个人资料分开存放。用户数据位于 `%LOCALAPPDATA%\cn.personaradar.standalone\workspace`。这里包含数据库、PDF、配置、日志，以及独立模型服务下载的权重。正在运行的系统 Ollama 可被复用，此时模型文件由该服务管理。

启动时会检查系统 Ollama 的版本和已安装模型。系统服务未启动时，内置引擎可以直接读取系统已有的模型目录。若两个目录都包含模型，优先使用已安装所配置文本模型的一侧。「设置 → 连接」显示当前引擎。高级用法可设置绝对路径环境变量 `PERSONARADAR_WORKSPACE` 选择个人资料目录。

上传 PDF 后请核对标题、作者、年份和摘要。旧条目可以在方向草稿中点击「重新识别 PDF」，核对后再确认方向。原文件超过保留期时需重新添加。

关闭窗口可保留托盘和后台任务。右键托盘查看扫描、模型和 Zotero 状态，也可直接打开主窗口、发起扫描、检查更新或退出。设置页也提供「检查更新」。更新器自动遵循 Windows 系统代理，并发核对魔搭国内镜像、[官方网站](https://favio8.github.io/personaradar/)清单与 GitHub Releases，优先走国内高速镜像并支持失败自动回退 GitHub 与 HTTP `Range` 断点续传；点击「立即下载更新」即可在应用内查看实时下载进度、下载来源与网速，并强制核对内置 Ed25519 发布签名和 SHA-256，校验通过后点击「立即重启并安装」即可自动优雅关闭本地服务、覆盖升级并重新启动 PersonaRadar（也可点击「官网下载」或「打开安装包目录」手动覆盖安装）。安装程序会等后台数据库和服务完全退出后再替换程序文件。有数据库结构变更时会先在资料目录的 `backups` 下生成并检查备份；迁移失败后重新启动会复用同一份备份，不会重复生成。`backups` 只保留最近 3 份升级前备份，需要长期保存的备份请及时归档至其他磁盘。用较旧的程序打开由新版本升级过的资料库时，启动会直接提示安装最新版本，不会生成备份。卸载保留个人资料。移动整套个人资料前请先从托盘退出，确认后台服务停止后复制上述目录。

## 从升级前备份恢复

升级成功后，安装程序保留上一版程序在 `app.previous`（约 500 MB），下次升级时替换。退出工作台后，可以将可信的升级前数据库备份恢复到一个新的空目录，再用上一版程序打开恢复目录。

```powershell
$install = Join-Path $env:LOCALAPPDATA 'Programs/PersonaRadar Studio'
$runtime = Join-Path $install 'app/runtime'
$original = Join-Path $env:LOCALAPPDATA 'cn.personaradar.standalone/workspace'
$recovered = Join-Path $env:LOCALAPPDATA 'PersonaRadar-Recovered'
$dump = 'C:/path/to/verified-before-upgrade.dump'
& "$runtime/python/python.exe" -I -B -X utf8 "$runtime/supervisor.py" --data $recovered --state "$recovered/restore.json" --parent $PID --restore-backup $dump
if ($LASTEXITCODE -ne 0) { throw '备份恢复失败' }
Copy-Item -LiteralPath "$original/data" -Destination "$recovered/data" -Recurse
$env:PERSONARADAR_WORKSPACE = $recovered
& "$install/app.previous/PersonaRadar.exe"
Remove-Item Env:PERSONARADAR_WORKSPACE
```

数据库备份包含论文、画像和回执。PDF 与设置来自相应的资料目录副本。恢复完成后核对 `restore.json` 中的 `phase: restored`，再打开旧版程序。应用内更新下载完成后会自动核对 SHA-256，校验通过即可一键重启并静默安装，或点击「打开安装包目录」手动查看安装包。

## 构建与验收

构建机需要 Windows x64、Python 3.11+、Rust/MSVC、Tauri CLI、Node/pnpm 和 NSIS 3。运行 `python desktop/distribution/package_windows.py` 会校验上游归档、根据后端锁文件装配运行环境、构建前端和桌面程序并生成安装包。构建输出在 `dist/windows`；下载缓存和临时载荷在 `build/windows`。仅变更界面时可用 `--reuse-runtime` 复用已验证的后台载荷。

验证安装内容可运行 `python desktop/distribution/verify_install.py "<安装目录>\app\runtime"`。验收使用独立资料库、内置推理服务和只包含 Windows 系统目录的 PATH，覆盖首次启动与二次启动后的数据保留。

### 发布签名与国内镜像加速

应用内更新只信任带有效 Ed25519 签名的 `SHA256SUMS.txt`。公钥写在 `desktop/src-tauri/src/updates.rs` 的 `RELEASE_PUBLIC_KEY_HEX`，私钥只存放在维护者的离线备份和仓库 Secret `RELEASE_SIGNING_KEY`（PKCS#8 PEM）中，不进入仓库。发布工作流在打包后运行 `python desktop/distribution/sign_release.py dist/windows/SHA256SUMS.txt` 生成 `SHA256SUMS.txt.sig`，并与安装包一起上传至 GitHub Releases；当仓库配置了 `MODELSCOPE_DATASET_ID` 与 `MODELSCOPE_TOKEN` 时，发布流水线（及手动工作流 `Sync Release to ModelScope`）还会先在本地完成 Ed25519 验签与 SHA-256 核对，再把签名清单与安装包同步至魔搭社区公开仓库，并自动刷新 [GitHub Pages 官网](https://favio8.github.io/personaradar/) 的 `latest.json`。桌面更新器支持自动读取 Windows 系统代理、魔搭国内镜像优先 + GitHub 回退与 HTTP `Range` 断点续传；缺少签名、签名不符或安装包摘要与签名清单不一致时，应用一律拒绝自动安装。

更换密钥时，先用旧私钥签名一个内置新公钥的版本，之后的版本再改用新私钥签名。私钥丢失后，已安装的客户端无法再自动更新，只能手动下载安装包。

