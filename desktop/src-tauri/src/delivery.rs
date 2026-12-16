use std::{
    collections::{HashMap, VecDeque},
    sync::Mutex,
    time::Duration,
};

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
const MAX_PENDING_POPUPS: usize = 16;
const MAX_UNACKED_SHOWS_PER_NOTICE: u8 = 2;
const ACK_RETRY_DELAYS: [Duration; 3] = [
    Duration::from_secs(0),
    Duration::from_secs(1),
    Duration::from_secs(3),
];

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
    #[serde(skip_serializing)]
    ack_in_flight: bool,
    #[serde(skip_serializing)]
    dismissed: bool,
}

#[derive(Default)]
struct PopupQueue {
    active: Option<Popup>,
    pending: VecDeque<Popup>,
    unacked_shows: HashMap<i64, u8>,
}

impl PopupQueue {
    fn should_skip_poll(&self) -> bool {
        !self.pending.is_empty()
            || self
                .active
                .as_ref()
                .is_some_and(|item| !item.acked && (!item.dismissed || item.ack_in_flight))
    }

    fn enqueue_or_activate(&mut self, popup: Popup) -> Option<Popup> {
        if self.unacked_shows.len() > 256 && !self.unacked_shows.contains_key(&popup.id) {
            self.unacked_shows.clear();
        }
        let count = self.unacked_shows.entry(popup.id).or_insert(0);
        if *count >= MAX_UNACKED_SHOWS_PER_NOTICE {
            return None;
        }
        *count = count.saturating_add(1);
        if self
            .active
            .as_ref()
            .is_some_and(|curr| !curr.acked && (!curr.dismissed || curr.ack_in_flight))
        {
            let duplicate = self
                .active
                .as_ref()
                .is_some_and(|curr| curr.lease_token == popup.lease_token)
                || self
                    .pending
                    .iter()
                    .any(|queued| queued.lease_token == popup.lease_token);
            if !duplicate && self.pending.len() < MAX_PENDING_POPUPS {
                self.pending.push_back(popup);
            }
            return None;
        }
        self.active = Some(popup.clone());
        Some(popup)
    }

    fn begin_ack(
        &mut self,
        expected_token: Option<&str>,
        dismiss: bool,
    ) -> (Option<Popup>, Option<Popup>, Option<Popup>) {
        let mut to_ack = None;
        let mut next = None;
        let mut advance = false;
        if let Some(item) = self.active.as_mut() {
            let token_matches =
                expected_token.is_none() || expected_token == Some(item.lease_token.as_str());
            if token_matches {
                if dismiss {
                    item.dismissed = true;
                }
                if !item.acked && !item.ack_in_flight {
                    item.ack_in_flight = true;
                    to_ack = Some(item.clone());
                } else if item.acked && item.dismissed {
                    advance = true;
                }
            }
        }
        let current = self.active.clone();
        if advance {
            if let Some(queued) = self.pending.pop_front() {
                self.active = Some(queued.clone());
                next = Some(queued);
            }
        }
        (current, to_ack, next)
    }

    fn finish_ack(&mut self, lease_token: &str, succeeded: bool) -> Option<Popup> {
        let mut advance = false;
        let mut acked_id = None;
        if let Some(item) = self.active.as_mut() {
            if item.lease_token == lease_token {
                item.ack_in_flight = false;
                if succeeded {
                    item.acked = true;
                    acked_id = Some(item.id);
                }
                if item.acked && item.dismissed {
                    advance = true;
                }
            }
        }
        if let Some(id) = acked_id {
            self.unacked_shows.remove(&id);
        }
        if advance {
            if let Some(queued) = self.pending.pop_front() {
                self.active = Some(queued.clone());
                return Some(queued);
            }
        }
        None
    }

    fn dismiss_by_token(&mut self, lease_token: &str) -> (bool, Option<Popup>) {
        let mut matched = false;
        let mut advance = false;
        if let Some(item) = self.active.as_mut() {
            if item.lease_token == lease_token {
                matched = true;
                item.dismissed = true;
                if item.acked {
                    advance = true;
                }
            }
        }
        let next = if advance {
            self.pending.pop_front().map(|queued| {
                self.active = Some(queued.clone());
                queued
            })
        } else {
            None
        };
        (matched, next)
    }

    fn clear_if_token(&mut self, lease_token: &str) -> Option<Popup> {
        if self
            .active
            .as_ref()
            .is_some_and(|item| item.lease_token == lease_token)
        {
            self.active = self.pending.pop_front();
            return self.active.clone();
        }
        None
    }
}

#[derive(Default)]
pub struct PopupState(Mutex<PopupQueue>);

fn spawn_acknowledge(app: &AppHandle, popup: &Popup) {
    let target = app.clone();
    let token = popup.lease_token.clone();
    let ids = popup.notice_ids.clone();
    tauri::async_runtime::spawn(async move {
        let succeeded = match reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(6))
            .build()
        {
            Ok(client) => acknowledge(&client, &target, &token, &ids).await,
            Err(error) => {
                eprintln!("无法初始化桌面提醒确认客户端：{error}");
                false
            }
        };
        let next = target
            .state::<PopupState>()
            .0
            .lock()
            .ok()
            .and_then(|mut queue| queue.finish_ack(&token, succeeded));
        if let Some(queued) = next {
            present_overlay(&target, queued);
        }
    });
}

fn begin_ack_for_action(
    app: &AppHandle,
    expected_token: Option<&str>,
    dismiss: bool,
) -> Result<(Option<Popup>, Option<Popup>, Option<Popup>), String> {
    let state = app.state::<PopupState>();
    let mut guard = state.0.lock().map_err(|_| "无法读取提醒")?;
    Ok(guard.begin_ack(expected_token, dismiss))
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
            .active
            .clone(),
        Some("close") => {
            window.hide().map_err(|_| "无法关闭提醒")?;
            let (payload, to_ack, next) = begin_ack_for_action(app, lease_token.as_deref(), true)?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            if let Some(queued) = next {
                present_overlay(app, queued);
            }
            payload
        }
        Some("open") => {
            window.hide().map_err(|_| "无法关闭提醒")?;
            let (payload, to_ack, next) = begin_ack_for_action(app, lease_token.as_deref(), true)?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            if let Some(queued) = next {
                present_overlay(app, queued);
            }
            open_inbox(app, payload.as_ref().and_then(|item| item.target));
            payload
        }
        Some("shown") => {
            let (payload, to_ack, next) = begin_ack_for_action(app, lease_token.as_deref(), false)?;
            if let Some(popup) = to_ack {
                spawn_acknowledge(app, &popup);
            }
            if let Some(queued) = next {
                present_overlay(app, queued);
            }
            payload
        }
        _ => return Err("未知提醒操作".into()),
    };
    Ok(payload)
}

async fn acknowledge_url_with_retry(
    client: &reqwest::Client,
    url: &str,
    token: &str,
    ids: &[i64],
    retry_delays: &[Duration],
) -> bool {
    if ids.is_empty() {
        return true;
    }
    let body = serde_json::json!({"lease_token": token, "ids": ids});
    for (attempt, delay) in retry_delays.iter().enumerate() {
        if !delay.is_zero() {
            tokio::time::sleep(*delay).await;
        }
        match client.post(url).json(&body).send().await {
            Ok(resp) if resp.status().is_success() => return true,
            Ok(resp) => {
                let status = resp.status();
                eprintln!(
                    "桌面提醒确认返回异常状态（第 {} 次）：{}",
                    attempt + 1,
                    status
                );
                if status.is_client_error() {
                    return false;
                }
            }
            Err(error) => {
                eprintln!("桌面提醒确认请求失败（第 {} 次）：{error}", attempt + 1);
            }
        }
    }
    false
}

async fn acknowledge(client: &reqwest::Client, app: &AppHandle, token: &str, ids: &[i64]) -> bool {
    if ids.is_empty() {
        return true;
    }
    let Ok(base) = app.state::<super::runtime::Runtime>().api_base() else {
        eprintln!("桌面提醒确认跳过：本地工作台尚未就绪");
        return false;
    };
    let url = format!("{base}/api/member/radar/delivery/notices/acknowledge");
    acknowledge_url_with_retry(client, &url, token, ids, &ACK_RETRY_DELAYS).await
}

fn show_native_fallback(app: &AppHandle, popup: &Popup, reason: &str) {
    let msg = format!("{reason}，已降级为系统通知");
    eprintln!("{msg}");
    app.state::<super::runtime::Runtime>().log_error(&msg);
    let result = app
        .notification()
        .builder()
        .title(popup.title.as_str())
        .body(popup.body.as_str())
        .extra("notice_id", popup.target)
        .show();
    if result.is_ok() {
        if let Ok((_, to_ack, next)) =
            begin_ack_for_action(app, Some(popup.lease_token.as_str()), true)
        {
            if let Some(ack_item) = to_ack {
                spawn_acknowledge(app, &ack_item);
            }
            if let Some(queued) = next {
                present_overlay(app, queued);
            }
        }
    } else {
        let err = "桌面提醒降级系统通知也未能提交，消息仍可在工作台查看";
        eprintln!("{err}");
        app.state::<super::runtime::Runtime>().log_error(err);
        let next = app
            .state::<PopupState>()
            .0
            .lock()
            .ok()
            .and_then(|mut queue| queue.clear_if_token(&popup.lease_token));
        if let Some(queued) = next {
            present_overlay(app, queued);
        }
    }
}

fn present_overlay(app: &AppHandle, popup: Popup) {
    let token = popup.lease_token.clone();
    let target = app.clone();
    let _ = app.run_on_main_thread(move || {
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
                Err(error) => {
                    show_native_fallback(
                        &target,
                        &popup,
                        &format!("创建桌面提醒窗口失败：{error}"),
                    );
                    return;
                }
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
        match window.show() {
            Ok(()) => {
                let _ =
                    window.eval("window.dispatchEvent(new Event('personaradar-delivery-popup'))");
            }
            Err(error) => {
                show_native_fallback(&target, &popup, &format!("显示桌面提醒窗口失败：{error}"));
            }
        }
    });
    let expires = app.clone();
    tauri::async_runtime::spawn(async move {
        tokio::time::sleep(Duration::from_secs(9)).await;
        let target = expires.clone();
        let _ = expires.run_on_main_thread(move || {
            let (matched, next) = target
                .state::<PopupState>()
                .0
                .lock()
                .ok()
                .map(|mut queue| queue.dismiss_by_token(&token))
                .unwrap_or((false, None));
            if matched {
                if let Some(window) = target.get_webview_window(POPUP) {
                    let _ = window.hide();
                }
            }
            if let Some(queued) = next {
                present_overlay(&target, queued);
            }
        });
    });
}

fn show_overlay(app: &AppHandle, popup: Popup) {
    let activated = app
        .state::<PopupState>()
        .0
        .lock()
        .ok()
        .and_then(|mut queue| queue.enqueue_or_activate(popup));
    if let Some(active) = activated {
        present_overlay(app, active);
    }
}

#[tauri::command]
pub fn desktop_autostart(
    window: WebviewWindow,
    app: AppHandle,
    enabled: Option<bool>,
) -> Result<bool, String> {
    if window.label() != "main" {
        return Err("仅主窗口允许执行此操作".into());
    }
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
            let _ = window.eval(format!(
                "(function(r){{var e=new CustomEvent('personaradar-navigate',{{detail:{{route:r}},cancelable:true}});window.dispatchEvent(e);if(!e.defaultPrevented){{location.assign(r);}}}})({route})"
            ));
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
            let skip_poll = desktop
                .state::<PopupState>()
                .0
                .lock()
                .map(|queue| queue.should_skip_poll())
                .unwrap_or(false);
            if skip_poll {
                continue;
            }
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
                        ack_in_flight: false,
                        dismissed: false,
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
                        delivered
                            .extend(jobs.iter().filter(|j| j.kind == "realtime").map(|j| j.id));
                    } else {
                        delivered.push(job.id);
                    }
                } else {
                    eprintln!("桌面提醒未能提交，消息仍可在工作台查看");
                }
            }
            let _ = acknowledge(&client, &desktop, &token, &delivered).await;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    fn sample_popup(id: i64, token: &str) -> Popup {
        Popup {
            id,
            target: Some(id),
            title: format!("Title {id}"),
            body: format!("Body {id}"),
            lease_token: token.into(),
            notice_ids: vec![id],
            acked: false,
            ack_in_flight: false,
            dismissed: false,
        }
    }

    #[test]
    fn popup_queue_does_not_overwrite_unacked_overlay_and_tracks_ack_completion() {
        let mut queue = PopupQueue::default();
        assert!(!queue.should_skip_poll());

        let first = queue.enqueue_or_activate(sample_popup(1, "tok-1"));
        assert_eq!(first.as_ref().map(|p| p.id), Some(1));
        assert!(queue.should_skip_poll());

        // Second overlay must be queued instead of overwriting the unacked active overlay.
        assert!(queue
            .enqueue_or_activate(sample_popup(2, "tok-2"))
            .is_none());
        assert_eq!(queue.active.as_ref().map(|p| p.id), Some(1));
        assert_eq!(queue.pending.len(), 1);

        // begin_ack marks in-flight but NOT acked until HTTP 2xx confirms it.
        let (_, to_ack, next) = queue.begin_ack(Some("tok-1"), false);
        assert_eq!(to_ack.as_ref().map(|p| p.id), Some(1));
        assert!(next.is_none());
        assert!(!queue.active.as_ref().unwrap().acked);
        assert!(queue.active.as_ref().unwrap().ack_in_flight);

        // Transient failure leaves acked=false and clears ack_in_flight so retry can happen.
        assert!(queue.finish_ack("tok-1", false).is_none());
        assert!(!queue.active.as_ref().unwrap().acked);
        assert!(!queue.active.as_ref().unwrap().ack_in_flight);

        // User closes popup -> triggers retry ack and dismisses.
        let (_, retry_ack, next_before_2xx) = queue.begin_ack(Some("tok-1"), true);
        assert_eq!(retry_ack.as_ref().map(|p| p.id), Some(1));
        assert!(next_before_2xx.is_none());

        // 2xx confirmation marks acked and advances to the queued overlay.
        let promoted = queue.finish_ack("tok-1", true);
        assert_eq!(promoted.as_ref().map(|p| p.id), Some(2));
        assert_eq!(queue.active.as_ref().map(|p| p.id), Some(2));
        assert!(queue.pending.is_empty());
    }

    #[tokio::test]
    async fn acknowledge_retries_transient_5xx_and_succeeds_on_2xx() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let mut count = 0usize;
            while count < 2 {
                let (mut stream, _) = listener.accept().await.unwrap();
                let mut buf = [0u8; 2048];
                let _ = stream.read(&mut buf).await;
                count += 1;
                let response = if count == 1 {
                    "HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
                } else {
                    "HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
                };
                stream.write_all(response.as_bytes()).await.unwrap();
            }
            count
        });

        let client = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(3))
            .build()
            .unwrap();
        let url = format!("http://{addr}/api/member/radar/delivery/notices/acknowledge");
        let ok = acknowledge_url_with_retry(
            &client,
            &url,
            "lease-1",
            &[101],
            &[Duration::from_millis(0), Duration::from_millis(20)],
        )
        .await;
        assert!(ok);
        assert_eq!(server.await.unwrap(), 2);
    }

    #[tokio::test]
    async fn acknowledge_stops_on_4xx_without_retrying() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (mut stream, _) = listener.accept().await.unwrap();
            let mut buf = [0u8; 2048];
            let _ = stream.read(&mut buf).await;
            stream
                .write_all(b"HTTP/1.1 409 Conflict\r\nContent-Length: 0\r\n\r\n")
                .await
                .unwrap();
        });

        let client = reqwest::Client::builder()
            .no_proxy()
            .timeout(Duration::from_secs(3))
            .build()
            .unwrap();
        let url = format!("http://{addr}/api/member/radar/delivery/notices/acknowledge");
        let ok = acknowledge_url_with_retry(
            &client,
            &url,
            "lease-expired",
            &[101],
            &[Duration::from_millis(0), Duration::from_millis(20)],
        )
        .await;
        assert!(!ok);
        server.await.unwrap();
    }
}
