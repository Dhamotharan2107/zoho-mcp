"""Vercel entrypoint for the zoho-mcp server.

Exposes the Zoho Mail MCP tools over MCP "streamable HTTP" (stateless), so it
can run as a Vercel Python function.

Environment variables (set in Vercel -> Project -> Settings -> Environment):
  MCP_AUTH_TOKEN     bearer token clients must send (required)
  ZOHO_MAIL_EMAIL    Zoho account email
  ZOHO_MAIL_PASSWORD Zoho app-specific password
  ZOHO_IMAP_HOST     default imap.zoho.in
  ZOHO_SMTP_HOST     default smtp.zoho.in

Design notes:
  * Serverless has no session state, so each request gets its own throwaway
    StreamableHTTPSessionManager run entirely inside the request's task. That
    avoids depending on the ASGI lifespan protocol, which Vercel does not
    reliably drive, and avoids anyio "cancel scope in a different task" errors.
  * Every request must carry `Authorization: Bearer <MCP_AUTH_TOKEN>`; the
    endpoint can read and send mail, so it must never be open.
"""

import hmac
import json
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from zoho_mcp import mcp  # noqa: E402

TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")

_SECURITY = TransportSecuritySettings(enable_dns_rebinding_protection=False)


def _new_manager() -> StreamableHTTPSessionManager:
    return StreamableHTTPSessionManager(
        app=mcp._mcp_server,
        json_response=True,
        stateless=True,
        security_settings=_SECURITY,
    )


def _json(status: int, payload: dict, extra_headers=None):
    body = json.dumps(payload).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    headers.extend(extra_headers or [])
    return status, headers, body


class VercelMCPApp:
    def __init__(self, token: str):
        self.token = token

    def _authorized(self, scope) -> bool:
        headers = dict(scope.get("headers") or [])
        provided = headers.get(b"authorization", b"").decode("latin-1")
        return hmac.compare_digest(provided, "Bearer " + self.token)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            # Nothing to start or stop: managers are per-request.
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return

        if scope["type"] != "http":
            return

        path = scope.get("path", "/")
        method = scope.get("method", "GET")

        # Public probe for any GET, because Vercel may rewrite the incoming
        # path before the function sees it. MCP itself only uses POST here, so
        # nothing sensitive is exposed.
        if method in ("GET", "HEAD"):
            status, headers, body = _json(
                200,
                {
                    "ok": True,
                    "server": "zoho-mcp",
                    "transport": "streamable-http",
                    "usage": "POST JSON-RPC to this URL with Authorization: Bearer <MCP_AUTH_TOKEN>",
                },
            )
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        if method == "OPTIONS":
            await send(
                {
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [
                        (b"access-control-allow-origin", b"*"),
                        (b"access-control-allow-headers", b"authorization, content-type, mcp-session-id, mcp-protocol-version"),
                        (b"access-control-allow-methods", b"POST, GET, DELETE, OPTIONS"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b""})
            return

        if not self.token:
            status, headers, body = _json(
                500,
                {"error": "server_misconfigured", "detail": "MCP_AUTH_TOKEN is not set"},
            )
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        if not self._authorized(scope):
            status, headers, body = _json(
                401,
                {"error": "unauthorized", "detail": "Send Authorization: Bearer <MCP_AUTH_TOKEN>"},
                [(b"www-authenticate", b'Bearer realm="zoho-mcp"')],
            )
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return

        # Vercel forwards the public path here; the MCP endpoint lives at "/".
        scope = dict(scope)
        scope["path"] = "/"
        scope["raw_path"] = b"/"

        manager = _new_manager()
        try:
            async with manager.run():
                await manager.handle_request(scope, receive, send)
        except Exception as exc:  # pragma: no cover - defensive
            status, headers, body = _json(
                500, {"error": "internal_error", "detail": str(exc)[:300]}
            )
            await send({"type": "http.response.start", "status": status, "headers": headers})
            await send({"type": "http.response.body", "body": body})


app = VercelMCPApp(TOKEN)
