mod delivery;
mod runtime;
mod services;
mod tray_panel;
mod updates;

use tauri::{
    image::Image,
    menu::MenuBuilder,
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager, WindowEvent,
};

const BACKEND: &str = "http://127.0.0.1:8000";

#[tauri::command]
fn desktop_window_action(window: tauri::WebviewWindow, action: &str) -> Result<bool, String> {
    if window.label() != "main" {
        return Err("仅主窗口允许执行此操作".into());
    }
    let result = match action {
        "drag" => window.start_dragging(),
        "minimize" => window.minimize(),
        "maximize" if window.is_maximized().unwrap_or(false) => window.unmaximize(),
        "maximize" => window.maximize(),
        "close" => window.close(),
        "state" => Ok(()),
        _ => return Err("未知窗口操作".into()),
    };
    result.map_err(|e| e.to_string())?;
    window.is_maximized().map_err(|e| e.to_string())
}

#[tauri::command]
async fn probe_local_services(
    window: tauri::WebviewWindow,
    backend_url: String,
    app: AppHandle,
) -> Result<services::LocalServicesStatus, String> {
    if window.label() != "main" {
        return Err("仅主窗口允许执行此操作".into());
    }
    let status = app.state::<runtime::Runtime>().status();
    let model_url = status["model_host"]
        .as_str()
        .unwrap_or(if cfg!(feature = "standalone") {
            ""
        } else {
            "http://127.0.0.1:11434"
        });
    let validated_backend;
    let base = if cfg!(feature = "standalone") {
        status["base"].as_str().unwrap_or("")
    } else {
        validated_backend = services::validate_loopback_url(&backend_url)?;
        &validated_backend
    };
    Ok(services::check_local_services(base, model_url, "http://127.0.0.1:23119").await)
}

pub(crate) async fn trigger_quick_scan_inner(app: AppHandle) -> Result<String, String> {
    let runtime = app.state::<runtime::Runtime>();
    if let Some(state) = runtime.status()["services"]["worker"].as_str() {
        match state {
            "starting" => return Err("论文扫描服务正在启动".into()),
            "failed" => return Err("论文扫描服务暂不可用".into()),
            _ => {}
        }
    }
    let base = runtime.api_base()?;
    services::trigger_scan(&base).await
}

#[tauri::command]
async fn trigger_quick_scan(
    window: tauri::WebviewWindow,
    app: AppHandle,
) -> Result<String, String> {
    if !matches!(window.label(), "main" | tray_panel::LABEL) {
        return Err("仅主窗口允许执行此操作".into());
    }
    trigger_quick_scan_inner(app).await
}

fn open_main(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        if let Err(error) = window
            .unminimize()
            .and_then(|_| window.show())
            .and_then(|_| window.set_focus())
        {
            eprintln!("无法显示主窗口：{error}");
        }
    }
}

pub fn run() -> tauri::Result<()> {
    let builder = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, _| {
            if !args.iter().any(|arg| arg == "--autostart") {
                open_main(app);
            }
        }))
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_notification::init());
    #[cfg(not(windows))]
    let builder = builder.plugin(tauri_plugin_autostart::init(
        tauri_plugin_autostart::MacosLauncher::LaunchAgent,
        Some(vec!["--autostart"]),
    ));
    builder
        .invoke_handler(tauri::generate_handler![
            runtime::desktop_runtime,
            runtime::desktop_startup_preview,
            runtime::restart_workspace,
            runtime::open_workspace_logs,
            desktop_window_action,
            probe_local_services,
            trigger_quick_scan,
            tray_panel::desktop_tray_action,
            updates::desktop_check_update,
            updates::desktop_open_release_page,
            updates::desktop_open_website,
            updates::desktop_open_update,
            updates::desktop_update_status,
            updates::desktop_start_update,
            updates::desktop_cancel_update,
            updates::desktop_install_update,
            updates::desktop_reveal_update,
            delivery::desktop_autostart,
            delivery::desktop_delivery_popup,
        ])
        .setup(|app| {
            let runtime = runtime::Runtime::new(app)?;
            app.manage(runtime);
            let handle = app.handle().clone();
            tauri::async_runtime::spawn_blocking(move || {
                let runtime = handle.state::<runtime::Runtime>();
                if let Err(error) = runtime.start() {
                    eprintln!("{error}");
                    runtime.log_error(&error);
                }
            });
            app.manage(updates::UpdateManager::default());
            app.manage(delivery::PopupState::default());
            delivery::start(app.handle());
            if let Some(window) = app.get_webview_window("main") {
                if let Some(monitor) = window.current_monitor()? {
                    let area = monitor.work_area();
                    let width = (area.size.width as f64 * 0.77).round() as u32;
                    let height = (area.size.height as f64 * 0.84).round() as u32;
                    let logical_width = area.size.width as f64 / monitor.scale_factor();
                    let logical_height = area.size.height as f64 / monitor.scale_factor();
                    window.set_min_size(Some(tauri::LogicalSize::new(
                        720.0_f64.min(logical_width * 0.77),
                        480.0_f64.min(logical_height * 0.84),
                    )))?;
                    window.set_size(tauri::PhysicalSize::new(width, height))?;
                    let frame = window.outer_size()?;
                    window.set_position(tauri::PhysicalPosition::new(
                        area.position.x + (area.size.width as i32 - frame.width as i32) / 2,
                        area.position.y + (area.size.height as i32 - frame.height as i32) / 2,
                    ))?;
                }
                if !std::env::args().any(|arg| arg == "--autostart") {
                    window.show()?;
                }
            }
            let panel_ready = match tray_panel::prepare(app.handle()) {
                Ok(()) => true,
                Err(error) => {
                    eprintln!("托盘面板未能初始化，已使用系统菜单：{error}");
                    false
                }
            };
            let mut tray = TrayIconBuilder::with_id("radar")
                .icon(Image::from_bytes(include_bytes!("../icons/icon.png"))?)
                .tooltip("PersonaRadar");
            if !panel_ready {
                let menu = MenuBuilder::new(app)
                    .text("open", "打开主窗口")
                    .text("quit", "退出")
                    .build()?;
                tray = tray
                    .menu(&menu)
                    .show_menu_on_left_click(false)
                    .on_menu_event(|app, event| match event.id.as_ref() {
                        "open" => open_main(app),
                        "quit" => app.exit(0),
                        _ => {}
                    });
            }
            tray.on_tray_icon_event(move |tray, event| match event {
                TrayIconEvent::Click {
                    button: MouseButton::Left,
                    button_state: MouseButtonState::Up,
                    ..
                } => open_main(tray.app_handle()),
                TrayIconEvent::Click {
                    button: MouseButton::Right,
                    button_state: MouseButtonState::Up,
                    position,
                    ..
                } if panel_ready => {
                    if let Err(error) = tray_panel::show(tray.app_handle(), position) {
                        eprintln!("无法显示托盘面板：{error}");
                        open_main(tray.app_handle());
                    }
                }
                _ => {}
            })
            .build(app)?;
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() == tray_panel::LABEL && matches!(event, WindowEvent::Focused(false)) {
                let _ = window.hide();
            }
            if let WindowEvent::CloseRequested { api, .. } = event {
                match window.hide() {
                    Ok(()) => api.prevent_close(),
                    Err(error) => eprintln!("无法隐藏主窗口：{error}"),
                }
            }
        })
        .run(tauri::generate_context!())
}
