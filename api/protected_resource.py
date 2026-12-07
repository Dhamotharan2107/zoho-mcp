from oauth_core import OAuthApp

_handler = OAuthApp("prm")


async def app(scope, receive, send):
    await _handler(scope, receive, send)
