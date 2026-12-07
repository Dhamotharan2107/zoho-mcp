from oauth_core import OAuthApp

_handler = OAuthApp("asm")


async def app(scope, receive, send):
    await _handler(scope, receive, send)
