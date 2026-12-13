use reqwest::{Client, Response, StatusCode, Url};
use serde::{Deserialize, Serialize};
use std::time::Duration;

#[derive(Serialize)]
pub struct ServiceProbe {
    pub ok: bool,
    pub detail: String,
}

#[derive(Serialize)]
pub struct OllamaProbe {
    pub ok: bool,
    pub detail: String,
    pub models: Vec<String>,
}

#[derive(Serialize)]
pub struct ZoteroProbe {
    pub ok: bool,
    pub detail: String,
    pub server_id: Option<String>,
}

#[derive(Serialize)]
pub struct LocalServicesStatus {
    pub backend: ServiceProbe,
    pub ollama: OllamaProbe,
    pub zotero: ZoteroProbe,
}

fn client(timeout: Duration) -> Result<Client, reqwest::Error> {
    Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout)
        .build()
}

pub fn validate_loopback_url(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    let parsed = Url::parse(trimmed).map_err(|_| "本机服务地址格式无效".to_string())?;
    if !matches!(parsed.scheme(), "http" | "https")
        || !parsed.username().is_empty()
        || parsed.password().is_some()
    {
        return Err("仅允许检测 http 或 https 本机回环地址".into());
    }
    let host = parsed
        .host_str()
        .map(|h| h.trim_start_matches('[').trim_end_matches(']'))
        .unwrap_or("");
    if !(host == "127.0.0.1" || host == "::1" || host.eq_ignore_ascii_case("localhost")) {
        return Err("仅允许检测本机回环地址（127.0.0.1 / localhost / ::1）".into());
    }
    Ok(trimmed.trim_end_matches('/').to_owned())
}

fn request_error(error: &reqwest::Error) -> String {
    if error.is_timeout() {
        "连接超时".into()
    } else if error.is_connect() {
        "连接失败，请检查本地服务是否正在运行".into()
    } else {
        "服务请求未能完成，请刷新后重试".into()
    }
}

async fn get(
    client: &Result<Client, reqwest::Error>,
    base: &str,
    path: &str,
) -> Result<Response, String> {
    if base.is_empty() {
        return Err("本地服务尚未就绪".into());
    }
    let response = client
        .as_ref()
        .map_err(request_error)?
        .get(format!("{}{path}", base.trim_end_matches('/')))
        .send()
        .await
        .map_err(|e| request_error(&e))?;
    match response.status() {
        StatusCode::OK => Ok(response),
        StatusCode::FORBIDDEN
            if path == "/api/" && response.headers().contains_key("X-Zotero-Version") =>
        {
            Err("Zotero 已启动，请在「设置 → 高级」开启本地 API 后刷新".into())
        }
        code => Err(format!("服务返回 HTTP {code}")),
    }
}

#[derive(Deserialize)]
struct Tags {
    models: Vec<Model>,
}
#[derive(Deserialize)]
struct Model {
    name: String,
}

pub async fn check_local_services(
    backend_url: &str,
    ollama_url: &str,
    zotero_url: &str,
) -> LocalServicesStatus {
    let client = client(Duration::from_secs(2));
    let (backend, ollama, zotero) = tokio::join!(
        get(&client, backend_url, "/health"),
        async {
            get(&client, ollama_url, "/api/tags")
                .await?
                .json::<Tags>()
                .await
                .map_err(|e| format!("模型列表读取失败：{e}"))
        },
        get(&client, zotero_url, "/api/")
    );
    let backend = ServiceProbe {
        ok: backend.is_ok(),
        detail: backend.map(|_| "在线".to_owned()).unwrap_or_else(|e| e),
    };
    let ollama = match ollama {
        Ok(tags) => {
            let models: Vec<_> = tags.models.into_iter().map(|model| model.name).collect();
            let minicpm = models
                .iter()
                .find(|name| name.to_lowercase().contains("minicpm"));
            OllamaProbe {
                ok: minicpm.is_some(),
                detail: minicpm
                    .cloned()
                    .unwrap_or_else(|| "服务在线，未安装 MiniCPM".into()),
                models,
            }
        }
        Err(detail) => OllamaProbe {
            ok: false,
            detail,
            models: vec![],
        },
    };
    let zotero = match zotero.and_then(|response| {
        response
            .headers()
            .get("Zotero-Server-ID")
            .map(|id| id.to_str().map(str::to_owned))
            .transpose()
            .map_err(|e| format!("服务标识无效：{e}"))
    }) {
        Ok(server_id) => ZoteroProbe {
            ok: true,
            detail: server_id
                .as_ref()
                .map(|id| format!("已连接 · {id}"))
                .unwrap_or_else(|| "已连接，本地资料库可读取".into()),
            server_id,
        },
        Err(detail) => ZoteroProbe {
            ok: false,
            detail,
            server_id: None,
        },
    };
    LocalServicesStatus {
        backend,
        ollama,
        zotero,
    }
}

#[derive(Deserialize)]
struct Scan {
    id: String,
}

pub async fn trigger_scan(backend_url: &str) -> Result<String, String> {
    let response = client(Duration::from_secs(30))
        .map_err(|e| request_error(&e))?
        .post(format!(
            "{}/api/member/radar/run-now",
            backend_url.trim_end_matches('/')
        ))
        .send()
        .await
        .map_err(|e| request_error(&e))?;
    let status = response.status();
    if !status.is_success() {
        let body = response.text().await.map_err(|e| request_error(&e))?;
        let parsed = serde_json::from_str::<serde_json::Value>(&body).unwrap_or_default();
        let text = parsed["detail"]["message"]
            .as_str()
            .or(parsed["detail"].as_str())
            .unwrap_or(&body);
        return Err(format!("扫描失败：HTTP {status} {text}"));
    }
    response
        .json::<Scan>()
        .await
        .map(|scan| scan.id)
        .map_err(|e| format!("扫描响应无效：{e}"))
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use tokio::{
        io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
        net::TcpListener,
    };

    pub(crate) async fn serve(
        expected: &'static str,
        status: &str,
        headers: &str,
        body: &str,
    ) -> String {
        let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = socket.local_addr().unwrap();
        let reply = format!(
            "HTTP/1.1 {status}\r\n{headers}Content-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        tokio::spawn(async move {
            let (mut stream, _) = socket.accept().await.unwrap();
            let mut reader = BufReader::new(&mut stream);
            let mut line = String::new();
            reader.read_line(&mut line).await.unwrap();
            assert_eq!(line.trim_end(), format!("{expected} HTTP/1.1"));
            loop {
                line.clear();
                if reader.read_line(&mut line).await.unwrap() == 0 || line == "\r\n" {
                    break;
                }
            }
            stream.write_all(reply.as_bytes()).await.unwrap();
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn services_online() {
        let api = serve("GET /health", "200 OK", "", "").await;
        let ai = serve(
            "GET /api/tags",
            "200 OK",
            "",
            r#"{"models":[{"name":"openbmb/minicpm:latest"}]}"#,
        )
        .await;
        let library = serve(
            "GET /api/",
            "200 OK",
            "Zotero-Server-ID: local-zotero\r\n",
            "",
        )
        .await;
        let result = check_local_services(&api, &ai, &library).await;
        assert!(result.backend.ok && result.ollama.ok && result.zotero.ok);
        assert_eq!(result.ollama.models, ["openbmb/minicpm:latest"]);
        assert_eq!(result.zotero.server_id.as_deref(), Some("local-zotero"));
    }

    #[tokio::test]
    async fn reports_http_connection_and_payload_errors() {
        let api = serve("GET /health", "503 Unavailable", "", "").await;
        let ai = serve("GET /api/tags", "200 OK", "", "{}").await;
        let socket = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let library = format!("http://{}", socket.local_addr().unwrap());
        drop(socket);
        let result = check_local_services(&api, &ai, &library).await;
        assert!(!result.backend.ok && result.backend.detail.contains("503"));
        assert!(!result.ollama.ok && result.ollama.detail.contains("模型列表"));
        assert!(!result.zotero.ok && result.zotero.detail.contains("连接"));
    }

    #[tokio::test]
    async fn reports_timeout_and_missing_model_independently() {
        let stalled = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let api = format!("http://{}", stalled.local_addr().unwrap());
        let ai = serve("GET /api/tags", "200 OK", "", r#"{"models":[]}"#).await;
        let library = serve("GET /api/", "200 OK", "", "").await;
        let result = check_local_services(&api, &ai, &library).await;
        assert!(!result.backend.ok && result.backend.detail.contains("超时"));
        assert!(!result.ollama.ok && result.ollama.detail.contains("未安装"));
        assert!(result.zotero.ok && result.zotero.server_id.is_none());
    }

    #[tokio::test]
    async fn scan_returns_id_or_backend_error() {
        let request = "POST /api/member/radar/run-now";
        let api = serve(request, "202 Accepted", "", r#"{"id":"scan-42"}"#).await;
        assert_eq!(trigger_scan(&api).await.unwrap(), "scan-42");
        let api = serve(request, "409 Conflict", "", r#"{"detail":"已有扫描"}"#).await;
        let error = trigger_scan(&api).await.unwrap_err();
        assert!(error.contains("409") && error.contains("已有扫描"));
        let api = serve(request, "202 Accepted", "", "{}").await;
        assert!(trigger_scan(&api).await.unwrap_err().contains("响应无效"));
    }

    #[test]
    fn validates_only_loopback_http_and_https_urls() {
        assert_eq!(
            validate_loopback_url("http://127.0.0.1:8000/").unwrap(),
            "http://127.0.0.1:8000"
        );
        assert_eq!(
            validate_loopback_url("https://localhost:8443").unwrap(),
            "https://localhost:8443"
        );
        assert_eq!(
            validate_loopback_url("http://[::1]:8000/").unwrap(),
            "http://[::1]:8000"
        );
        for bad in [
            "",
            "http://example.com",
            "http://169.254.169.254/latest/meta-data",
            "http://192.168.1.10:8000",
            "file:///etc/passwd",
            "http://user:pass@127.0.0.1:8000",
        ] {
            assert!(
                validate_loopback_url(bad).is_err(),
                "expected error for {bad}"
            );
        }
    }

    #[tokio::test]
    async fn local_service_probe_does_not_follow_redirects() {
        let api = serve(
            "GET /health",
            "302 Found",
            "Location: http://example.com/\r\n",
            "",
        )
        .await;
        let ai = serve("GET /api/tags", "200 OK", "", r#"{"models":[]}"#).await;
        let library = serve("GET /api/", "200 OK", "", "").await;
        let result = check_local_services(&api, &ai, &library).await;
        assert!(!result.backend.ok && result.backend.detail.contains("302"));
    }
}
