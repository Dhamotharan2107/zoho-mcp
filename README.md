# zoho-mcp

Python MCP server exposing Zoho Mail over IMAP/SMTP (stdio transport).
This is a copy of `~/zoho_mail_mcp.py`, renamed to `zoho-mcp`.

## Files

- `zoho_mcp.py` - server code (FastMCP name: `zoho-mcp`)
- `.env` - credentials (chmod 600, do not commit)
- `run.sh` - loads `.env` and starts the server on stdio
- `requirements.txt` - `mcp==1.30.0`

## Tools

`check_connection`, `list_folders`, `list_messages`, `search_messages`,
`get_message`, `mark_as_read`, `mark_as_unread`, `move_message`,
`delete_message`, `send_email`

`send_email` accepts an optional `attachments` list of local file paths, for
example `attachments=["/home/me/report.pdf", "/home/me/logo.png"]`.

## Run manually

```sh
./run.sh
```

## Register in OpenCode

```json
"zoho-mcp": {
  "type": "local",
  "command": ["/home/contact_inotechsoftware/zoho-mcp/run.sh"],
  "enabled": true,
  "timeout": 30000
}
```

Note: do not enable both `zoho-mail` and `zoho-mcp` at once - they expose
identical tool names and the model will see duplicates.
