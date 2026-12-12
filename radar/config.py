"""Startup settings from environment variables.

Everything else (notification, message texts, interval, ...) is edited in the
web UI and stored in the database, see radar/settings.py. The environment
variables below marked "default" only seed those values on first start.
"""

import os


def _env(name, default):
    value = os.environ.get(name)
    return value if value not in (None, "") else default


VERSION = _env("STOCKRADAR_VERSION", "dev")
DB_PATH = _env("STOCKRADAR_DB", "stockradar.db")
LEGACY_JSON = _env("STOCKRADAR_LEGACY_JSON", "aktien_config.json")

# Web UI
HOST = _env("STOCKRADAR_HOST", "0.0.0.0")
PORT = int(_env("STOCKRADAR_PORT", "7337"))
# If a password is set, the web UI asks for user name and password (HTTP Basic Auth).
USER = _env("STOCKRADAR_USER", "broker")
PASSWORD = _env("STOCKRADAR_PASSWORD", "")
# The placeholder password from docker-compose.yml; the UI warns while it is in use.
EXAMPLE_PASSWORD = "changepassword1"
PASSWORD_IS_EXAMPLE = PASSWORD == EXAMPLE_PASSWORD

# Defaults for the settings page
DEFAULT_NOTIFY_URL = _env("STOCKRADAR_NOTIFY_URL", "http://127.0.0.1:3030/send")
DEFAULT_RECIPIENT = _env("STOCKRADAR_RECIPIENT", "user")
DEFAULT_INTERVAL = int(_env("STOCKRADAR_INTERVAL", "600"))
