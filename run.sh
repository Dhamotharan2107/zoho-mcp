#!/bin/sh
# Launcher for the zoho-mcp stdio MCP server.
set -a
. "$(dirname "$0")/.env"
set +a
exec "$(dirname "$0")/venv/bin/python" "$(dirname "$0")/zoho_mcp.py"
