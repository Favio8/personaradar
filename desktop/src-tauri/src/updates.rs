use ed25519_dalek::{Signature, VerifyingKey};
use reqwest::{Client, StatusCode, Url};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::io::{Read, Write};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
#[cfg(windows)]
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::Manager;

const RELEASES: &str = "https://api.github.com/repos/Favio8/personaradar/releases/latest";
const RELEASE_PAGE: &str = "https://github.com/Favio8/personaradar/releases/latest";
const DOWNLOADS: &str = "https://github.com/Favio8/personaradar/releases/download";
const WEBSITE_URL: &str = "https://favio8.github.io/personaradar/";
const PAGES_LATEST_URL: &str = "https://favio8.github.io/personaradar/latest.json";
const DEFAULT_MODELSCOPE_DATASET: &str = "Favio2046/PersonaRadar-Releases";
const MAX_METADATA_BYTES: usize = 64 * 1024;
const MAX_CHECKSUM_BYTES: usize = 16 * 1024;
const MAX_SIGNATURE_BYTES: usize = 1024;
/// Ed25519 key that signs every release's SHA256SUMS.txt. The private half is kept
/// offline and in the RELEASE_SIGNING_KEY GitHub secret, never in this repository.
/// desktop/distribution/sign_release.py reads this constant to refuse a mismatched key.
const RELEASE_PUBLIC_KEY_HEX: &str =
    "6a9253ad539bd770abe44c5b6bc25289977e61419bfcfbdac49ae794596abccc";
const MAX_INSTALLER_BYTES: usize = 512 * 1024 * 1024;
static API_PAUSE_UNTIL: AtomicU64 = AtomicU64::new(0);

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    body: Option<String>,
    assets: Vec<Asset>,
}

#[derive(Deserialize)]
struct Asset {
    name: String,
    digest: Option<String>,
}

#[derive(Deserialize)]
struct MirrorMetadata {
    tag: String,
    notes: Option<String>,
    installer_name: Option<String>,
    sha256: Option<String>,
    mirror_dataset: Option<String>,
    mirror_ready: Option<bool>,
}

#[derive(Clone, Debug)]
struct MirrorLookupResult {
    info: UpdateInfo,
    dataset: Option<String>,
    mirror_ready: Option<bool>,
}

struct CancelSignal {
    cancelled: AtomicBool,
    notify: tokio::sync::Notify,
}

impl CancelSignal {
    fn new() -> Self {
        Self {
            cancelled: AtomicBool::new(false),
            notify: tokio::sync::Notify::new(),
        }
    }

    fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
        self.notify.notify_waiters();
    }

    fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }

    async fn notified(&self) {
        loop {
            let fut = self.notify.notified();
            tokio::pin!(fut);
            fut.as_mut().enable();
            if self.is_cancelled() {
                return;
            }
            fut.await;
            if self.is_cancelled() {
                return;
            }
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum DownloadChannel {
    ModelScope,
    GitHub,
}

impl DownloadChannel {
    fn as_str(self) -> &'static str {
        match self {
            Self::ModelScope => "modelscope",
            Self::GitHub => "github",
        }
    }
}

#[derive(Clone, Debug)]
struct DownloadEndpoint {
    channel: DownloadChannel,
    base_url: String,
}

#[derive(Clone, Debug, Serialize)]
pub struct UpdateInfo {
    status: &'static str,
    current_version: String,
    latest_version: Option<String>,
    tag: Option<String>,
    notes: Option<String>,
    sha256: Option<String>,
    source: Option<&'static str>,
}

#[derive(Clone, Debug, Serialize, PartialEq)]
pub struct UpdateProgress {
    pub phase: String,
    pub tag: Option<String>,
    pub version: Option<String>,
    pub downloaded: u64,
    pub total: Option<u64>,
    pub percent: Option<f64>,
    pub speed_bps: Option<u64>,
    pub installer_path: Option<String>,
    pub error: Option<String>,
    pub source: Option<String>,
}

impl Default for UpdateProgress {
    fn default() -> Self {
        Self {
            phase: "idle".into(),
            tag: None,
            version: None,
            downloaded: 0,
            total: None,
            percent: None,
            speed_bps: None,
            installer_path: None,
            error: None,
            source: None,
        }
    }
}

#[derive(Clone, Debug)]
struct StagedInstaller {
    tag: String,
    path: PathBuf,
    sha256: String,
}

#[derive(Default)]
struct UpdateState {
    progress: UpdateProgress,
    staged: Option<StagedInstaller>,
    cancel: Option<Arc<CancelSignal>>,
    run_id: u64,
    mirror_dataset: Option<String>,
    mirror_ready_for_tag: Option<(String, bool)>,
}

#[derive(Default)]
pub struct UpdateManager {
    state: Mutex<UpdateState>,
    download_lock: tokio::sync::Mutex<()>,
}

impl UpdateManager {
    pub fn snapshot(&self) -> UpdateProgress {
        self.state
            .lock()
            .map(|guard| guard.progress.clone())
            .unwrap_or_default()
    }

    fn mirror_dataset(&self) -> Option<String> {
        self.state
            .lock()
            .ok()
            .and_then(|guard| guard.mirror_dataset.clone())
    }

    fn set_mirror_dataset(&self, dataset: Option<String>) {
        if let Some(ds) = dataset.filter(|value| valid_dataset_id(value)) {
            if let Ok(mut guard) = self.state.lock() {
                guard.mirror_dataset = Some(ds);
            }
        }
    }

    fn set_mirror_ready(&self, tag: Option<&str>, mirror_ready: Option<bool>) {
        if let Ok(mut guard) = self.state.lock() {
            match (tag, mirror_ready) {
                (Some(t), Some(ready)) => {
                    guard.mirror_ready_for_tag = Some((t.to_owned(), ready));
                }
                (Some(t), None) => {
                    if guard
                        .mirror_ready_for_tag
                        .as_ref()
                        .is_some_and(|(recorded, _)| recorded != t)
                    {
                        guard.mirror_ready_for_tag = None;
                    }
                }
                _ => {}
            }
        }
    }

    fn is_mirror_ready_for(&self, tag: &str) -> bool {
        self.state
            .lock()
            .ok()
            .and_then(|guard| {
                guard
                    .mirror_ready_for_tag
                    .as_ref()
                    .filter(|(recorded, _)| recorded == tag)
                    .map(|(_, ready)| *ready)
            })
            .unwrap_or(true)
    }

    fn is_current_job(&self, job_id: u64) -> bool {
        self.state
            .lock()
            .map(|guard| guard.run_id == job_id)
            .unwrap_or(false)
    }

    fn remove_pending_if_current(&self, job_id: u64, pending: &Path) {
        if self.is_current_job(job_id) {
            let _ = fs::remove_file(pending);
        }
    }

    fn update_if_current<F>(&self, job_id: u64, updater: F)
    where
        F: FnOnce(&mut UpdateProgress),
    {
        if let Ok(mut guard) = self.state.lock() {
            if guard.run_id == job_id {
                updater(&mut guard.progress);
            }
        }
    }

    fn set_error(&self, job_id: u64, message: impl Into<String>) {
        let message = message.into();
        self.update_if_current(job_id, |progress| {
            progress.phase = "error".into();
            progress.speed_bps = None;
            progress.error = Some(message);
        });
    }

    fn set_cancelled(&self, job_id: u64) {
        self.update_if_current(job_id, |progress| {
            progress.phase = "cancelled".into();
            progress.speed_bps = None;
            progress.error = None;
        });
    }

    fn finish_ready(
        &self,
        job_id: u64,
        cancel_flag: &CancelSignal,
        staged: StagedInstaller,
        size: u64,
    ) -> bool {
        if cancel_flag.is_cancelled() {
            return false;
        }
        if let Ok(mut guard) = self.state.lock() {
            if guard.run_id != job_id || cancel_flag.is_cancelled() {
                return false;
            }
            let path_text = staged.path.to_string_lossy().into_owned();
            guard.staged = Some(staged);
            guard.progress.phase = "ready".into();
            guard.progress.downloaded = size;
            guard.progress.total = Some(size);
            guard.progress.percent = Some(100.0);
            guard.progress.speed_bps = None;
            guard.progress.installer_path = Some(path_text);
            guard.progress.error = None;
            return true;
        }
        false
    }
}

fn stable_version(tag: &str) -> Option<[u64; 3]> {
    let version = tag.strip_prefix('v').unwrap_or(tag);
    let mut numbers = version.split('.');
    let mut parts = [0; 3];
    for part in &mut parts {
        let number = numbers.next()?;
        if number.is_empty()
            || !number.bytes().all(|byte| byte.is_ascii_digit())
            || (number.len() > 1 && number.starts_with('0'))
        {
            return None;
        }
        *part = number.parse().ok()?;
    }
    numbers.next().is_none().then_some(parts)
}

fn format_version(parts: [u64; 3]) -> String {
    format!("{}.{}.{}", parts[0], parts[1], parts[2])
}

fn installer_name(parts: [u64; 3]) -> String {
    format!(
        "PersonaRadar-{}.{}.{}-Windows-x64-Setup.exe",
        parts[0], parts[1], parts[2]
    )
}

fn valid_hash(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
}

fn valid_dataset_id(value: &str) -> bool {
    let value = value.trim();
    let Some((owner, name)) = value.split_once('/') else {
        return false;
    };
    if owner.is_empty() || name.is_empty() || name.contains('/') {
        return false;
    }
    let valid_segment = |seg: &str| {
        !matches!(seg, "." | "..")
            && !seg.contains("..")
            && seg
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
    };
    valid_segment(owner) && valid_segment(name)
}

fn configured_modelscope_dataset() -> Option<&'static str> {
    let raw = option_env!("PERSONARADAR_MODELSCOPE_DATASET")
        .unwrap_or(DEFAULT_MODELSCOPE_DATASET)
        .trim();
    valid_dataset_id(raw).then_some(raw)
}

fn modelscope_latest_url(dataset: &str) -> String {
    format!("https://modelscope.cn/datasets/{dataset}/resolve/master/latest.json")
}

fn modelscope_releases_base(dataset: &str) -> String {
    format!("https://modelscope.cn/datasets/{dataset}/resolve/master/releases")
}

fn build_download_endpoints(
    mirror_dataset: Option<&str>,
    prefer_mirror: bool,
) -> Vec<DownloadEndpoint> {
    let mut endpoints = Vec::with_capacity(2);
    let default_dataset = configured_modelscope_dataset();
    let mirror = mirror_dataset
        .filter(|value| valid_dataset_id(value))
        .or(default_dataset)
        .map(|ds| DownloadEndpoint {
            channel: DownloadChannel::ModelScope,
            base_url: modelscope_releases_base(ds),
        });
    let github = DownloadEndpoint {
        channel: DownloadChannel::GitHub,
        base_url: DOWNLOADS.to_owned(),
    };
    if prefer_mirror {
        if let Some(ms) = mirror {
            endpoints.push(ms);
        }
        endpoints.push(github);
    } else {
        endpoints.push(github);
        if let Some(ms) = mirror {
            endpoints.push(ms);
        }
    }
    endpoints
}

fn parse_content_range(header: &str, expected_start: u64) -> Option<u64> {
    let rest = header.trim().strip_prefix("bytes ")?;
    let (range, total) = rest.split_once('/')?;
    let (start, end) = range.split_once('-')?;
    let start: u64 = start.parse().ok()?;
    let end: u64 = end.parse().ok()?;
    let total: u64 = total.parse().ok()?;
    if start != expected_start
        || end < start
        || total <= end
        || total > MAX_INSTALLER_BYTES as u64
    {
        return None;
    }
    Some(total)
}

fn compute_percent(downloaded: u64, total: Option<u64>) -> Option<f64> {
    let total = total?;
    if total == 0 {
        return None;
    }
    let ratio = (downloaded as f64 / total as f64).clamp(0.0, 1.0);
    Some((ratio * 1000.0).round() / 10.0)
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file = fs::File::open(path).map_err(|_| "无法读取已下载的安装包")?;
    let mut hasher = Sha256::new();
    let mut buffer = [0u8; 64 * 1024];
    loop {
        let count = file.read(&mut buffer).map_err(|_| "校验安装包时读取失败")?;
        if count == 0 {
            break;
        }
        hasher.update(&buffer[..count]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

fn rename_with_retry(src: &Path, dst: &Path) -> Result<(), String> {
    for attempt in 0..6 {
        if dst.exists() {
            let _ = fs::remove_file(dst);
        }
        match fs::rename(src, dst) {
            Ok(()) => return Ok(()),
            Err(_) if attempt < 5 => std::thread::sleep(Duration::from_millis(200)),
            Err(_) => return Err("无法保存已验证的安装包".into()),
        }
    }
    Err("无法保存已验证的安装包".into())
}

#[cfg(any(windows, test))]
fn derive_install_dir(relaunch_exe: &Path) -> Option<PathBuf> {
    let app_dir = relaunch_exe.parent()?;
    if matches!(
        app_dir.file_name().and_then(|n| n.to_str()),
        Some("app" | "app.previous")
    ) {
        app_dir.parent().map(Path::to_path_buf)
    } else {
        None
    }
}

#[cfg(any(windows, test))]
fn resolve_relaunch_exe(current_exe: &Path, install_dir: Option<&Path>) -> PathBuf {
    install_dir
        .map(|dir| dir.join("app").join("PersonaRadar.exe"))
        .unwrap_or_else(|| current_exe.to_path_buf())
}

#[cfg(any(windows, test))]
fn base64_encode(bytes: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(bytes.len().div_ceil(3) * 4);
    for chunk in bytes.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let n = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((n >> 18) & 0x3F) as usize] as char);
        out.push(TABLE[((n >> 12) & 0x3F) as usize] as char);
        out.push(if chunk.len() > 1 {
            TABLE[((n >> 6) & 0x3F) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            TABLE[(n & 0x3F) as usize] as char
        } else {
            '='
        });
    }
    out
}

#[cfg(any(windows, test))]
fn encode_powershell_command(script: &str) -> String {
    let mut utf16le = Vec::with_capacity(script.len() * 2);
    for unit in script.encode_utf16() {
        utf16le.extend_from_slice(&unit.to_le_bytes());
    }
    base64_encode(&utf16le)
}

#[cfg(any(windows, test))]
fn build_windows_update_script(app_pid: u32, supervisor_pid: Option<u32>) -> String {
    let sup_pid = supervisor_pid.unwrap_or(0);
    format!(
        concat!(
            "$ErrorActionPreference = 'Continue'\r\n",
            "$appPid = {app_pid}\r\n",
            "$supPid = {sup_pid}\r\n",
            "$installer = $env:PR_INSTALLER\r\n",
            "$installDir = $env:PR_INSTALL_DIR\r\n",
            "$relaunch = if ($installDir) {{ Join-Path $installDir 'app\\PersonaRadar.exe' }} else {{ $env:PR_RELAUNCH }}\r\n",
            "$logPath = $env:PR_UPDATE_LOG\r\n",
            "$expectedHash = $env:PR_SHA256\r\n",
            "$targetVer = if ($env:PR_TARGET_VERSION) {{ $env:PR_TARGET_VERSION }} else {{ '新版本' }}\r\n",
            "function Write-Log([string]$msg) {{\r\n",
            "  if ($logPath) {{\r\n",
            "    try {{ Add-Content -LiteralPath $logPath -Value \"$(Get-Date -Format 's') $msg\" -Encoding UTF8 }} catch {{}}\r\n",
            "  }}\r\n",
            "}}\r\n",
            "function Lock-Installer {{\r\n",
            "  # Hash through a handle that blocks writers and keep it open while the\r\n",
            "  # installer runs, so the verified bytes are the bytes that execute.\r\n",
            "  try {{\r\n",
            "    $stream = [System.IO.File]::Open($installer, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)\r\n",
            "    $sha = [System.Security.Cryptography.SHA256]::Create()\r\n",
            "    $actual = [System.BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '')\r\n",
            "    if ($expectedHash -and $actual -ieq $expectedHash) {{ return ,$stream }}\r\n",
            "    $stream.Dispose()\r\n",
            "    Write-Log \"Installer hash mismatch before launch actual=$actual\"\r\n",
            "  }} catch {{\r\n",
            "    Write-Log \"Cannot verify installer before launch: $_\"\r\n",
            "  }}\r\n",
            "  return $null\r\n",
            "}}\r\n",
            "function Start-PersonaRadar {{\r\n",
            "  $target = if ($installDir) {{ Join-Path $installDir 'app\\PersonaRadar.exe' }} else {{ $relaunch }}\r\n",
            "  if ($target -and (Test-Path -LiteralPath $target)) {{\r\n",
            "    Start-Process -FilePath $target\r\n",
            "  }} elseif ($relaunch -and (Test-Path -LiteralPath $relaunch)) {{\r\n",
            "    Start-Process -FilePath $relaunch\r\n",
            "  }} else {{\r\n",
            "    $fallback = Join-Path $env:LOCALAPPDATA 'Programs\\PersonaRadar Studio\\app\\PersonaRadar.exe'\r\n",
            "    if (Test-Path -LiteralPath $fallback) {{ Start-Process -FilePath $fallback }}\r\n",
            "  }}\r\n",
            "}}\r\n",
            "function Start-InteractiveInstaller {{\r\n",
            "  try {{\r\n",
            "    if ($installDir) {{\r\n",
            "      Start-Process -FilePath $installer -ArgumentList \"/D=$installDir\"\r\n",
            "    }} else {{\r\n",
            "      Start-Process -FilePath $installer\r\n",
            "    }}\r\n",
            "  }} catch {{}}\r\n",
            "}}\r\n",
            "Write-Log \"Start update handoff appPid=$appPid supPid=$supPid target=$targetVer\"\r\n",
            "$uiOk = $false\r\n",
            "try {{\r\n",
            "  Add-Type -AssemblyName System.Windows.Forms\r\n",
            "  Add-Type -AssemblyName System.Drawing\r\n",
            "  [System.Windows.Forms.Application]::EnableVisualStyles()\r\n",
            "  $uiOk = $true\r\n",
            "}} catch {{\r\n",
            "  Write-Log \"WinForms unavailable: $_\"\r\n",
            "}}\r\n",
            "if (-not $uiOk) {{\r\n",
            "  if ($appPid -gt 0) {{ try {{ Wait-Process -Id $appPid -Timeout 30 -ErrorAction SilentlyContinue }} catch {{}} }}\r\n",
            "  if ($supPid -gt 0) {{ try {{ Wait-Process -Id $supPid -Timeout 90 -ErrorAction SilentlyContinue }} catch {{}} }}\r\n",
            "  Start-Sleep -Milliseconds 1200\r\n",
            "  $script:lockStream = Lock-Installer\r\n",
            "  if (-not $script:lockStream) {{ Start-PersonaRadar; exit 1 }}\r\n",
            "  $nsisArgs = if ($installDir) {{ \"/S /D=$installDir\" }} else {{ '/S' }}\r\n",
            "  $psi = New-Object System.Diagnostics.ProcessStartInfo\r\n",
            "  $psi.FileName = $installer\r\n",
            "  $psi.Arguments = $nsisArgs\r\n",
            "  $psi.UseShellExecute = $false\r\n",
            "  $proc = [System.Diagnostics.Process]::Start($psi)\r\n",
            "  $proc.WaitForExit()\r\n",
            "  Write-Log \"Headless silent installer exited code=$($proc.ExitCode)\"\r\n",
            "  if ($proc.ExitCode -eq 0) {{ Start-PersonaRadar }} else {{ Start-InteractiveInstaller }}\r\n",
            "  exit 0\r\n",
            "}}\r\n",
            "$form = New-Object System.Windows.Forms.Form\r\n",
            "$form.Text = 'PersonaRadar 更新安装'\r\n",
            "$form.ClientSize = New-Object System.Drawing.Size(460, 178)\r\n",
            "$form.StartPosition = 'CenterScreen'\r\n",
            "$form.FormBorderStyle = 'FixedDialog'\r\n",
            "$form.MaximizeBox = $false\r\n",
            "$form.MinimizeBox = $true\r\n",
            "$form.TopMost = $true\r\n",
            "$form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Font\r\n",
            "$form.BackColor = [System.Drawing.Color]::FromArgb(245, 241, 232)\r\n",
            "$titleLbl = New-Object System.Windows.Forms.Label\r\n",
            "$titleLbl.Text = \"正在更新 PersonaRadar 至 v$targetVer\"\r\n",
            "$titleLbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 11.5, [System.Drawing.FontStyle]::Bold)\r\n",
            "$titleLbl.ForeColor = [System.Drawing.Color]::FromArgb(27, 29, 34)\r\n",
            "$titleLbl.Location = New-Object System.Drawing.Point(24, 20)\r\n",
            "$titleLbl.Size = New-Object System.Drawing.Size(412, 28)\r\n",
            "$form.Controls.Add($titleLbl)\r\n",
            "$statusLbl = New-Object System.Windows.Forms.Label\r\n",
            "$statusLbl.Text = '正在安全退出主程序与本地服务…'\r\n",
            "$statusLbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.2)\r\n",
            "$statusLbl.ForeColor = [System.Drawing.Color]::FromArgb(79, 75, 67)\r\n",
            "$statusLbl.Location = New-Object System.Drawing.Point(24, 54)\r\n",
            "$statusLbl.Size = New-Object System.Drawing.Size(346, 24)\r\n",
            "$form.Controls.Add($statusLbl)\r\n",
            "$pctLbl = New-Object System.Windows.Forms.Label\r\n",
            "$pctLbl.Text = '8%'\r\n",
            "$pctLbl.TextAlign = [System.Drawing.ContentAlignment]::MiddleRight\r\n",
            "$pctLbl.Font = New-Object System.Drawing.Font('Consolas', 9.5, [System.Drawing.FontStyle]::Bold)\r\n",
            "$pctLbl.ForeColor = [System.Drawing.Color]::FromArgb(181, 56, 42)\r\n",
            "$pctLbl.Location = New-Object System.Drawing.Point(374, 54)\r\n",
            "$pctLbl.Size = New-Object System.Drawing.Size(62, 24)\r\n",
            "$form.Controls.Add($pctLbl)\r\n",
            "$bar = New-Object System.Windows.Forms.ProgressBar\r\n",
            "$bar.Location = New-Object System.Drawing.Point(24, 86)\r\n",
            "$bar.Size = New-Object System.Drawing.Size(412, 18)\r\n",
            "$bar.Minimum = 0\r\n",
            "$bar.Maximum = 100\r\n",
            "$bar.Value = 8\r\n",
            "$form.Controls.Add($bar)\r\n",
            "$hintLbl = New-Object System.Windows.Forms.Label\r\n",
            "$hintLbl.Text = '个人科研画像、论文数据与本地模型将完整保留，安装完成后会自动启动新版本。'\r\n",
            "$hintLbl.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 8.5)\r\n",
            "$hintLbl.ForeColor = [System.Drawing.Color]::FromArgb(107, 102, 92)\r\n",
            "$hintLbl.Location = New-Object System.Drawing.Point(24, 116)\r\n",
            "$hintLbl.Size = New-Object System.Drawing.Size(412, 42)\r\n",
            "$form.Controls.Add($hintLbl)\r\n",
            "$script:stage = 'wait_app'\r\n",
            "$script:stageAt = Get-Date\r\n",
            "$script:installProc = $null\r\n",
            "$script:lockStream = $null\r\n",
            "$script:doneAt = $null\r\n",
            "function Set-Progress([int]$val, [string]$msg) {{\r\n",
            "  $clamped = [Math]::Max(0, [Math]::Min(100, $val))\r\n",
            "  $bar.Value = $clamped\r\n",
            "  $pctLbl.Text = \"$clamped%\"\r\n",
            "  if ($msg) {{ $statusLbl.Text = $msg }}\r\n",
            "}}\r\n",
            "function Test-PidAlive([int]$procId) {{\r\n",
            "  if ($procId -le 0) {{ return $false }}\r\n",
            "  try {{ $null = Get-Process -Id $procId -ErrorAction Stop; return $true }} catch {{ return $false }}\r\n",
            "}}\r\n",
            "$form.Add_FormClosing({{\r\n",
            "  if ($script:stage -eq 'installing') {{\r\n",
            "    $_.Cancel = $true\r\n",
            "    $hintLbl.Text = '正在写入新版本文件，请等待安装完成后自动关闭…'\r\n",
            "  }}\r\n",
            "}})\r\n",
            "$timer = New-Object System.Windows.Forms.Timer\r\n",
            "$timer.Interval = 250\r\n",
            "$timer.Add_Tick({{\r\n",
            "  $elapsed = ((Get-Date) - $script:stageAt).TotalSeconds\r\n",
            "  switch ($script:stage) {{\r\n",
            "    'wait_app' {{\r\n",
            "      if (-not (Test-PidAlive $appPid) -or $elapsed -ge 30) {{\r\n",
            "        $script:stage = 'wait_sup'\r\n",
            "        $script:stageAt = Get-Date\r\n",
            "        Set-Progress 16 '正在等待本地数据库与后台服务安全退出…'\r\n",
            "      }} else {{\r\n",
            "        Set-Progress ([Math]::Min(15, 8 + [int]($elapsed * 0.5))) ''\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "    'wait_sup' {{\r\n",
            "      if (-not (Test-PidAlive $supPid) -or $elapsed -ge 90) {{\r\n",
            "        $script:stage = 'settle'\r\n",
            "        $script:stageAt = Get-Date\r\n",
            "        Set-Progress 24 '本地服务已安全退出，正在启动安装程序…'\r\n",
            "      }} else {{\r\n",
            "        Set-Progress ([Math]::Min(23, 16 + [int]($elapsed * 0.4))) ''\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "    'settle' {{\r\n",
            "      if ($elapsed -ge 1.0 -and -not $script:lockStream) {{\r\n",
            "        $script:lockStream = Lock-Installer\r\n",
            "        if (-not $script:lockStream) {{\r\n",
            "          $script:stage = 'failed'\r\n",
            "          Set-Progress 100 '安装包校验未通过，已取消本次安装。'\r\n",
            "          $hintLbl.Text = \"正在重新打开当前版本，可稍后重新下载更新。日志：$logPath\"\r\n",
            "          Start-PersonaRadar\r\n",
            "          $script:doneAt = Get-Date\r\n",
            "          return\r\n",
            "        }}\r\n",
            "      }}\r\n",
            "      if ($elapsed -ge 1.0) {{\r\n",
            "        $nsisArgs = if ($installDir) {{ \"/S /D=$installDir\" }} else {{ '/S' }}\r\n",
            "        Write-Log \"Running silent installer args=$nsisArgs\"\r\n",
            "        try {{\r\n",
            "          $psi = New-Object System.Diagnostics.ProcessStartInfo\r\n",
            "          $psi.FileName = $installer\r\n",
            "          $psi.Arguments = $nsisArgs\r\n",
            "          $psi.UseShellExecute = $false\r\n",
            "          $script:installProc = [System.Diagnostics.Process]::Start($psi)\r\n",
            "          $script:stage = 'installing'\r\n",
            "          $script:stageAt = Get-Date\r\n",
            "          Set-Progress 30 '正在解压并覆盖安装新版本工作台…'\r\n",
            "        }} catch {{\r\n",
            "          Write-Log \"Failed to start silent installer: $_\"\r\n",
            "          $script:stage = 'failed'\r\n",
            "          Set-Progress 100 '自动安装启动失败，正在打开安装向导…'\r\n",
            "          $hintLbl.Text = \"请在安装向导中完成升级。日志：$logPath\"\r\n",
            "          Start-InteractiveInstaller\r\n",
            "          $script:doneAt = Get-Date\r\n",
            "        }}\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "    'installing' {{\r\n",
            "      if ($script:installProc -and $script:installProc.HasExited) {{\r\n",
            "        $exitCode = $script:installProc.ExitCode\r\n",
            "        Write-Log \"Silent installer exited with code=$exitCode\"\r\n",
            "        if ($exitCode -eq 0) {{\r\n",
            "          $titleLbl.Text = \"PersonaRadar v$targetVer 安装完成\"\r\n",
            "          $pctLbl.ForeColor = [System.Drawing.Color]::FromArgb(63, 125, 90)\r\n",
            "          Set-Progress 100 '更新成功！正在重新启动 PersonaRadar…'\r\n",
            "          $hintLbl.Text = '新版本即将自动打开，本窗口将在片刻后关闭。'\r\n",
            "          Start-PersonaRadar\r\n",
            "          $script:stage = 'done'\r\n",
            "          $script:doneAt = Get-Date\r\n",
            "        }} else {{\r\n",
            "          Write-Log 'Silent upgrade failed; launching interactive installer fallback'\r\n",
            "          Set-Progress 100 \"静默安装未完成（退出码 $exitCode），正在打开安装向导…\"\r\n",
            "          $hintLbl.Text = \"请在弹出的安装向导中继续完成升级。日志：$logPath\"\r\n",
            "          Start-InteractiveInstaller\r\n",
            "          $script:stage = 'failed'\r\n",
            "          $script:doneAt = Get-Date\r\n",
            "        }}\r\n",
            "      }} else {{\r\n",
            "        $secs = [int]$elapsed\r\n",
            "        $pct = [Math]::Min(94, 30 + [int](64 * (1 - [Math]::Exp(-$elapsed / 18.0))))\r\n",
            "        Set-Progress $pct \"正在安装新版本与本地运行环境（已用时 $secs 秒）…\"\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "    'done' {{\r\n",
            "      if ($script:doneAt -and ((Get-Date) - $script:doneAt).TotalSeconds -ge 2.2) {{\r\n",
            "        $timer.Stop()\r\n",
            "        $form.Close()\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "    'failed' {{\r\n",
            "      if ($script:doneAt -and ((Get-Date) - $script:doneAt).TotalSeconds -ge 4.0) {{\r\n",
            "        $timer.Stop()\r\n",
            "        $form.Close()\r\n",
            "      }}\r\n",
            "    }}\r\n",
            "  }}\r\n",
            "}})\r\n",
            "$form.Add_Shown({{ $timer.Start() }})\r\n",
            "[void]$form.ShowDialog()\r\n",
            "$timer.Dispose()\r\n",
            "$form.Dispose()\r\n",
            "Write-Log \"Updater UI finished stage=$($script:stage)\"\r\n"
        ),
        app_pid = app_pid,
        sup_pid = sup_pid,
    )
}

#[cfg(windows)]
fn powershell_executable() -> PathBuf {
    if let Some(root) = std::env::var_os("SystemRoot") {
        let candidate = PathBuf::from(root)
            .join("System32")
            .join("WindowsPowerShell")
            .join("v1.0")
            .join("powershell.exe");
        if candidate.is_file() {
            return candidate;
        }
    }
    PathBuf::from("powershell.exe")
}

fn release_tag(url: &Url) -> Option<String> {
    if url.scheme() != "https"
        || url.host_str() != Some("github.com")
        || url.port_or_known_default() != Some(443)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
    {
        return None;
    }
    let parts: Vec<_> = url.path_segments()?.collect();
    match parts.as_slice() {
        [owner, repo, "releases", "tag", tag]
            if owner.eq_ignore_ascii_case("Favio8")
                && repo.eq_ignore_ascii_case("personaradar")
                && stable_version(tag).is_some() =>
        {
            Some((*tag).to_owned())
        }
        _ => None,
    }
}

fn manifest_digest(manifest: &str, name: &str) -> Option<String> {
    let mut entries = manifest.lines().filter_map(|line| {
        let mut fields = line.split_whitespace();
        let digest = fields.next()?;
        let filename = fields.next()?.trim_start_matches('*');
        (filename == name && fields.next().is_none() && valid_hash(digest))
            .then(|| digest.to_ascii_lowercase())
    });
    let value = entries.next()?;
    entries.next().is_none().then_some(value)
}

fn describe_release(current: String, release: Option<Release>) -> Result<UpdateInfo, String> {
    let mut result = UpdateInfo {
        status: "unpublished",
        current_version: current,
        latest_version: None,
        tag: None,
        notes: None,
        sha256: None,
        source: Some("github"),
    };
    let Some(release) = release else {
        return Ok(result);
    };
    let published = stable_version(&release.tag_name).ok_or("发布版本格式无效")?;
    let current = stable_version(&result.current_version).ok_or("本机版本格式无效")?;
    result.latest_version = Some(format_version(published));
    if published <= current {
        result.status = "current";
        return Ok(result);
    }
    result.notes = release
        .body
        .map(|notes| notes.chars().take(4_000).collect());
    if let Some(asset) = release
        .assets
        .iter()
        .find(|a| a.name == installer_name(published))
    {
        result.status = "available";
        result.tag = Some(release.tag_name);
        result.sha256 = asset.digest.as_deref().and_then(|digest| {
            digest
                .strip_prefix("sha256:")
                .filter(|hash| valid_hash(hash))
                .map(str::to_owned)
        });
    } else {
        result.status = "installer_missing";
    }
    Ok(result)
}

fn describe_mirror_metadata(
    current: String,
    meta: MirrorMetadata,
    source: &'static str,
) -> Result<MirrorLookupResult, String> {
    let published = stable_version(&meta.tag).ok_or("镜像发布版本格式无效")?;
    let expected_name = installer_name(published);
    if let Some(name) = meta.installer_name.as_deref() {
        if name != expected_name {
            return Err("镜像安装包名称不匹配".into());
        }
    }
    let digest = meta
        .sha256
        .as_deref()
        .filter(|hash| valid_hash(hash))
        .map(|hash| format!("sha256:{}", hash.to_ascii_lowercase()));
    let mut info = describe_release(
        current,
        Some(Release {
            tag_name: meta.tag,
            body: meta.notes,
            assets: vec![Asset {
                name: expected_name,
                digest,
            }],
        }),
    )?;
    info.source = Some(source);
    let dataset = meta
        .mirror_dataset
        .map(|value| value.trim().to_owned())
        .filter(|value| valid_dataset_id(value));
    Ok(MirrorLookupResult {
        info,
        dataset,
        mirror_ready: meta.mirror_ready,
    })
}

fn merge_mirror_results(
    results: Vec<Result<MirrorLookupResult, String>>,
) -> Result<MirrorLookupResult, String> {
    let mut last_err = "镜像更新清单暂不可用".to_string();
    let mut best: Option<MirrorLookupResult> = None;

    for res in results {
        match res {
            Ok(candidate) => {
                best = Some(match best {
                    None => candidate,
                    Some(prev) => {
                        let prev_ver = prev.info.latest_version.clone();
                        let cand_ver = candidate.info.latest_version.clone();
                        let prev_source = prev.info.source;
                        let cand_source = candidate.info.source;
                        let prev_ds = prev.dataset.clone();
                        let cand_ds = candidate.dataset.clone();
                        let prev_ready = prev.mirror_ready;
                        let cand_ready = candidate.mirror_ready;

                        let chosen = pick_newer_update(prev.info, Some(candidate.info));
                        let same_ver = prev_ver.is_some() && prev_ver == cand_ver;
                        let chosen_is_cand = chosen.latest_version == cand_ver
                            && (!same_ver || chosen.source == cand_source);

                        let dataset = if chosen_is_cand {
                            cand_ds.or(prev_ds)
                        } else {
                            prev_ds.or(cand_ds)
                        };
                        let mirror_ready = if same_ver {
                            // If ModelScope itself already serves this exact tag in latest.json,
                            // its files are present unless explicitly marked false.
                            if (prev_source == Some("modelscope") && prev_ready != Some(false))
                                || (cand_source == Some("modelscope") && cand_ready != Some(false))
                            {
                                Some(true)
                            } else if prev_ready == Some(false) || cand_ready == Some(false) {
                                Some(false)
                            } else {
                                cand_ready.or(prev_ready)
                            }
                        } else if chosen_is_cand {
                            cand_ready
                        } else {
                            prev_ready
                        };

                        MirrorLookupResult {
                            info: chosen,
                            dataset,
                            mirror_ready,
                        }
                    }
                });
            }
            Err(err) => last_err = err,
        }
    }

    best.ok_or(last_err)
}

fn pick_newer_update(primary: UpdateInfo, secondary: Option<UpdateInfo>) -> UpdateInfo {
    let Some(other) = secondary else {
        return primary;
    };
    let primary_ver = primary.latest_version.as_deref().and_then(stable_version);
    let other_ver = other.latest_version.as_deref().and_then(stable_version);
    match (primary_ver, other_ver) {
        (Some(a), Some(b)) if b > a => other,
        (Some(a), Some(b)) if a > b => primary,
        (None, Some(_)) => other,
        (Some(_), None) => primary,
        _ => {
            if primary.status != "available" && other.status == "available" {
                other
            } else if primary.notes.is_none() && other.notes.is_some() {
                other
            } else if primary.sha256.is_none() && other.sha256.is_some() {
                other
            } else {
                primary
            }
        }
    }
}

fn asset_redirect_allowed_for(channel: DownloadChannel, url: &Url) -> bool {
    if url.scheme() != "https"
        || url.port_or_known_default() != Some(443)
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return false;
    }
    match (channel, url.host_str()) {
        (
            DownloadChannel::GitHub,
            Some(
                "github.com"
                    | "release-assets.githubusercontent.com"
                    | "objects.githubusercontent.com",
            ),
        ) => true,
        (DownloadChannel::ModelScope, Some(host)) => {
            let lower = host.to_ascii_lowercase();
            lower == "modelscope.cn" || lower.ends_with(".modelscope.cn")
        }
        _ => false,
    }
}

fn metadata_redirect_allowed(url: &Url) -> bool {
    if asset_redirect_allowed_for(DownloadChannel::ModelScope, url) {
        return true;
    }
    url.scheme() == "https"
        && url.port_or_known_default() == Some(443)
        && url.username().is_empty()
        && url.password().is_none()
        && url
            .host_str()
            .is_some_and(|host| host.eq_ignore_ascii_case("favio8.github.io"))
}

fn asset_redirect_policy_for(channel: DownloadChannel) -> reqwest::redirect::Policy {
    reqwest::redirect::Policy::custom(move |attempt| {
        if attempt.previous().len() < 4 && asset_redirect_allowed_for(channel, attempt.url()) {
            attempt.follow()
        } else {
            attempt.stop()
        }
    })
}

fn metadata_client(timeout: Duration) -> reqwest::Result<Client> {
    let policy = reqwest::redirect::Policy::custom(|attempt| {
        if attempt.previous().len() < 4 && metadata_redirect_allowed(attempt.url()) {
            attempt.follow()
        } else {
            attempt.stop()
        }
    });
    Client::builder()
        .connect_timeout(Duration::from_secs(6))
        .timeout(timeout)
        .user_agent("PersonaRadar Desktop")
        .redirect(policy)
        .build()
}

fn asset_client_for(channel: DownloadChannel, timeout: Duration) -> reqwest::Result<Client> {
    Client::builder()
        .connect_timeout(Duration::from_secs(10))
        .timeout(timeout)
        .user_agent("PersonaRadar Desktop")
        .redirect(asset_redirect_policy_for(channel))
        .build()
}

fn installer_client_for(channel: DownloadChannel) -> reqwest::Result<Client> {
    Client::builder()
        .connect_timeout(Duration::from_secs(15))
        .read_timeout(Duration::from_secs(45))
        .user_agent("PersonaRadar Desktop")
        .redirect(asset_redirect_policy_for(channel))
        .build()
}

#[derive(Debug, PartialEq, Eq)]
enum FetchSmallError {
    NotFound,
    Network,
    TooLarge,
}

async fn fetch_small_once(
    client: &Client,
    url: &str,
    limit: usize,
) -> Result<Vec<u8>, FetchSmallError> {
    let mut response = client
        .get(url)
        .send()
        .await
        .map_err(|_| FetchSmallError::Network)?;
    if response.status() == StatusCode::NOT_FOUND {
        return Err(FetchSmallError::NotFound);
    }
    if !response.status().is_success() {
        return Err(FetchSmallError::Network);
    }
    if response
        .content_length()
        .is_some_and(|size| size > limit as u64)
    {
        return Err(FetchSmallError::TooLarge);
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response
        .chunk()
        .await
        .map_err(|_| FetchSmallError::Network)?
    {
        if bytes.len() + chunk.len() > limit {
            return Err(FetchSmallError::TooLarge);
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}

async fn fetch_small(client: &Client, url: &str, limit: usize) -> Result<Vec<u8>, FetchSmallError> {
    let mut last_err = FetchSmallError::Network;
    for delay_secs in [0_u64, 1, 2] {
        if delay_secs > 0 {
            tokio::time::sleep(Duration::from_secs(delay_secs)).await;
        }
        match fetch_small_once(client, url, limit).await {
            Ok(bytes) => return Ok(bytes),
            Err(FetchSmallError::Network) => last_err = FetchSmallError::Network,
            Err(err) => return Err(err),
        }
    }
    Err(last_err)
}

fn decode_hex<const N: usize>(text: &str) -> Option<[u8; N]> {
    let text = text.trim();
    if text.len() != N * 2 || !text.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let mut out = [0u8; N];
    for (index, byte) in out.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[index * 2..index * 2 + 2], 16).ok()?;
    }
    Some(out)
}

/// Verify the detached signature over the exact manifest bytes.
fn manifest_signed_by(manifest: &[u8], signature_text: &[u8], public_key_hex: &str) -> bool {
    let Some(key) = decode_hex::<32>(public_key_hex) else {
        return false;
    };
    let Ok(key) = VerifyingKey::from_bytes(&key) else {
        return false;
    };
    let Some(signature) = std::str::from_utf8(signature_text)
        .ok()
        .and_then(decode_hex::<64>)
    else {
        return false;
    };
    key.verify_strict(manifest, &Signature::from_bytes(&signature))
        .is_ok()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum SignedDigestError {
    NotFound(&'static str),
    Network(&'static str),
    Invalid(&'static str),
}

impl SignedDigestError {
    fn message(self) -> &'static str {
        match self {
            Self::NotFound(msg) | Self::Network(msg) | Self::Invalid(msg) => msg,
        }
    }
}

/// Checksum of `filename` from the release's signed SHA256SUMS.txt.
///
/// The GitHub asset digest and the manifest are both served by the release
/// itself, so neither proves who built the installer. Only a manifest signed by
/// RELEASE_PUBLIC_KEY_HEX is trusted.
async fn signed_digest_from_url(
    client: &Client,
    base_url: &str,
    tag: &str,
    filename: &str,
) -> Result<String, SignedDigestError> {
    let manifest = fetch_small(
        client,
        &format!("{base_url}/{tag}/SHA256SUMS.txt"),
        MAX_CHECKSUM_BYTES,
    )
    .await
    .map_err(|err| match err {
        FetchSmallError::NotFound => {
            SignedDigestError::NotFound("此版本缺少安装包校验清单，已停止自动更新")
        }
        FetchSmallError::Network => {
            SignedDigestError::Network("下载安装包校验清单超时或网络中断，请稍后重试")
        }
        FetchSmallError::TooLarge => {
            SignedDigestError::Invalid("安装包校验清单大小异常，已停止自动更新")
        }
    })?;
    let signature = fetch_small(
        client,
        &format!("{base_url}/{tag}/SHA256SUMS.txt.sig"),
        MAX_SIGNATURE_BYTES,
    )
    .await
    .map_err(|err| match err {
        FetchSmallError::NotFound => {
            SignedDigestError::NotFound("此版本缺少发布签名，已停止自动更新")
        }
        FetchSmallError::Network => {
            SignedDigestError::Network("下载发布签名超时或网络中断，请稍后重试")
        }
        FetchSmallError::TooLarge => {
            SignedDigestError::Invalid("发布签名文件大小异常，已停止自动更新")
        }
    })?;
    if !manifest_signed_by(&manifest, &signature, RELEASE_PUBLIC_KEY_HEX) {
        return Err(SignedDigestError::Invalid("发布签名校验失败，已停止自动更新"));
    }
    let manifest = std::str::from_utf8(&manifest)
        .map_err(|_| SignedDigestError::Invalid("安装包校验清单格式无效"))?;
    manifest_digest(manifest, filename)
        .ok_or(SignedDigestError::NotFound("校验清单中没有此安装包"))
}

async fn signed_digest_from_endpoints(
    endpoints: &[DownloadEndpoint],
    tag: &str,
    filename: &str,
    override_client: Option<&Client>,
) -> Result<String, SignedDigestError> {
    let mut last_err = SignedDigestError::Network("无法建立更新校验连接");
    for endpoint in endpoints {
        let owned_client;
        let client = match override_client {
            Some(c) => c,
            None => match asset_client_for(endpoint.channel, Duration::from_secs(20)) {
                Ok(c) => {
                    owned_client = c;
                    &owned_client
                }
                Err(_) => {
                    last_err = SignedDigestError::Network("无法建立更新校验连接");
                    continue;
                }
            },
        };
        match signed_digest_from_url(client, &endpoint.base_url, tag, filename).await {
            Ok(digest) => return Ok(digest),
            Err(err) => last_err = err,
        }
    }
    Err(last_err)
}

async fn check_public_release_with_endpoints(
    client: &Client,
    current: String,
    api_found_no_release: bool,
    release_page: &str,
    digest_endpoints: &[DownloadEndpoint],
    digest_client: Option<&Client>,
) -> Result<UpdateInfo, String> {
    let response = client
        .get(release_page)
        .send()
        .await
        .map_err(|_| "暂时无法连接 GitHub 发布页，请稍后重试")?;
    let location = response
        .headers()
        .get(reqwest::header::LOCATION)
        .and_then(|header| header.to_str().ok())
        .and_then(|location| response.url().join(location).ok());
    let tag = response
        .status()
        .is_redirection()
        .then(|| location.as_ref().and_then(release_tag))
        .flatten();
    let Some(tag) = tag else {
        if api_found_no_release
            && (response.status() == StatusCode::NOT_FOUND
                || location.as_ref().is_some_and(|url| {
                    url.as_str()
                        .eq_ignore_ascii_case("https://github.com/Favio8/personaradar/releases")
                }))
        {
            return describe_release(current, None);
        }
        return Err("暂时无法读取 GitHub 的最新版本，可打开发布页查看".into());
    };
    let published = stable_version(&tag).ok_or("发布版本格式无效")?;
    let installed = stable_version(&current).ok_or("本机版本格式无效")?;
    let mut assets = vec![];
    if published > installed {
        let name = installer_name(published);
        match signed_digest_from_endpoints(digest_endpoints, &tag, &name, digest_client).await {
            Ok(digest) => {
                assets.push(Asset {
                    name,
                    digest: Some(format!("sha256:{digest}")),
                });
            }
            Err(SignedDigestError::NotFound(_)) => {}
            Err(err) => return Err(err.message().to_string()),
        }
    }
    describe_release(
        current,
        Some(Release {
            tag_name: tag,
            body: None,
            assets,
        }),
    )
}

async fn check_public_release(
    client: &Client,
    current: String,
    api_found_no_release: bool,
    release_page: &str,
) -> Result<UpdateInfo, String> {
    let endpoints = build_download_endpoints(None, true);
    check_public_release_with_endpoints(
        client,
        current,
        api_found_no_release,
        release_page,
        &endpoints,
        None,
    )
    .await
}

fn rate_pause_until(response: &reqwest::Response, now: u64) -> u64 {
    let seconds = response
        .headers()
        .get("retry-after")
        .and_then(|value| value.to_str().ok()?.parse::<u64>().ok())
        .unwrap_or(60);
    let reset = response
        .headers()
        .get("x-ratelimit-reset")
        .and_then(|value| value.to_str().ok()?.parse::<u64>().ok())
        .unwrap_or(now);
    now.saturating_add(seconds).max(reset)
}

async fn lookup_update(
    client: &Client,
    current: String,
    api_url: &str,
    release_page: &str,
    pause_until: &AtomicU64,
) -> Result<UpdateInfo, String> {
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let mut missing = false;
    if now >= pause_until.load(Ordering::Relaxed) {
        if let Ok(response) = client.get(api_url).send().await {
            match response.status() {
                StatusCode::OK => {
                    if let Ok(release) = response.json().await {
                        if let Ok(info) = describe_release(current.clone(), Some(release)) {
                            return Ok(info);
                        }
                    }
                }
                StatusCode::NOT_FOUND => missing = true,
                StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS => {
                    pause_until.fetch_max(rate_pause_until(&response, now), Ordering::Relaxed);
                }
                _ => {}
            }
        }
    }
    check_public_release(client, current, missing, release_page).await
}

async fn fetch_mirror_metadata(
    client: &Client,
    url: &str,
    current: String,
    source: &'static str,
) -> Result<MirrorLookupResult, String> {
    let bytes = fetch_small_once(client, url, MAX_METADATA_BYTES)
        .await
        .map_err(|_| "镜像更新清单暂不可用".to_string())?;
    let meta: MirrorMetadata =
        serde_json::from_slice(&bytes).map_err(|_| "镜像更新清单格式无效".to_string())?;
    describe_mirror_metadata(current, meta, source)
}

async fn lookup_fast_mirrors(
    client: &Client,
    current: String,
    mirror_urls: &[(&'static str, String)],
) -> Result<MirrorLookupResult, String> {
    if mirror_urls.is_empty() {
        return Err("镜像更新清单暂不可用".to_string());
    }
    let results = match mirror_urls {
        [(source, url)] => vec![fetch_mirror_metadata(client, url, current, source).await],
        [(s1, u1), (s2, u2)] => {
            let (r1, r2) = tokio::join!(
                fetch_mirror_metadata(client, u1, current.clone(), s1),
                fetch_mirror_metadata(client, u2, current, s2),
            );
            vec![r1, r2]
        }
        _ => {
            let mut set = tokio::task::JoinSet::new();
            for &(source, ref url) in mirror_urls {
                let c = client.clone();
                let u = url.clone();
                let cur = current.clone();
                set.spawn(async move { fetch_mirror_metadata(&c, &u, cur, source).await });
            }
            let mut out = Vec::with_capacity(mirror_urls.len());
            while let Some(joined) = set.join_next().await {
                if let Ok(res) = joined {
                    out.push(res);
                }
            }
            out
        }
    };
    merge_mirror_results(results)
}

async fn lookup_update_with_mirrors(
    meta_client: &Client,
    github_client: &Client,
    current: String,
    mirror_urls: &[(&'static str, String)],
    api_url: &str,
    release_page: &str,
    pause_until: &AtomicU64,
) -> Result<MirrorLookupResult, String> {
    if mirror_urls.is_empty() {
        return lookup_update(github_client, current, api_url, release_page, pause_until)
            .await
            .map(|info| MirrorLookupResult {
                info,
                dataset: None,
                mirror_ready: None,
            });
    }

    let fast_fut = lookup_fast_mirrors(meta_client, current.clone(), mirror_urls);
    let github_fut = lookup_update(github_client, current, api_url, release_page, pause_until);
    tokio::pin!(fast_fut);
    tokio::pin!(github_fut);

    tokio::select! {
        fast_res = &mut fast_fut => {
            match fast_res {
                Ok(mirror_res) => {
                    let grace = if mirror_res.info.status == "available" {
                        Duration::from_millis(1500)
                    } else {
                        Duration::from_millis(3500)
                    };
                    let gh_opt = match tokio::time::timeout(grace, &mut github_fut).await {
                        Ok(Ok(gh_info)) => Some(gh_info),
                        _ => None,
                    };
                    let mirror_ver = mirror_res.info.latest_version.clone();
                    let chosen = pick_newer_update(mirror_res.info, gh_opt);
                    let mirror_ready = (chosen.latest_version == mirror_ver)
                        .then_some(mirror_res.mirror_ready)
                        .flatten();
                    Ok(MirrorLookupResult {
                        info: chosen,
                        dataset: mirror_res.dataset,
                        mirror_ready,
                    })
                }
                Err(_) => github_fut.await.map(|info| MirrorLookupResult {
                    info,
                    dataset: None,
                    mirror_ready: None,
                }),
            }
        }
        gh_res = &mut github_fut => {
            match gh_res {
                Ok(gh_info) => {
                    let mirror_res = match tokio::time::timeout(
                        Duration::from_millis(800),
                        &mut fast_fut,
                    )
                    .await
                    {
                        Ok(Ok(res)) => Some(res),
                        _ => None,
                    };
                    let (mirror_info, mirror_ds, mirror_ver, raw_ready) = match mirror_res {
                        Some(res) => (
                            Some(res.info.clone()),
                            res.dataset,
                            res.info.latest_version,
                            res.mirror_ready,
                        ),
                        None => (None, None, None, None),
                    };
                    let chosen = pick_newer_update(gh_info, mirror_info);
                    let mirror_ready = (chosen.latest_version == mirror_ver)
                        .then_some(raw_ready)
                        .flatten();
                    Ok(MirrorLookupResult {
                        info: chosen,
                        dataset: mirror_ds,
                        mirror_ready,
                    })
                }
                Err(gh_err) => match fast_fut.await {
                    Ok(fast) => Ok(fast),
                    Err(_) => Err(gh_err),
                },
            }
        }
    }
}

/// Job ids restart with every app session, so a download killed mid-way leaves an
/// orphaned `.part` file in the tag directory. Preserve the active resumable file
/// named `keep_name` when present; removal fails harmlessly for a locked file.
fn remove_stale_partial_downloads(tag_dir: &Path, keep_name: Option<&str>) {
    let Ok(entries) = fs::read_dir(tag_dir) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_file()
            && path.extension().is_some_and(|ext| ext == "part")
            && keep_name.is_none_or(|keep| path.file_name().and_then(|n| n.to_str()) != Some(keep))
        {
            let _ = fs::remove_file(path);
        }
    }
}

fn cleanup_stale_update_dirs(updates_root: &Path, keep_tag: &str) {
    let Ok(entries) = fs::read_dir(updates_root) else {
        return;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && entry.file_name().to_str() != Some(keep_tag) {
            let _ = fs::remove_dir_all(path);
        }
    }
}

async fn sleep_or_cancel(duration: Duration, cancel_flag: &CancelSignal) -> bool {
    if cancel_flag.is_cancelled() {
        return true;
    }
    tokio::select! {
        biased;
        _ = cancel_flag.notified() => true,
        _ = tokio::time::sleep(duration) => cancel_flag.is_cancelled(),
    }
}

#[allow(clippy::too_many_arguments)]
async fn download_installer_from_endpoints(
    manager: &UpdateManager,
    endpoints: &[DownloadEndpoint],
    tag: &str,
    filename: &str,
    expected: &str,
    pending: &Path,
    job_id: u64,
    cancel_flag: &CancelSignal,
    override_client: Option<&Client>,
) -> Result<Option<u64>, String> {
    let mut last_err = "安装包下载失败，请检查网络后重试".to_string();

    for endpoint in endpoints {
        if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
            manager.remove_pending_if_current(job_id, pending);
            manager.set_cancelled(job_id);
            return Ok(None);
        }

        let owned_client;
        let client = match override_client {
            Some(c) => c,
            None => match installer_client_for(endpoint.channel) {
                Ok(c) => {
                    owned_client = c;
                    &owned_client
                }
                Err(_) => {
                    last_err = "无法建立下载连接".into();
                    continue;
                }
            },
        };

        let url = format!("{}/{tag}/{filename}", endpoint.base_url);
        let source_name = endpoint.channel.as_str().to_owned();

        for attempt in 0..3_u8 {
            if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
                manager.remove_pending_if_current(job_id, pending);
                manager.set_cancelled(job_id);
                return Ok(None);
            }
            if attempt > 0
                && sleep_or_cancel(Duration::from_secs(attempt as u64), cancel_flag).await
            {
                manager.remove_pending_if_current(job_id, pending);
                manager.set_cancelled(job_id);
                return Ok(None);
            }

            let mut existing_len = fs::metadata(pending).map(|m| m.len()).unwrap_or(0);
            if existing_len >= MAX_INSTALLER_BYTES as u64 {
                manager.remove_pending_if_current(job_id, pending);
                existing_len = 0;
            }

            let mut request = client.get(&url);
            if existing_len > 0 {
                request = request.header(
                    reqwest::header::RANGE,
                    format!("bytes={existing_len}-"),
                );
            }

            let mut response = tokio::select! {
                biased;
                _ = cancel_flag.notified() => {
                    manager.remove_pending_if_current(job_id, pending);
                    manager.set_cancelled(job_id);
                    return Ok(None);
                }
                res = request.send() => match res {
                    Ok(resp) => resp,
                    Err(_) => {
                        last_err = "安装包下载失败，请检查网络后重试".into();
                        continue;
                    }
                }
            };

            if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
                manager.remove_pending_if_current(job_id, pending);
                manager.set_cancelled(job_id);
                return Ok(None);
            }

            let status = response.status();
            if status == StatusCode::NOT_FOUND {
                last_err = "安装包暂不可下载".into();
                break;
            }
            if status == StatusCode::RANGE_NOT_SATISFIABLE && existing_len > 0 {
                let check_path = pending.to_path_buf();
                if let Ok(Ok(actual_hash)) =
                    tokio::task::spawn_blocking(move || sha256_file(&check_path)).await
                {
                    if actual_hash.eq_ignore_ascii_case(expected) {
                        return Ok(Some(existing_len));
                    }
                }
                manager.remove_pending_if_current(job_id, pending);
                last_err = "断点续传偏移无效，已重置重下".into();
                continue;
            }
            if status != StatusCode::OK && status != StatusCode::PARTIAL_CONTENT {
                last_err = "安装包暂不可下载".into();
                continue;
            }

            let resumed = status == StatusCode::PARTIAL_CONTENT && existing_len > 0;
            let (mut file, mut downloaded, total) = if resumed {
                let parsed_total = response
                    .headers()
                    .get(reqwest::header::CONTENT_RANGE)
                    .and_then(|value| value.to_str().ok())
                    .and_then(|value| parse_content_range(value, existing_len));
                let Some(total_len) = parsed_total else {
                    manager.remove_pending_if_current(job_id, pending);
                    last_err = "服务器返回的续传区间无效".into();
                    continue;
                };
                let opened = fs::OpenOptions::new()
                    .write(true)
                    .append(true)
                    .open(pending)
                    .map_err(|_| "无法续写安装包".to_string())?;
                (opened, existing_len, Some(total_len))
            } else {
                let total_len = response.content_length();
                if total_len.is_some_and(|size| size > MAX_INSTALLER_BYTES as u64) {
                    manager.remove_pending_if_current(job_id, pending);
                    last_err = "安装包大小异常".into();
                    break;
                }
                let created =
                    fs::File::create(pending).map_err(|_| "无法写入安装包".to_string())?;
                (created, 0_u64, total_len)
            };

            manager.update_if_current(job_id, |progress| {
                progress.phase = "downloading".into();
                progress.downloaded = downloaded;
                progress.total = total;
                progress.percent = compute_percent(downloaded, total);
                progress.speed_bps = None;
                progress.error = None;
                progress.source = Some(source_name.clone());
            });

            let mut sample_at = Instant::now();
            let mut sample_bytes = downloaded;
            let mut last_emit = Instant::now();
            let mut current_speed: Option<u64> = None;
            let mut stream_complete = false;

            loop {
                if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
                    drop(file);
                    manager.remove_pending_if_current(job_id, pending);
                    manager.set_cancelled(job_id);
                    return Ok(None);
                }
                let chunk = tokio::select! {
                    biased;
                    _ = cancel_flag.notified() => {
                        drop(file);
                        manager.remove_pending_if_current(job_id, pending);
                        manager.set_cancelled(job_id);
                        return Ok(None);
                    }
                    res = response.chunk() => match res {
                        Ok(Some(chunk)) => chunk,
                        Ok(None) => {
                            stream_complete = true;
                            break;
                        }
                        Err(_) => {
                            let _ = file.flush();
                            last_err = "安装包下载中断，请重试".into();
                            break;
                        }
                    }
                };
                downloaded = downloaded.saturating_add(chunk.len() as u64);
                if downloaded > MAX_INSTALLER_BYTES as u64 {
                    drop(file);
                    manager.remove_pending_if_current(job_id, pending);
                    return Err("安装包大小异常".into());
                }
                if file.write_all(&chunk).is_err() {
                    drop(file);
                    manager.remove_pending_if_current(job_id, pending);
                    return Err("安装包写入失败，请检查磁盘空间".into());
                }

                let now = Instant::now();
                if now.duration_since(last_emit) >= Duration::from_millis(150) {
                    let dt = now.duration_since(sample_at).as_secs_f64();
                    if dt >= 0.2 {
                        let delta = downloaded.saturating_sub(sample_bytes);
                        current_speed = Some((delta as f64 / dt).round() as u64);
                        if dt >= 2.0 {
                            sample_at = now;
                            sample_bytes = downloaded;
                        }
                    }
                    last_emit = now;
                    let percent = compute_percent(downloaded, total);
                    manager.update_if_current(job_id, |progress| {
                        progress.phase = "downloading".into();
                        progress.downloaded = downloaded;
                        progress.total = total;
                        progress.percent = percent;
                        progress.speed_bps = current_speed;
                        progress.source = Some(source_name.clone());
                    });
                }
            }

            if !stream_complete {
                drop(file);
                continue;
            }
            if total.is_some_and(|expected_total| downloaded < expected_total) {
                let _ = file.flush();
                drop(file);
                last_err = "安装包下载未完整，请重试".into();
                continue;
            }
            if file.sync_all().is_err() {
                drop(file);
                manager.remove_pending_if_current(job_id, pending);
                return Err("安装包保存失败".into());
            }
            drop(file);

            if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
                manager.remove_pending_if_current(job_id, pending);
                manager.set_cancelled(job_id);
                return Ok(None);
            }

            manager.update_if_current(job_id, |progress| {
                progress.phase = "verifying".into();
                progress.downloaded = downloaded;
                progress.total = total.or(Some(downloaded));
                progress.percent = Some(100.0);
                progress.speed_bps = None;
            });

            let check_path = pending.to_path_buf();
            let actual_hash = tokio::task::spawn_blocking(move || sha256_file(&check_path))
                .await
                .map_err(|_| "校验任务异常中断".to_string())??;

            if actual_hash.eq_ignore_ascii_case(expected) {
                return Ok(Some(downloaded));
            }
            // Discard corrupted bytes; if this was a resumed partial file, retry the same
            // endpoint cleanly from byte 0 before falling back to the next source.
            manager.remove_pending_if_current(job_id, pending);
            last_err = "安装包 SHA-256 校验失败，请重新下载。".into();
            if resumed && attempt < 2 {
                continue;
            }
            break;
        }
    }

    Err(last_err)
}

async fn download_update_job(
    app: tauri::AppHandle,
    tag: String,
    version: [u64; 3],
    job_id: u64,
    cancel_flag: Arc<CancelSignal>,
) -> Result<(), String> {
    let manager = app.state::<UpdateManager>();
    if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
        manager.set_cancelled(job_id);
        return Ok(());
    }

    let release = tokio::select! {
        biased;
        _ = cancel_flag.notified() => {
            manager.set_cancelled(job_id);
            return Ok(());
        }
        res = check_update_inner(app.clone()) => res?,
    };
    if release.tag.as_deref() != Some(tag.as_str()) {
        return Err("发布版本已变化，请重新检查更新。".into());
    }
    let filename = installer_name(version);
    let mirror_dataset = manager.mirror_dataset();
    let prefer_mirror = manager.is_mirror_ready_for(&tag);
    let endpoints = build_download_endpoints(mirror_dataset.as_deref(), prefer_mirror);
    let expected = tokio::select! {
        biased;
        _ = cancel_flag.notified() => {
            manager.set_cancelled(job_id);
            return Ok(());
        }
        res = signed_digest_from_endpoints(&endpoints, &tag, &filename, None) => {
            res.map_err(|err| err.message().to_string())?
        }
    };
    if release
        .sha256
        .as_deref()
        .is_some_and(|published| !published.eq_ignore_ascii_case(&expected))
    {
        return Err("发布信息与签名校验清单不一致，已停止自动更新".into());
    }

    let _io_guard = tokio::select! {
        biased;
        _ = cancel_flag.notified() => {
            manager.set_cancelled(job_id);
            return Ok(());
        }
        guard = manager.download_lock.lock() => guard,
    };

    if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
        manager.set_cancelled(job_id);
        return Ok(());
    }

    let updates_root = app
        .path()
        .app_local_data_dir()
        .map_err(|_| "无法定位应用数据目录")?
        .join("updates");
    let tag_dir = updates_root.join(&tag);
    fs::create_dir_all(&tag_dir).map_err(|_| "无法创建更新缓存目录")?;
    let target_path = tag_dir.join(&filename);

    if target_path.is_file() {
        manager.update_if_current(job_id, |progress| {
            progress.phase = "verifying".into();
            progress.speed_bps = None;
        });
        let check_path = target_path.clone();
        let existing_hash = tauri::async_runtime::spawn_blocking(move || sha256_file(&check_path))
            .await
            .map_err(|_| "校验任务异常中断")?;
        if let Ok(actual) = existing_hash {
            if actual.eq_ignore_ascii_case(&expected) {
                let size = fs::metadata(&target_path).map(|m| m.len()).unwrap_or(0);
                let staged = StagedInstaller {
                    tag: tag.clone(),
                    path: target_path.clone(),
                    sha256: expected.clone(),
                };
                if manager.finish_ready(job_id, &cancel_flag, staged, size) {
                    cleanup_stale_update_dirs(&updates_root, &tag);
                }
                return Ok(());
            }
        }
        let _ = fs::remove_file(&target_path);
    }

    let part_name = format!("installer-{}.part", &expected[..12]);
    let pending = tag_dir.join(&part_name);
    remove_stale_partial_downloads(&tag_dir, Some(&part_name));

    let Some(downloaded) = download_installer_from_endpoints(
        &manager,
        &endpoints,
        &tag,
        &filename,
        &expected,
        &pending,
        job_id,
        &cancel_flag,
        None,
    )
    .await?
    else {
        return Ok(());
    };

    if cancel_flag.is_cancelled() || !manager.is_current_job(job_id) {
        manager.set_cancelled(job_id);
        return Ok(());
    }

    if let Err(err) = rename_with_retry(&pending, &target_path) {
        manager.remove_pending_if_current(job_id, &pending);
        return Err(err);
    }

    let staged = StagedInstaller {
        tag: tag.clone(),
        path: target_path.clone(),
        sha256: expected,
    };
    if manager.finish_ready(job_id, &cancel_flag, staged, downloaded) {
        cleanup_stale_update_dirs(&updates_root, &tag);
    }
    Ok(())
}

async fn check_update_inner(app: tauri::AppHandle) -> Result<UpdateInfo, String> {
    let github_client = Client::builder()
        .connect_timeout(Duration::from_secs(8))
        .timeout(Duration::from_secs(12))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("PersonaRadar Desktop")
        .build()
        .map_err(|_| "无法建立更新查询连接")?;
    let meta_client =
        metadata_client(Duration::from_secs(6)).map_err(|_| "无法建立镜像更新查询连接")?;

    let manager = app.state::<UpdateManager>();
    let mut mirror_urls: Vec<(&'static str, String)> = Vec::with_capacity(2);
    if let Some(ds) = manager
        .mirror_dataset()
        .filter(|value| valid_dataset_id(value))
        .or_else(|| configured_modelscope_dataset().map(str::to_owned))
    {
        mirror_urls.push(("modelscope", modelscope_latest_url(&ds)));
    }
    mirror_urls.push(("pages", PAGES_LATEST_URL.to_owned()));

    let result = lookup_update_with_mirrors(
        &meta_client,
        &github_client,
        app.package_info().version.to_string(),
        &mirror_urls,
        RELEASES,
        RELEASE_PAGE,
        &API_PAUSE_UNTIL,
    )
    .await?;
    manager.set_mirror_dataset(result.dataset);
    manager.set_mirror_ready(result.info.tag.as_deref(), result.mirror_ready);
    Ok(result.info)
}

#[tauri::command]
pub async fn desktop_check_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<UpdateInfo, String> {
    ensure_update_window(&window)?;
    check_update_inner(app).await
}

fn is_allowed_update_window(label: &str) -> bool {
    matches!(label, "main" | crate::tray_panel::LABEL)
}

fn ensure_update_window(window: &tauri::WebviewWindow) -> Result<(), String> {
    if is_allowed_update_window(window.label()) {
        Ok(())
    } else {
        Err("仅主窗口允许执行此操作".into())
    }
}

#[tauri::command]
pub fn desktop_open_release_page(window: tauri::WebviewWindow) -> Result<(), String> {
    ensure_update_window(&window)?;
    tauri_plugin_opener::open_url(RELEASE_PAGE, None::<&str>)
        .map_err(|_| "无法打开 GitHub 发布页".into())
}

#[tauri::command]
pub fn desktop_open_website(window: tauri::WebviewWindow) -> Result<(), String> {
    ensure_update_window(&window)?;
    tauri_plugin_opener::open_url(WEBSITE_URL, None::<&str>)
        .map_err(|_| "无法打开 PersonaRadar 官网".into())
}

#[tauri::command]
pub fn desktop_update_status(
    window: tauri::WebviewWindow,
    state: tauri::State<'_, UpdateManager>,
) -> Result<UpdateProgress, String> {
    ensure_update_window(&window)?;
    Ok(state.snapshot())
}

#[tauri::command]
pub async fn desktop_start_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    tag: String,
) -> Result<UpdateProgress, String> {
    ensure_update_window(&window)?;
    let version = stable_version(&tag).ok_or("发布版本格式无效")?;
    let version_str = format_version(version);
    let manager = app.state::<UpdateManager>();

    let (job_id, flag, initial) = {
        let mut guard = manager.state.lock().map_err(|_| "更新状态暂不可用")?;
        if matches!(
            guard.progress.phase.as_str(),
            "preparing" | "downloading" | "verifying"
        ) && guard.progress.tag.as_deref() == Some(tag.as_str())
        {
            return Ok(guard.progress.clone());
        }
        if guard.progress.phase == "installing" {
            return Err("正在安装更新，请稍候。".into());
        }
        if guard.progress.phase == "ready"
            && guard.progress.tag.as_deref() == Some(tag.as_str())
            && guard
                .staged
                .as_ref()
                .is_some_and(|s| s.tag == tag && s.path.is_file())
        {
            return Ok(guard.progress.clone());
        }

        if let Some(prev) = guard.cancel.take() {
            prev.cancel();
        }
        let flag = Arc::new(CancelSignal::new());
        guard.cancel = Some(flag.clone());
        guard.staged = None;
        guard.run_id = guard.run_id.saturating_add(1);
        let job_id = guard.run_id;
        let initial = UpdateProgress {
            phase: "preparing".into(),
            tag: Some(tag.clone()),
            version: Some(version_str),
            downloaded: 0,
            total: None,
            percent: Some(0.0),
            speed_bps: None,
            installer_path: None,
            error: None,
            source: None,
        };
        guard.progress = initial.clone();
        (job_id, flag, initial)
    };

    let task_app = app.clone();
    tauri::async_runtime::spawn(async move {
        if let Err(err) = download_update_job(task_app.clone(), tag, version, job_id, flag).await {
            task_app.state::<UpdateManager>().set_error(job_id, err);
        }
    });
    Ok(initial)
}

#[tauri::command]
pub fn desktop_cancel_update(
    window: tauri::WebviewWindow,
    state: tauri::State<'_, UpdateManager>,
) -> Result<UpdateProgress, String> {
    ensure_update_window(&window)?;
    if let Ok(mut guard) = state.state.lock() {
        if let Some(flag) = guard.cancel.take() {
            flag.cancel();
        }
        guard.run_id = guard.run_id.saturating_add(1);
        if matches!(
            guard.progress.phase.as_str(),
            "preparing" | "downloading" | "verifying"
        ) {
            guard.progress.phase = "cancelled".into();
            guard.progress.speed_bps = None;
            guard.progress.error = None;
        }
        return Ok(guard.progress.clone());
    }
    Ok(UpdateProgress::default())
}

#[tauri::command]
pub async fn desktop_install_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    ensure_update_window(&window)?;
    let manager = app.state::<UpdateManager>();
    let staged = {
        let mut guard = manager.state.lock().map_err(|_| "无法读取安装包状态")?;
        if guard.progress.phase == "installing" {
            return Err("正在启动安装程序，请勿重复点击。".into());
        }
        let staged = guard
            .staged
            .clone()
            .ok_or("尚未下载完成安装包，请先下载更新。")?;
        if !staged.path.is_file() {
            guard.staged = None;
            guard.progress.phase = "error".into();
            guard.progress.error = Some("安装包文件不存在，请重新下载。".into());
            return Err("安装包文件不存在，请重新下载。".into());
        }
        guard.progress.phase = "installing".into();
        guard.progress.speed_bps = None;
        guard.progress.error = None;
        staged
    };

    let verify_path = staged.path.clone();
    let actual_hash = match tauri::async_runtime::spawn_blocking(move || sha256_file(&verify_path))
        .await
        .map_err(|_| "校验任务异常中断".to_string())
        .and_then(|res| res)
    {
        Ok(hash) => hash,
        Err(err) => {
            if let Ok(mut guard) = manager.state.lock() {
                guard.progress.phase = "ready".into();
                guard.progress.error = Some(err.clone());
            }
            return Err(err);
        }
    };

    if !actual_hash.eq_ignore_ascii_case(&staged.sha256) {
        if let Ok(mut guard) = manager.state.lock() {
            guard.staged = None;
            guard.progress.phase = "error".into();
            guard.progress.error = Some("安装包完整性校验失败，请重新下载。".into());
        }
        return Err("安装包完整性校验失败，请重新下载。".into());
    }

    let launch_result: Result<(), String> = async {
        #[cfg(windows)]
        {
            let app_pid = std::process::id();
            let supervisor_pid = app.state::<crate::runtime::Runtime>().supervisor_pid();
            let current_exe = std::env::current_exe().map_err(|_| "无法定位当前程序路径")?;
            let install_dir = derive_install_dir(&current_exe);
            let relaunch_exe = resolve_relaunch_exe(&current_exe, install_dir.as_deref());
            let updates_root = app
                .path()
                .app_local_data_dir()
                .map_err(|_| "无法定位应用数据目录")?
                .join("updates");
            fs::create_dir_all(&updates_root).map_err(|_| "无法准备更新脚本目录")?;
            let log_path = updates_root.join("apply-update.log");
            let script = build_windows_update_script(app_pid, supervisor_pid);
            let encoded_command = encode_powershell_command(&script);

            let mut cmd = Command::new(powershell_executable());
            cmd.args([
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
            ])
            .arg(&encoded_command)
            .env("PR_INSTALLER", &staged.path)
            .env("PR_RELAUNCH", &relaunch_exe)
            .env("PR_UPDATE_LOG", &log_path)
            .env("PR_TARGET_VERSION", staged.tag.trim_start_matches('v'))
            .env("PR_SHA256", &staged.sha256)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            // CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP (never combine with DETACHED_PROCESS:
            // on Windows, CREATE_NO_WINDOW | DETACHED_PROCESS causes powershell.exe to exit 0
            // immediately without running the script).
            .creation_flags(0x08000000 | 0x00000200);
            if let Some(dir) = install_dir {
                cmd.env("PR_INSTALL_DIR", dir);
            }
            let mut child = cmd
                .spawn()
                .map_err(|_| "无法启动安装程序，请尝试打开所在目录手动安装")?;
            tokio::time::sleep(Duration::from_millis(250)).await;
            if let Ok(Some(_)) = child.try_wait() {
                return Err(
                    "自动安装脚本未能启动，请点击「打开安装包目录」手动运行安装程序".into(),
                );
            }

            let exit_handle = app.clone();
            tauri::async_runtime::spawn(async move {
                tokio::time::sleep(Duration::from_millis(300)).await;
                exit_handle.exit(0);
            });
            Ok(())
        }

        #[cfg(not(windows))]
        {
            tauri_plugin_opener::reveal_item_in_dir(&staged.path)
                .map_err(|_| "安装包已就绪，请手动运行安装程序".into())
        }
    }
    .await;

    if let Err(err) = launch_result {
        if let Ok(mut guard) = manager.state.lock() {
            guard.progress.phase = "ready".into();
            guard.progress.error = Some(err.clone());
        }
        return Err(err);
    }

    Ok(())
}

#[tauri::command]
pub fn desktop_reveal_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    ensure_update_window(&window)?;
    let staged = app
        .state::<UpdateManager>()
        .state
        .lock()
        .map_err(|_| "无法读取安装包状态")?
        .staged
        .clone()
        .ok_or("尚未找到已下载的安装包")?;
    if !staged.path.is_file() {
        return Err("安装包文件不存在，请重新下载。".into());
    }
    tauri_plugin_opener::reveal_item_in_dir(&staged.path)
        .map_err(|_| "安装包已通过校验，请在本地目录中查看".into())
}

#[tauri::command]
pub async fn desktop_open_update(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
    tag: String,
) -> Result<(), String> {
    desktop_start_update(window, app, tag).await.map(|_| ())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stable_releases_require_the_expected_installer() {
        let release = Release {
            tag_name: "v0.2.10".into(),
            body: Some("Changes".into()),
            assets: vec![Asset {
                name: "PersonaRadar-0.2.10-Windows-x64-Setup.exe".into(),
                digest: Some(format!("sha256:{}", "a".repeat(64))),
            }],
        };
        assert_eq!(
            describe_release("0.2.9".into(), Some(release))
                .unwrap()
                .status,
            "available"
        );
        assert_eq!(
            describe_release("0.2.9".into(), None).unwrap().status,
            "unpublished"
        );
        assert!(stable_version("v0.3.0-beta").is_none());
        assert!(stable_version("../../0.3.0").is_none());
    }

    #[test]
    fn fallback_accepts_only_our_release_redirect_and_exact_installer_checksum() {
        let canonical =
            Url::parse("https://github.com/Favio8/personaradar/releases/tag/v0.2.4").unwrap();
        assert_eq!(release_tag(&canonical).as_deref(), Some("v0.2.4"));
        for url in [
            "https://github.com/someone/personaradar/releases/tag/v0.2.4",
            "https://github.com.example/Favio8/personaradar/releases/tag/v0.2.4",
            "https://github.com/Favio8/personaradar/releases/tag/v0.2.4-beta",
        ] {
            assert!(release_tag(&Url::parse(url).unwrap()).is_none());
        }
        let checksum = "a".repeat(64);
        let installer = "PersonaRadar-0.2.4-Windows-x64-Setup.exe";
        let manifest = format!("{checksum}  {installer}\n");
        assert_eq!(manifest_digest(&manifest, installer), Some(checksum));
        assert!(manifest_digest(&manifest, "unrelated.exe").is_none());
        assert!(manifest_digest(&manifest.repeat(2), installer).is_none());
    }

    #[test]
    fn manifest_signature_is_bound_to_the_embedded_key_and_exact_bytes() {
        // Produced by sign_release.py with the real release key, so this also proves
        // the Python signer and the Rust verifier agree on the format.
        let manifest = format!(
            "{}  PersonaRadar-0.0.1-Windows-x64-Setup.exe\n",
            "a".repeat(64)
        );
        let signature = b"0341a664b277e3d9be5171b9e21986d6d3fd507933ecc406133a38544a75dbf7\
e656ca0ee70ba2a9394d4b06ee39fdc7e887a9e72e3b7b6913d74f112c38b109\n";
        assert!(manifest_signed_by(
            manifest.as_bytes(),
            signature,
            RELEASE_PUBLIC_KEY_HEX
        ));

        let tampered = manifest.replacen('a', "b", 1);
        assert!(!manifest_signed_by(
            tampered.as_bytes(),
            signature,
            RELEASE_PUBLIC_KEY_HEX
        ));

        use ed25519_dalek::{Signer, SigningKey};
        let other = SigningKey::from_bytes(&[7u8; 32]);
        let forged: String = other
            .sign(manifest.as_bytes())
            .to_bytes()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        assert!(!manifest_signed_by(
            manifest.as_bytes(),
            forged.as_bytes(),
            RELEASE_PUBLIC_KEY_HEX
        ));
        let other_key: String = other
            .verifying_key()
            .to_bytes()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        assert!(manifest_signed_by(
            manifest.as_bytes(),
            forged.as_bytes(),
            &other_key
        ));

        assert!(!manifest_signed_by(
            manifest.as_bytes(),
            b"",
            RELEASE_PUBLIC_KEY_HEX
        ));
        assert!(!manifest_signed_by(
            manifest.as_bytes(),
            b"zz".repeat(64).as_slice(),
            RELEASE_PUBLIC_KEY_HEX
        ));
        assert!(!manifest_signed_by(manifest.as_bytes(), signature, "00"));
    }

    #[cfg(windows)]
    #[test]
    fn windows_handoff_script_parses_and_refuses_a_swapped_installer() {
        let dir = std::env::temp_dir().join(format!("pr-update-script-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let encoded = encode_powershell_command(&build_windows_update_script(0, None));
        let installer = dir.join("installer.exe");
        fs::write(&installer, b"verified bytes").unwrap();
        let good = format!("{:x}", Sha256::digest(b"verified bytes"));

        // Decode the UTF-16LE -EncodedCommand payload as PowerShell does, parse it,
        // and verify Lock-Installer accepts the verified file and rejects a mismatch.
        let probe = format!(
            "$src=[System.Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($env:PR_TEST_SCRIPT)); \
             $e=$null; $ast=[System.Management.Automation.Language.Parser]::ParseInput($src,[ref]$null,[ref]$e); \
             if ($e.Count) {{ $e | % {{ $_.Message }}; exit 2 }}; \
             $fn=$ast.FindAll({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }}, $true) | ? {{ $_.Name -in 'Lock-Installer','Write-Log' }}; \
             $fn | % {{ . ([scriptblock]::Create($_.Extent.Text)) }}; \
             $installer='{}'; $logPath=$null; \
             $expectedHash='{}'; $s=Lock-Installer; if (-not $s) {{ exit 3 }}; $s.Dispose(); \
             $expectedHash='{}'; if (Lock-Installer) {{ exit 4 }}; exit 0",
            installer.display(),
            good,
            "0".repeat(64),
        );
        let status = Command::new(powershell_executable())
            .args([
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                &encode_powershell_command(&probe),
            ])
            .env("PR_TEST_SCRIPT", &encoded)
            .status()
            .unwrap();
        let _ = fs::remove_dir_all(&dir);
        assert_eq!(status.code(), Some(0));
    }

    #[test]
    fn powershell_encoded_command_uses_utf16le_base64_and_fits_command_line_limit() {
        // "hi" -> UTF-16LE bytes [0x68, 0x00, 0x69, 0x00] -> base64 "aABpAA=="
        assert_eq!(encode_powershell_command("hi"), "aABpAA==");
        // "更新" -> U+66F4 (F4 66), U+65B0 (B0 65) -> base64 "9GawZQ=="
        assert_eq!(encode_powershell_command("更新"), "9GawZQ==");
        // Verify the full handoff script fits cleanly under Windows' 32,767-char limit.
        let encoded = encode_powershell_command(&build_windows_update_script(4242, Some(9001)));
        assert!(
            encoded.len() < 32_000,
            "encoded script too long for CreateProcessW: {} chars",
            encoded.len()
        );
    }

    #[test]
    fn progress_percentage_and_windows_handoff_script_are_well_formed() {
        assert_eq!(compute_percent(0, Some(1000)), Some(0.0));
        assert_eq!(compute_percent(256, Some(1024)), Some(25.0));
        assert_eq!(compute_percent(2048, Some(1024)), Some(100.0));
        assert_eq!(compute_percent(100, Some(0)), None);
        assert_eq!(compute_percent(100, None), None);

        let script = build_windows_update_script(4242, Some(9001));
        assert!(script.contains("$appPid = 4242"));
        assert!(script.contains("$supPid = 9001"));
        assert!(script.contains("$env:PR_INSTALLER"));
        assert!(script.contains("$env:PR_INSTALL_DIR"));
        assert!(script.contains("$env:PR_TARGET_VERSION"));
        assert!(script.contains("$env:PR_SHA256"));
        assert!(script.contains("function Lock-Installer"));
        assert!(script.contains("function Start-InteractiveInstaller"));
        assert!(script.contains("-ArgumentList \"/D=$installDir\""));
        assert!(script.contains("Join-Path $installDir 'app\\PersonaRadar.exe'"));
        assert!(script.contains("[System.IO.FileShare]::Read"));
        assert!(script.contains("System.Windows.Forms.ProgressBar"));
        assert!(script.contains("System.Diagnostics.ProcessStartInfo"));

        let derived = derive_install_dir(Path::new(
            r"D:\Apps\PersonaRadar Studio\app\PersonaRadar.exe",
        ));
        assert_eq!(
            derived.as_deref(),
            Some(Path::new(r"D:\Apps\PersonaRadar Studio"))
        );
        let from_previous = derive_install_dir(Path::new(
            r"D:\Apps\PersonaRadar Studio\app.previous\PersonaRadar.exe",
        ));
        assert_eq!(
            from_previous.as_deref(),
            Some(Path::new(r"D:\Apps\PersonaRadar Studio"))
        );
        assert_eq!(
            resolve_relaunch_exe(
                Path::new(r"D:\Apps\PersonaRadar Studio\app.previous\PersonaRadar.exe"),
                from_previous.as_deref()
            ),
            Path::new(r"D:\Apps\PersonaRadar Studio\app\PersonaRadar.exe")
        );
        assert!(derive_install_dir(Path::new(r"D:\Custom\PersonaRadar.exe")).is_none());
    }

    #[test]
    fn finish_ready_rejects_superseded_or_cancelled_jobs() {
        let manager = UpdateManager::default();
        {
            let mut guard = manager.state.lock().unwrap();
            guard.run_id = 2;
        }
        let cancel = CancelSignal::new();
        let staged = StagedInstaller {
            tag: "v0.2.19".into(),
            path: PathBuf::from("a.exe"),
            sha256: "a".repeat(64),
        };
        assert!(!manager.finish_ready(1, &cancel, staged.clone(), 100));
        cancel.cancel();
        assert!(!manager.finish_ready(2, &cancel, staged.clone(), 100));
        let fresh = CancelSignal::new();
        assert!(manager.finish_ready(2, &fresh, staged, 100));
        assert_eq!(manager.snapshot().phase, "ready");
    }

    #[tokio::test]
    async fn forbidden_rest_query_uses_public_release_and_respects_backoff() {
        use crate::services::tests::serve;
        let api = serve("GET /api", "403 Forbidden", "Retry-After: 75\r\n", "").await;
        let location = "Location: https://github.com/Favio8/personaradar/releases/tag/v0.2.4\r\n";
        let first = serve("GET /release", "302 Found", location, "").await;
        let second = serve("GET /release", "302 Found", location, "").await;
        let pause = AtomicU64::new(0);
        let client = Client::builder()
            .timeout(Duration::from_secs(2))
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .unwrap();
        let result = lookup_update(
            &client,
            "0.2.4".into(),
            &format!("{api}/api"),
            &format!("{first}/release"),
            &pause,
        )
        .await
        .unwrap();
        assert_eq!(result.status, "current");
        assert_eq!(result.latest_version.as_deref(), Some("0.2.4"));
        assert!(pause.load(Ordering::Relaxed) > 0);
        let again = lookup_update(
            &client,
            "0.2.4".into(),
            "http://127.0.0.1:1/not-used",
            &format!("{second}/release"),
            &pause,
        )
        .await
        .unwrap();
        assert_eq!(again.status, "current");
    }

    #[tokio::test]
    async fn fetch_small_distinguishes_not_found_network_and_oversize() {
        use crate::services::tests::serve;
        let client = Client::builder()
            .timeout(Duration::from_secs(2))
            .no_proxy()
            .build()
            .unwrap();
        let not_found = serve("GET /sig", "404 Not Found", "", "").await;
        assert_eq!(
            fetch_small(&client, &format!("{not_found}/sig"), 1024).await,
            Err(FetchSmallError::NotFound)
        );
        let server_err = serve("GET /sig", "503 Service Unavailable", "", "").await;
        assert_eq!(
            fetch_small_once(&client, &format!("{server_err}/sig"), 1024).await,
            Err(FetchSmallError::Network)
        );
        let oversize = serve("GET /sig", "200 OK", "", &"a".repeat(32)).await;
        assert_eq!(
            fetch_small_once(&client, &format!("{oversize}/sig"), 16).await,
            Err(FetchSmallError::TooLarge)
        );
    }

    #[test]
    fn dataset_id_and_redirect_allowlists_are_strictly_scoped() {
        assert!(valid_dataset_id("Favio2046/PersonaRadar-Releases"));
        for bad in [
            "",
            "only-one-part",
            "a/b/c",
            "../evil/repo",
            "Favio2046/..",
            "Favio2046/bad name",
        ] {
            assert!(!valid_dataset_id(bad), "should reject {bad}");
        }

        assert!(asset_redirect_allowed_for(
            DownloadChannel::ModelScope,
            &Url::parse("https://modelscope.cn/datasets/a/b").unwrap()
        ));
        assert!(asset_redirect_allowed_for(
            DownloadChannel::ModelScope,
            &Url::parse("https://cdn-lfs-cn-1.modelscope.cn/file").unwrap()
        ));
        assert!(!asset_redirect_allowed_for(
            DownloadChannel::ModelScope,
            &Url::parse("https://evil-modelscope.cn/file").unwrap()
        ));
        assert!(!asset_redirect_allowed_for(
            DownloadChannel::ModelScope,
            &Url::parse("https://github.com/Favio8/personaradar").unwrap()
        ));
        assert!(!asset_redirect_allowed_for(
            DownloadChannel::GitHub,
            &Url::parse("https://cdn-lfs-cn-1.modelscope.cn/file").unwrap()
        ));
        assert!(metadata_redirect_allowed(
            &Url::parse("https://favio8.github.io/personaradar/latest.json").unwrap()
        ));
        assert!(!metadata_redirect_allowed(
            &Url::parse("http://favio8.github.io/personaradar/latest.json").unwrap()
        ));
    }

    #[test]
    fn content_range_parser_enforces_exact_offset_and_bounds() {
        assert_eq!(parse_content_range("bytes 5-9/10", 5), Some(10));
        assert_eq!(parse_content_range("bytes 0-0/1", 0), Some(1));
        assert_eq!(parse_content_range("bytes 4-9/10", 5), None);
        assert_eq!(parse_content_range("bytes 5-9/*", 5), None);
        assert_eq!(parse_content_range("bytes 9-5/10", 9), None);
        assert_eq!(parse_content_range("bytes 5-10/10", 5), None);
        assert_eq!(parse_content_range("bytes */10", 0), None);
    }

    #[test]
    fn pick_newer_update_prevents_stale_mirror_downgrade() {
        let mirror_old = UpdateInfo {
            status: "current",
            current_version: "0.2.52".into(),
            latest_version: Some("0.2.52".into()),
            tag: None,
            notes: None,
            sha256: None,
            source: Some("modelscope"),
        };
        let github_new = UpdateInfo {
            status: "available",
            current_version: "0.2.52".into(),
            latest_version: Some("0.2.53".into()),
            tag: Some("v0.2.53".into()),
            notes: Some("new release".into()),
            sha256: Some("a".repeat(64)),
            source: Some("github"),
        };
        let picked = pick_newer_update(mirror_old, Some(github_new));
        assert_eq!(picked.latest_version.as_deref(), Some("0.2.53"));
        assert_eq!(picked.source, Some("github"));
    }

    #[tokio::test]
    async fn signed_digest_falls_back_from_missing_mirror_to_github() {
        use crate::services::tests::serve;
        let mirror = serve(
            "GET /v0.0.1/SHA256SUMS.txt",
            "404 Not Found",
            "",
            "",
        )
        .await;
        let manifest_body = format!(
            "{}  PersonaRadar-0.0.1-Windows-x64-Setup.exe\n",
            "a".repeat(64)
        );
        let sig_body = "0341a664b277e3d9be5171b9e21986d6d3fd507933ecc406133a38544a75dbf7\
e656ca0ee70ba2a9394d4b06ee39fdc7e887a9e72e3b7b6913d74f112c38b109\n";
        let socket = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = socket.local_addr().unwrap();
        let m_body = manifest_body.clone();
        let s_body = sig_body.to_owned();
        tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
            for _ in 0..2 {
                let (mut stream, _) = socket.accept().await.unwrap();
                let mut reader = BufReader::new(&mut stream);
                let mut req_line = String::new();
                reader.read_line(&mut req_line).await.unwrap();
                let mut line = String::new();
                while reader.read_line(&mut line).await.unwrap() > 0 && line != "\r\n" {
                    line.clear();
                }
                let body = if req_line.contains(".sig") {
                    &s_body
                } else {
                    &m_body
                };
                let reply = format!(
                    "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                stream.write_all(reply.as_bytes()).await.unwrap();
            }
        });

        let client = Client::builder()
            .timeout(Duration::from_secs(3))
            .no_proxy()
            .build()
            .unwrap();
        let endpoints = vec![
            DownloadEndpoint {
                channel: DownloadChannel::ModelScope,
                base_url: mirror,
            },
            DownloadEndpoint {
                channel: DownloadChannel::GitHub,
                base_url: format!("http://{addr}"),
            },
        ];
        let digest = signed_digest_from_endpoints(
            &endpoints,
            "v0.0.1",
            "PersonaRadar-0.0.1-Windows-x64-Setup.exe",
            Some(&client),
        )
        .await
        .unwrap();
        assert_eq!(digest, "a".repeat(64));
    }

    #[tokio::test]
    async fn download_installer_resumes_partial_file_and_falls_back_from_mirror_404() {
        use crate::services::tests::serve;
        let full_payload = b"hello-resumed!";
        let expected = format!("{:x}", Sha256::digest(full_payload));

        let mirror = serve("GET /v0.2.53/setup.exe", "404 Not Found", "", "").await;
        let socket = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = socket.local_addr().unwrap();
        tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
            let (mut stream, _) = socket.accept().await.unwrap();
            let mut reader = BufReader::new(&mut stream);
            let mut headers = String::new();
            let mut line = String::new();
            while reader.read_line(&mut line).await.unwrap() > 0 && line != "\r\n" {
                headers.push_str(&line);
                line.clear();
            }
            assert!(
                headers.to_ascii_lowercase().contains("range: bytes=6-"),
                "expected Range resume header, got: {headers}"
            );
            let tail = &full_payload[6..];
            let reply = format!(
                "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 6-13/14\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                tail.len()
            );
            stream.write_all(reply.as_bytes()).await.unwrap();
            stream.write_all(tail).await.unwrap();
        });

        let dir = std::env::temp_dir().join(format!("pr-resume-test-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let pending = dir.join("installer.part");
        fs::write(&pending, &full_payload[..6]).unwrap();

        let manager = UpdateManager::default();
        {
            let mut guard = manager.state.lock().unwrap();
            guard.run_id = 1;
        }
        let cancel = CancelSignal::new();
        let client = Client::builder()
            .timeout(Duration::from_secs(3))
            .no_proxy()
            .build()
            .unwrap();
        let endpoints = vec![
            DownloadEndpoint {
                channel: DownloadChannel::ModelScope,
                base_url: mirror,
            },
            DownloadEndpoint {
                channel: DownloadChannel::GitHub,
                base_url: format!("http://{addr}"),
            },
        ];

        let size = download_installer_from_endpoints(
            &manager,
            &endpoints,
            "v0.2.53",
            "setup.exe",
            &expected,
            &pending,
            1,
            &cancel,
            Some(&client),
        )
        .await
        .unwrap();
        assert_eq!(size, Some(14));
        assert_eq!(fs::read(&pending).unwrap(), full_payload);
        assert_eq!(manager.snapshot().source.as_deref(), Some("github"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn corrupted_part_resume_retries_from_byte_zero_on_last_endpoint() {
        let full_payload = b"valid-installer-bytes!";
        let expected = format!("{:x}", Sha256::digest(full_payload));

        let socket = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = socket.local_addr().unwrap();
        let payload_copy = full_payload.to_vec();
        let server = tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
            for req_idx in 0..2 {
                let (mut stream, _) = socket.accept().await.unwrap();
                let mut reader = BufReader::new(&mut stream);
                let mut headers = String::new();
                let mut line = String::new();
                while reader.read_line(&mut line).await.unwrap() > 0 && line != "\r\n" {
                    headers.push_str(&line);
                    line.clear();
                }
                if req_idx == 0 {
                    assert!(
                        headers.to_ascii_lowercase().contains("range: bytes=6-"),
                        "attempt 0 should resume from existing corrupted prefix: {headers}"
                    );
                    let tail = &payload_copy[6..];
                    let reply = format!(
                        "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 6-{}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        payload_copy.len() - 1,
                        payload_copy.len(),
                        tail.len()
                    );
                    stream.write_all(reply.as_bytes()).await.unwrap();
                    stream.write_all(tail).await.unwrap();
                } else {
                    assert!(
                        !headers.to_ascii_lowercase().contains("range:"),
                        "attempt 1 should retry cleanly from byte 0 without Range: {headers}"
                    );
                    let reply = format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        payload_copy.len()
                    );
                    stream.write_all(reply.as_bytes()).await.unwrap();
                    stream.write_all(&payload_copy).await.unwrap();
                }
            }
        });

        let dir = std::env::temp_dir().join(format!("pr-corrupt-resume-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let pending = dir.join("installer.part");
        fs::write(&pending, b"XXXXXX").unwrap();

        let manager = UpdateManager::default();
        {
            let mut guard = manager.state.lock().unwrap();
            guard.run_id = 1;
        }
        let cancel = CancelSignal::new();
        let client = Client::builder()
            .timeout(Duration::from_secs(5))
            .no_proxy()
            .build()
            .unwrap();
        let endpoints = vec![DownloadEndpoint {
            channel: DownloadChannel::GitHub,
            base_url: format!("http://{addr}"),
        }];

        let size = download_installer_from_endpoints(
            &manager,
            &endpoints,
            "v0.2.54",
            "setup.exe",
            &expected,
            &pending,
            1,
            &cancel,
            Some(&client),
        )
        .await
        .unwrap();
        server.await.unwrap();
        assert_eq!(size, Some(full_payload.len() as u64));
        assert_eq!(fs::read(&pending).unwrap(), full_payload);
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn range_not_satisfiable_accepts_already_complete_valid_part_file() {
        use crate::services::tests::serve;
        let full_payload = b"complete-valid-installer";
        let expected = format!("{:x}", Sha256::digest(full_payload));
        let server = serve(
            "GET /v0.2.54/setup.exe",
            "416 Range Not Satisfiable",
            "Content-Range: bytes */24\r\n",
            "",
        )
        .await;

        let dir = std::env::temp_dir().join(format!("pr-416-complete-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let pending = dir.join("installer.part");
        fs::write(&pending, full_payload).unwrap();

        let manager = UpdateManager::default();
        {
            let mut guard = manager.state.lock().unwrap();
            guard.run_id = 1;
        }
        let cancel = CancelSignal::new();
        let client = Client::builder()
            .timeout(Duration::from_secs(3))
            .no_proxy()
            .build()
            .unwrap();
        let endpoints = vec![DownloadEndpoint {
            channel: DownloadChannel::GitHub,
            base_url: server,
        }];

        let size = download_installer_from_endpoints(
            &manager,
            &endpoints,
            "v0.2.54",
            "setup.exe",
            &expected,
            &pending,
            1,
            &cancel,
            Some(&client),
        )
        .await
        .unwrap();
        assert_eq!(size, Some(full_payload.len() as u64));
        assert_eq!(fs::read(&pending).unwrap(), full_payload);
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn cancel_interrupts_inflight_download_and_stale_job_preserves_new_part_file() {
        let stalled = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = stalled.local_addr().unwrap();
        let _hold = tokio::spawn(async move {
            let (_stream, _) = stalled.accept().await.unwrap();
            tokio::time::sleep(Duration::from_secs(30)).await;
        });

        let dir = std::env::temp_dir().join(format!("pr-cancel-race-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let pending = dir.join("installer.part");
        fs::write(&pending, b"new-job-bytes").unwrap();

        let manager = Arc::new(UpdateManager::default());
        {
            let mut guard = manager.state.lock().unwrap();
            guard.run_id = 1;
        }
        let cancel = Arc::new(CancelSignal::new());
        let client = Client::builder()
            .timeout(Duration::from_secs(30))
            .no_proxy()
            .build()
            .unwrap();
        let endpoints = vec![DownloadEndpoint {
            channel: DownloadChannel::GitHub,
            base_url: format!("http://{addr}"),
        }];

        let cancel_trigger = cancel.clone();
        let mgr_trigger = manager.clone();
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(80)).await;
            {
                let mut guard = mgr_trigger.state.lock().unwrap();
                guard.run_id = 2; // Superseded by a retry job.
            }
            cancel_trigger.cancel();
        });

        let started = Instant::now();
        let res = download_installer_from_endpoints(
            &manager,
            &endpoints,
            "v0.2.54",
            "setup.exe",
            &"a".repeat(64),
            &pending,
            1,
            &cancel,
            Some(&client),
        )
        .await
        .unwrap();
        assert_eq!(res, None);
        assert!(
            started.elapsed() < Duration::from_secs(2),
            "cancel should wake immediately instead of waiting for HTTP timeout"
        );
        // Stale job #1 MUST NOT delete the `.part` file now owned by job #2.
        assert_eq!(fs::read(&pending).unwrap(), b"new-job-bytes");
        let _ = fs::remove_dir_all(&dir);
    }

    #[tokio::test]
    async fn lookup_update_with_mirrors_succeeds_when_github_is_unreachable() {
        use crate::services::tests::serve;
        let payload = serde_json::json!({
            "tag": "v0.2.53",
            "installer_name": "PersonaRadar-0.2.53-Windows-x64-Setup.exe",
            "sha256": "b".repeat(64),
            "notes": "Mirror release notes",
            "mirror_dataset": "Favio2046/PersonaRadar-Releases",
            "mirror_ready": true
        })
        .to_string();
        let mirror = serve("GET /latest.json", "200 OK", "", &payload).await;
        let client = Client::builder()
            .timeout(Duration::from_secs(2))
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .unwrap();
        let pause = AtomicU64::new(0);
        let result = lookup_update_with_mirrors(
            &client,
            &client,
            "0.2.52".into(),
            &[("modelscope", format!("{mirror}/latest.json"))],
            "http://127.0.0.1:1/unreachable-api",
            "http://127.0.0.1:1/unreachable-page",
            &pause,
        )
        .await
        .unwrap();
        assert_eq!(result.info.status, "available");
        assert_eq!(result.info.latest_version.as_deref(), Some("0.2.53"));
        assert_eq!(result.info.source, Some("modelscope"));
        assert_eq!(
            result.dataset.as_deref(),
            Some("Favio2046/PersonaRadar-Releases")
        );
        assert_eq!(result.mirror_ready, Some(true));
    }

    #[tokio::test]
    async fn stale_modelscope_200_does_not_hide_newer_pages_and_propagates_mirror_ready_false() {
        use crate::services::tests::serve;
        let stale_ms_payload = serde_json::json!({
            "tag": "v0.2.52",
            "installer_name": "PersonaRadar-0.2.52-Windows-x64-Setup.exe",
            "sha256": "a".repeat(64),
            "notes": "Stale ModelScope release",
            "mirror_dataset": "Favio2046/PersonaRadar-Releases",
            "mirror_ready": true
        })
        .to_string();
        let newer_pages_payload = serde_json::json!({
            "tag": "v0.2.54",
            "installer_name": "PersonaRadar-0.2.54-Windows-x64-Setup.exe",
            "sha256": "b".repeat(64),
            "notes": "Fresh Pages release before mirror sync",
            "mirror_dataset": "Favio2046/PersonaRadar-Releases",
            "mirror_ready": false
        })
        .to_string();

        let ms = serve("GET /ms/latest.json", "200 OK", "", &stale_ms_payload).await;
        let pages = serve("GET /pages/latest.json", "200 OK", "", &newer_pages_payload).await;
        let client = Client::builder()
            .timeout(Duration::from_secs(2))
            .no_proxy()
            .build()
            .unwrap();

        let result = lookup_fast_mirrors(
            &client,
            "0.2.52".into(),
            &[
                ("modelscope", format!("{ms}/ms/latest.json")),
                ("pages", format!("{pages}/pages/latest.json")),
            ],
        )
        .await
        .unwrap();

        assert_eq!(result.info.status, "available");
        assert_eq!(result.info.latest_version.as_deref(), Some("0.2.54"));
        assert_eq!(result.info.source, Some("pages"));
        assert_eq!(result.mirror_ready, Some(false));

        let manager = UpdateManager::default();
        manager.set_mirror_dataset(result.dataset);
        manager.set_mirror_ready(result.info.tag.as_deref(), result.mirror_ready);
        assert!(!manager.is_mirror_ready_for("v0.2.54"));
        assert!(manager.is_mirror_ready_for("v0.2.55"));

        let deprioritized = build_download_endpoints(
            manager.mirror_dataset().as_deref(),
            manager.is_mirror_ready_for("v0.2.54"),
        );
        assert_eq!(deprioritized[0].channel, DownloadChannel::GitHub);
        let preferred = build_download_endpoints(manager.mirror_dataset().as_deref(), true);
        assert_eq!(preferred[0].channel, DownloadChannel::ModelScope);
    }

    #[tokio::test]
    async fn check_public_release_propagates_network_error_instead_of_installer_missing() {
        use crate::services::tests::serve;
        let location = "Location: https://github.com/Favio8/personaradar/releases/tag/v0.2.54\r\n";
        let page_net = serve("GET /release", "302 Found", location, "").await;
        let page_404 = serve("GET /release", "302 Found", location, "").await;
        let not_found = serve("GET /v0.2.54/SHA256SUMS.txt", "404 Not Found", "", "").await;

        let client = Client::builder()
            .timeout(Duration::from_secs(2))
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .build()
            .unwrap();

        // Connection refused / unreachable digest host is a Network error -> must return Err, not installer_missing.
        let net_endpoints = vec![DownloadEndpoint {
            channel: DownloadChannel::GitHub,
            base_url: "http://127.0.0.1:1".into(),
        }];
        let err = check_public_release_with_endpoints(
            &client,
            "0.2.53".into(),
            false,
            &format!("{page_net}/release"),
            &net_endpoints,
            Some(&client),
        )
        .await
        .unwrap_err();
        assert!(err.contains("超时或网络中断"), "unexpected error: {err}");

        // Genuine 404 NotFound -> still reports installer_missing.
        let missing_endpoints = vec![DownloadEndpoint {
            channel: DownloadChannel::GitHub,
            base_url: not_found,
        }];
        let info = check_public_release_with_endpoints(
            &client,
            "0.2.53".into(),
            false,
            &format!("{page_404}/release"),
            &missing_endpoints,
            Some(&client),
        )
        .await
        .unwrap();
        assert_eq!(info.status, "installer_missing");
    }

    #[test]
    fn update_window_guard_only_allows_main_and_tray_panel() {
        assert!(is_allowed_update_window("main"));
        assert!(is_allowed_update_window(crate::tray_panel::LABEL));
        assert!(!is_allowed_update_window("delivery-popup"));
        assert!(!is_allowed_update_window("evil"));
    }
}
