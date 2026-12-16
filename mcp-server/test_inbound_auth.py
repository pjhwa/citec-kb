import asyncio
import os
import sys
from types import SimpleNamespace

import httpx
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

sys.path.insert(0, os.path.dirname(__file__))
import server  # noqa: E402
from mcp.server.lowlevel.server import request_ctx  # noqa: E402


def _with_request(headers):
    tok = request_ctx.set(SimpleNamespace(request=SimpleNamespace(headers=headers)))
    return tok


def test_inbound_bearer_overrides_server_token(monkeypatch):
    monkeypatch.setattr(server, "CITEC_KB_TOKEN", "shared")
    tok = _with_request({"authorization": "Bearer user-tok"})
    try:
        h = server._headers("kb_search")
    finally:
        request_ctx.reset(tok)
    assert h["Authorization"] == "Bearer user-tok"
    assert h["X-Citec-Tool"] == "kb_search"


def test_inbound_api_key_forwarded(monkeypatch):
    monkeypatch.setattr(server, "CITEC_KB_TOKEN", "")
    tok = _with_request({"x-api-key": "k1"})
    try:
        h = server._headers()
    finally:
        request_ctx.reset(tok)
    assert h["X-API-Key"] == "k1" and "Authorization" not in h


def test_fallback_to_server_token_without_inbound(monkeypatch):
    monkeypatch.setattr(server, "CITEC_KB_TOKEN", "shared")
    monkeypatch.setattr(server, "MCP_REQUIRE_AUTH", False)
    assert server._headers()["Authorization"] == "Bearer shared"


def test_require_auth_never_falls_back_to_shared_token(monkeypatch):
    monkeypatch.setattr(server, "CITEC_KB_TOKEN", "shared")
    monkeypatch.setattr(server, "MCP_REQUIRE_AUTH", True)
    assert "Authorization" not in server._headers()


def _app():
    return Starlette(routes=[Route("/mcp", lambda r: PlainTextResponse("in"), methods=["GET", "POST"])])


def _mock_api(monkeypatch, me_by_cred, status=200):
    calls = []

    def handler(request):
        calls.append(request)
        cred = request.headers.get("authorization") or request.headers.get("x-api-key")
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, json=me_by_cred.get(cred, me_by_cred["*"]))

    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(server.httpx, "AsyncClient", factory)
    return calls


ENFORCED_ANON = {"auth_mode": "apikey", "principal": {"auth_via": "anonymous"}}
USER = {"auth_mode": "apikey", "principal": {"auth_via": "apikey", "name": "hong"}}


def test_gate_rejects_missing_credential(monkeypatch):
    _mock_api(monkeypatch, {"*": ENFORCED_ANON})
    c = TestClient(server._AuthGate(_app(), base_url="http://api"))
    r = c.post("/mcp")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_gate_rejects_unknown_token_and_accepts_valid(monkeypatch):
    calls = _mock_api(monkeypatch, {"*": ENFORCED_ANON, "Bearer good": USER})
    c = TestClient(server._AuthGate(_app(), base_url="http://api"))
    assert c.post("/mcp", headers={"Authorization": "Bearer bad"}).status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Bearer good"}).text == "in"
    n = len(calls)
    assert c.post("/mcp", headers={"Authorization": "Bearer good"}).status_code == 200
    assert len(calls) == n  # cached


def test_gate_accepts_x_api_key(monkeypatch):
    _mock_api(monkeypatch, {"*": ENFORCED_ANON, "kk": USER})
    c = TestClient(server._AuthGate(_app(), base_url="http://api"))
    assert c.post("/mcp", headers={"X-API-Key": "kk"}).status_code == 200


def test_gate_passes_when_api_auth_is_off(monkeypatch):
    _mock_api(monkeypatch, {"*": {"auth_mode": "off", "principal": {"auth_via": "anonymous"}}})
    c = TestClient(server._AuthGate(_app(), base_url="http://api"))
    assert c.post("/mcp", headers={"Authorization": "Bearer anything"}).status_code == 200


def test_gate_503_when_api_down(monkeypatch):
    _mock_api(monkeypatch, {"*": USER}, status=500)
    c = TestClient(server._AuthGate(_app(), base_url="http://api"))
    assert c.post("/mcp", headers={"Authorization": "Bearer good"}).status_code == 503
