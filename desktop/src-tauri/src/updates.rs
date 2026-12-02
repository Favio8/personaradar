use reqwest::{Client, StatusCode, Url};
use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const RELEASES: &str = "https://api.github.com/repos/Favio8/personaradar/releases/latest";
const RELEASE_PAGE: &str = "https://github.com/Favio8/personaradar/releases/latest";
const DOWNLOADS: &str = "https://github.com/Favio8/personaradar/releases/download";
const MAX_CHECKSUM_BYTES: usize = 16 * 1024;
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

fn valid_hash(value: &str) -> bool {
    value.len() == 64 && value.bytes().all(|b| b.is_ascii_hexdigit())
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
                .filter(|hash| valid_hash(hash))
                .map(str::to_owned)
        });
    } else {
        result.status = "installer_missing";
    }
    Ok(result)
}

fn asset_redirect_allowed(url: &Url) -> bool {
    url.scheme() == "https"
        && url.port_or_known_default() == Some(443)
        && url.username().is_empty()
        && url.password().is_none()
        && matches!(
            url.host_str(),
            Some(
                "github.com"
                    | "release-assets.githubusercontent.com"
                    | "objects.githubusercontent.com"
            )
        )
}

async fn public_digest(tag: &str, filename: &str) -> Option<String> {
    let asset_client = Client::builder()
        .timeout(Duration::from_secs(8))
        .user_agent("PersonaRadar Desktop")
        .redirect(reqwest::redirect::Policy::custom(|attempt| {
            if attempt.previous().len() < 4 && asset_redirect_allowed(attempt.url()) {
                attempt.follow()
            } else {
                attempt.stop()
            }
        }))
        .build()
        .ok()?;
    let mut response = asset_client
        .get(format!("{DOWNLOADS}/{tag}/SHA256SUMS.txt"))
        .send()
        .await
        .ok()?
        .error_for_status()
        .ok()?;
    if response
        .content_length()
        .is_some_and(|size| size > MAX_CHECKSUM_BYTES as u64)
    {
        return None;
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.ok()? {
        if bytes.len() + chunk.len() > MAX_CHECKSUM_BYTES {
            return None;
        }
        bytes.extend_from_slice(&chunk);
    }
    manifest_digest(std::str::from_utf8(&bytes).ok()?, filename)
}

async fn check_public_release(
    client: &Client,
    current: String,
    api_found_no_release: bool,
    release_page: &str,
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
        if let Some(digest) = public_digest(&tag, &name).await {
            assets.push(Asset {
                name,
                digest: Some(format!("sha256:{digest}")),
            });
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

#[tauri::command]
pub async fn desktop_check_update(app: tauri::AppHandle) -> Result<UpdateInfo, String> {
    let client = Client::builder()
        .timeout(Duration::from_secs(8))
        .redirect(reqwest::redirect::Policy::none())
        .user_agent("PersonaRadar Desktop")
        .build()
        .map_err(|_| "无法建立更新查询连接")?;
    lookup_update(
        &client,
        app.package_info().version.to_string(),
        RELEASES,
        RELEASE_PAGE,
        &API_PAUSE_UNTIL,
    )
    .await
}

#[tauri::command]
pub fn desktop_open_release_page() -> Result<(), String> {
    tauri_plugin_opener::open_url(RELEASE_PAGE, None::<&str>)
        .map_err(|_| "无法打开 GitHub 发布页".into())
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
}
