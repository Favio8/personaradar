use serde_json::{json, Value};
use sha2::{Digest, Sha256};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::{
    fs,
    io::Read,
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex,
    },
};
use tauri::Manager;

pub struct Runtime {
    state: PathBuf,
    data: PathBuf,
    files: PathBuf,
    child: Mutex<Option<Child>>,
    last_record: Mutex<Option<Value>>,
    launching: AtomicBool,
}

impl Runtime {
    pub fn new(app: &tauri::App) -> Result<Self, Box<dyn std::error::Error>> {
        let data = match std::env::var_os("PERSONARADAR_WORKSPACE") {
            Some(path) if cfg!(feature = "standalone") && PathBuf::from(&path).is_absolute() => PathBuf::from(path),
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
            child: Mutex::new(None),
            last_record: Mutex::new(None),
            launching: AtomicBool::new(true),
        })
    }

    pub fn start(&self) -> Result<(), String> {
        let result = self.spawn_workspace();
        self.launching.store(false, Ordering::Release);
        result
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
        fs::create_dir_all(self.data.join("logs")).map_err(|e| e.to_string())?;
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
        let output = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(self.data.join("logs/launcher.log"))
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
            None => self.last_record.lock().ok().and_then(|cached| cached.clone()),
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

#[tauri::command]
pub fn desktop_runtime(runtime: tauri::State<'_, Runtime>) -> Value {
    runtime.status()
}

#[tauri::command]
pub async fn restart_workspace(app: tauri::AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || app.state::<Runtime>().start())
        .await
        .map_err(|error| error.to_string())?
}

#[tauri::command]
pub fn open_workspace_logs(runtime: tauri::State<'_, Runtime>) -> Result<(), String> {
    let logs = runtime.data.join("logs");
    fs::create_dir_all(&logs).map_err(|e| e.to_string())?;
    tauri_plugin_opener::open_path(logs, None::<&str>).map_err(|e| e.to_string())
}
