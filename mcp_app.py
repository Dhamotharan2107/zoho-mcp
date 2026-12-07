"""MCP endpoint for the Vercel build.

Served by its own function (``api/mcp.py``) so the public URL stays ``/mcp``
even though Vercel rewrites the request to ``/api/mcp``.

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

from zoho_mcp import mcp  # noqa: E402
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

        if not STATIC_TOKEN and not SECRET:
            await send_json(send, 500, {"error": "server_misconfigured", "detail": "MCP_AUTH_TOKEN is not set"})
            return

        if not self._authorized(scope):
            challenge = f'Bearer resource_metadata="{base}/.well-known/oauth-protected-resource", scope="{SCOPE}"'
            await send_json(
                send,
                401,
                {"error": "unauthorized", "mcp": base + "/mcp"},
                [("www-authenticate", challenge)],
            )
            return

        scope = dict(scope)
        scope["path"] = "/"
        scope["raw_path"] = b"/"

        manager = StreamableHTTPSessionManager(
            app=mcp._mcp_server,
            json_response=True,
            stateless=True,
            security_settings=_SECURITY,
        )
        try:
            async with manager.run():
                await manager.handle_request(scope, receive, send)
        except Exception as exc:  # pragma: no cover
            await send_json(send, 500, {"error": "internal_error", "detail": str(exc)[:300]})

    @staticmethod
    def _authorized(scope) -> bool:
        header = headers(scope).get("authorization", "")
        if not header.startswith("Bearer "):
            return False
        value = header[7:].strip()
        if STATIC_TOKEN and hmac.compare_digest(value, STATIC_TOKEN):
            return True
        return verify(value, "access") is not None
