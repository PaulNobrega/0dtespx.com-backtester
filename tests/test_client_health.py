"""The platform's GET /health answers HTTP 200 with an empty body."""

import httpx
import pytest

from packages.zerodtespx_api.dtespx_client import DteSpxClient


@pytest.mark.asyncio
async def test_health_accepts_empty_200_body(monkeypatch):
    """A bare 200 with no JSON must still report the service as healthy."""
    sent = {}

    async def fake_get(self, url, **kwargs):
        sent["url"] = url
        return httpx.Response(200, content=b"")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    client = DteSpxClient(base_url="https://example.test")
    result = await client.health()
    assert sent["url"].endswith("/health")
    assert result.status == "ok"
    assert result.version is None


@pytest.mark.asyncio
async def test_health_parses_json_body_when_present(monkeypatch):
    async def fake_get(self, url, **kwargs):
        return httpx.Response(
            200,
            json={"status": "ok", "version": "9.9.9"},
            headers={"content-type": "application/json"},
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    client = DteSpxClient(base_url="https://example.test")
    result = await client.health()
    assert result.version == "9.9.9"


@pytest.mark.asyncio
async def test_health_tolerates_non_json_body_on_200(monkeypatch):
    async def fake_get(self, url, **kwargs):
        return httpx.Response(200, content=b"<html>gateway</html>",
                              headers={"content-type": "text/html"})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    client = DteSpxClient(base_url="https://example.test")
    result = await client.health()
    assert result.status == "ok"


@pytest.mark.asyncio
async def test_health_raises_on_real_error_status(monkeypatch):
    from packages.zerodtespx_api.dtespx_client.exceptions import ApiError

    async def fake_get(self, url, **kwargs):
        return httpx.Response(503, text="unavailable")

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    client = DteSpxClient(base_url="https://example.test")
    with pytest.raises(ApiError):
        await client.health()
