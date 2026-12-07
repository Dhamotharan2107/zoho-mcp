"""Vercel function: public health/info probe at ``/``.

The real endpoints live in sibling functions and are wired up in ``vercel.json``:

  /mcp                                        -> api/mcp.py
  /.well-known/oauth-protected-resource       -> api/protected_resource.py
  /.well-known/oauth-authorization-server     -> api/authorization_server.py
  /register                                   -> api/register.py
  /authorize                                  -> api/authorize.py
  /token                                      -> api/token.py
"""

from oauth_core import OAuthApp

_handler = OAuthApp("index")


async def app(scope, receive, send):
    await _handler(scope, receive, send)
