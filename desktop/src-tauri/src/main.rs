#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{fs, io::Write, path::PathBuf};

fn launcher_log_path() -> Option<PathBuf> {
    if cfg!(feature = "standalone") {
        if let Some(workspace) = std::env::var_os("PERSONARADAR_WORKSPACE") {
            let path = PathBuf::from(workspace);
            if path.is_absolute() {
                return Some(path.join("logs").join("launcher.log"));
            }
        }
    }
    std::env::var_os("LOCALAPPDATA").map(|base| {
        PathBuf::from(base)
            .join("cn.personaradar.standalone")
            .join("workspace")
            .join("logs")
            .join("launcher.log")
    })
}

fn record_startup_error(message: &str) -> Option<PathBuf> {
    let path = launcher_log_path()?;
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    if let Ok(meta) = fs::metadata(&path) {
        if meta.len() > 5_000_000 {
            let old = path.with_file_name("launcher.old.log");
            let _ = fs::remove_file(&old);
            let _ = fs::rename(&path, &old);
        }
    }
    if let Ok(mut file) = fs::OpenOptions::new().create(true).append(true).open(&path) {
        let _ = writeln!(file, "{message}");
    }
    Some(path)
}

#[cfg(windows)]
fn show_startup_error_dialog(message: &str) {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;

    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(
            hwnd: *mut core::ffi::c_void,
            text: *const u16,
            caption: *const u16,
            utype: u32,
        ) -> i32;
    }

    const MB_OK: u32 = 0x0000_0000;
    const MB_ICONERROR: u32 = 0x0000_0010;

    let text: Vec<u16> = OsStr::new(message).encode_wide().chain(Some(0)).collect();
    let caption: Vec<u16> = OsStr::new("PersonaRadar 启动失败")
        .encode_wide()
        .chain(Some(0))
        .collect();
    unsafe {
        MessageBoxW(
            core::ptr::null_mut(),
            text.as_ptr(),
            caption.as_ptr(),
            MB_OK | MB_ICONERROR,
        );
    }
}

fn main() {
    if let Err(err) = personaradar_desktop::run() {
        let log_line = format!("PersonaRadar startup error: {err}");
        eprintln!("{log_line}");
        let log_path = record_startup_error(&log_line);
        #[cfg(windows)]
        {
            let detail = match log_path {
                Some(path) => format!(
                    "PersonaRadar 启动失败：{err}\n\n请检查系统 WebView2 运行时或重新运行安装程序。\n日志文件：{}",
                    path.display()
                ),
                None => format!(
                    "PersonaRadar 启动失败：{err}\n\n请检查系统 WebView2 运行时或重新运行安装程序。"
                ),
            };
            show_startup_error_dialog(&detail);
        }
        #[cfg(not(windows))]
        let _ = log_path;
        std::process::exit(1);
    }
}
