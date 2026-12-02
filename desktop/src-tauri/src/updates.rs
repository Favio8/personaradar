use reqwest::StatusCode;
use serde::{Deserialize, Serialize};
use std::time::Duration;

const RELEASES: &str = "https://api.github.com/repos/Favio8/personaradar/releases/latest";
const DOWNLOADS: &str = "https://github.com/Favio8/personaradar/releases/download";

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

#[derive(Serialize)]
pub struct UpdateInfo {
    status: &'static str,
    current_version: String,
    latest_version: Option<String>,
    tag: Option<String>,
    notes: Option<String>,
    sha256: Option<String>,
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

fn installer_name(parts: [u64; 3]) -> String {
    format!(
        "PersonaRadar-{}.{}.{}-Windows-x64-Setup.exe",
        parts[0], parts[1], parts[2]
    )
}

fn describe_release(current: String, release: Option<Release>) -> Result<UpdateInfo, String> {
    let mut result = UpdateInfo {
        status: "unpublished",
        current_version: current,
        latest_version: None,
        tag: None,
        notes: None,
        sha256: None,
    };
    let Some(release) = release else {
        return Ok(result);
    };
    let published = stable_version(&release.tag_name).ok_or("发布版本格式无效")?;
    let current = stable_version(&result.current_version).ok_or("本机版本格式无效")?;
    result.latest_version = Some(published.map(|part| part.to_string()).join("."));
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
                .filter(|hash| hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()))
                .map(str::to_owned)
        });
    } else {
        result.status = "installer_missing";
    }
    Ok(result)
}

#[tauri::command]
pub async fn desktop_check_update(app: tauri::AppHandle) -> Result<UpdateInfo, String> {
    let current = app.package_info().version.to_string();
    let response = reqwest::Client::builder()
        .timeout(Duration::from_secs(8))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("PersonaRadar Desktop")
        .build()
        .map_err(|_| "无法建立更新查询连接")?
        .get(RELEASES)
        .send()
        .await
        .map_err(|_| "无法连接 GitHub 发布渠道，请稍后重试")?;
    if response.status() == StatusCode::NOT_FOUND {
        return describe_release(current, None);
    }
    if !response.status().is_success() {
        return Err(format!("更新查询返回 HTTP {}", response.status().as_u16()));
    }
    let release = response
        .json()
        .await
        .map_err(|_| "GitHub 发布信息格式无效")?;
    describe_release(current, Some(release))
}

#[tauri::command]
pub fn desktop_open_update(tag: &str) -> Result<(), String> {
    let version = stable_version(tag).ok_or("发布版本格式无效")?;
    tauri_plugin_opener::open_url(
        format!("{DOWNLOADS}/{tag}/{}", installer_name(version)),
        None::<&str>,
    )
    .map_err(|_| "无法打开安装包下载地址".into())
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
}
