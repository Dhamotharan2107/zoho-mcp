from oauth_core import OAuthApp

_handler = OAuthApp("authorize")


async def app(scope, receive, send):
    await _handler(scope, receive, send)
