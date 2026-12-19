"""Tests of the MCP HTTP transport over a real socket: JSON-RPC edge cases, auth, size limit, origin check."""

import http.client
import json

import pytest

from ble_sniffer_bridge import __version__
from ble_sniffer_bridge.mcp_server import BODY_LIMIT, McpServer
from ble_sniffer_bridge.tools import ToolContext

TOKEN = "test-token-123"


@pytest.fixture
def server(engine):
    srv = McpServer(ToolContext(engine), host="127.0.0.1", port=0, token=TOKEN)
    srv.start()
    yield srv
    srv.stop()


def request(server, method="POST", path="/mcp", body=None, headers=None, token=TOKEN, raw=None):
    """Perform one HTTP request; returns ``(status, headers, parsed JSON or raw bytes)``."""
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    hdrs = {"Content-Type": "application/json"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    hdrs.update(headers or {})
    payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    conn.request(method, path, body=payload, headers=hdrs)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    try:
        data = json.loads(data) if data else None
    except ValueError:
        pass
    return resp.status, dict(resp.getheaders()), data


def rpc(server, method, params=None, request_id=1, **kwargs):
    message = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return request(server, body=message, **kwargs)


def test_initialize_negotiates_protocol_version(server):
    status, _, body = rpc(server, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})
    assert status == 200 and body["id"] == 1
    result = body["result"]
    assert result["protocolVersion"] == "2025-03-26" and result["capabilities"] == {"tools": {}}
    assert result["serverInfo"] == {"name": "ble-sniffer-bridge", "version": __version__}
    assert "since" in result["instructions"]
    assert rpc(server, "initialize", {"protocolVersion": "1999-01-01"})[2]["result"]["protocolVersion"] == "2025-06-18"


def test_tools_list_and_call(server):
    _, _, body = rpc(server, "tools/list")
    tools = {t["name"]: t for t in body["result"]["tools"]}
    assert len(tools) == 16 and tools["wait_for"]["inputSchema"]["required"] == ["filter"]
    _, _, body = rpc(server, "tools/call", {"name": "mark", "arguments": {"label": "hi"}})
    result = body["result"]
    assert result["isError"] is False and json.loads(result["content"][0]["text"])["seq"] == 1


def test_ping_notification_and_unknown_method(server):
    assert rpc(server, "ping")[2]["result"] == {}
    status, _, body = request(server, body={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202 and body is None
    status, _, body = rpc(server, "nope")
    assert status == 200 and body["error"]["code"] == -32601


def test_bad_params_and_unknown_tool(server):
    assert rpc(server, "tools/call", {"name": "nope"})[2]["error"]["code"] == -32602
    status, _, body = request(server, body={"jsonrpc": "2.0", "id": 3, "method": "ping", "params": [1]})
    assert body["error"]["code"] == -32600
    status, _, body = request(server, body={"id": 4, "method": "ping"})
    assert body["error"]["code"] == -32600


def test_tool_argument_errors_are_results(server):
    _, _, body = rpc(server, "tools/call", {"name": "mark", "arguments": {"label": 5}})
    assert body["result"]["isError"] is True and "label" in body["result"]["content"][0]["text"]


def test_batch(server):
    batch = [{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/x"},
             {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    status, _, body = request(server, body=batch)
    assert status == 200 and [r["id"] for r in body] == [1, 2]
    assert request(server, body=[{"jsonrpc": "2.0", "method": "notifications/x"}])[0] == 202
    assert request(server, body=[])[0] == 400


def test_parse_error(server):
    status, _, body = request(server, raw=b"{not json")
    assert status == 400 and body["error"]["code"] == -32700


def test_auth(server):
    status, headers, _ = rpc(server, "ping", token=None)
    assert status == 401 and headers["WWW-Authenticate"] == "Bearer"
    assert rpc(server, "ping", token="wrong")[0] == 401
    assert rpc(server, "ping", token=None, headers={"Authorization": f"Basic {TOKEN}"})[0] == 401
    assert rpc(server, "ping")[0] == 200


def test_methods_and_paths(server):
    assert request(server, "GET", "/mcp")[0] == 405
    assert request(server, "DELETE", "/mcp")[0] == 405
    assert request(server, "GET", "/healthz", token=None) == (200, request(server, "GET", "/healthz")[1], {"ok": True})
    assert request(server, "GET", "/other", token=None)[0] == 404
    assert request(server, "POST", "/other", body={})[0] == 404


def test_oversized_body_is_rejected(server):
    # The server drains the body and answers with Connection: close, so the 413 arrives reliably on Windows too.
    status, headers, _ = request(server, raw=b"x" * (BODY_LIMIT + 1))
    assert status == 413
    assert headers.get("Connection", "").lower() == "close"


@pytest.mark.parametrize("value", ["abc", "-5", "1.5"])
def test_invalid_content_length_gives_400(server, value):
    """Non-numeric / negative Content-Length is a clean 400 (sent over a raw socket: http.client would fix it)."""
    import socket
    with socket.create_connection(("127.0.0.1", server.port), timeout=10) as sock:
        sock.sendall((f"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n"
                      f"Authorization: Bearer {TOKEN}\r\nContent-Length: {value}\r\n\r\n").encode())
        reply = b""
        while chunk := sock.recv(4096):                         # server closes the connection after the 400
            reply += chunk
    assert reply.startswith(b"HTTP/1.0 400") or reply.startswith(b"HTTP/1.1 400")


def test_origin_check(server):
    host = f"127.0.0.1:{server.port}"
    assert rpc(server, "ping", headers={"Origin": f"http://{host}"})[0] == 200
    assert rpc(server, "ping", headers={"Origin": "http://evil.example"})[0] == 403


def test_no_auth_mode(engine):
    srv = McpServer(ToolContext(engine), host="127.0.0.1", port=0, token=None)
    srv.start()
    try:
        assert rpc(srv, "ping", token=None)[0] == 200
    finally:
        srv.stop()


def test_keep_alive_connection_serves_several_requests(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    for i in range(3):
        conn.request("POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping"}),
                     {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        assert json.loads(conn.getresponse().read())["id"] == i
    conn.close()
