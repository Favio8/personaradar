use serde_json::{json, Value};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::{
    fs,
    path::PathBuf,
    process::{Child, Command, Stdio},
    sync::Mutex,
};
use tauri::Manager;

pub struct Runtime {
    state: PathBuf,
    data: PathBuf,
    files: PathBuf,
    child: Mutex<Option<Child>>,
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
        })
    }

    pub fn start(&self) -> Result<(), String> {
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
        let record = fs::read(&self.state)
            .ok()
            .and_then(|v| serde_json::from_slice::<Value>(&v).ok());
        let running = self
            .child
            .lock()
            .ok()
            .and_then(|mut p| p.as_mut()?.try_wait().ok())
            .is_some_and(|code| code.is_none());
        if !running && !record.as_ref().is_some_and(|v| v["phase"] == "failed") {
            return json!({"phase":"failed","detail":"本地服务已退出，请重试或重新运行安装程序。","logs":self.data});
        }
        record.unwrap_or_else(|| json!({"phase":"starting","detail":"正在启动个人论文工作台"}))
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
}

#[tauri::command]
pub fn desktop_runtime(runtime: tauri::State<'_, Runtime>) -> Value {
    runtime.status()
}

#[tauri::command]
pub fn restart_workspace(runtime: tauri::State<'_, Runtime>) -> Result<(), String> {
    runtime.start()
}

#[tauri::command]
pub fn open_workspace_logs(runtime: tauri::State<'_, Runtime>) -> Result<(), String> {
    let logs = runtime.data.join("logs");
    fs::create_dir_all(&logs).map_err(|e| e.to_string())?;
    tauri_plugin_opener::open_path(logs, None::<&str>).map_err(|e| e.to_string())
}
