"""Background loop: fetch prices from Yahoo, evaluate rules, send alerts."""

import logging
import threading
import time
from datetime import datetime

import yfinance as yf

from . import db, notify, settings

log = logging.getLogger("stockradar")

ABS_KINDS = ("above", "below")
PCT_KINDS = ("pct_up", "pct_down")
KIND_LABEL = {"above": "Kurs über", "below": "Kurs unter", "pct_up": "Anstieg", "pct_down": "Fall"}
PAUSE_BETWEEN_TICKERS = 1.0  # seconds, to stay friendly with Yahoo

# Yahoo quotes some exchanges in sub-units, e.g. London in pence (GBp).
SUBUNITS = {"GBp": ("GBP", 0.01), "GBX": ("GBP", 0.01), "ZAc": ("ZAR", 0.01), "ILA": ("ILS", 0.01)}

wake = threading.Event()
state = {"last_run": None, "next_run": None, "running": False}


def fmt(value, digits=None):
    """German number format: 1.234,56"""
    if value is None:
        return "–"
    if digits is None:
        digits = 2 if abs(value) >= 1 else 4
    text = f"{value:,.{digits}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def signed(value, digits=1):
    return ("+" if value >= 0 else "−") + fmt(abs(value), digits)


def price_round(value):
    return round(value, 2 if value >= 1 else 4)


# ---------------------------------------------------------------- Yahoo

def fx_rate(src, dst, cache=None):
    """Factor to convert an amount in `src` into `dst`."""
    if not src or not dst:
        raise LookupError("Währung unbekannt")
    if src == dst:
        return 1.0
    (s, fs), (d, fd) = SUBUNITS.get(src, (src.upper(), 1.0)), SUBUNITS.get(dst, (dst.upper(), 1.0))
    if s == d:
        return fs / fd
    cache = {} if cache is None else cache
    if s + d not in cache:
        hist = yf.Ticker(f"{s}{d}=X").history(period="5d", interval="1d")
        closes = hist["Close"].dropna() if not hist.empty else []
        if len(closes) == 0:
            raise LookupError(f"Kein Wechselkurs {s}/{d}")
        cache[s + d] = float(closes.iloc[-1])
    return cache[s + d] * fs / fd


def fetch_quote(ticker, fx_cache=None):
    """Current price, previous close, range of the last 5 trading days, rate to home currency."""
    t = yf.Ticker(ticker)
    hist = t.history(period="1mo", interval="1d", auto_adjust=False)
    if not hist.empty:
        hist = hist.dropna(subset=["Close"])
    if len(hist) < 2:
        raise LookupError(f"Keine Kursdaten für '{ticker}' gefunden")
    meta = t.history_metadata or {}
    week = hist.tail(5)
    quote = {
        "ticker": ticker,
        "price": float(hist["Close"].iloc[-1]),
        "prev_close": float(hist["Close"].iloc[-2]),
        "week_high": float(week["High"].max()),
        "week_low": float(week["Low"].min()),
        "session": hist.index[-1].date().isoformat(),
        "currency": meta.get("currency"),
        "name": meta.get("longName") or meta.get("shortName") or ticker,
        "fx_rate": None,
    }
    try:
        quote["fx_rate"] = fx_rate(quote["currency"], settings.get("home_currency"), fx_cache)
    except Exception as e:
        log.warning("%s: %s", ticker, e)
    return quote


def search(query):
    """Look up tickers by company name."""
    if not hasattr(yf, "Search"):
        return []
    quotes = yf.Search(query, max_results=8, news_count=0).quotes
    return [
        {
            "ticker": q.get("symbol"),
            "name": q.get("longname") or q.get("shortname") or q.get("symbol"),
            "exchange": q.get("exchDisp") or q.get("exchange"),
            "type": q.get("typeDisp") or q.get("quoteType"),
        }
        for q in quotes
        if q.get("symbol")
    ]


# ---------------------------------------------------------------- rules

def pct_base(rule, quote):
    if rule["reference"] == "week":
        return quote["week_low"] if rule["kind"] == "pct_up" else quote["week_high"]
    return quote["prev_close"]


def evaluate(rule, quote, limit_price):
    """True if the rule fires. `limit_price` is the price in the rule's currency."""
    kind, threshold = rule["kind"], rule["threshold"]
    if kind == "above":
        return limit_price >= threshold
    if kind == "below":
        return limit_price <= threshold
    change = (quote["price"] / pct_base(rule, quote) - 1) * 100
    return change >= threshold if kind == "pct_up" else -change >= threshold


def build_fields(rule, stock, quote, limit_price, action):
    """Placeholder values for message texts and the request body."""
    kind = rule["kind"]
    currency = stock.get("currency") or quote.get("currency") or ""
    if kind in PCT_KINDS:
        base = pct_base(rule, quote)
        reference = ("vom Wochentief" if kind == "pct_up" else "vom Wochenhoch") \
            if rule["reference"] == "week" else "seit Vortagesschluss"
        limit, limit_currency = fmt(rule["threshold"], 1), "%"
    else:
        base, reference = quote["prev_close"], "seit Vortagesschluss"
        limit, limit_currency = fmt(rule["threshold"]), rule.get("currency") or currency
    now = datetime.now()
    fx = quote.get("fx_rate")
    return {
        "name": stock["name"],
        "ticker": stock["ticker"],
        "rule": KIND_LABEL[kind],
        "price": fmt(quote["price"]),
        "currency": currency,
        "price_home": fmt(quote["price"] * fx) if fx else "–",
        "home_currency": settings.get("home_currency"),
        "limit": limit,
        "limit_currency": limit_currency,
        "limit_price": fmt(limit_price),
        "change": signed((quote["price"] / base - 1) * 100),
        "base": fmt(base),
        "reference": reference,
        "action": action,
        "date": now.strftime("%d.%m.%Y"),
        "time": now.strftime("%H:%M"),
    }


def band_limit(kind, price, pct):
    """New dynamic limit `pct` percent above (kind=above) or below the price."""
    return price_round(price * (1 + pct / 100) if kind == "above" else price * (1 - pct / 100))


def adjust_counterpart(con, rule, stock, quote, limit_price, fx_cache):
    """Dynamic limits work as a band around the price: when one side fires, the
    dynamic limits on the other side follow the price too. If the stock has no
    limit on the other side at all, a dynamic one is created. Fixed or disabled
    limits on the other side are left alone. Returns a text for the message."""
    opposite = "below" if rule["kind"] == "above" else "above"
    label = "Unteres" if opposite == "below" else "Oberes"
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM rules WHERE stock_id = ? AND kind = ? AND auto_adjust = 1 AND active = 1",
        (stock["id"], opposite))]

    if not rows:
        if con.execute("SELECT 1 FROM rules WHERE stock_id = ? AND kind = ?", (stock["id"], opposite)).fetchone():
            return ""
        new = band_limit(opposite, limit_price, rule["adjust_pct"])
        db.add_rule(con, stock["id"], opposite, new, auto_adjust=True, adjust_pct=rule["adjust_pct"],
                    currency=rule["currency"])
        return f"{label} Limit angelegt: {fmt(new)} {rule['currency'] or stock.get('currency') or ''}."

    parts = []
    for other in rows:
        try:
            price = limit_price_for(other, stock, quote, fx_cache)
        except Exception as e:
            log.warning("%s: %s", stock["ticker"], e)
            continue
        new = band_limit(opposite, price, other["adjust_pct"])
        con.execute("UPDATE rules SET threshold = ? WHERE id = ?", (new, other["id"]))
        parts.append(f"{fmt(new)} {other['currency'] or stock.get('currency') or ''}")
    return f"{label} Limit: {', '.join(parts)}." if parts else ""


def fire(con, rule, stock, quote, limit_price, fx_cache=None):
    """Adjust or deactivate the rule and record the alert. Returns the event id."""
    threshold, active = rule["threshold"], 1
    limit_currency = rule["currency"] or stock.get("currency") or ""
    if not rule["auto_adjust"]:
        active = 0
        action = "Regel wurde deaktiviert."
    elif rule["kind"] in ABS_KINDS:
        threshold = band_limit(rule["kind"], limit_price, rule["adjust_pct"])
        action = f"Neues Limit: {fmt(threshold)} {limit_currency}."
        other = adjust_counterpart(con, rule, stock, quote, limit_price, fx_cache)
        if other:
            action += " " + other
    else:
        action = "Nächste Meldung frühestens am nächsten Handelstag."

    fields = build_fields(rule, stock, quote, limit_price, action)
    message = notify.render_message(rule["kind"], fields)
    con.execute(
        "UPDATE rules SET threshold = ?, active = ?, last_fired_at = ?, last_fired_session = ? WHERE id = ?",
        (threshold, active, db.now(), quote["session"], rule["id"]),
    )
    log.info("ALERT %s", message)
    return db.add_event(con, "alert", message, fields, stock_id=stock["id"], rule_id=rule["id"])


def limit_price_for(rule, stock, quote, fx_cache):
    """Current price in the currency the rule's limit is set in."""
    stock_currency = stock.get("currency") or quote["currency"]
    rule_currency = rule["currency"] or stock_currency
    if rule["kind"] in PCT_KINDS or rule_currency == stock_currency:
        return quote["price"]
    if rule_currency == settings.get("home_currency") and quote["fx_rate"]:
        return quote["price"] * quote["fx_rate"]
    return quote["price"] * fx_rate(stock_currency, rule_currency, fx_cache)


def check_stock(stock, fx_cache):
    try:
        quote = fetch_quote(stock["ticker"], fx_cache)
    except Exception as e:
        log.warning("%s: %s", stock["ticker"], e)
        with db.tx() as con:
            con.execute("UPDATE stocks SET last_error = ?, last_checked = ? WHERE id = ?",
                        (str(e), db.now(), stock["id"]))
        db.bump()
        return []

    event_ids, errors = [], []
    with db.tx() as con:
        stock["currency"] = stock["currency"] or quote["currency"]
        rule_ids = [r["id"] for r in con.execute(
            "SELECT id FROM rules WHERE stock_id = ? AND active = 1 ORDER BY id", (stock["id"],))]
        for rule_id in rule_ids:
            # read each rule fresh: a dynamic limit that fired may have moved the other side
            row = con.execute("SELECT * FROM rules WHERE id = ? AND active = 1", (rule_id,)).fetchone()
            if not row:
                continue
            rule = dict(row)
            if rule["kind"] in PCT_KINDS and rule["last_fired_session"] == quote["session"]:
                continue  # already reported for this trading day
            try:
                limit_price = limit_price_for(rule, stock, quote, fx_cache)
            except Exception as e:
                errors.append(str(e))
                continue
            if evaluate(rule, quote, limit_price):
                event_ids.append(fire(con, rule, stock, quote, limit_price, fx_cache))
        con.execute(
            """UPDATE stocks SET last_price = ?, prev_close = ?, week_high = ?, week_low = ?, fx_rate = ?,
                      currency = ?, last_checked = ?, last_error = ?
               WHERE id = ?""",
            (quote["price"], quote["prev_close"], quote["week_high"], quote["week_low"], quote["fx_rate"],
             stock["currency"], db.now(), "; ".join(errors) or None, stock["id"]),
        )
    db.bump()
    return event_ids


def run_cycle():
    notify.retry_unsent()
    with db.tx() as con:
        stocks = [dict(r) for r in con.execute(
            """SELECT * FROM stocks
               WHERE active = 1 AND id IN (SELECT stock_id FROM rules WHERE active = 1) ORDER BY id""")]
    log.info("Checking %d stocks: %s", len(stocks), ", ".join(s["ticker"] for s in stocks))
    fx_cache = {}
    for i, stock in enumerate(stocks):
        if i:
            time.sleep(PAUSE_BETWEEN_TICKERS)
        for event_id in check_stock(stock, fx_cache):
            notify.deliver(event_id)


def loop():
    while True:
        state["running"] = True
        db.bump()
        try:
            run_cycle()
        except Exception:
            log.exception("Check cycle failed")
        interval = settings.get("check_interval")
        state.update(running=False, last_run=db.now(), next_run=time.time() + interval)
        db.bump()
        wake.wait(interval)
        wake.clear()


def start():
    threading.Thread(target=loop, name="monitor", daemon=True).start()


# ---------------------------------------------------------------- preview

SAMPLE_STOCK = {"id": None, "name": "Nvidia", "ticker": "NVDA", "currency": "USD"}
SAMPLE_QUOTE = {"price": 215.30, "prev_close": 204.50, "week_high": 230.10, "week_low": 198.20,
                "currency": "USD", "fx_rate": 0.92, "session": ""}
SAMPLE_RULES = {
    "above": {"kind": "above", "threshold": 180.0, "currency": "EUR", "reference": "prev_close"},
    "below": {"kind": "below", "threshold": 220.0, "currency": "USD", "reference": "prev_close"},
    "pct_up": {"kind": "pct_up", "threshold": 5.0, "currency": None, "reference": "prev_close"},
    "pct_down": {"kind": "pct_down", "threshold": 5.0, "currency": None, "reference": "week"},
}
SAMPLE_ACTIONS = {
    "above": "Neues Limit: 207,98 EUR. Unteres Limit: 188,18 EUR.",
    "below": "Regel wurde deaktiviert.",
    "pct_up": "Nächste Meldung frühestens am nächsten Handelstag.",
    "pct_down": "Regel wurde deaktiviert.",
}


def sample_fields(kind):
    rule = SAMPLE_RULES[kind]
    limit_price = SAMPLE_QUOTE["price"] * (SAMPLE_QUOTE["fx_rate"] if rule["currency"] == "EUR" else 1)
    return build_fields(rule, SAMPLE_STOCK, SAMPLE_QUOTE, limit_price, SAMPLE_ACTIONS[kind])
