"""
Minimal MCP server over streamable HTTP (JSON-RPC 2.0 on ``POST /mcp``), standard library only.

Supported subset: ``initialize``, ``notifications/initialized`` (and any other notification),
``ping``, ``tools/list`` and ``tools/call``. Replies are plain ``application/json`` (no SSE, no
sessions - allowed by the streamable HTTP transport); ``GET /mcp`` answers 405 because the server
never initiates messages. ``GET /healthz`` is an unauthenticated liveness probe.

Security: bearer token (constant-time compare), request body limit, DNS-rebinding guard (an
``Origin`` header must name the requested host). The default bind address is loopback.

Errors: protocol problems are JSON-RPC errors (``-32700`` parse, ``-32600`` invalid request,
``-32601`` unknown method, ``-32602`` bad params / unknown tool). Tool failures (bad tool arguments,
dongle problems) are *results* with ``isError: true`` so the model can read and correct them.
"""

import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import __version__
from .tools import ToolContext, ToolError, build_tools, dumps, validate

log = logging.getLogger(__name__)

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
BODY_LIMIT = 256 * 1024
# Upper bound of rejected-request body bytes the server reads and discards before answering 413. Draining
# (instead of closing with unread data) avoids a TCP RST on Windows that would abort the client's read.
DRAIN_LIMIT = 4 * BODY_LIMIT
INSTRUCTIONS = (
    "Controls a BLE / XN297L sniffer dongle and reads what it captured. Frames in the ring buffer have a "
    "monotonic `seq`. Race-free test pattern: take status.buffer.last_seq (or the seq of `mark`) BEFORE "
    "sending a stimulus, then call wait_for(filter, since=<that seq>). Timestamps `t` are UTC epoch ms; "
    "`d` is device time in microseconds (exact spacing). Use get_frames with `since`=next_seq to page."
)

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602


def _error(request_id, code: int, message: str) -> dict:
    """JSON-RPC error response."""
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class McpServer:
    """HTTP server wrapping a :class:`~ble_sniffer_bridge.tools.ToolContext`."""

    def __init__(self, ctx: ToolContext, host: str = "127.0.0.1", port: int = 8765, token: str | None = None):
        self.ctx = ctx
        self.token = token
        self.tools = {tool.name: tool for tool in build_tools()}
        handler = type("Handler", (_Handler,), {"server_ref": self})
        self.httpd = ThreadingHTTPServer((host, port), handler)    # raises OSError if the port is taken
        self.httpd.daemon_threads = True
        self._thread = None

    @property
    def port(self) -> int:
        """The bound port (useful with port 0 in tests)."""
        return self.httpd.server_address[1]

    def start(self) -> None:
        """Serve in a background thread."""
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="mcp-http", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Shut the server down."""
        self.httpd.shutdown()
        self.httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    # ----------------------------------------------------------- JSON-RPC

    def handle_message(self, message):
        """Process one JSON-RPC message; returns the response dict or ``None`` (notification / response)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "not a JSON-RPC 2.0 message")
        if "method" not in message:
            return None                                         # a response from the client: nothing to do
        request_id, method = message.get("id"), message["method"]
        params = message.get("params") or {}
        if "id" not in message:
            return None                                         # notification
        if not isinstance(method, str) or not isinstance(params, dict):
            return _error(request_id, INVALID_REQUEST, "method must be a string and params an object")
        try:
            result = self._dispatch(method, params)
        except _RpcError as exc:
            return _error(request_id, exc.code, str(exc))
        except Exception:  # noqa: BLE001 - never kill the connection thread
            log.exception("unexpected error in %s", method)
            return _error(request_id, -32603, "internal error")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: dict) -> dict:
        """Route one request to its handler."""
        if method == "initialize":
            wanted = params.get("protocolVersion")
            return {"protocolVersion": wanted if wanted in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "ble-sniffer-bridge", "version": __version__},
                    "instructions": INSTRUCTIONS}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [tool.to_json() for tool in self.tools.values()]}
        if method == "tools/call":
            return self._call_tool(params)
        raise _RpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _call_tool(self, params: dict) -> dict:
        """``tools/call``: validate, run the handler and wrap the answer."""
        name, args = params.get("name"), params.get("arguments") or {}
        tool = self.tools.get(name)
        if tool is None:
            raise _RpcError(INVALID_PARAMS, f"unknown tool: {name}")
        started = time.monotonic()
        try:
            validate(tool.schema, args)
            payload, is_error = tool.handler(self.ctx, args), False
        except ToolError as exc:
            payload, is_error = {"error": str(exc), **({"hint": exc.hint} if exc.hint else {})}, True
        except Exception as exc:  # noqa: BLE001 - report instead of crashing the request
            log.exception("tool %s failed", name)
            payload, is_error = {"error": f"internal error: {exc}"}, True
        log.info("tool %s %s in %d ms", name, "failed" if is_error else "ok", (time.monotonic() - started) * 1000)
        return {"content": [{"type": "text", "text": dumps(payload)}], "isError": is_error}


class _RpcError(Exception):
    """A JSON-RPC protocol level error."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class _Handler(BaseHTTPRequestHandler):
    """HTTP request handler (one thread per connection)."""

    protocol_version = "HTTP/1.1"
    server_ref: McpServer = None                                # set by McpServer via a subclass

    def log_message(self, fmt, *args):                          # route http.server logging to ``logging``
        log.debug("http %s", fmt % args)

    # ---------------------------------------------------------------- helpers

    def _reply(self, status: int, body: bytes = b"", content_type: str = "application/json", headers=()) -> None:
        """Send a complete response (always with Content-Length: keep-alive safe)."""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _discard_body(self, length: int) -> None:
        """Read and drop up to ``DRAIN_LIMIT`` bytes of a rejected request body.

        Closing a socket that still has unread incoming data makes Windows send a RST, which destroys the
        response before the client can read it. Draining a bounded amount keeps the rejection reliable
        without letting a client make us read unbounded data.
        """
        remaining = min(length, DRAIN_LIMIT)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:                                       # client went away
                return
            remaining -= len(chunk)

    def _authorised(self) -> bool:
        """Check the bearer token (no token configured = auth disabled, only possible on loopback)."""
        token = self.server_ref.token
        if token is None:
            return True
        header = self.headers.get("Authorization", "")
        supplied = header[7:] if header.lower().startswith("bearer ") else ""
        return hmac.compare_digest(supplied.encode(), token.encode())

    def _origin_ok(self) -> bool:
        """DNS rebinding guard: a browser-supplied Origin must match the Host header."""
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).netloc == self.headers.get("Host", "")

    # ------------------------------------------------------------------ verbs

    def do_GET(self):  # noqa: N802 - http.server naming
        if self.path == "/healthz":
            self._reply(200, b'{"ok":true}')
        elif self.path == "/mcp":
            self._reply(405, b'{"error":"POST only"}', headers=[("Allow", "POST")])
        else:
            self._reply(404, b'{"error":"not found"}')

    def do_DELETE(self):  # noqa: N802
        self._reply(405, b'{"error":"POST only"}', headers=[("Allow", "POST")])

    def do_POST(self):  # noqa: N802
        if self.path != "/mcp":
            self._reply(404, b'{"error":"not found"}')
            return
        if not self._origin_ok():
            self._reply(403, b'{"error":"origin not allowed"}')
            return
        if not self._authorised():
            self._reply(401, b'{"error":"unauthorized"}', headers=[("WWW-Authenticate", "Bearer")])
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1                                         # non-numeric header
        if length < 0:
            self.close_connection = True                        # body framing unknown: do not reuse the socket
            self._reply(400, b'{"error":"invalid Content-Length"}', headers=[("Connection", "close")])
            return
        if length > BODY_LIMIT:
            self._discard_body(length)
            self.close_connection = True                        # the unread rest would corrupt keep-alive
            self._reply(413, b'{"error":"request too large"}', headers=[("Connection", "close")])
            return
        raw = self.rfile.read(length)
        try:
            message = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self._reply(400, dumps(_error(None, PARSE_ERROR, "invalid JSON")).encode())
            return
        self._answer(message)

    def _answer(self, message) -> None:
        """Handle a single message or a batch and send the HTTP reply."""
        server = self.server_ref
        if isinstance(message, list):
            if not message:
                self._reply(400, dumps(_error(None, INVALID_REQUEST, "empty batch")).encode())
                return
            responses = [r for r in (server.handle_message(m) for m in message) if r is not None]
            body = responses or None
        else:
            body = server.handle_message(message)
        if body is None:
            self._reply(202)                                    # only notifications / responses
        else:
            self._reply(200, dumps(body).encode("utf-8"))
