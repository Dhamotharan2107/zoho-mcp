# zoho-mcp (Vercel / streamable HTTP)

The same 10 Zoho Mail tools as the stdio server, exposed over **MCP streamable HTTP** so it can run as a Vercel Python function.

```
zoho-mcp-vercel/
├── api/index.py      # Vercel entrypoint: bearer auth + per-request MCP transport
├── zoho_mcp.py       # tool implementations (IMAP/SMTP), unchanged from stdio version
├── requirements.txt  # mcp==1.30.0
├── vercel.json       # routes every path to the function, includes zoho_mcp.py
└── .env.example      # variables to create in the Vercel dashboard
```

## Differences from the stdio server

| stdio version | this version |
|---|---|
| `mcp.run(transport="stdio")` | per-request `StreamableHTTPSessionManager` (stateless) |
| local process lifetime | no session state; safe on serverless |
| no auth (local pipe) | `Authorization: Bearer <MCP_AUTH_TOKEN>` required |
| — | `GET /health` public probe, `GET /` info |

The MCP endpoint is reachable at **any path** (everything is routed to the function), so `https://<project>.vercel.app/mcp` is the URL to use.

## Deploy

```sh
cd ~/zoho-mcp-vercel
vercel            # first run: link/create the project
vercel --prod     # production deploy
```

In **Vercel → Project → Settings → Environment Variables**, add:

| Name | Value |
|---|---|
| `MCP_AUTH_TOKEN` | long random string, e.g. `openssl rand -hex 32` |
| `ZOHO_MAIL_EMAIL` | your Zoho address |
| `ZOHO_MAIL_PASSWORD` | Zoho **app-specific** password |
| `ZOHO_IMAP_HOST` | `imap.zoho.in` |
| `ZOHO_SMTP_HOST` | `smtp.zoho.in` |

Then redeploy so the variables are picked up.

## Verify

```sh
curl https://<project>.vercel.app/health
# {"ok":true,"server":"zoho-mcp","transport":"streamable-http"}

curl -s -X POST https://<project>.vercel.app/mcp \
  -H "Authorization: Bearer $MCP_AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

Without the header you get `401`. A `500 server_misconfigured` means `MCP_AUTH_TOKEN` is missing.

## Connect from OpenCode

```json
"zoho-mail": {
  "type": "remote",
  "url": "https://<project>.vercel.app/mcp",
  "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" },
  "enabled": true
}
```

Keep the local stdio `zoho-mail` entry disabled while the remote one is enabled — both expose identical tool names.

## Limits / notes

- **Body size:** MCP transport caps request bodies at 4 MiB, and Vercel caps responses around 4.5 MB — `get_message` for a mail with a large attachment can fail.
- **Cold starts:** each request may start a fresh instance; IMAP login adds roughly 1 s.
- **Zoho rate limits:** repeated logins from rotating datacenter IPs can be flagged. If it starts failing, move to a long-lived host (Fly/Railway/Render) with a stable IP.
- **This endpoint can read, delete and send mail.** Treat `MCP_AUTH_TOKEN` like a password; rotate it if it leaks, and never commit `.env`.
