"""Vercel entrypoint for zoho-mcp and the WaGate WhatsApp MCP.

Vercel's Python runtime builds one ASGI app per project and sends every path to
it unchanged (``server.py`` is a supported entrypoint name). This module
dispatches by path to the right handler:

  /                                           public health/info probe
  /mcp                                        Zoho Mail MCP streamable HTTP
  /whatsapp/mcp                               WaGate WhatsApp MCP streamable HTTP
  /.well-known/oauth-protected-resource       resource metadata (RFC 9728)
  /.well-known/oauth-authorization-server     auth server metadata (RFC 8414)
  /register                                   dynamic client registration
  /authorize                                  password login form / submit
  /token                                      code and refresh token exchange

Authentication is either a static ``MCP_AUTH_TOKEN`` bearer token (OpenCode,
scripts; ``WA_MCP_TOKEN`` for the WhatsApp endpoint) or an OAuth 2.1 access
token issued by ``/token`` (ChatGPT). Nothing is stored server-side: codes and
tokens are HMAC-signed, so the app stays stateless on Vercel.

The WhatsApp tools are imported lazily so the mail endpoints keep a fast cold
start.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from oauth_core import OAuthApp, handle_lifespan  # noqa: E402
from mcp_app import MCPApp  # noqa: E402
from zoho_mcp import mcp as zoho_server  # noqa: E402

_home = OAuthApp("index")
_register = OAuthApp("register")
_authorize = OAuthApp("authorize")
_token = OAuthApp("token")
_protected_resource = OAuthApp("prm")
_authorization_server = OAuthApp("asm")
_mcp = MCPApp(zoho_server, mount="/mcp", scope="mail")

_whatsapp_app = None


def _whatsapp():
    global _whatsapp_app
    if _whatsapp_app is None:
        from wa_mcp import mcp as wa_server  # noqa: PLC0415

        _whatsapp_app = MCPApp(
            wa_server,
            mount="/whatsapp/mcp",
            scope="whatsapp",
            token=os.environ.get("WA_MCP_TOKEN", ""),
            allow_oauth=False,  # static bearer only; mail OAuth tokens must not reach WhatsApp
        )
    return _whatsapp_app


def _target(path: str):
    if path == "/mcp" or path.startswith("/mcp/"):
        return _mcp
    if path == "/whatsapp/mcp" or path.startswith("/whatsapp/mcp/"):
        return _whatsapp()
    if path.startswith("/.well-known/oauth-protected-resource"):
        return _protected_resource
    if path.startswith("/.well-known/oauth-authorization-server"):
        return _authorization_server
    if path == "/register":
        return _register
    if path == "/authorize":
        return _authorize
    if path == "/token":
        return _token
    return _home


async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        await handle_lifespan(receive, send)
        return
    if scope["type"] != "http":
        return

    path = (scope.get("path") or "/").rstrip("/") or "/"
    await _target(path)(scope, receive, send)
