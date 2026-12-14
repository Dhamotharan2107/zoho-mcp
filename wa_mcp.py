"""WhatsApp tools for the WaGate HTTP gateway, exposed over MCP.

WaGate (https://wagate.opendrap.website) keeps the WhatsApp session on its own
servers and exposes a plain JSON REST API, so this module only makes outbound
HTTPS calls — a good fit for the Vercel serverless runtime.

Every send goes through :mod:`wa_pacing` first: minimum gap + jitter, rolling
per-minute/hour caps, a cooldown after N sends, and a daily cap. That protects
the WhatsApp number from the burst patterns that trigger bans. Bulk sends are
expanded into paced single sends on purpose — WaGate's own ``/bulk`` endpoint
would fire the whole batch at once and defeat the pacing.

Environment variables
---------------------
  WA_API_URL         base URL, default https://wagate.opendrap.website/v1
  WA_API_TOKEN       organization API token (required)
  WA_DEFAULT_DEVICE  device id or name used when a tool omits ``device``
  WA_MAX_BULK        contacts processed per send_bulk call (default 5)
  WA_CALL_BUDGET     seconds send_bulk may spend before returning (default 45)
  WA_HTTP_TIMEOUT    per-request timeout in seconds (default 25)
  plus the WA_* pacing variables documented in wa_pacing.py
"""

import asyncio
import os
import sys
import time
from urllib.parse import urljoin

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import httpx  # noqa: E402
from mcp.server.fastmcp import FastMCP  # noqa: E402

from wa_pacing import PacingError, pacing  # noqa: E402

mcp = FastMCP("wagate-whatsapp-mcp")

DEFAULT_API = "https://wagate.opendrap.website/v1"
MAX_MEDIA_BYTES = 16 * 1024 * 1024


# ------------------------------------------------------------------ config ---
def _api_base() -> str:
    return (os.environ.get("WA_API_URL") or DEFAULT_API).rstrip("/")


def _api_token() -> str:
    token = os.environ.get("WA_API_TOKEN", "")
    if not token:
        raise RuntimeError("Missing required environment variable: WA_API_TOKEN")
    return token


def _timeout() -> float:
    try:
        return float(os.environ.get("WA_HTTP_TIMEOUT", 25))
    except ValueError:
        return 25.0


def _device(device: str | None) -> str | None:
    return device or os.environ.get("WA_DEFAULT_DEVICE") or None


# -------------------------------------------------------------------- http ---
def _error_text(payload) -> str:
    if isinstance(payload, dict):
        for key in ("error", "message", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
    if isinstance(payload, str) and payload:
        return payload[:300]
    return "request failed"


async def _call(
    method: str,
    path: str,
    *,
    body: dict | None = None,
    params: dict | None = None,
    headers: dict | None = None,
    files: dict | None = None,
):
    """Call WaGate and return ``(status, payload)``. Never raises for HTTP errors."""
    request_headers = {
        "authorization": f"Bearer {_api_token()}",
        "accept": "application/json",
    }
    if body is not None:
        request_headers["content-type"] = "application/json"
    request_headers.update(headers or {})

    try:
        async with httpx.AsyncClient(timeout=_timeout()) as client:
            response = await client.request(
                method,
                _api_base() + path,
                json=body,
                params=params,
                headers=request_headers,
                files=files,
            )
    except httpx.HTTPError as exc:
        return 0, {"error": "gateway_unreachable", "detail": str(exc)[:300]}

    try:
        payload = response.json()
    except ValueError:
        payload = {"raw": response.text[:300]}
    return response.status_code, payload


def _ok(status: int, payload) -> dict:
    if 200 <= status < 300:
        if isinstance(payload, dict):
            return {"ok": True, **payload}
        return {"ok": True, "result": payload}
    return {
        "ok": False,
        "status": status,
        "error": "wagate_error",
        "detail": _error_text(payload),
        "gateway_response": payload,
    }


def _paced_error(exc: PacingError) -> dict:
    return {
        "ok": False,
        "error": "rate_limited",
        "reason": exc.reason,
        "detail": exc.detail,
        "retry_after_seconds": exc.retry_after,
        "pacing": pacing.snapshot(),
        "hint": "Do not retry immediately. Wait retry_after_seconds, then send again.",
    }


def _device_error() -> dict:
    return {
        "ok": False,
        "error": "device_required",
        "detail": "Pass a device id or name, or set WA_DEFAULT_DEVICE.",
    }


def _normalize_number(value: str) -> str | None:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if 10 <= len(digits) <= 15:
        return digits
    return None


# ------------------------------------------------------- clients / devices ---
@mcp.tool(description="List WaGate clients (your customers) with their ids.")
async def list_clients():
    status, payload = await _call("GET", "/clients")
    return _ok(status, payload)


@mcp.tool(description="Create a WaGate client. Returns the client id.")
async def create_client(name: str, contact: str | None = None):
    body = {"name": name}
    if contact:
        body["contact"] = contact
    status, payload = await _call("POST", "/clients", body=body)
    return _ok(status, payload)


@mcp.tool(description="List WhatsApp devices with ids, names and connection status.")
async def list_devices():
    status, payload = await _call("GET", "/devices")
    return _ok(status, payload)


@mcp.tool(
    description=(
        "Create a WhatsApp device for a client. 'client' accepts a client id or a "
        "client name (auto-created when new). Returns the device id; scan its QR "
        "next to connect the phone."
    )
)
async def create_device(client: str, name: str | None = None):
    body = {"name": name or client}
    status, payload = await _call("POST", f"/clients/{client}/devices", body=body)
    return _ok(status, payload)


@mcp.tool(description="Get the current pairing QR (data URI) for a device; it rotates about every 60s while unpaired.")
async def device_qr(device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    status, payload = await _call("GET", f"/devices/{target}/qr")
    return _ok(status, payload)


@mcp.tool(description="Request an 8-character pairing code for a device, so the owner can link it without scanning a QR.")
async def pairing_code(phone: str, device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    number = _normalize_number(phone)
    if not number:
        return {"ok": False, "error": "invalid_number", "detail": "Use digits with country code, 10-15 long."}
    status, payload = await _call("POST", f"/devices/{target}/pair", body={"phone": number})
    return _ok(status, payload)


@mcp.tool(description="Connection status of a device: pending, pairing, connected or offline.")
async def device_status(device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    status, payload = await _call("GET", f"/devices/{target}/status")
    return _ok(status, payload)


@mcp.tool(description="Which WhatsApp account a device is logged in as (jid, name, phone).")
async def device_user(device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    status, payload = await _call("GET", f"/devices/{target}/user")
    return _ok(status, payload)


@mcp.tool(description="Close or resume a device socket without unpairing (no QR needed).")
async def toggle_device_connection(action: str, device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    action = (action or "").strip().lower()
    if action not in ("disconnect", "reconnect"):
        return {"ok": False, "error": "invalid_action", "detail": "action must be 'disconnect' or 'reconnect'."}
    status, payload = await _call("POST", f"/devices/{target}/{action}")
    return _ok(status, payload)


@mcp.tool(description="Log a device out of WhatsApp and delete it. Requires confirm=true.")
async def delete_device(device: str, confirm: bool = False):
    if not confirm:
        return {
            "ok": False,
            "error": "confirmation_required",
            "detail": "Pass confirm=true to log the device out and delete it.",
        }
    status, payload = await _call("DELETE", f"/devices/{device}")
    return _ok(status, payload)


@mcp.tool(description="List every WhatsApp session on the organization with connection state.")
async def list_sessions():
    status, payload = await _call("GET", "/sessions")
    return _ok(status, payload)


# ------------------------------------------------------------- messaging ---
@mcp.tool(description="Show the current rate limit, cooldown and daily usage for sends.")
async def pacing_status():
    return {"ok": True, **pacing.snapshot()}


@mcp.tool(
    description=(
        "Send one WhatsApp message (text or saved template). Paced: may sleep a few "
        "seconds before sending to respect rate limits. Returns rate_limited with "
        "retry_after_seconds when the next slot is too far away — wait, then retry."
    )
)
async def send_message(
    to: str,
    text: str | None = None,
    template: str | None = None,
    variables: dict | None = None,
    image_url: str | None = None,
    media_type: str | None = None,
    header_text: str | None = None,
    footer: str | None = None,
    buttons: list | None = None,
    device: str | None = None,
    idempotency_key: str | None = None,
):
    target = _device(device)
    if not target:
        return _device_error()
    body: dict = {}
    if to:
        number = _normalize_number(to)
        if not number:
            return {"ok": False, "error": "invalid_number", "detail": "Use digits with country code, 10-15 long."}
        body["to"] = number
    if text:
        body["text"] = text
    if template:
        body["template"] = template
        if variables:
            body["variables"] = variables
    if not text and not template:
        return {"ok": False, "error": "missing_content", "detail": "Provide text or template."}
    for key, value in (
        ("image_url", image_url),
        ("media_type", media_type),
        ("header_text", header_text),
        ("footer", footer),
        ("buttons", buttons),
    ):
        if value:
            body[key] = value

    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    try:
        pace = await pacing.acquire()
    except PacingError as exc:
        return _paced_error(exc)

    status, payload = await _call("POST", f"/devices/{target}/messages", body=body, headers=headers)
    result = _ok(status, payload)
    result["pacing"] = pace
    return result


@mcp.tool(description="Send a message to a WhatsApp group (group JID ends with @g.us). Paced like send_message.")
async def send_group(group_jid: str, message: str, device: str | None = None, idempotency_key: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    if not group_jid.endswith("@g.us"):
        return {"ok": False, "error": "invalid_group", "detail": "group_jid must end with @g.us."}
    try:
        pace = await pacing.acquire()
    except PacingError as exc:
        return _paced_error(exc)

    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    status, payload = await _call(
        "POST",
        f"/devices/{target}/send-group",
        body={"group_jid": group_jid, "message": message},
        headers=headers,
    )
    result = _ok(status, payload)
    result["pacing"] = pace
    return result


@mcp.tool(
    description=(
        "Send the same message to several contacts, one at a time with pacing and "
        "cooldowns. Returns per-contact results. Capped at WA_MAX_BULK contacts per "
        "call; any leftovers are returned as 'remaining' — call again after a pause."
    )
)
async def send_bulk(
    contacts: list,
    text: str | None = None,
    template: str | None = None,
    variables: dict | None = None,
    device: str | None = None,
):
    target = _device(device)
    if not target:
        return _device_error()
    if not text and not template:
        return {"ok": False, "error": "missing_content", "detail": "Provide text or template."}
    if not contacts:
        return {"ok": False, "error": "missing_contacts", "detail": "Pass a non-empty contacts list."}

    try:
        max_bulk = int(os.environ.get("WA_MAX_BULK", 5))
    except ValueError:
        max_bulk = 5
    try:
        budget = float(os.environ.get("WA_CALL_BUDGET", 45))
    except ValueError:
        budget = 45.0

    queue = []
    for item in contacts:
        if isinstance(item, dict):
            number = _normalize_number(item.get("number") or item.get("to") or "")
            # per-contact variables override the shared set
            extra = {k: v for k, v in item.items() if k not in ("number", "to")}
        else:
            number = _normalize_number(item)
            extra = {}
        if number:
            queue.append((number, extra))

    if not queue:
        return {"ok": False, "error": "invalid_number", "detail": "No usable phone numbers in contacts."}

    batch, remaining = queue[:max_bulk], queue[max_bulk:]
    started = time.time()
    results = []
    for index, (number, extra) in enumerate(batch):
        if index and time.time() - started > budget:
            remaining = batch[index:] + remaining
            break
        try:
            pace = await pacing.acquire()
        except PacingError as exc:
            remaining = batch[index:] + remaining
            return {
                **_paced_error(exc),
                "sent": results,
                "remaining": [n for n, _ in remaining],
            }

        body: dict = {"to": number}
        if text:
            body["text"] = text
        if template:
            body["template"] = template
            merged = dict(variables or {})
            merged.update(extra.get("variables") or {})
            if merged:
                body["variables"] = merged
        status, payload = await _call("POST", f"/devices/{target}/messages", body=body)
        outcome = _ok(status, payload)
        outcome["to"] = number
        outcome["pacing"] = pace
        results.append(outcome)

    sent_ok = sum(1 for item in results if item.get("ok"))
    return {
        "ok": sent_ok == len(batch),
        "sent_count": sent_ok,
        "attempted": len(results),
        "results": results,
        "remaining": [n for n, _ in remaining],
        "next_call_hint": (
            "Wait at least a minute before sending the remaining contacts." if remaining else None
        ),
    }


@mcp.tool(description="Delivery status of a message: queued, sent, delivered, read or failed.")
async def message_status(message_id: str):
    status, payload = await _call("GET", f"/messages/{message_id}")
    return _ok(status, payload)


@mcp.tool(description="Check whether a phone number is registered on WhatsApp.")
async def check_number(number: str, device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    normalized = _normalize_number(number)
    if not normalized:
        return {"ok": False, "error": "invalid_number", "detail": "Use digits with country code, 10-15 long."}
    status, payload = await _call("GET", f"/devices/{target}/check", params={"number": normalized})
    return _ok(status, payload)


@mcp.tool(description="Address book synced from the device.")
async def list_contacts(device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    status, payload = await _call("GET", f"/devices/{target}/contacts")
    return _ok(status, payload)


@mcp.tool(description="Groups the device has joined, with group JIDs.")
async def list_groups(device: str | None = None):
    target = _device(device)
    if not target:
        return _device_error()
    status, payload = await _call("GET", f"/devices/{target}/groups")
    return _ok(status, payload)


# -------------------------------------------------------------- templates ---
@mcp.tool(description="List saved message templates.")
async def list_templates():
    status, payload = await _call("GET", "/templates")
    return _ok(status, payload)


@mcp.tool(description="Fetch one template by id.")
async def get_template(template_id: str):
    status, payload = await _call("GET", f"/templates/{template_id}")
    return _ok(status, payload)


@mcp.tool(
    description=(
        "Create a reusable template with {{variables}}, optional header (text, image "
        "or document), footer and native buttons. Interactive headers/footers/buttons "
        "require type='marketing'."
    )
)
async def create_template(
    name: str,
    body: str,
    header_text: str | None = None,
    footer: str | None = None,
    image_url: str | None = None,
    media_type: str | None = None,
    buttons: list | None = None,
    type: str = "marketing",
):
    payload: dict = {"name": name, "body": body, "type": type}
    for key, value in (
        ("header_text", header_text),
        ("footer", footer),
        ("image_url", image_url),
        ("media_type", media_type),
        ("buttons", buttons),
    ):
        if value:
            payload[key] = value
    status, response = await _call("POST", "/templates", body=payload)
    return _ok(status, response)


@mcp.tool(description="Replace a template's content (buttons included) by id.")
async def update_template(
    template_id: str,
    name: str | None = None,
    body: str | None = None,
    header_text: str | None = None,
    footer: str | None = None,
    image_url: str | None = None,
    media_type: str | None = None,
    buttons: list | None = None,
    type: str | None = None,
):
    payload: dict = {}
    for key, value in (
        ("name", name),
        ("body", body),
        ("header_text", header_text),
        ("footer", footer),
        ("image_url", image_url),
        ("media_type", media_type),
        ("buttons", buttons),
        ("type", type),
    ):
        if value is not None:
            payload[key] = value
    status, response = await _call("PUT", f"/templates/{template_id}", body=payload)
    return _ok(status, response)


@mcp.tool(description="Delete a template by id.")
async def delete_template(template_id: str):
    status, payload = await _call("DELETE", f"/templates/{template_id}")
    return _ok(status, payload)


@mcp.tool(description="Render a template with variables without sending it, to preview the final text.")
async def preview_template(template_id: str, variables: dict | None = None):
    status, payload = await _call(
        "POST", f"/templates/{template_id}/preview", body={"variables": variables or {}}
    )
    return _ok(status, payload)


@mcp.tool(
    description=(
        "Upload template header media. Pass a public http(s) URL; the file is fetched "
        "and forwarded to WaGate (JPG/PNG/WebP up to 5 MB, documents up to 16 MB). "
        "Use the returned URL as create_template(image_url=...)."
    )
)
async def upload_template_media(media_url: str):
    if not media_url.startswith(("http://", "https://")):
        return {"ok": False, "error": "invalid_media_url", "detail": "media_url must be a public http(s) URL."}
    try:
        async with httpx.AsyncClient(timeout=_timeout(), follow_redirects=True) as client:
            download = await client.get(media_url)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": "media_download_failed", "detail": str(exc)[:300]}
    if download.status_code >= 400:
        return {"ok": False, "error": "media_download_failed", "status": download.status_code}
    content = download.content
    if len(content) > MAX_MEDIA_BYTES:
        return {"ok": False, "error": "media_too_large", "detail": f"{len(content)} bytes exceeds 16 MB."}

    filename = media_url.split("?")[0].rsplit("/", 1)[-1] or "upload"
    content_type = download.headers.get("content-type", "application/octet-stream").split(";")[0]
    status, payload = await _call("POST", "/templates/media", files={"file": (filename, content, content_type)})
    return _ok(status, payload)


# -------------------------------------------------------------- webhooks ---
@mcp.tool(description="Set the single webhook URL that receives events for all devices (must be public http/https).")
async def set_webhook(url: str):
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "invalid_url", "detail": "url must start with http:// or https://."}
    status, payload = await _call("PUT", "/webhook", body={"url": url})
    return _ok(status, payload)


@mcp.tool(description="Organization plan, device counts and message usage — also a quick token check.")
async def get_stats():
    status, payload = await _call("GET", "/stats")
    return _ok(status, payload)


__all__ = ["mcp"]
