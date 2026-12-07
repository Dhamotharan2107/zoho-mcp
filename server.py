"""Vercel entrypoint for zoho-mcp.

Vercel's Python runtime builds one ASGI app per project and sends every path to
it unchanged (``server.py`` is a supported entrypoint name). This module
dispatches by path to the right handler:

  /                                           public health/info probe
  /mcp                                        MCP streamable HTTP
  /.well-known/oauth-protected-resource       resource metadata (RFC 9728)
  /.well-known/oauth-authorization-server     auth server metadata (RFC 8414)
  /register                                   dynamic client registration
  /authorize                                  password login form / submit
  /token                                      code and refresh token exchange

Authentication is either the static ``MCP_AUTH_TOKEN`` bearer token (OpenCode,
scripts) or an OAuth 2.1 access token issued by ``/token`` (ChatGPT). Nothing is
stored server-side: codes and tokens are HMAC-signed, so the app stays
stateless on Vercel.
"""

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from oauth_core import OAuthApp, handle_lifespan  # noqa: E402
from mcp_app import MCPApp  # noqa: E402

_home = OAuthApp("index")
_register = OAuthApp("register")
_authorize = OAuthApp("authorize")
_token = OAuthApp("token")
_protected_resource = OAuthApp("prm")
_authorization_server = OAuthApp("asm")
_mcp = MCPApp()


def _target(path: str):
    if path == "/mcp" or path.startswith("/mcp/"):
        return _mcp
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
