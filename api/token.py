from oauth_core import OAuthApp

_handler = OAuthApp("token")


async def app(scope, receive, send):
    await _handler(scope, receive, send)
