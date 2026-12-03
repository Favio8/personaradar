# PersonaRadar 桌面工作台

先启动单人模式后端（默认 127.0.0.1:8000）。在「设置 → 连接」中配置大模型和 Zotero，或查看后端、当前模型和资料库的连接状态。
「通用」可以选择本地论文库或可写的 Zotero 子分类。「外观」能调整配色和动效，默认遵循系统减少动效设置。窗口按当前工作区宽 77%、高 84% 居中打开，右上角提供窗口控制。
模型配置保存后，新扫描会自动采用新值。设置保存在后端的 `data/workspace_settings` 私有目录，Compose 中通过同名卷与 Worker 共享，其中可能包含密钥。
Zotero 9 在「设置 → 高级」开启本地 API 后可浏览文件夹。写入指定文件夹可选择 Zotero Web 并配置个人库 ID 和密钥，或在支持本地写入的 Zotero 10+ 上授权。
Windows 需要 Rust、MSVC 构建工具、WebView2 和 Tauri v2 CLI（`cargo install tauri-cli --version "^2"`）。

- 在 `frontend/` 安装项目依赖，运行 `pnpm dev --host 127.0.0.1 --strictPort`。
- 在 `desktop/src-tauri/` 运行 `cargo tauri dev` 打开开发窗口。
- 构建时先在 `frontend/` 运行 `pnpm build`，再在 `desktop/src-tauri/` 运行 `cargo test` 和 `cargo build`。
- Windows 调试程序位于 `target/debug/personaradar-desktop.exe`。在仓库根目录运行 `python desktop/distribution/package_windows.py` 可构建包含本地运行环境的独立安装包。
- 桌面 WebView 优先读取本地存储 `personaradar_api_base`，其次读取构建变量 `VITE_API_BASE_URL`。托盘扫描使用默认本地后端。
- 关闭窗口后程序留在托盘。左键恢复窗口，右键打开状态面板，可查看最近扫描、模型和 Zotero，或发起扫描、检查更新和退出。
