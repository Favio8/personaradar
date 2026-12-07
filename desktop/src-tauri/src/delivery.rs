use std::{sync::Mutex, time::Duration};

use serde::{Deserialize, Serialize};
use tauri::{
    AppHandle, Manager, PhysicalPosition, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_notification::NotificationExt;

#[derive(Deserialize)]
struct Notice {
    id: i64,
    kind: String,
    title: String,
    body: String,
    reminder_style: Option<String>,
    lease_token: String,
}

const POPUP: &str = "delivery-popup";

#[derive(Clone, Serialize)]
pub struct Popup {
    id: i64,
    target: Option<i64>,
    title: String,
    body: String,
    lease_token: String,
    #[serde(skip_serializing)]
    notice_ids: Vec<i64>,
    #[serde(skip_serializing)]
    acked: bool,
}

#[derive(Default)]
pub struct PopupState(Mutex<Option<Popup>>);

fn spawn_acknowledge(app: &AppHandle, popup: &Popup) {
    let target = app.clone();
    let token = popup.lease_token.clone();
    let ids = popup.notice_ids.clone();
    tauri::async_runtime::spawn(async move {
        if let Ok(client) = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(6))
            .build()
        {
            acknowledge(&client, &target, &token, &ids).await;
        }
    });
}

fn mark_and_take_unacked(
    app: &AppHandle,
    expected_token: Option<&str>,
) -> Result<(Option<Popup>, Option<Popup>), String> {
    let mut guard = app
        .state::<PopupState>()
        .0
        .lock()
        .map_err(|_| "无法读取提醒")?;
    let mut to_ack = None;
    if let Some(item) = guard.as_mut() {
        let token_matches =
            expected_token.is_none() || expected_token == Some(item.lease_token.as_str());
        if token_matches && !item.acked {
            item.acked = true;
            to_ack = Some(item.clone());
        }
    }
    Ok((guard.clone(), to_ack))
}

#[tauri::command]
pub fn desktop_delivery_popup(
    window: WebviewWindow,
    action: Option<String>,
    lease_token: Option<String>,
) -> Result<Option<Popup>, String> {
    if window.label() != POPUP {
        return Err("该操作仅适用于桌面提醒".into());
    }
    let app = window.app_handle();
    let payload = match action.as_deref() {
        None => app
            .state::<PopupState>()
            .0
            .lock()
            .map_err(|_| "无法读取提醒")?
            .clone(),
        Some("close") => {
            window.hide().map_err(|_| "无法关闭提醒")?;
            let (payload, to_ack) = mark_and_take_unacked(app, lease_token.as_deref())?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            payload
        }
        Some("open") => {
            window.hide().map_err(|_| "无法关闭提醒")?;
            let (payload, to_ack) = mark_and_take_unacked(app, lease_token.as_deref())?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            open_inbox(app, payload.as_ref().and_then(|item| item.target));
            payload
        }
        Some("shown") => {
            let (payload, to_ack) = mark_and_take_unacked(app, lease_token.as_deref())?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            payload
        }
        _ => return Err("未知提醒操作".into()),
    };
    Ok(payload)
}

async fn acknowledge(client: &reqwest::Client, app: &AppHandle, token: &str, ids: &[i64]) {
    if ids.is_empty() {
        return;
    }
    if let Ok(base) = app.state::<super::runtime::Runtime>().api_base() {
        match client
            .post(format!("{base}/api/member/radar/delivery/notices/acknowledge"))
            .json(&serde_json::json!({"lease_token": token, "ids": ids}))
            .send()
            .await
        {
            Ok(resp) if !resp.status().is_success() => {
                eprintln!("桌面提醒确认返回异常状态：{}", resp.status());
            }
            Err(error) => {
                eprintln!("桌面提醒确认请求失败：{error}");
            }
            _ => {}
        }
    }
}

fn show_overlay(app: &AppHandle, popup: Popup) {
    let token = popup.lease_token.clone();
    let target = app.clone();
    let _ = app.run_on_main_thread(move || {
        let state = target.state::<PopupState>();
        if let Ok(mut current) = state.0.lock() {
            *current = Some(popup);
        }
        let window = match target.get_webview_window(POPUP) {
            Some(window) => window,
            None => match WebviewWindowBuilder::new(
                &target,
                POPUP,
                WebviewUrl::App("index.html?surface=notice".into()),
            )
            .title("PersonaRadar 提醒")
            .inner_size(366.0, 132.0)
            .resizable(false)
            .decorations(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .focused(false)
            .visible(false)
            .build()
            {
                Ok(window) => window,
                Err(_) => return,
            },
        };
        if let Ok(Some(monitor)) = window.primary_monitor() {
            let area = monitor.work_area();
            if let Ok(size) = window.outer_size() {
                let margin = (14.0 * monitor.scale_factor()).round() as i32;
                let x = (area.position.x + area.size.width as i32 - size.width as i32 - margin)
                    .max(area.position.x);
                let y = (area.position.y + area.size.height as i32 - size.height as i32 - margin)
                    .max(area.position.y);
                let _ = window.set_position(PhysicalPosition::new(x, y));
            }
        }
        if window.show().is_ok() {
            let _ = window.eval("window.dispatchEvent(new Event('personaradar-delivery-popup'))");
        }
    });
    let expires = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(Duration::from_secs(9)).await;
        let target = expires.clone();
        let _ = expires.run_on_main_thread(move || {
            let state = target.state::<PopupState>();
            let current_token = state
                .0
                .lock()
                .ok()
                .and_then(|value| value.as_ref().map(|v| v.lease_token.clone()));
            if current_token.as_deref() == Some(token.as_str()) {
                if let Some(window) = target.get_webview_window(POPUP) {
                    let _ = window.hide();
                }
            }
        });
    });
}

#[tauri::command]
pub fn desktop_autostart(app: AppHandle, enabled: Option<bool>) -> Result<bool, String> {
    let manager = app.autolaunch();
    match enabled {
        Some(true) => manager.enable().map_err(|_| "无法启用登录启动")?,
        Some(false) => manager.disable().map_err(|_| "无法关闭登录启动")?,
        None => {}
    }
    manager
        .is_enabled()
        .map_err(|_| "无法读取登录启动状态".into())
}

pub fn open_inbox(app: &AppHandle, notice_id: Option<i64>) {
    super::open_main(app);
    if let Some(window) = app.get_webview_window("main") {
        let route = notice_id
            .map(|id| format!("/?notice={id}"))
            .unwrap_or_else(|| "/?inbox=1".into());
        if let Ok(route) = serde_json::to_string(&route) {
            let _ = window.eval(format!("location.assign({route})"));
        }
    }
}

pub fn start(app: &AppHandle) {
    if !cfg!(feature = "standalone") {
        return;
    }
    let activate = app.clone();
    let _ = app.notification().on_action(move |action| {
        if action.action_id() != "tap" {
            return;
        }
        let id = action
            .notification()
            .and_then(|notice| notice.extra().get("notice_id"))
            .and_then(serde_json::Value::as_i64)
            .filter(|value| *value > 0);
        let target = activate.clone();
        let _ = activate.run_on_main_thread(move || {
            open_inbox(&target, id);
        });
    });
    let desktop = app.clone();
    tauri::async_runtime::spawn(async move {
        let Ok(client) = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(6))
            .build()
        else {
            return;
        };
        loop {
            tokio::time::sleep(Duration::from_secs(12)).await;
            let Ok(base) = desktop.state::<super::runtime::Runtime>().api_base() else {
                continue;
            };
            let Ok(response) = client
                .post(format!("{base}/api/member/radar/delivery/notices/claim"))
                .send()
                .await
                .and_then(reqwest::Response::error_for_status)
            else {
                continue;
            };
            let Ok(jobs) = response.json::<Vec<Notice>>().await else {
                continue;
            };
            let Some(token) = jobs.first().map(|job| job.lease_token.clone()) else {
                continue;
            };
            if let Some(first) = jobs
                .first()
                .filter(|job| job.reminder_style.as_deref() == Some("overlay"))
            {
                let grouped = jobs.len() > 1;
                show_overlay(
                    &desktop,
                    Popup {
                        id: first.id,
                        lease_token: token,
                        notice_ids: jobs.iter().map(|job| job.id).collect(),
                        target: (!grouped).then_some(first.id),
                        title: if grouped {
                            "PersonaRadar · 新消息".into()
                        } else {
                            format!("PersonaRadar · {}", first.title)
                        },
                        body: if grouped {
                            format!("收到 {} 条新消息，打开消息记录查看。", jobs.len())
                        } else {
                            first.body.clone()
                        },
                        acked: false,
                    },
                );
                continue;
            }
            let realtime_count = jobs.iter().filter(|job| job.kind == "realtime").count();
            let mut grouped = false;
            let mut delivered = Vec::new();
            for job in &jobs {
                let (title, body) = if job.kind == "realtime" && realtime_count > 1 {
                    if grouped {
                        continue;
                    }
                    grouped = true;
                    (
                        "PersonaRadar · 资讯更新".into(),
                        format!("发现 {realtime_count} 条新资讯，打开消息记录查看。"),
                    )
                } else {
                    (format!("PersonaRadar · {}", job.title), job.body.clone())
                };
                if desktop
                    .notification()
                    .builder()
                    .title(title)
                    .body(body)
                    .extra(
                        "notice_id",
                        (job.kind != "realtime" || realtime_count == 1).then_some(job.id),
                    )
                    .show()
                    .is_ok()
                {
                    if job.kind == "realtime" && realtime_count > 1 {
                        delivered.extend(jobs.iter().filter(|j| j.kind == "realtime").map(|j| j.id));
                    } else {
                        delivered.push(job.id);
                    }
                } else {
                    eprintln!("桌面提醒未能提交，消息仍可在工作台查看");
                }
            }
            acknowledge(&client, &desktop, &token, &delivered).await;
        }
    });
}
