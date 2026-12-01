import asyncio

from httpx import ASGITransport, AsyncClient

from app.main import app


def test_admin_route_requires_bearer_token() -> None:
    async def request() -> int:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            response = await client.get("/api/admin/jobs/missing")
        return response.status_code

    assert asyncio.run(request()) == 401
