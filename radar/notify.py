"""Builds message texts from templates and sends them to the HTTP endpoint."""

import json
import logging
import re
import urllib.error
import urllib.request

from . import db, settings

log = logging.getLogger("stockradar")

# Undelivered alerts are retried on later cycles, but not forever.
MAX_ATTEMPTS = 10

PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fill(template, fields):
    """Replace {name} placeholders; unknown placeholders stay as they are."""
    def repl(m):
        key = m.group(1)
        return str(fields[key]) if key in fields and fields[key] is not None else m.group(0)
    return PLACEHOLDER.sub(repl, template)


def _fill_json(node, fields):
    if isinstance(node, str):
        return fill(node, fields)
    if isinstance(node, dict):
        return {fill(k, fields): _fill_json(v, fields) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill_json(v, fields) for v in node]
    return node


def render_message(kind, fields, conf=None):
    conf = conf or settings.current()
    text = fill(conf[f"msg_{kind}"], fields)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def build_request(fields, conf=None):
    """Returns (url, method, headers, body_text) for the given placeholder values."""
    conf = conf or settings.current()
    headers = settings.parse_headers(conf["notify_headers"])
    if settings.is_json(headers):
        body = json.dumps(_fill_json(json.loads(conf["notify_body"]), fields), ensure_ascii=False)
    else:
        body = fill(conf["notify_body"], fields)
    return conf["notify_url"], conf["notify_method"], headers, body


def _error_detail(error):
    """Short reason from an error response, e.g. Telegram's {"description": "Bad Request: chat not found"}."""
    try:
        text = error.read(2000).decode("utf-8", "replace").strip()
    except Exception:
        return ""
    try:
        data = json.loads(text)
        text = data.get("description") or data.get("error") or data.get("message") or text
    except (ValueError, AttributeError):
        pass
    text = " ".join(str(text).split())
    return f": {text[:200]}" if text else ""


def send(fields, conf=None):
    """Send one notification. Returns None on success, otherwise an error string."""
    try:
        url, method, headers, body = build_request(fields, conf)
    except Exception as e:
        return f"Vorlage fehlerhaft: {e}"
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            if 200 <= response.status < 300:
                return None
            return f"HTTP {response.status}"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}{_error_detail(e)}"
    except Exception as e:  # connection refused, timeout, ...
        return str(getattr(e, "reason", e))


def deliver(event_id, conf=None):
    """Send one stored event and record the outcome."""
    with db.tx() as con:
        event = con.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not event or event["sent"]:
        return None
    fields = json.loads(event["data"] or "{}")
    fields["message"] = event["message"]
    error = send(fields, conf)
    with db.tx() as con:
        con.execute(
            "UPDATE events SET sent = ?, attempts = attempts + 1, error = ? WHERE id = ?",
            (int(error is None), error, event_id),
        )
    db.bump()
    if error:
        log.warning("Notification failed (%s): %s", error, event["message"])
    else:
        log.info("Notification sent: %s", event["message"])
    return error


def retry_unsent():
    with db.tx() as con:
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM events WHERE kind = 'alert' AND sent = 0 AND attempts < ? ORDER BY id",
            (MAX_ATTEMPTS,))]
    for event_id in ids:
        if deliver(event_id):
            break  # endpoint is still down, try again next cycle
