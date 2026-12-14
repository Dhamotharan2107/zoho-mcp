"""MCP endpoints for the Vercel build.

Each public URL (``/mcp`` for Zoho Mail, ``/whatsapp/mcp`` for WaGate) gets its
own :class:`MCPApp` bound to one FastMCP server, so the tool sets stay separate
while the deployment, domain and function stay shared.

A new stateless ``StreamableHTTPSessionManager`` is created per request because
the serverless runtime does not reliably drive ASGI lifespans and FastMCP's
manager is one-shot.
"""

import hmac
import sys
import os

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from mcp.server.streamable_http_manager import StreamableHTTPSessionManager  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402

from oauth_core import (  # noqa: E402
    SCOPE,
    SECRET,
    STATIC_TOKEN,
    base_url,
    handle_lifespan,
    headers,
    send_json,
    send_options,
    verify,
)

_SECURITY = TransportSecuritySettings(enable_dns_rebinding_protection=False)


class MCPApp:
    """Serve one FastMCP server at one path, behind bearer auth.

    ``token`` overrides the shared ``MCP_AUTH_TOKEN`` for this endpoint, and
    ``scope`` is the OAuth scope an access token must carry to be accepted.
    """

    def __init__(self, server, mount: str = "/mcp", scope: str = SCOPE, token: str = "", allow_oauth: bool = True):
        self._server = server
        self.mount = mount
        self.scope = scope
        self.token = token
        self.allow_oauth = allow_oauth

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await handle_lifespan(receive, send)
            return

        if scope["type"] != "http":
            return

        if scope.get("method") == "OPTIONS":
            await send_options(send)
            return

        base = base_url(scope)

        if not self._token() and not SECRET:
            await send_json(send, 500, {"error": "server_misconfigured", "detail": "MCP_AUTH_TOKEN is not set"})
            return

        if not self._authorized(scope):
            challenge = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource", scope="{self.scope}"'
            await send_json(
                send,
                401,
                {"error": "unauthorized", "mcp": base + self.mount},
                [("www-authenticate", challenge)],
            )
            return

        scope = dict(scope)
        scope["path"] = "/"
        scope["raw_path"] = b"/"

        manager = StreamableHTTPSessionManager(
            app=self._server._mcp_server,
            json_response=True,
            stateless=True,
            security_settings=_SECURITY,
        )
        try:
            async with manager.run():
                await manager.handle_request(scope, receive, send)
        except Exception as exc:  # pragma: no cover
            await send_json(send, 500, {"error": "internal_error", "detail": str(exc)[:300]})

    def _token(self) -> str:
        return self.token or STATIC_TOKEN

    def _authorized(self, scope) -> bool:
        header = headers(scope).get("authorization", "")
        if not header.startswith("Bearer "):
            return False
        value = header[7:].strip()
        expected = self._token()
        if expected and hmac.compare_digest(value, expected):
            return True
        if not self.allow_oauth:
            return False
        claims = verify(value, "access")
        if not claims:
            return False
        granted = str(claims.get("scope", "")).split()
        return self.scope in granted
