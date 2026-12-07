from mcp_app import MCPApp

_handler = MCPApp()


async def app(scope, receive, send):
    await _handler(scope, receive, send)
