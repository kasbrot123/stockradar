"""Settings edited in the web UI, stored in the database."""

import json
import re
import threading

from . import config, db

DEFAULTS = {
    # Notification request
    "notify_url": config.DEFAULT_NOTIFY_URL,
    "notify_method": "POST",
    "notify_headers": "Content-Type: application/json",
    "notify_body": json.dumps({"recipient": config.DEFAULT_RECIPIENT, "message": "{message}"}, indent=2),
    # Message texts per rule kind
    "msg_above": "{name} ({ticker}) ist über deinem Limit {limit} {limit_currency}. "
                 "Aktuell: {limit_price} {limit_currency}. {action}",
    "msg_below": "{name} ({ticker}) ist unter deinem Limit {limit} {limit_currency}. "
                 "Aktuell: {limit_price} {limit_currency}. {action}",
    "msg_pct_up": "{name} ({ticker}) {change} % {reference} ({base} → {price} {currency}). "
                  "Regel: {limit} %. {action}",
    "msg_pct_down": "{name} ({ticker}) {change} % {reference} ({base} → {price} {currency}). "
                    "Regel: {limit} %. {action}",
    # General
    "home_currency": "EUR",
    "check_interval": config.DEFAULT_INTERVAL,
    # Defaults for new rules
    "default_auto_adjust": True,
    "default_adjust_pct": 5.0,
    "default_reference": "prev_close",
    "default_limit_currency": "home",   # home | stock
}

# Placeholders that can be used in message texts and in the request body.
PLACEHOLDERS = {
    "message": "Fertiger Nachrichtentext (nur im Body)",
    "name": "Name der Aktie",
    "ticker": "Ticker, z. B. NVDA",
    "rule": "Regelart, z. B. „Kurs über“",
    "price": "Aktueller Kurs in Aktienwährung",
    "currency": "Aktienwährung",
    "price_home": "Aktueller Kurs in Heimatwährung",
    "home_currency": "Heimatwährung",
    "limit": "Limit (Preis oder Prozent)",
    "limit_currency": "Währung des Limits",
    "limit_price": "Aktueller Kurs in Limit-Währung",
    "change": "Änderung in %, mit Vorzeichen",
    "base": "Bezugskurs der Prozent-Regel",
    "reference": "„seit Vortagesschluss“ / „vom Wochentief“ / „vom Wochenhoch“",
    "action": "Was mit der Regel passiert ist",
    "date": "Datum",
    "time": "Uhrzeit",
}

_lock = threading.Lock()
_cache = {}


class SettingsError(ValueError):
    pass


def load():
    stored = db.load_settings()
    with _lock:
        _cache.clear()
        _cache.update(DEFAULTS)
        _cache.update({k: v for k, v in stored.items() if k in DEFAULTS})


def get(key):
    with _lock:
        return _cache.get(key, DEFAULTS[key])


def current():
    with _lock:
        return dict(_cache or DEFAULTS)


def parse_headers(text):
    headers = {}
    for line in str(text).splitlines():
        if not line.strip():
            continue
        if ":" not in line:
            raise SettingsError(f"Header ohne Doppelpunkt: „{line.strip()}“")
        name, value = line.split(":", 1)
        headers[name.strip()] = value.strip()
    return headers


def is_json(headers):
    return any(k.lower() == "content-type" and "json" in v.lower() for k, v in headers.items())


def validate(values):
    """Checks and normalizes a (partial) settings dict. Raises SettingsError."""
    out = {}
    for key, value in values.items():
        if key not in DEFAULTS:
            continue
        if key == "notify_url":
            value = str(value).strip()
            if not re.match(r"^https?://", value):
                raise SettingsError("URL muss mit http:// oder https:// beginnen")
        elif key == "notify_method":
            value = str(value).upper()
            if value not in ("POST", "PUT"):
                raise SettingsError("Methode muss POST oder PUT sein")
        elif key == "notify_headers":
            parse_headers(value)
        elif key == "notify_body" or key.startswith("msg_"):
            value = str(value)
            if not value.strip():
                raise SettingsError("Vorlage darf nicht leer sein")
        elif key == "home_currency":
            value = str(value).strip().upper()
            if not re.match(r"^[A-Z]{3}$", value):
                raise SettingsError("Heimatwährung: dreistelliger Code, z. B. EUR")
        elif key == "check_interval":
            try:
                value = int(value)
            except (TypeError, ValueError):
                raise SettingsError("Intervall muss eine Zahl sein")
            if value < 60:
                raise SettingsError("Intervall mindestens 60 Sekunden")
        elif key == "default_auto_adjust":
            value = bool(value)
        elif key == "default_adjust_pct":
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise SettingsError("Abstand muss eine Zahl sein")
            if value <= 0:
                raise SettingsError("Abstand muss größer als 0 sein")
        elif key == "default_reference":
            if value not in db.REFERENCES:
                raise SettingsError("Unbekannter Bezug")
        elif key == "default_limit_currency":
            if value not in ("home", "stock"):
                raise SettingsError("Unbekannte Limit-Währung")
        out[key] = value

    merged = {**current(), **out}
    headers = parse_headers(merged["notify_headers"])
    if is_json(headers):
        try:
            json.loads(merged["notify_body"])
        except json.JSONDecodeError as e:
            raise SettingsError(f"Body ist kein gültiges JSON: {e.msg} (Zeile {e.lineno})")
    return out


def update(values):
    clean = validate(values)
    db.save_settings(clean)
    load()
    return current()


def reset(keys):
    return update({k: DEFAULTS[k] for k in keys if k in DEFAULTS})
