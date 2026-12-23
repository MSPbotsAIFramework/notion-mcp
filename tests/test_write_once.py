"""Changes are sent once and report an unknown outcome as unknown; paging and the secret-returning tool."""
import json

import httpx
import pytest

from notion_mcp.api_client import GeneratedClient, NotionClient, NotionCredentials, NotionError
from notion_mcp.generated_tools import generated as G
from notion_mcp.generated_tools import generated_notes as N
from notion_mcp.generated_tools.generated_ops import OPS
from notion_mcp.server import _credentials_var
from notion_mcp import tools as old_tools

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # pragma: no cover
    from fastmcp import FastMCP


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import asyncio

    async def fast(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


def _nc(handler):
    return NotionClient(NotionCredentials("k"), http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


ANSWERS = {
    "500": lambda r: httpx.Response(500, json={"code": "internal_server_error", "message": "x"}),
    "503": lambda r: httpx.Response(503, text="down"),
    "302": lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}),
    "empty": lambda r: httpx.Response(200, content=b""),
    "html": lambda r: httpx.Response(200, text="<html>"),
}


@pytest.mark.parametrize("kind", sorted(ANSWERS))
async def test_old_write_tools_report_unknown_and_are_sent_once(kind):
    calls = []

    def handler(request):
        calls.append(request)
        return ANSWERS[kind](request)

    nc = _nc(handler)
    app = FastMCP("t")
    old_tools.register(app, lambda: nc)
    for name, args in (("notion_create_page", {"parent_page_id": "p", "properties": {"title": "t"}}),
                       ("notion_append_block_children", {"block_id": "b", "children": [{"type": "paragraph", "text": "x"}]})):
        calls.clear()
        res = await app.call_tool(name, args)
        text = "".join(getattr(c, "text", "") for c in (res[0] if isinstance(res, tuple) else res))
        err = json.loads(text)["error"]
        assert err["retryable"] is False and "may already have been carried out" in err["message"], (name, kind, text)
        assert len(calls) == 1, (name, kind)


async def test_old_write_timeout_is_unknown():
    calls = []

    def handler(request):
        calls.append(1)
        raise httpx.ReadTimeout("t", request=request)

    with pytest.raises(NotionError) as e:
        await _nc(handler).create_page({})
    env = json.loads(e.value.to_envelope())["error"]
    assert env["retryable"] is False and "may already" in env["message"] and len(calls) == 1


async def test_write_429_is_not_carried_out_and_retryable_after_retries():
    with pytest.raises(NotionError) as e:
        await _nc(lambda r: httpx.Response(429, json={"code": "rate_limited", "message": "slow"})).update_page("p", {})
    env = json.loads(e.value.to_envelope())["error"]
    assert env["retryable"] is True and "Not carried out" in env["message"]


async def test_write_4xx_gives_the_vendor_reason():
    with pytest.raises(NotionError) as e:
        await _nc(lambda r: httpx.Response(400, json={"code": "validation_error", "message": "title is required"})).create_page({})
    env = json.loads(e.value.to_envelope())["error"]
    assert env["retryable"] is False and "title is required" in env["message"]


async def test_reads_still_retry_5xx_and_post_reads_too():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, text="x")

    with pytest.raises(NotionError):
        await GeneratedClient(_nc(handler)).request("POST", "/v1/search", json_body={}, read_only=True)
    assert len(calls) == 4


def _tool(name, handler, **kw):
    app = FastMCP("t")
    G.register(app, lambda: GeneratedClient(_nc(handler)), check_grant=lambda n: True, guard=N.oauth_guard, shape=N.shape, **kw)
    return app


async def _call(app, name, args):
    res = await app.call_tool(name, args)
    return "".join(getattr(c, "text", "") for c in (res[0] if isinstance(res, tuple) else res))


async def test_generated_write_empty_or_redirect_is_unknown():
    for kind in ("302", "empty", "html", "503"):
        app = _tool("x", ANSWERS[kind])
        out = json.loads(await _call(app, "notion_patch_page", {"page_id": "p", "body": {}}))["error"]
        assert out["retryable"] is False and "may already have been carried out" in out["message"], kind


async def test_next_page_is_kept_when_a_page_is_cut():
    rows = [{"id": str(i), "t": "x" * 700} for i in range(60)]
    payload = {"object": "list", "results": rows, "has_more": True, "next_cursor": "CUR"}
    app = _tool("x", lambda r: httpx.Response(200, json=payload))
    out = json.loads(await _call(app, "notion_get_block_children", {"block_id": "b"}))
    assert out["next_cursor"] == "CUR" and out["has_more"] is True
    assert 0 < len(out["results"]) < 60 and "page_size=" in out["_truncated"] and "NOT shown" in out["_truncated"]


async def test_small_page_untouched():
    payload = {"results": [{"id": "1"}], "has_more": False, "next_cursor": None}
    app = _tool("x", lambda r: httpx.Response(200, json=payload))
    out = json.loads(await _call(app, "notion_get_block_children", {"block_id": "b"}))
    assert out["results"] == [{"id": "1"}] and "_truncated" not in out


async def test_oauth_token_is_secret_tool_with_basic_auth_and_unfiltered():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"access_token": "secret_abc", "refresh_token": "r_1", "bot_id": "b"})

    app = _tool("x", handler)
    out = await _call(app, "notion_oauth_token", {"client_id": "cid", "client_secret": "csec",
                                                   "body": {"grant_type": "refresh_token", "refresh_token": "r_0"}})
    assert json.loads(out)["access_token"] == "secret_abc"
    import base64
    assert seen["auth"] == "Basic " + base64.b64encode(b"cid:csec").decode()
    assert "client_secret" not in json.dumps(seen["body"])
    tool = await app.get_tool("notion_oauth_token") if hasattr(app, "_tool_manager") is False else app._tool_manager.get_tool("notion_oauth_token")
    assert tool.description.startswith("Returns a password / secret in plain text")
    # no other tool says it returns a secret
    for op in OPS:
        if op["name"] != "notion_oauth_token":
            assert not G._summary(op).startswith("Returns a password / secret")


async def test_secret_tool_string_not_cut_but_normal_tool_is():
    long = "T" * (G.MAX_STR + 1000)  # fake token / url, longer than the per-string cap
    app = _tool("x", lambda r: httpx.Response(200, json={"access_token": long, "bot_id": "b"}))
    out = await _call(app, "notion_oauth_token", {"client_id": "cid", "client_secret": "csec",
                                                   "body": {"grant_type": "refresh_token", "refresh_token": "r_0"}})
    assert json.loads(out)["access_token"] == long
    app = _tool("x", lambda r: httpx.Response(200, json={"object": "page", "id": "p", "url": long}))
    out = json.loads(await _call(app, "notion_retrieve_a_page", {"page_id": "p"}))
    assert len(out["url"]) == G.MAX_STR + 1


async def test_oauth_errors_do_not_echo_the_client_secret():
    app = _tool("x", lambda r: httpx.Response(401, json={"code": "unauthorized", "message": "bad TOPSECRET and tok_value_9"}))
    out = await _call(app, "notion_introspect_token", {"client_id": "cid", "client_secret": "TOPSECRET", "body": {"token": "tok_value_9"}})
    assert "TOPSECRET" not in out and "tok_value_9" not in out and "unauthorized" in out


async def test_file_send_is_multipart():
    seen = {}

    def handler(request):
        seen["ct"] = request.headers["content-type"]
        seen["body"] = request.content
        return httpx.Response(200, json={"id": "f", "status": "uploaded"})

    app = _tool("x", handler)
    await _call(app, "notion_send_file_upload", {"file_upload_id": "f", "body": {"file": {"filename": "a.txt", "content_type": "text/plain", "content_base64": "aGk="}}})
    assert seen["ct"].startswith("multipart/form-data") and b"hi" in seen["body"]


async def test_long_text_is_not_cut_at_600_and_markdown_is_whole():
    md = "m" * 5000
    app = _tool("x", lambda r: httpx.Response(200, json={"markdown": md}))
    assert json.loads(await _call(app, "notion_retrieve_page_markdown", {"page_id": "p"}))["markdown"] == md
    long = "t" * 100
    app = _tool("x", lambda r: httpx.Response(200, json={"results": [{"rich_text": [{"c": long}] * 80}], "has_more": False}))
    out = json.loads(await _call(app, "notion_get_block_children", {"block_id": "b"}))
    assert len(out["results"][0]["rich_text"]) == 80


async def test_single_oversized_record_keeps_next_cursor_and_says_so():
    rows = [{"id": str(i), **{f"k{j}": "x" * 3000 for j in range(12)}} for i in range(3)]
    app = _tool("x", lambda r: httpx.Response(200, json={"results": rows, "has_more": True, "next_cursor": "C2"}))
    out = json.loads(await _call(app, "notion_get_block_children", {"block_id": "b"}))
    assert out["next_cursor"] == "C2" and not out.get("results") and "page_size=1" in out["_truncated"]


async def test_old_write_post_send_failure_is_unknown(monkeypatch):
    nc = _nc(lambda r: httpx.Response(200, json=[1]))
    app = FastMCP("t")
    old_tools.register(app, lambda: nc)
    text = "".join(getattr(c, "text", "") for c in (lambda r: r[0] if isinstance(r, tuple) else r)(
        await app.call_tool("notion_create_page", {"parent_page_id": "p", "properties": {"title": "t"}})))
    err = json.loads(text)["error"]
    assert err["retryable"] is False and "may already have been carried out" in err["message"]


async def test_write_is_not_resent_on_529_but_is_on_429():
    for status, n in ((529, 1), (429, 4)):
        calls = []

        def handler(request):
            calls.append(1)
            return httpx.Response(status, json={"message": "x"})

        with pytest.raises(NotionError):
            await GeneratedClient(_nc(handler)).request("POST", "/v1/pages", json_body={}, write=True)
        assert len(calls) == n, status


async def test_token_fields_are_withheld_everywhere_but_the_secret_tool():
    app = _tool("x", lambda r: httpx.Response(200, json={"active": True, "access_token": "AT", "scope": "s"}))
    out = await _call(app, "notion_introspect_token", {"client_id": "c", "client_secret": "s", "body": {"token": "t"}})
    assert "AT" not in out and "active" in out


async def test_columns_named_token_or_secret_are_kept():
    app = _tool("x", lambda r: httpx.Response(200, json={"properties": {"Token": {"id": "a"}, "secret": {"id": "b"}}}))
    out = json.loads(await _call(app, "notion_retrieve_a_page", {"page_id": "p"}))
    assert set(out["properties"]) == {"Token", "secret"}


async def test_non_json_200_read_is_unchanged_and_write_is_unknown():
    def handler(request):
        return httpx.Response(200, text="<html>ok</html>", headers={"content-type": "text/html"})

    nc = _nc(handler)
    assert await nc.get_page("p") == {"raw_response": "<html>ok</html>"}
    with pytest.raises(NotionError) as ei:
        await nc.update_page("p", {})
    err = json.loads(ei.value.to_envelope())["error"]
    assert err["retryable"] is False and "may already have been carried out" in err["message"]
