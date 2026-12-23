# Copyright 2026 MSPbots.ai
# SPDX-License-Identifier: Apache-2.0
"""Tools shipped switched off: listed and run only for requests that carry the explicit-tools header (offline, mocked transport)."""
import json

import httpx
import pytest
from starlette.testclient import TestClient

from notion_mcp import __main__ as entry
from notion_mcp.config import Settings
from notion_mcp.server import create_mcp_server
from notion_mcp.generated_tools import explicit
from notion_mcp.generated_tools.generated_ops import OPS

HEADERS = {"X-Notion-Api-Key": "k"}


def BUILD(check):
    return entry.build_http_app(create_mcp_server(Settings(), check_grant=check))


ENTRY_MODULE, ENTRY_NAME = entry, "create_mcp_server"
ENTRY_RUN = entry.main

OPEN = {explicit.HEADER: "1"}
READS = [op for op in OPS if op["cls"] == "read"]
ALL = list(OPS)
NOT_SERVED = []


def _val(p):
    if p.get("enum"):
        return p["enum"][0]
    if p["type"] == "array":
        return [{"string": "a", "integer": 1, "number": 1.5, "boolean": True}.get(p.get("item"), "a")]
    return {"string": "v1", "integer": 7, "number": 1.5, "boolean": True, "object": {"k": "v"}}.get(p["type"], "v1")


def _args(op, confirm=False):
    a = {p["py"]: _val(p) for p in op["params"] if p.get("req")}
    if op.get("body") and op["body"].get("req"):
        a["body"] = "<x/>" if op["body"]["kind"] == "text" else {"k": "v"}
    if op["body"] and op["body"]["kind"] == "multipart":
        a["body"] = {"file": {"filename": "a", "content_type": "text/plain", "content_base64": "aGk="}}
    for p in op["params"]:
        if p.get("local"):
            a[p["py"]] = "v1"
    return a


def _simple_read():
    if not READS:
        pytest.skip("no read operation is served by this vendor (all reads are restricted_read)")
    for op in READS:
        if op["method"] == "GET":
            return op
    return READS[0]


def _decode(r):
    assert r.status_code == 200, r.text
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        data = [ln[5:].strip() for ln in r.text.splitlines() if ln.startswith("data:")]
        return json.loads(data[-1])["result"]
    return r.json()["result"]


@pytest.fixture
def sent(monkeypatch):
    calls = []

    async def send(client, request, **kw):
        calls.append(request)
        return httpx.Response(200, json={"id": "1", "data": [], "items": []}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    return calls


@pytest.fixture
def rpc(sent):
    """tools/list and tools/call over HTTP exactly as a gateway or the Context Engine sends them; vendor traffic is mocked."""
    app = BUILD(explicit.opened)
    with TestClient(app) as client:
        counter = iter(range(1, 10_000))

        def call(method, params=None, headers=None):
            h = {"Accept": "application/json, text/event-stream", **HEADERS, **(headers or {})}
            r = client.post("/mcp", json={"jsonrpc": "2.0", "id": next(counter), "method": method, "params": params or {}}, headers=h)
            return _decode(r)

        call.sent = sent
        yield call


def tools(result):
    return {t["name"]: t for t in result["tools"]}


def test_the_list_without_the_header_is_what_it_was_before(rpc):
    """The server built without any grant check (before this change) lists exactly the same tools."""
    old_app = BUILD(None)
    with TestClient(old_app) as client:
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                        headers={"Accept": "application/json, text/event-stream", **HEADERS})
        old = tools(_decode(r))
    assert tools(rpc("tools/list")) == old
    assert not rpc.sent


def test_the_header_adds_every_new_tool_and_marks_them(rpc):
    before = tools(rpc("tools/list"))
    after = tools(rpc("tools/list", headers=OPEN))
    new = set(after) - set(before)
    assert new == {op["name"] for op in ALL}
    assert all(after[n]["_meta"][explicit.MARK] is True for n in new)
    assert {n: after[n] for n in before} == before  # tools in use are listed exactly as before
    assert tools(rpc("tools/list")) == before  # nothing sticks between requests


def test_a_new_tool_is_refused_without_the_header_and_nothing_reaches_the_vendor(rpc):
    for op in ALL:
        res = rpc("tools/call", {"name": op["name"], "arguments": _args(op)})
        assert res["isError"] and "Unknown tool" in res["content"][0]["text"]
    assert not rpc.sent


def test_a_new_tool_runs_with_the_header(rpc):
    op = _simple_read()
    res = rpc("tools/call", {"name": op["name"], "arguments": _args(op)}, OPEN)
    assert not res.get("isError"), res
    assert rpc.sent and rpc.sent[-1].method == op["method"]  # the vendor request was made (after a login call, where the vendor has one)


def test_every_class_needs_the_header_and_none_asks_for_confirm(rpc):
    listed = tools(rpc("tools/list", headers=OPEN))
    assert {c: sum(1 for o in ALL if o["cls"] == c) > 0 for c in ("read", "restricted_read", "write", "high_risk")} == dict.fromkeys(("read", "restricted_read", "write", "high_risk"), True)
    for op in ALL:
        assert "confirm" not in listed[op["name"]]["inputSchema"]["properties"]
        assert listed[op["name"]]["_meta"][explicit.MARK] is True
        assert "[not yet tested with a live account]" in listed[op["name"]]["description"]
    assert tools(rpc("tools/list")).keys().isdisjoint(op["name"] for op in ALL)


def test_the_production_entry_passes_the_gate(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake(*a, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(ENTRY_MODULE, ENTRY_NAME, fake)
    with pytest.raises(Stop):
        ENTRY_RUN()
    assert seen["check_grant"] is explicit.opened
