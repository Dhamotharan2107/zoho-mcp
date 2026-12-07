"""OAuth 2.1 helpers shared by the Vercel functions.

The Vercel variant of zoho-mcp is split into small functions, one per public
route (see ``vercel.json``). Vercel rewrites each public path to its function
file, and the function knows which endpoint it is from the ``role`` it was
created with, so nothing depends on the rewritten request path.

Nothing is stored server-side: authorization codes, access tokens and refresh
tokens are HMAC-signed values, so the server stays stateless on Vercel.

Environment variables
---------------------
  MCP_AUTH_TOKEN    static bearer token (OpenCode, scripts). Also the fallback
                    login password / signing secret if the two below are unset.
  OAUTH_PASSWORD    password for the /authorize login page
  OAUTH_SECRET      HMAC key for signing codes/tokens (openssl rand -hex 32)
"""

import base64
import hashlib
import hmac
import html
import json
import os
import time
from urllib.parse import parse_qs, urlencode

STATIC_TOKEN = os.environ.get("MCP_AUTH_TOKEN", "")
PASSWORD = os.environ.get("OAUTH_PASSWORD") or STATIC_TOKEN
SECRET = (os.environ.get("OAUTH_SECRET") or STATIC_TOKEN or "").encode()
SCOPE = "mail"
CODE_TTL = 120
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600

CORS_HEADERS = [
    (b"access-control-allow-origin", b"*"),
    (b"access-control-allow-headers", b"authorization, content-type, mcp-session-id, mcp-protocol-version"),
    (b"access-control-allow-methods", b"POST, GET, DELETE, OPTIONS"),
]


# ---------------------------------------------------------------- tokens ---
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def sign(payload: dict) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
    return body + "." + sig


def verify(token: str, kind: str):
    try:
        body, sig = token.split(".", 1)
        expected = _b64e(hmac.new(SECRET, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        claims = json.loads(_b64d(body))
        if claims.get("typ") != kind or claims.get("exp", 0) < time.time():
            return None
        return claims
    except Exception:
        return None


# ------------------------------------------------------------------ http ---
def headers(scope) -> dict:
    return {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in (scope.get("headers") or [])}


def base_url(scope) -> str:
    h = headers(scope)
    proto = h.get("x-forwarded-proto", "").split(",")[0].strip() or scope.get("scheme") or "https"
    host = h.get("x-forwarded-host") or h.get("host") or "localhost"
    return f"{proto}://{host}"


async def read_body(receive, limit: int = 1_000_000) -> bytes:
    chunks, size = [], 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break
        chunk = message.get("body", b"")
        size += len(chunk)
        if size > limit:
            break
        chunks.append(chunk)
        if not message.get("more_body"):
            break
    return b"".join(chunks)


async def send_response(send, status, body: bytes, content_type="application/json", extra=None):
    out = [
        (b"content-type", content_type.encode()),
        (b"content-length", str(len(body)).encode()),
        (b"cache-control", b"no-store"),
    ]
    for key, value in (extra or []):
        out.append((key.encode() if isinstance(key, str) else key, value.encode() if isinstance(value, str) else value))
    await send({"type": "http.response.start", "status": status, "headers": out})
    await send({"type": "http.response.body", "body": body})


async def send_json(send, status, payload, extra=None):
    await send_response(send, status, json.dumps(payload).encode(), "application/json", extra)


async def send_options(send):
    await send({"type": "http.response.start", "status": 204, "headers": CORS_HEADERS})
    await send({"type": "http.response.body", "body": b""})


async def send_redirect(send, location):
    await send(
        {
            "type": "http.response.start",
            "status": 302,
            "headers": [(b"location", location.encode()), (b"cache-control", b"no-store")],
        }
    )
    await send({"type": "http.response.body", "body": b""})


async def handle_lifespan(receive, send) -> bool:
    while True:
        message = await receive()
        if message["type"] == "lifespan.startup":
            await send({"type": "lifespan.startup.complete"})
        elif message["type"] == "lifespan.shutdown":
            await send({"type": "lifespan.shutdown.complete"})
            return True


# ------------------------------------------------------------- oauth docs ---
def protected_resource(base):
    return {
        "resource": base + "/mcp",
        "authorization_servers": [base],
        "scopes_supported": [SCOPE],
        "bearer_methods_supported": ["header"],
        "resource_documentation": base + "/",
    }


def auth_server_metadata(base):
    return {
        "issuer": base,
        "authorization_endpoint": base + "/authorize",
        "token_endpoint": base + "/token",
        "registration_endpoint": base + "/register",
        "scopes_supported": [SCOPE],
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "service_documentation": base + "/",
    }


def login_page(params: dict, error: str = "") -> str:
    hidden = "\n".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in params.items()
    )
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>zoho-mcp - sign in</title>
<style>
 body{{font-family:system-ui,sans-serif;background:#0f1115;color:#e7e9ee;display:flex;min-height:100vh;align-items:center;justify-content:center;margin:0}}
 .card{{background:#171a21;padding:32px;border-radius:14px;width:min(92vw,360px);box-shadow:0 10px 40px #0006}}
 h1{{font-size:18px;margin:0 0 6px}} p{{color:#9aa3b2;font-size:13px;margin:0 0 18px}}
 input[type=password]{{width:100%;padding:11px 12px;border-radius:9px;border:1px solid #2b303b;background:#0f1115;color:#fff;font-size:15px;box-sizing:border-box}}
 button{{width:100%;margin-top:14px;padding:11px;border:0;border-radius:9px;background:#3b82f6;color:#fff;font-size:15px;font-weight:600;cursor:pointer}}
 .err{{color:#f87171;font-size:13px}}
</style></head>
<body><form class="card" method="post" action="/authorize">
 <h1>Connect Zoho Mail</h1>
 <p>Enter the access password to authorize this MCP connection.</p>
 {err}
 <input type="password" name="password" placeholder="Access password" autofocus required>
 {hidden}
 <button type="submit">Authorize</button>
</form></body></html>"""


def _safe_redirect(uri: str) -> bool:
    if not uri:
        return False
    if uri.startswith("https://"):
        return True
    return uri.startswith("http://localhost") or uri.startswith("http://127.0.0.1")


# -------------------------------------------------------------------- app ---
class OAuthApp:
    """One OAuth endpoint (or the health probe) in its own function."""

    def __init__(self, role: str):
        self.role = role

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await handle_lifespan(receive, send)
            return

        if scope["type"] != "http":
            return

        method = scope.get("method", "GET")
        base = base_url(scope)

        if method == "OPTIONS":
            await send_options(send)
            return

        role = self.role

        if role == "prm":
            await send_json(send, 200, protected_resource(base))
            return

        if role == "asm":
            await send_json(send, 200, auth_server_metadata(base))
            return

        if role == "register":
            if method != "POST":
                await send_json(send, 405, {"error": "method_not_allowed"})
                return
            try:
                body = json.loads(await read_body(receive) or b"{}")
            except Exception:
                body = {}
            await send_json(
                send,
                201,
                {
                    "client_id": "chatgpt-mcp-client",
                    "client_id_issued_at": int(time.time()),
                    "client_name": body.get("client_name") or "ChatGPT",
                    "redirect_uris": body.get("redirect_uris") or [],
                    "grant_types": ["authorization_code", "refresh_token"],
                    "response_types": ["code"],
                    "token_endpoint_auth_method": "none",
                    "scope": SCOPE,
                },
            )
            return

        if role == "authorize":
            if method == "GET":
                query = parse_qs(scope.get("query_string", b"").decode())
                params = {k: v[0] for k, v in query.items()}
                missing = [k for k in ("client_id", "redirect_uri") if not params.get(k)]
                if missing:
                    await send_json(send, 400, {"error": "invalid_request", "missing": missing})
                    return
                if not _safe_redirect(params["redirect_uri"]):
                    await send_json(send, 400, {"error": "invalid_request", "detail": "redirect_uri must be https"})
                    return
                await send_response(send, 200, login_page(params).encode(), "text/html; charset=utf-8")
                return

            if method == "POST":
                form = parse_qs((await read_body(receive)).decode())
                params = {k: v[0] for k, v in form.items()}
                password = params.pop("password", "")
                redirect_uri = params.get("redirect_uri", "")
                if not _safe_redirect(redirect_uri):
                    await send_json(send, 400, {"error": "invalid_request", "detail": "bad redirect_uri"})
                    return
                if not PASSWORD or not hmac.compare_digest(password, PASSWORD):
                    await send_response(send, 401, login_page(params, "Incorrect password.").encode(), "text/html; charset=utf-8")
                    return
                code = sign(
                    {
                        "typ": "code",
                        "cid": params.get("client_id", ""),
                        "redirect_uri": redirect_uri,
                        "cc": params.get("code_challenge", ""),
                        "res": params.get("resource", ""),
                        "scope": params.get("scope", SCOPE),
                        "exp": int(time.time()) + CODE_TTL,
                    }
                )
                separator = "&" if "?" in redirect_uri else "?"
                location = f"{redirect_uri}{separator}" + urlencode(
                    {"code": code, "state": params.get("state", "")}
                )
                await send_redirect(send, location)
                return

            await send_json(send, 405, {"error": "method_not_allowed"})
            return

        if role == "token":
            if method != "POST":
                await send_json(send, 405, {"error": "method_not_allowed"})
                return
            form = parse_qs((await read_body(receive)).decode())
            data = {k: v[0] for k, v in form.items()}
            grant = data.get("grant_type")

            if grant == "authorization_code":
                claims = verify(data.get("code", ""), "code")
                if not claims:
                    await send_json(send, 400, {"error": "invalid_grant", "detail": "code invalid or expired"})
                    return
                if data.get("client_id") and data["client_id"] != claims.get("cid"):
                    await send_json(send, 400, {"error": "invalid_grant", "detail": "client mismatch"})
                    return
                if data.get("redirect_uri") and data["redirect_uri"] != claims.get("redirect_uri"):
                    await send_json(send, 400, {"error": "invalid_grant", "detail": "redirect_uri mismatch"})
                    return
                challenge = claims.get("cc") or ""
                if challenge:
                    verifier = data.get("code_verifier", "")
                    computed = _b64e(hashlib.sha256(verifier.encode()).digest())
                    if not hmac.compare_digest(computed, challenge):
                        await send_json(send, 400, {"error": "invalid_grant", "detail": "PKCE verification failed"})
                        return
                now = int(time.time())
                access = sign({"typ": "access", "sub": "owner", "scope": claims.get("scope", SCOPE), "exp": now + ACCESS_TTL})
                refresh = sign({"typ": "refresh", "sub": "owner", "scope": claims.get("scope", SCOPE), "exp": now + REFRESH_TTL})
                await send_json(
                    send,
                    200,
                    {
                        "access_token": access,
                        "token_type": "Bearer",
                        "expires_in": ACCESS_TTL,
                        "refresh_token": refresh,
                        "scope": claims.get("scope", SCOPE),
                    },
                )
                return

            if grant == "refresh_token":
                claims = verify(data.get("refresh_token", ""), "refresh")
                if not claims:
                    await send_json(send, 400, {"error": "invalid_grant", "detail": "refresh token invalid"})
                    return
                now = int(time.time())
                access = sign({"typ": "access", "sub": "owner", "scope": claims.get("scope", SCOPE), "exp": now + ACCESS_TTL})
                await send_json(
                    send,
                    200,
                    {
                        "access_token": access,
                        "token_type": "Bearer",
                        "expires_in": ACCESS_TTL,
                        "refresh_token": data["refresh_token"],
                        "scope": claims.get("scope", SCOPE),
                    },
                )
                return

            await send_json(send, 400, {"error": "unsupported_grant_type"})
            return

        # role == "index": public info probe
        if method in ("GET", "HEAD"):
            await send_json(
                send,
                200,
                {
                    "ok": True,
                    "server": "zoho-mcp",
                    "transport": "streamable-http",
                    "mcp": base + "/mcp",
                    "oauth": {
                        "protected_resource_metadata": base + "/.well-known/oauth-protected-resource",
                        "authorization_server_metadata": base + "/.well-known/oauth-authorization-server",
                    },
                },
            )
            return

        await send_json(send, 404, {"error": "not_found"})
