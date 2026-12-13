import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.mark.parametrize("single_user_mode", [True, False])
def test_desktop_cors(monkeypatch: pytest.MonkeyPatch, single_user_mode: bool) -> None:
    settings = main.get_settings().model_copy(update={"single_user_mode": single_user_mode})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    client = TestClient(main.create_app())
    origin = {"Origin": "http://tauri.localhost"}
    preflight = client.options(
        "/health", headers={**origin, "Access-Control-Request-Method": "GET"}
    )
    response = client.get("/health", headers=origin)
    assert response.status_code == 200
    if single_user_mode:
        assert preflight.status_code == 200
    for result in (preflight, response):
        assert result.headers.get("access-control-allow-origin") == (
            origin["Origin"] if single_user_mode else None
        )
        assert result.headers.get("access-control-allow-credentials") == (
            "true" if single_user_mode else None
        )


@pytest.mark.parametrize(
    ("app_env", "desktop_managed", "expect_dev_allowed"),
    [
        ("development", False, True),
        ("development", True, False),
        ("production", False, False),
        ("test", False, False),
    ],
)
def test_dev_cors_origins_only_allowed_in_non_desktop_development(
    monkeypatch: pytest.MonkeyPatch,
    app_env: str,
    desktop_managed: bool,
    expect_dev_allowed: bool,
) -> None:
    settings = main.get_settings().model_copy(
        update={
            "single_user_mode": True,
            "app_env": app_env,
            "desktop_managed": desktop_managed,
        }
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    client = TestClient(main.create_app())

    for dev_origin in (
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ):
        resp = client.get("/health", headers={"Origin": dev_origin})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == (
            dev_origin if expect_dev_allowed else None
        )

    # Tauri desktop origins always remain allowed in single-user mode.
    for tauri_origin in ("http://tauri.localhost", "https://tauri.localhost", "tauri://localhost"):
        resp = client.get("/health", headers={"Origin": tauri_origin})
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == tauri_origin


def test_single_user_csrf_guard_blocks_cross_site_and_untrusted_origins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = main.get_settings().model_copy(
        update={
            "single_user_mode": True,
            "app_env": "development",
            "desktop_managed": True,
        }
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    app = main.create_app()

    @app.post("/_csrf_probe")
    async def _probe() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)

    # Cross-site Sec-Fetch-Site without Origin is blocked.
    assert client.post("/_csrf_probe", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # Untrusted Origin or null Origin is blocked.
    assert (
        client.post("/_csrf_probe", headers={"Origin": "https://evil.example"}).status_code == 403
    )
    assert client.post("/_csrf_probe", headers={"Origin": "null"}).status_code == 403
    # Dev origin is blocked when desktop_managed=True.
    assert (
        client.post("/_csrf_probe", headers={"Origin": "http://localhost:5173"}).status_code == 403
    )

    # Tauri desktop origin is allowed (including with WebView2's Sec-Fetch-Site: cross-site).
    assert (
        client.post(
            "/_csrf_probe",
            headers={"Origin": "http://tauri.localhost", "Sec-Fetch-Site": "cross-site"},
        ).status_code
        == 200
    )
    # Same-origin request is allowed.
    assert (
        client.post(
            "/_csrf_probe",
            headers={"Origin": "http://testserver", "Host": "testserver"},
        ).status_code
        == 200
    )
    # Non-browser clients without Origin / cross-site header are allowed.
    assert client.post("/_csrf_probe").status_code == 200
