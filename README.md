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
├── zoho_mcp.py         # Zoho Mail tools (IMAP/SMTP)
├── wa_mcp.py           # WhatsApp tools (WaGate REST gateway)
├── wa_pacing.py        # send pacing: min interval, caps, cooldowns
├── requirements.txt    # mcp==1.30.0, httpx
├── .python-version     # 3.12
├── vercel.json         # function maxDuration
└── .env.example        # variables to create in the Vercel dashboard
```

Vercel's Python runtime builds **one ASGI app per project**, so `server.py` handles every route:

| Path | Handler |
|---|---|
| `/` | public health/info probe |
| `/mcp` | Zoho Mail MCP streamable HTTP (bearer or OAuth token required) |
| `/whatsapp/mcp` | WhatsApp MCP streamable HTTP via WaGate (bearer token required) |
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
| `WA_API_URL` | `https://wagate.opendrap.website/v1` |
| `WA_API_TOKEN` | WaGate org API token |
| `WA_DEFAULT_DEVICE` | device id or name used when a tool omits `device` |
| `WA_MCP_TOKEN` | bearer token for `/whatsapp/mcp` (different from `MCP_AUTH_TOKEN`) |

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

```json
"whatsapp": {
  "type": "remote",
  "url": "https://<project>.vercel.app/whatsapp/mcp",
  "headers": { "Authorization": "Bearer <WA_MCP_TOKEN>" },
  "enabled": true
}
```

## WhatsApp endpoint (`/whatsapp/mcp`)

Wraps the [WaGate](https://wagate.opendrap.website/docs) REST gateway. The
WhatsApp session stays on WaGate's servers, so Vercel only makes outbound HTTPS
calls — no socket, no QR refresh loop, no persistent process.

Tools (28): clients and devices (`list_clients`, `create_client`,
`list_devices`, `create_device`, `device_qr`, `pairing_code`, `device_status`,
`device_user`, `toggle_device_connection`, `delete_device`, `list_sessions`),
messaging (`send_message`, `send_group`, `send_bulk`, `message_status`,
`check_number`, `list_contacts`, `list_groups`, `pacing_status`), templates
(`list_templates`, `get_template`, `create_template`, `update_template`,
`delete_template`, `preview_template`, `upload_template_media`) and org tools
(`set_webhook`, `get_stats`).

### Anti-ban pacing

Every send passes through `wa_pacing.py` before it reaches WaGate:

| Variable | Default | Effect |
|---|---|---|
| `WA_MIN_INTERVAL` | 6 s | minimum gap between two sends |
| `WA_JITTER_PCT` | 35 | random extra gap, as % of the interval |
| `WA_MAX_PER_MINUTE` | 8 | rolling 60 s cap |
| `WA_MAX_PER_HOUR` | 120 | rolling 3600 s cap |
| `WA_DAILY_LIMIT` | 300 | per UTC day, hard stop |
| `WA_COOLDOWN_EVERY` | 15 | pause after this many sends (0 = off) |
| `WA_COOLDOWN_SEC` | 45 | length of that pause |
| `WA_MAX_WAIT` | 25 s | longest a tool call waits before refusing |
| `WA_MAX_BULK` | 5 | contacts per `send_bulk` call |
| `WA_CALL_BUDGET` | 45 s | time `send_bulk` may spend before returning leftovers |

When the next slot is farther away than `WA_MAX_WAIT`, the tool returns
`{"ok": false, "error": "rate_limited", "retry_after_seconds": N}` instead of
sleeping past Vercel's function timeout — the agent should wait N seconds and
retry. `pacing_status` shows limits, current usage and the next available slot.

`send_bulk` deliberately expands the batch into paced single sends. WaGate's
`POST /devices/{id}/bulk` would fire everything at once, which is exactly the
burst pattern that gets numbers banned.

Pacing counters live in memory **per instance**, so they are a safety net, not a
global quota: Vercel may run several instances. For a hard cross-instance limit,
move the counters to Vercel KV/Upstash, or keep bulk campaigns to a single
long-lived worker.

### Verify

```sh
curl -s -X POST https://<project>.vercel.app/whatsapp/mcp \
  -H "Authorization: Bearer $WA_MCP_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}'
```

The Zoho and WhatsApp endpoints accept different tokens on purpose: `MCP_AUTH_TOKEN`
cannot call WhatsApp tools and `WA_MCP_TOKEN` cannot read mail.

## Limits / notes

- **Body size:** MCP transport caps request bodies at 4 MiB, and Vercel caps responses around 4.5 MB — `get_message` for a mail with a large attachment can fail.
- **Cold starts:** each request may start a fresh instance; IMAP login adds roughly 1 s.
- **Zoho rate limits:** repeated logins from rotating datacenter IPs can be flagged. If it starts failing, move to a long-lived host (Fly/Railway/Render) with a stable IP.
- **This endpoint can read, delete and send mail.** Treat `MCP_AUTH_TOKEN` / `OAUTH_PASSWORD` like passwords; rotate them if they leak, and never commit `.env`.
- Revoking access for a client: rotate `OAUTH_SECRET` (invalidates every issued token) or `OAUTH_PASSWORD`.
