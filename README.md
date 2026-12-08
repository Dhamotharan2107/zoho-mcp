# zoho-mcp (Vercel / streamable HTTP)

The same 10 Zoho Mail tools as the stdio server, exposed over **MCP streamable HTTP** and deployed as a Vercel Python app.

Two kinds of clients are supported:

- **OAuth 2.1 clients** (ChatGPT connectors) — sign in once on a small password page.
- **Static bearer clients** (OpenCode, scripts, curl) — send `Authorization: Bearer <MCP_AUTH_TOKEN>`.

```
zoho-mcp-vercel/
├── server.py           # Vercel entrypoint: dispatches by path
├── oauth_core.py       # OAuth 2.1 server, HMAC-signed tokens (stdlib only)
├── mcp_app.py          # bearer check + per-request MCP transport
├── zoho_mcp.py         # tool implementations (IMAP/SMTP)
├── requirements.txt    # mcp==1.30.0
├── .python-version     # 3.12
├── vercel.json         # function maxDuration
└── .env.example        # variables to create in the Vercel dashboard
```

Vercel's Python runtime builds **one ASGI app per project**, so `server.py` handles every route:

| Path | Handler |
|---|---|
| `/` | public health/info probe |
| `/mcp` | MCP streamable HTTP (bearer or OAuth token required) |
| `/.well-known/oauth-protected-resource` | resource metadata (RFC 9728) |
| `/.well-known/oauth-authorization-server` | authorization server metadata (RFC 8414) |
| `/register` | dynamic client registration |
| `/authorize` | password login form / submit |
| `/token` | authorization code + refresh token exchange |

Do not rename `server.py` to `index.py` or `api/index.py`: those names make Vercel treat the file as a single-app entrypoint with the wrong routing, and keep `server.py` at the repository root.

## Auth model

- `MCP_AUTH_TOKEN` — static bearer token; also the fallback password and signing secret.
- `OAUTH_PASSWORD` — password for the `/authorize` sign-in page (ChatGPT).
- `OAUTH_SECRET` — HMAC key for codes/tokens. Generate with `openssl rand -hex 32`.

Codes, access tokens and refresh tokens are signed values (no database), so the server stays stateless. Access tokens live 1 hour; refresh tokens 30 days.

## Attachments

`send_email` takes an optional `attachments` list of local file paths on the
**server host**. Paths are read server-side, so on Vercel a client-side path
will not exist there; use the stdio server for local files, or host the file
and link to it instead.

## Deploy



Import the repository in the Vercel dashboard (or run `vercel` then `vercel --prod`), then add these in **Project → Settings → Environment Variables**:

| Name | Value |
|---|---|
| `MCP_AUTH_TOKEN` | long random string, e.g. `openssl rand -hex 32` |
| `OAUTH_PASSWORD` | password you will type when connecting ChatGPT |
| `OAUTH_SECRET` | `openssl rand -hex 32` (separate from the token) |
| `ZOHO_MAIL_EMAIL` | your Zoho address |
| `ZOHO_MAIL_PASSWORD` | Zoho **app-specific** password |
| `ZOHO_IMAP_HOST` | `imap.zoho.in` |
| `ZOHO_SMTP_HOST` | `smtp.zoho.in` |

Redeploy after adding or changing variables.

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
