use serde_json::{json, Value};
use sha2::{Digest, Sha256};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::{
    fs,
    io::{Read, Write},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
    thread,
    time::{Duration, Instant},
};
use tauri::Manager;

const MAX_LAUNCHER_LOG_BYTES: u64 = 5_000_000;
const STOP_REQUEST_FILE: &str = "stop.request";
// Restart waits for worker drain, both pg_ctl attempts and Redis shutdown.
// The fast PostgreSQL stop alone can take 35 seconds on a busy disk.
const GRACEFUL_STOP_TIMEOUT: Duration = Duration::from_secs(150);

pub(crate) fn rotate_launcher_log(logs_dir: &Path) {
    let path = logs_dir.join("launcher.log");
    if let Ok(meta) = fs::metadata(&path) {
        if meta.len() > MAX_LAUNCHER_LOG_BYTES {
            let old = logs_dir.join("launcher.old.log");
            let _ = fs::remove_file(&old);
            let _ = fs::rename(&path, &old);
        }
    }
}

pub(crate) fn append_launcher_log(data_dir: &Path, message: &str) {
    let logs_dir = data_dir.join("logs");
    if fs::create_dir_all(&logs_dir).is_err() {
        return;
    }
    rotate_launcher_log(&logs_dir);
    if let Ok(mut file) = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(logs_dir.join("launcher.log"))
    {
        let _ = writeln!(file, "{message}");
    }
}

fn stop_child_gracefully(child: &mut Child, stop_file: &Path, timeout: Duration) -> bool {
    if matches!(child.try_wait(), Ok(Some(_))) {
        return true;
    }
    if let Some(parent) = stop_file.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let _ = fs::write(stop_file, b"restart\n");
    let deadline = Instant::now() + timeout;
    while Instant::now() < deadline {
        if matches!(child.try_wait(), Ok(Some(_))) {
            return true;
        }
        thread::sleep(Duration::from_millis(200));
    }
    let _ = child.kill();
    let _ = child.wait();
    false
}

pub struct Runtime {
    state: PathBuf,
    data: PathBuf,
    files: PathBuf,
    lifecycle: Mutex<()>,
    child: Mutex<Option<Child>>,
    last_record: Mutex<Option<Value>>,
    launching: AtomicBool,
}

impl Runtime {
    pub fn new(app: &tauri::App) -> Result<Self, Box<dyn std::error::Error>> {
        let data = match std::env::var_os("PERSONARADAR_WORKSPACE") {
            Some(path) if cfg!(feature = "standalone") && PathBuf::from(&path).is_absolute() => {
                PathBuf::from(path)
            }
            _ => app.path().app_local_data_dir()?.join("workspace"),
        };
        let files = std::env::current_exe()?
            .parent()
            .ok_or("应用目录不可用")?
            .join("runtime");
        Ok(Self {
            state: data.join(format!("launch-{}.json", std::process::id())),
            data,
            files,
            lifecycle: Mutex::new(()),
            child: Mutex::new(None),
            last_record: Mutex::new(None),
            launching: AtomicBool::new(true),
        })
    }

    pub fn log_error(&self, message: &str) {
        append_launcher_log(&self.data, message);
    }

    pub fn start(&self) -> Result<(), String> {
        let _guard = self.lifecycle.lock().map_err(|e| e.to_string())?;
        let result = self.spawn_workspace();
        self.launching.store(false, Ordering::Release);
        result
    }

    pub fn restart(&self) -> Result<(), String> {
        if !cfg!(feature = "standalone") {
            return Ok(());
        }
        let _guard = self.lifecycle.lock().map_err(|e| e.to_string())?;
        self.launching.store(true, Ordering::Release);
        let result = self.restart_inner();
        self.launching.store(false, Ordering::Release);
        result
    }

    fn restart_inner(&self) -> Result<(), String> {
        let existing = {
            let mut slot = self.child.lock().map_err(|e| e.to_string())?;
            slot.take()
        };
        let stop_file = self.data.join(STOP_REQUEST_FILE);
        if let Some(mut process) = existing {
            if !stop_child_gracefully(&mut process, &stop_file, GRACEFUL_STOP_TIMEOUT) {
                self.log_error("重启工作区时本地服务未在超时内退出，已强制终止旧进程");
            }
        }
        let _ = fs::remove_file(&stop_file);
        self.spawn_workspace()
    }

    fn spawn_workspace(&self) -> Result<(), String> {
        if !cfg!(feature = "standalone") {
            return Ok(());
        }
        let mut child = self.child.lock().map_err(|e| e.to_string())?;
        if let Some(process) = child.as_mut() {
            if process.try_wait().map_err(|e| e.to_string())?.is_none() {
                return Ok(());
            }
        }
        let logs_dir = self.data.join("logs");
        fs::create_dir_all(&logs_dir).map_err(|e| e.to_string())?;
        let _ = fs::remove_file(self.data.join(STOP_REQUEST_FILE));
        if self.state.exists() {
            fs::remove_file(&self.state).map_err(|e| e.to_string())?;
        }
        if let Ok(mut cached) = self.last_record.lock() {
            *cached = None;
        }
        let mut cmd = Command::new(self.files.join("python/python.exe"));
        cmd.args(["-I", "-B", "-X", "utf8"])
            .arg(self.files.join("supervisor.py"))
            .arg("--data")
            .arg(&self.data)
            .arg("--state")
            .arg(&self.state)
            .arg("--parent")
            .arg(std::process::id().to_string())
            .current_dir(&self.data)
            .stdin(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(0x08000000);
        rotate_launcher_log(&logs_dir);
        let output = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(logs_dir.join("launcher.log"))
            .map_err(|e| e.to_string())?;
        cmd.stdout(output.try_clone().map_err(|e| e.to_string())?)
            .stderr(output);
        *child = Some(
            cmd.spawn()
                .map_err(|e| format!("本地运行环境未能启动，请重新运行安装程序。{e}"))?,
        );
        Ok(())
    }

    pub fn status(&self) -> Value {
        if !cfg!(feature = "standalone") {
            return json!({"phase":"external"});
        }
        if self.launching.load(Ordering::Acquire) {
            return json!({"phase":"starting","detail":"正在启动个人论文工作台"});
        }
        let record = fs::read(&self.state)
            .ok()
            .and_then(|v| serde_json::from_slice::<Value>(&v).ok());
        let effective = match record {
            Some(parsed) => {
                if let Ok(mut cached) = self.last_record.lock() {
                    *cached = Some(parsed.clone());
                }
                Some(parsed)
            }
            None => self
                .last_record
                .lock()
                .ok()
                .and_then(|cached| cached.clone()),
        };
        let running = self
            .child
            .lock()
            .ok()
            .and_then(|mut p| p.as_mut()?.try_wait().ok())
            .is_some_and(|code| code.is_none());
        if !running && !effective.as_ref().is_some_and(|v| v["phase"] == "failed") {
            return json!({"phase":"failed","detail":"本地服务已退出，请重试或重新运行安装程序。","logs":self.data});
        }
        effective.unwrap_or_else(|| json!({"phase":"starting","detail":"正在启动个人论文工作台"}))
    }

    pub fn api_base(&self) -> Result<String, String> {
        if !cfg!(feature = "standalone") {
            return Ok(super::BACKEND.to_string());
        }
        self.status()["base"]
            .as_str()
            .map(str::to_string)
            .ok_or_else(|| "工作台仍在启动".to_string())
    }

    #[allow(dead_code)]
    pub fn supervisor_pid(&self) -> Option<u32> {
        let mut child = self.child.lock().ok()?;
        let process = child.as_mut()?;
        if process.try_wait().ok()?.is_none() {
            Some(process.id())
        } else {
            None
        }
    }
}

#[derive(serde::Deserialize, serde::Serialize)]
struct PreviewEntry {
    title: String,
    excerpt: String,
    source: String,
    date: Option<String>,
}

#[derive(serde::Deserialize, serde::Serialize)]
pub struct StartupPreview {
    #[serde(skip_serializing)]
    workspace: String,
    saved_at: String,
    papers: Vec<PreviewEntry>,
    news: Vec<PreviewEntry>,
}

fn read_limited(path: PathBuf, limit: u64) -> Option<Vec<u8>> {
    let mut bytes = Vec::new();
    fs::File::open(path)
        .ok()?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .ok()?;
    (bytes.len() as u64 <= limit).then_some(bytes)
}

#[tauri::command]
pub async fn desktop_startup_preview(window: tauri::WebviewWindow) -> Option<StartupPreview> {
    if !cfg!(feature = "standalone") || window.label() != "main" {
        return None;
    }
    let data = window.state::<Runtime>().data.clone();
    tauri::async_runtime::spawn_blocking(move || {
        if !data.join("postgres/PG_VERSION").is_file() {
            return None;
        }
        let credentials = read_limited(data.join("credentials.json"), 16 * 1024)?;
        let snapshot = read_limited(data.join("startup-preview.json"), 64 * 1024)?;
        let mut preview: StartupPreview = serde_json::from_slice(&snapshot).ok()?;
        if preview.workspace != format!("{:x}", Sha256::digest(credentials)) {
            return None;
        }
        preview.papers.truncate(6);
        preview.news.truncate(6);
        Some(preview)
    })
    .await
    .ok()
    .flatten()
}

fn is_allowed_runtime_window(label: &str) -> bool {
    matches!(label, "main" | crate::tray_panel::LABEL)
}

#[tauri::command]
pub fn desktop_runtime(
    window: tauri::WebviewWindow,
    runtime: tauri::State<'_, Runtime>,
) -> Result<Value, String> {
    if !is_allowed_runtime_window(window.label()) {
        return Err("仅主窗口允许执行此操作".into());
    }
    Ok(runtime.status())
}

#[tauri::command]
pub async fn restart_workspace(
    window: tauri::WebviewWindow,
    app: tauri::AppHandle,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("仅主窗口允许执行此操作".into());
    }
    tauri::async_runtime::spawn_blocking(move || app.state::<Runtime>().restart())
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
pub fn open_workspace_logs(
    window: tauri::WebviewWindow,
    runtime: tauri::State<'_, Runtime>,
) -> Result<(), String> {
    if window.label() != "main" {
        return Err("仅主窗口允许执行此操作".into());
    }
    let logs = runtime.data.join("logs");
    fs::create_dir_all(&logs).map_err(|e| e.to_string())?;
    tauri_plugin_opener::open_path(logs, None::<&str>).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unique_temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "personaradar-runtime-test-{}-{}-{}",
            label,
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn rotate_launcher_log_rotates_only_when_over_5mb() {
        let dir = unique_temp_dir("rotate");
        let log = dir.join("launcher.log");
        let old = dir.join("launcher.old.log");

        // Small file should remain untouched.
        fs::write(&log, b"small log\n").unwrap();
        rotate_launcher_log(&dir);
        assert!(log.exists());
        assert!(!old.exists());

        // File > 5 MB should be moved to launcher.old.log.
        fs::write(&log, vec![b'a'; (MAX_LAUNCHER_LOG_BYTES + 1) as usize]).unwrap();
        rotate_launcher_log(&dir);
        assert!(!log.exists());
        assert!(old.exists());
        assert_eq!(
            fs::metadata(&old).unwrap().len(),
            MAX_LAUNCHER_LOG_BYTES + 1
        );

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn append_launcher_log_creates_logs_dir_and_writes_line() {
        let dir = unique_temp_dir("append");
        append_launcher_log(&dir, "test startup error");
        let content = fs::read_to_string(dir.join("logs/launcher.log")).unwrap();
        assert!(content.contains("test startup error"));
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn runtime_window_guard_only_allows_main_and_tray_panel() {
        assert!(is_allowed_runtime_window("main"));
        assert!(is_allowed_runtime_window(crate::tray_panel::LABEL));
        assert!(!is_allowed_runtime_window("delivery-popup"));
        assert!(!is_allowed_runtime_window("unknown"));
    }
}
