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
