use tauri::{
    AppHandle, Manager, PhysicalPosition, PhysicalSize, WebviewUrl, WebviewWindow,
    WebviewWindowBuilder,
};

pub const LABEL: &str = "tray-panel";
const WIDTH: f64 = 344.0;
const HEIGHT: f64 = 410.0;
const GAP: f64 = 10.0;

pub fn prepare(app: &AppHandle) -> tauri::Result<()> {
    WebviewWindowBuilder::new(
        app,
        LABEL,
        WebviewUrl::App("index.html?surface=tray".into()),
    )
    .title("PersonaRadar 托盘")
    .inner_size(WIDTH, HEIGHT)
    .decorations(false)
    .resizable(false)
    .always_on_top(true)
    .skip_taskbar(true)
    .visible(false)
    .build()?;
    Ok(())
}

fn placement(
    cursor: PhysicalPosition<f64>,
    origin: PhysicalPosition<i32>,
    area: PhysicalSize<u32>,
    scale: f64,
) -> (PhysicalPosition<i32>, PhysicalSize<u32>) {
    let gap = (GAP * scale).round() as i32;
    let width = ((WIDTH * scale).round() as u32).min(area.width);
    let height = ((HEIGHT * scale).round() as u32).min(area.height);
    let right = origin.x + area.width as i32;
    let bottom = origin.y + area.height as i32;
    let x = (cursor.x.round() as i32 - width as i32 / 2).clamp(origin.x, right - width as i32);
    let above = cursor.y.round() as i32 - height as i32 - gap;
    let below = cursor.y.round() as i32 + gap;
    let y = if above >= origin.y { above } else { below }.clamp(origin.y, bottom - height as i32);
    (
        PhysicalPosition::new(x, y),
        PhysicalSize::new(width, height),
    )
}

pub fn show(app: &AppHandle, cursor: PhysicalPosition<f64>) -> tauri::Result<()> {
    let Some(window) = app.get_webview_window(LABEL) else {
        super::open_main(app);
        return Ok(());
    };
    let monitor = window
        .monitor_from_point(cursor.x, cursor.y)?
        .or(window.current_monitor()?);
    if let Some(monitor) = monitor {
        let area = monitor.work_area();
        let (position, size) = placement(cursor, area.position, area.size, monitor.scale_factor());
        window.set_position(position)?;
        window.set_size(size)?;
    }
    window.show()?;
    window.set_focus()
}

#[tauri::command]
pub async fn desktop_tray_action(window: WebviewWindow, action: String) -> Result<(), String> {
    if window.label() != LABEL {
        return Err("该操作仅适用于托盘面板".into());
    }
    let app = window.app_handle();
    match action.as_str() {
        "open" => {
            window.hide().map_err(|e| e.to_string())?;
            super::open_main(app);
        }
        "inbox" => {
            window.hide().map_err(|e| e.to_string())?;
            super::delivery::open_inbox(app, None);
        }
        "scan" => {
            super::trigger_quick_scan_inner(app.clone()).await?;
        }
        "hide" => window.hide().map_err(|e| e.to_string())?,
        "quit" => app.exit(0),
        _ => return Err("未知托盘操作".into()),
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn placement_keeps_panel_inside_the_clicked_monitor() {
        let (pos, size) = placement(
            PhysicalPosition::new(-10.0, 1080.0),
            PhysicalPosition::new(-1920, 0),
            PhysicalSize::new(1920, 1040),
            1.5,
        );
        assert_eq!(pos.x + size.width as i32, 0);
        assert!(pos.y >= 0);
        assert!(pos.y + size.height as i32 <= 1040);
    }
}
