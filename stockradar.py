#!/usr/bin/env python3
"""
Stockradar: watches stock prices and sends a message over HTTP when a limit
is hit. Stocks and limits are managed in a small web UI.

Run:  python stockradar.py
Then open http://<server>:7337 in the browser.

Settings are environment variables, see radar/config.py and the README.
"""

import logging
import signal
import sys

from radar import config, db, monitor, settings
from radar.web import app


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    log = logging.getLogger("stockradar")
    logging.getLogger("waitress.queue").setLevel(logging.ERROR)
    # `docker stop` / systemd send SIGTERM: exit right away instead of being killed after a timeout
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    try:
        db.init()
    except db.DatabaseError as e:
        log.error("%s", e)
        sys.exit(1)
    settings.load()
    db.import_legacy_json_if_empty(config.LEGACY_JSON)
    monitor.start()

    if not config.PASSWORD:
        log.warning("STOCKRADAR_PASSWORD is not set: the web UI is open to everyone who can reach it.")
    elif config.PASSWORD_IS_EXAMPLE:
        log.warning("STOCKRADAR_PASSWORD is still the example password '%s': please change it.", config.EXAMPLE_PASSWORD)
    log.info("Stockradar %s, web UI on http://%s:%d, notifications to %s",
             config.VERSION, config.HOST, config.PORT, settings.get("notify_url"))

    try:
        from waitress import serve
    except ImportError:
        app.run(host=config.HOST, port=config.PORT)
    else:
        serve(app, host=config.HOST, port=config.PORT, threads=4)


if __name__ == "__main__":
    main()
