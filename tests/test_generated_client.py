import httpx
import pytest

from notion_mcp.api_client import GENERATED_NOTION_VERSION, GeneratedClient, NotionClient, NotionCredentials, NotionError


def _client(handler):
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GeneratedClient(NotionClient(NotionCredentials("k"), http_client=http))


async def test_generated_client_sends_spec_version_and_strips_v1():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["version"] = request.headers["Notion-Version"]
        return httpx.Response(200, json={"ok": 1})

    out = await _client(handler).request("GET", "/v1/pages/abc", params={"x": 1})
    assert out == {"ok": 1}
    assert seen["url"] == "https://api.notion.com/v1/pages/abc?x=1"
    assert seen["version"] == GENERATED_NOTION_VERSION


async def test_generated_write_is_not_retried_on_5xx():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json={"code": "service_unavailable", "message": "x"})

    with pytest.raises(NotionError):
        await _client(handler).request("POST", "/v1/pages", json_body={})
    assert len(calls) == 1


async def test_generated_client_rejects_non_v1_path():
    with pytest.raises(NotionError):
        await _client(lambda r: httpx.Response(200, json={})).request("GET", "pages")
