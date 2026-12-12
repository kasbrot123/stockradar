"""Web UI and JSON API."""

import hmac
import re
import time

from flask import Flask, Response, jsonify, request

from . import config, db, monitor, notify, settings

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.json.ensure_ascii = False


class BadRequest(Exception):
    pass


@app.errorhandler(BadRequest)
@app.errorhandler(settings.SettingsError)
def bad_request(e):
    return jsonify(error=str(e)), 400


@app.get("/healthz")
def healthz():
    """Liveness check for Docker; needs no password and reveals nothing."""
    return jsonify(ok=True)


@app.before_request
def require_password():
    if not config.PASSWORD or request.path == "/healthz":
        return None
    auth = request.authorization
    if auth and auth.password:
        # compare both, always: the response time must not reveal which one was wrong
        user_ok = hmac.compare_digest((auth.username or "").encode(), config.USER.encode())
        password_ok = hmac.compare_digest(auth.password.encode(), config.PASSWORD.encode())
        if user_ok and password_ok:
            return None
    return Response("Passwort erforderlich", 401, {"WWW-Authenticate": 'Basic realm="Stockradar"'})


READ_ONLY_POSTS = {"/api/settings/preview", "/api/lookup", "/api/check"}


@app.after_request
def count_changes(response):
    # Every successful write makes open browser tabs reload their data.
    if (request.method != "GET" and response.status_code < 400 and request.path.startswith("/api/")
            and request.path not in READ_ONLY_POSTS):
        db.bump()
    return response


# ---------------------------------------------------------------- validation

def _number(data, key, minimum=0.0):
    try:
        value = float(data[key])
    except (KeyError, TypeError, ValueError):
        raise BadRequest(f"'{key}' muss eine Zahl sein")
    if value <= minimum:
        raise BadRequest(f"'{key}' muss größer als {minimum:g} sein")
    return value


def parse_rule(data, partial=False):
    """Validated column values for a rule; with partial=True only the given keys."""
    out = {}
    if "kind" in data or not partial:
        if data.get("kind") not in db.RULE_KINDS:
            raise BadRequest("Unbekannte Regelart")
        out["kind"] = data["kind"]
    if "threshold" in data or not partial:
        out["threshold"] = _number(data, "threshold")
    if "currency" in data:
        currency = data["currency"] or None
        if currency is not None and not re.match(r"^[A-Za-z]{3}$", str(currency)):
            raise BadRequest("Ungültige Währung")
        out["currency"] = currency
    if "reference" in data:
        if data["reference"] not in db.REFERENCES:
            raise BadRequest("Unbekannter Bezug")
        out["reference"] = data["reference"]
    if "auto_adjust" in data:
        out["auto_adjust"] = int(bool(data["auto_adjust"]))
    if "adjust_pct" in data:
        out["adjust_pct"] = _number(data, "adjust_pct")
    if "active" in data:
        out["active"] = int(bool(data["active"]))
    return out


def _ticker(data):
    ticker = str(data.get("ticker") or "").strip().upper()
    if not ticker:
        raise BadRequest("Ticker fehlt")
    return ticker


def _json():
    return request.get_json(force=True, silent=True) or {}


# ---------------------------------------------------------------- pages

@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/favicon.ico")
def favicon():
    # browsers ask for this path by default; answer with the SVG icon
    return app.send_static_file("icon.svg")


# ---------------------------------------------------------------- status

@app.get("/api/status")
def status():
    next_run = monitor.state["next_run"]
    return jsonify(
        version=db.version(),
        last_run=monitor.state["last_run"],
        running=monitor.state["running"],
        next_run_in=max(0, int(next_run - time.time())) if next_run else None,
        interval=settings.get("check_interval"),
        home_currency=settings.get("home_currency"),
        example_password=config.PASSWORD_IS_EXAMPLE,
        app_version=config.VERSION,
    )


@app.post("/api/check")
def check_now():
    monitor.wake.set()
    return jsonify(ok=True)


# ---------------------------------------------------------------- stocks & rules

@app.get("/api/stocks")
def stocks():
    return jsonify(db.list_stocks())


@app.get("/api/search")
def search():
    query = request.args.get("q", "").strip()
    if len(query) < 2:
        return jsonify([])
    try:
        return jsonify(monitor.search(query))
    except Exception as e:
        raise BadRequest(f"Suche fehlgeschlagen: {e}")


@app.post("/api/lookup")
def lookup():
    ticker = _ticker(_json())
    try:
        return jsonify(monitor.fetch_quote(ticker))
    except Exception as e:
        raise BadRequest(str(e))


@app.post("/api/stocks")
def create_stock():
    data = _json()
    ticker = _ticker(data)
    rules = [parse_rule(r) for r in data.get("rules", [])]
    if not rules:
        raise BadRequest("Mindestens eine Regel angeben")
    try:
        quote = monitor.fetch_quote(ticker)
    except Exception as e:
        raise BadRequest(str(e))
    name = str(data.get("name") or "").strip() or quote["name"]
    with db.tx() as con:
        stock_id = db.get_or_create_stock(con, ticker, name, quote)
        for rule in rules:
            db.add_rule(con, stock_id, **rule)
    return jsonify(id=stock_id), 201


@app.patch("/api/stocks/<int:stock_id>")
def update_stock(stock_id):
    data = _json()
    changes = {}
    if "name" in data:
        changes["name"] = str(data["name"] or "").strip()
        if not changes["name"]:
            raise BadRequest("Name fehlt")
    if "active" in data:
        changes["active"] = int(bool(data["active"]))
    if not changes:
        raise BadRequest("Keine Änderungen")
    columns = ", ".join(f"{key} = ?" for key in changes)
    with db.tx() as con:
        con.execute(f"UPDATE stocks SET {columns} WHERE id = ?", (*changes.values(), stock_id))
    return jsonify(ok=True)


@app.delete("/api/stocks/<int:stock_id>")
def delete_stock(stock_id):
    with db.tx() as con:
        con.execute("DELETE FROM stocks WHERE id = ?", (stock_id,))
    return jsonify(ok=True)


@app.post("/api/stocks/<int:stock_id>/rules")
def create_rule(stock_id):
    rule = parse_rule(_json())
    with db.tx() as con:
        if not db.get_stock(con, stock_id):
            return jsonify(error="Aktie nicht gefunden"), 404
        rule_id = db.add_rule(con, stock_id, **rule)
    return jsonify(id=rule_id), 201


@app.patch("/api/rules/<int:rule_id>")
def update_rule(rule_id):
    changes = parse_rule(_json(), partial=True)
    changes.pop("kind", None)
    if not changes:
        raise BadRequest("Keine Änderungen")
    # A changed or re-enabled rule may fire again today.
    if {"threshold", "reference", "currency"} & changes.keys() or changes.get("active") == 1:
        changes["last_fired_session"] = None
    columns = ", ".join(f"{key} = ?" for key in changes)
    with db.tx() as con:
        con.execute(f"UPDATE rules SET {columns} WHERE id = ?", (*changes.values(), rule_id))
    return jsonify(ok=True)


@app.delete("/api/rules/<int:rule_id>")
def delete_rule(rule_id):
    with db.tx() as con:
        con.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    return jsonify(ok=True)


# ---------------------------------------------------------------- settings & history

@app.get("/api/events")
def events():
    return jsonify(db.list_events(min(int(request.args.get("limit", 100)), 500)))


@app.get("/api/settings")
def get_settings():
    return jsonify(values=settings.current(), defaults=settings.DEFAULTS, placeholders=settings.PLACEHOLDERS)


@app.put("/api/settings")
def put_settings():
    return jsonify(values=settings.update(_json()))


@app.post("/api/settings/reset")
def reset_settings():
    return jsonify(values=settings.reset(_json().get("keys", [])))


def _draft():
    """Saved settings with unsaved changes from the request applied (validated, not stored)."""
    draft = _json()
    return {**settings.current(), **settings.validate(draft)}


@app.post("/api/settings/preview")
def preview():
    conf = _draft()
    messages = {kind: notify.render_message(kind, monitor.sample_fields(kind), conf) for kind in db.RULE_KINDS}
    fields = {**monitor.sample_fields("above"), "message": messages["above"]}
    url, method, headers, body = notify.build_request(fields, conf)
    return jsonify(messages=messages, request={"url": url, "method": method, "headers": headers, "body": body})


@app.post("/api/test-notify")
def test_notify():
    conf = _draft()
    fields = {**monitor.sample_fields("above"),
              "message": "Testnachricht von Stockradar – die Benachrichtigung funktioniert."}
    with db.tx() as con:
        event_id = db.add_event(con, "test", fields["message"], fields)
    error = notify.deliver(event_id, conf)
    if error:
        raise BadRequest(f"Senden an {conf['notify_url']} fehlgeschlagen: {error}")
    return jsonify(ok=True)
