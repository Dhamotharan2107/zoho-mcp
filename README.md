# zoho-mcp (Vercel / streamable HTTP)

The same 10 Zoho Mail tools as the stdio server, exposed over **MCP streamable HTTP** and deployable as Vercel Python functions.

Two kinds of clients are supported:

- **OAuth 2.1 clients** (ChatGPT connectors) — sign in once on a small password page.
- **Static bearer clients** (OpenCode, scripts, curl) — send `Authorization: Bearer <MCP_AUTH_TOKEN>`.

```
zoho-mcp-vercel/
├── api/
│   ├── index.py                 # GET /            public info probe
│   ├── mcp.py                   # /mcp             MCP streamable HTTP
│   ├── protected_resource.py    # /.well-known/oauth-protected-resource
│   ├── authorization_server.py  # /.well-known/oauth-authorization-server
│   ├── register.py              # POST /register   dynamic client registration
│   ├── authorize.py             # GET/POST /authorize
│   └── token.py                 # POST /token      code + refresh exchange
├── oauth_core.py                # OAuth 2.1 server, HMAC tokens (stdlib only)
├── mcp_app.py                   # bearer check + per-request MCP transport
├── zoho_mcp.py                  # tool implementations (IMAP/SMTP)
├── requirements.txt             # mcp==1.30.0
├── vercel.json                  # rewrites public paths -> api/*.py functions
└── .env.example                 # variables to create in the Vercel dashboard
```

## Why one function per route

Vercel backend projects route rewritten requests using the **destination** path, so a single catch-all function cannot tell `/.well-known/oauth-protected-resource` from `/authorize`. Each public path is therefore rewritten to its own small function (`vercel.json`), and each function knows its role at construction time. Only `api/mcp.py` bundles the MCP SDK and the Zoho tools; the OAuth functions are tiny.

## Auth model

- `MCP_AUTH_TOKEN` — static bearer token; also the fallback password and signing secret.
- `OAUTH_PASSWORD` — password for the `/authorize` sign-in page (ChatGPT).
- `OAUTH_SECRET` — HMAC key for codes/tokens. Generate with `openssl rand -hex 32`.

Codes, access tokens and refresh tokens are signed values (no database), so the server stays stateless. Access tokens live 1 hour; refresh tokens 30 days.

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
| `OAUTH_PASSWORD` | password you will type when connecting ChatGPT |
| `OAUTH_SECRET` | `openssl rand -hex 32` (separate from the token) |
| `ZOHO_MAIL_EMAIL` | your Zoho address |
| `ZOHO_MAIL_PASSWORD` | Zoho **app-specific** password |
| `ZOHO_IMAP_HOST` | `imap.zoho.in` |
| `ZOHO_SMTP_HOST` | `smtp.zoho.in` |

Then redeploy so the variables are picked up.

## Verify

```sh
curl https://<project>.vercel.app/
# {"ok":true,...,"mcp":"https://<project>.vercel.app/mcp",...}

curl https://<project>.vercel.app/.well-known/oauth-protected-resource
curl https://<project>.vercel.app/.well-known/oauth-authorization-server

curl -s -X POST https://<project>.vercel.app/mcp \
  -H "Authorization: Bearer $MCP_AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

Without valid auth you get `401` with a `WWW-Authenticate` header pointing at the protected-resource metadata. A `500 server_misconfigured` means `MCP_AUTH_TOKEN` and `OAUTH_SECRET` are both missing.

## Connect from ChatGPT

1. Open <https://chatgpt.com/plugins> → **+** → **Add custom MCP server**.
2. Name it (e.g. `Zoho Mail`) and set the URL to `https://<project>.vercel.app/mcp`.
3. For **Authentication**, choose **OAuth**.
4. ChatGPT opens the sign-in page — enter `OAUTH_PASSWORD` and authorize.

After connecting, the tools are available in chats with `@Zoho Mail` (Work tab for custom connectors).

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
- **This endpoint can read, delete and send mail.** Treat `MCP_AUTH_TOKEN` / `OAUTH_PASSWORD` like passwords; rotate them if they leak, and never commit `.env`.
- Revoking access for a client: rotate `OAUTH_SECRET` (invalidates every issued token) or `OAUTH_PASSWORD`.
