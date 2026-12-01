import asyncio

from httpx import ASGITransport, AsyncClient

from app.main import app, create_app


def test_create_app() -> None:
    application = create_app()

    assert application.title == "Research Radar API"


def test_health_check() -> None:
    async def request_health() -> tuple[int, dict[str, str]]:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/health")
        return response.status_code, response.json()

    status_code, response_body = asyncio.run(request_health())

    assert status_code == 200
    assert response_body == {"status": "ok"}
