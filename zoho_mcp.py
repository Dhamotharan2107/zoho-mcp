import email
import html as html_lib
import imaplib
import mimetypes
import os
import re
import smtplib
from contextlib import contextmanager
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("zoho-mcp")


def _required(name, default=None):
    value = os.environ.get(name, default)
    if not value:
        raise RuntimeError("Missing required environment variable: " + name)
    return value


def _imap_host():
    return _required("ZOHO_IMAP_HOST", "imap.zoho.in")


def _smtp_host():
    return _required("ZOHO_SMTP_HOST", "smtp.zoho.in")


def _account():
    return _required("ZOHO_MAIL_EMAIL")


def _password():
    return _required("ZOHO_MAIL_PASSWORD")


@contextmanager
def _imap_connection():
    mail = imaplib.IMAP4_SSL(
        _imap_host(), int(os.environ.get("ZOHO_IMAP_PORT", "993")), timeout=30
    )
    try:
        mail.login(_account(), _password())
        yield mail
    finally:
        try:
            mail.close()
        except Exception:
            pass
        try:
            mail.logout()
        except Exception:
            pass


def _quote_folder(folder):
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _select(mail, folder):
    status, data = mail.select(_quote_folder(folder), readonly=False)
    if status != "OK":
        raise RuntimeError("Cannot open folder '%s': %s" % (folder, data))


def _valid_uid(uid):
    try:
        value = int(uid)
    except (TypeError, ValueError):
        raise RuntimeError("uid must be an integer")
    if value <= 0:
        raise RuntimeError("uid must be positive")
    return str(value)


def _parse(data):
    raw = None
    if isinstance(data, list) and data and data[0] is not None:
        raw = data[0][1] if isinstance(data[0], tuple) else data[0]
    if raw is None:
        raise RuntimeError("Message not found")
    return email.message_from_bytes(raw, policy=policy.default)


def _flags(data):
    if isinstance(data, list) and data and data[0] is not None:
        head = data[0][0] if isinstance(data[0], tuple) else b""
        match = re.search(rb"FLAGS \(([^)]*)\)", head)
        if match:
            return match.group(1).decode("utf-8", "replace")
    return ""


def _date_key(message):
    try:
        return parsedate_to_datetime(message.get("Date")).timestamp()
    except Exception:
        return 0.0


def _summary(message, uid, flags=""):
    attachments = [part.get_filename() for part in message.iter_attachments()]
    attachments = [name for name in attachments if name]
    body_part = message.get_body(preferencelist=("plain", "html"))
    snippet = ""
    if body_part is not None:
        try:
            snippet = body_part.get_content()[:200].strip()
        except Exception:
            snippet = ""
    return {
        "uid": int(uid),
        "from": str(message.get("From", "")),
        "to": str(message.get("To", "")),
        "subject": str(message.get("Subject", "")),
        "date": str(message.get("Date", "")),
        "message_id": str(message.get("Message-ID", "")),
        "unread": "\\Seen" not in flags,
        "starred": "\\Flagged" in flags,
        "attachments": attachments,
        "snippet": snippet,
    }


def _search_uids(mail, folder, unread_only, since, query, limit):
    _select(mail, folder)
    criteria = ["UNSEEN"] if unread_only else ["ALL"]
    if since:
        try:
            parsed = datetime.strptime(since, "%Y-%m-%d")
        except ValueError:
            parsed = datetime.strptime(since, "%d-%b-%Y")
        criteria.append('SINCE "%s"' % parsed.strftime("%d-%b-%Y"))
    if query:
        escaped = query.replace("\\", "\\\\").replace('"', '\\"')
        criteria.append('TEXT "%s"' % escaped)
    status, data = mail.uid("SEARCH", None, *criteria)
    if status != "OK":
        raise RuntimeError("IMAP search failed: %s" % data)
    uids = [value for value in (data[0] or b"").split() if value]
    uids = [value.decode() for value in uids]
    rows = []
    for uid in uids:
        status, fetched = mail.uid("FETCH", uid, "(BODY.PEEK[HEADER] FLAGS)")
        if status != "OK" or not fetched or fetched[0] is None:
            continue
        message = _parse(fetched)
        rows.append((_date_key(message), uid, message, _flags(fetched)))
    rows.sort(key=lambda row: row[0], reverse=True)
    return rows[:limit]


@mcp.tool(description="Verify Zoho Mail credentials and IMAP connectivity.")
def check_connection():
    with _imap_connection() as mail:
        status, data = mail.list()
        count = len(data) if data else 0
    return {"connected": True, "account": _account(), "folders": count}


@mcp.tool(description="List all Zoho Mail IMAP folders/mailboxes.")
def list_folders():
    with _imap_connection() as mail:
        status, data = mail.list()
        if status != "OK":
            raise RuntimeError("Cannot list folders: %s" % data)
        folders = []
        for item in data or []:
            line = item.decode("utf-8", "replace")
            name = line.rsplit(' "/" ', 1)[-1].strip().strip('"')
            if name:
                folders.append(name)
    return folders


@mcp.tool(
    description="List recent messages in a folder with summaries. Use uid with get_message to read the full body."
)
def list_messages(folder="INBOX", limit=20, unread_only=False, since=None):
    with _imap_connection() as mail:
        rows = _search_uids(mail, folder, unread_only, since, "", int(limit))
    return [_summary(message, uid, flags) for _, uid, message, flags in rows]


@mcp.tool(
    description="Search messages in a folder by text in subject, body, or headers."
)
def search_messages(query, folder="INBOX", limit=20, unread_only=False, since=None):
    if not query or not query.strip():
        raise RuntimeError("query must not be empty")
    with _imap_connection() as mail:
        rows = _search_uids(mail, folder, unread_only, since, query.strip(), int(limit))
    return [_summary(message, uid, flags) for _, uid, message, flags in rows]


@mcp.tool(description="Read a full email message by uid, including body and attachment names.")
def get_message(uid, folder="INBOX"):
    uid = _valid_uid(uid)
    with _imap_connection() as mail:
        _select(mail, folder)
        status, data = mail.uid("FETCH", uid, "(BODY.PEEK[] FLAGS)")
        if status != "OK":
            raise RuntimeError("Message not found: %s" % uid)
        message = _parse(data)
        flags = _flags(data)
    body_part = message.get_body(preferencelist=("plain", "html"))
    body = ""
    if body_part is not None:
        try:
            body = body_part.get_content()
        except Exception:
            body = ""
    result = _summary(message, uid, flags)
    result["body"] = body
    result["body_type"] = body_part.get_content_type() if body_part else None
    return result


def _read_attachments(attachments):
    """Load local files into (data, maintype, subtype, filename) tuples."""
    if not attachments:
        return []
    if isinstance(attachments, (str, bytes, os.PathLike)):
        attachments = [attachments]
    parts = []
    for item in attachments:
        path = os.path.expanduser(str(item).strip())
        if not path:
            continue
        if not os.path.isfile(path):
            raise RuntimeError("Attachment not found: %s" % path)
        filename = os.path.basename(path)
        content_type, encoding = mimetypes.guess_type(path)
        if encoding or not content_type:
            maintype, subtype = "application", "octet-stream"
        else:
            maintype, subtype = content_type.split("/", 1)
        with open(path, "rb") as handle:
            data = handle.read()
        parts.append((data, maintype, subtype, filename))
    return parts


@mcp.tool(
    description=(
        "Send an email through Zoho SMTP. Set reply_to_uid to reply to an existing "
        "message in folder. Pass attachment file paths via attachments."
    )
)
def send_email(
    to: str,
    subject: str,
    body: str,
    cc: str | None = None,
    bcc: str | None = None,
    html: bool = False,
    reply_to_uid: str | int | None = None,
    folder: str = "INBOX",
    attachments: list[str] | None = None,
):
    if not to or not str(to).strip():
        raise RuntimeError("to must not be empty")
    if not subject or not str(subject).strip():
        raise RuntimeError("subject must not be empty")
    sender = _account()
    reply_headers = {}
    if reply_to_uid is not None:
        uid = _valid_uid(reply_to_uid)
        with _imap_connection() as mail:
            _select(mail, folder)
            status, data = mail.uid(
                "FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT MESSAGE-ID)])"
            )
            if status != "OK":
                raise RuntimeError("Message not found: %s" % uid)
            original = _parse(data)
        message_id = str(original.get("Message-ID", "")).strip()
        if message_id:
            reply_headers["In-Reply-To"] = message_id
            reply_headers["References"] = message_id
        original_subject = str(original.get("Subject", "")).strip()
        if original_subject and not original_subject.lower().startswith("re:"):
            subject = "Re: " + original_subject

    message = EmailMessage()
    message["From"] = sender
    message["To"] = str(to).strip()
    if cc:
        message["Cc"] = str(cc).strip()
    if bcc:
        message["Bcc"] = str(bcc).strip()
    message["Subject"] = str(subject).strip()
    for key, value in reply_headers.items():
        message[key] = value
    text_body = str(body)
    if html:
        text_body = re.sub(r"(?i)<br\s*/?>", "\n", text_body)
        text_body = html_lib.unescape(re.sub(r"<[^>]+>", "", text_body))
        text_body = re.sub(r"\n{3,}", "\n\n", text_body).strip()
    message.set_content(text_body)
    if html:
        message.add_alternative(str(body), subtype="html")

    attachment_parts = _read_attachments(attachments)
    for data, maintype, subtype, filename in attachment_parts:
        message.add_attachment(
            data, maintype=maintype, subtype=subtype, filename=filename
        )

    security = os.environ.get("ZOHO_SMTP_SECURITY", "ssl").lower()
    port = int(os.environ.get("ZOHO_SMTP_PORT", "465" if security == "ssl" else "587"))
    if security == "ssl":
        server = smtplib.SMTP_SSL(_smtp_host(), port, timeout=30)
    else:
        server = smtplib.SMTP(_smtp_host(), port, timeout=30)
    try:
        if security == "starttls":
            server.starttls()
        server.login(sender, _password())
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass
    return {
        "sent": True,
        "to": str(to).strip(),
        "subject": str(subject).strip(),
        "attachments": [part[3] for part in attachment_parts],
    }


def _set_flag(uid, folder, flag, remove=False):
    uid = _valid_uid(uid)
    action = "-FLAGS" if remove else "+FLAGS"
    with _imap_connection() as mail:
        _select(mail, folder)
        status, data = mail.uid("STORE", uid, action, "(%s)" % flag)
        if status != "OK":
            raise RuntimeError("Cannot update message: %s" % data)
    return {"uid": int(uid), "folder": folder, "flag": flag, "removed": remove}


@mcp.tool(description="Mark an email as read.")
def mark_as_read(uid, folder="INBOX"):
    return _set_flag(uid, folder, "\\Seen")


@mcp.tool(description="Mark an email as unread.")
def mark_as_unread(uid, folder="INBOX"):
    return _set_flag(uid, folder, "\\Seen", remove=True)


@mcp.tool(description="Move an email to another folder.")
def move_message(uid, destination, folder="INBOX"):
    uid = _valid_uid(uid)
    with _imap_connection() as mail:
        _select(mail, folder)
        status, data = mail.uid("COPY", uid, _quote_folder(destination))
        if status != "OK":
            raise RuntimeError("Cannot move message: %s" % data)
        status, data = mail.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
        if status != "OK":
            raise RuntimeError("Cannot mark message deleted: %s" % data)
        mail.expunge()
    return {"moved": True, "uid": int(uid), "from": folder, "to": destination}


@mcp.tool(description="Delete an email, moving it to Trash when available.")
def delete_message(uid, folder="INBOX"):
    uid = _valid_uid(uid)
    trash = os.environ.get("ZOHO_TRASH_FOLDER", "Trash")
    with _imap_connection() as mail:
        _select(mail, folder)
        if folder != trash:
            mail.uid("COPY", uid, _quote_folder(trash))
        status, data = mail.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
        if status != "OK":
            raise RuntimeError("Cannot delete message: %s" % data)
        mail.expunge()
    return {"deleted": True, "uid": int(uid), "folder": folder}


if __name__ == "__main__":
    mcp.run(transport="stdio")
