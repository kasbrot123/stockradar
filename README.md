# Stock Radar

Watches stock prices from Yahoo Finance and sends a message over HTTP when a
limit is hit. Stocks, limits and the notification are managed in a web UI
that also works on a phone.

![Watchlist with price, daily change, 5-day range and rules; one stock opened for editing](docs/screenshot_watchlist.png)

<details>
<summary>Settings page: notification request, message texts, history</summary>

![Settings page with notification URL, body template, live preview and message texts](docs/screenshot_settings.png)

</details>

## Rules

Each stock can have any number of rules:

| Rule        | Fires when                                                           |
|-------------|----------------------------------------------------------------------|
| Kurs über   | current price ≥ limit                                                |
| Kurs unter  | current price ≤ limit                                                |
| Anstieg ≥ % | rise vs. previous close (or vs. the low of the last 5 trading days)  |
| Fall ≥ %    | fall vs. previous close (or vs. the high of the last 5 trading days) |

Price limits can be set in the stock's own currency or in your home currency
(default EUR). The price is converted with the current exchange rate from
Yahoo (e.g. `USDEUR=X`). Switching a rule's currency in the UI converts its value.
Percent rules always use the stock's own currency.

What happens after a rule fires:

- **Without the checkbox:** the rule deactivates itself. Re-enable it in the UI.
- **Price limits with "dynamisch":** the upper and lower limit form a band around
  the price that follows it. When one side fires, both move to the current price
  ± the distance (default 5 %). If the stock has no limit on the other side, a
  dynamic one is created, so you also notice when the price turns around.
  Example: upper limit 213, price rises to 220 → alert, new upper limit 231,
  lower limit 209. Fixed (not dynamic) or disabled limits are never moved.
- **Percent rules with "täglich wiederholen":** fire at most once per trading day.

Alerts that could not be delivered are retried on the next checks (up to 10 times).

The switch in front of each ticker pauses the whole stock: it is not checked
anymore, and its rules keep their settings for when you switch it on again.
"Inaktive ausblenden" above the list hides paused stocks and stocks without
any active rule.

**Check interval:** default 10 minutes, minimum 1 minute. Use 5 minutes or more:
Yahoo Finance has no official limit, but blocks for a while after too many
requests ("Too Many Requests"). Each check makes one request per active stock,
plus exchange rates.

## Notification

Configured on the settings page (`EINSTELLUNGEN`):

- URL, method (POST/PUT) and headers
- Body template. With a JSON content type, placeholders inside JSON strings are
  filled in safely, so the result is always valid JSON. Default:

  ```json
  { "recipient": "user", "message": "{message}" }
  ```

- Message texts per rule type, e.g.
  `{name} ({ticker}) ist über deinem Limit {limit} {limit_currency}. Aktuell: {limit_price} {limit_currency}. {action}`

The settings page shows a live preview of the messages and the request, a
button to send a test message, and the history of all messages.

Placeholders: `{message}` (only in the body), `{name}`, `{ticker}`, `{rule}`,
`{price}`, `{currency}`, `{price_home}`, `{home_currency}`, `{limit}`,
`{limit_currency}`, `{limit_price}`, `{change}`, `{base}`, `{reference}`,
`{action}`, `{date}`, `{time}`.

## Telegram

Stockradar can send alerts directly to Telegram through the Telegram Bot API.
No extra software is needed; it is a normal POST request.

**1. Create a bot**

In Telegram, open a chat with [@BotFather](https://t.me/BotFather), send
`/newbot` and follow the steps. At the end you get a token like
`123456789:AAH...`. Keep it secret: anyone with the token can control the bot.

**2. Start a chat with your bot**

Open your new bot (BotFather links it) and send it any message, e.g. `/start`.
A bot cannot write to you before you have written to it.

**3. Find your chat ID**

Open this address in the browser, with your token filled in:

```
https://api.telegram.org/bot<TOKEN>/getUpdates
```

In the answer, look for `"chat":{"id":123456789,...}`. That number is your chat ID.
If the answer is empty (`"result":[]`), send the bot another message and reload.

For a group: add the bot to the group, send a command in the group such as
`/start@YourBotName`, then reload `getUpdates`. Group IDs are negative, e.g. `-1001234567890`.

**4. Enter it in Stockradar**

On the settings page under `BENACHRICHTIGUNG`:

| Field   | Value                                                   |
|---------|---------------------------------------------------------|
| URL     | `https://api.telegram.org/bot<TOKEN>/sendMessage`       |
| METHODE | `POST`                                                  |
| HEADER  | `Content-Type: application/json`                        |
| BODY    | see below                                               |

```json
{
  "chat_id": "123456789",
  "text": "{message}"
}
```

Press `TEST SENDEN`; the test message should arrive in Telegram. Then `SPEICHERN`.

Optional fields in the body:

- `"disable_notification": true`: deliver silently, without sound
- `"parse_mode": "HTML"` together with e.g. `"text": "<b>{ticker}</b> {message}"`
  for bold text. Only use it if your message texts contain no `<`, `>` or `&`
  characters, otherwise Telegram rejects the message.

**Troubleshooting** (the error is shown after `TEST SENDEN` and in the history)

| Error                                  | Cause                                                    |
|----------------------------------------|----------------------------------------------------------|
| `HTTP 401: Unauthorized`               | wrong token in the URL                                   |
| `HTTP 400: Bad Request: chat not found`| wrong chat ID, or you never wrote to the bot             |
| `HTTP 403: Forbidden: bot was blocked by the user` | you blocked the bot; unblock it in Telegram  |
| `CERTIFICATE_VERIFY_FAILED`            | Python cannot verify HTTPS; on Linux install `ca-certificates`, on macOS run `Install Certificates.command` of your Python installation |

The token is part of the URL and is visible on the settings page, so set
`STOCKRADAR_PASSWORD` if others can reach the web UI.

## Setup

Stockradar only sends alerts while it is running, so it fits best on a machine
that is always on: a home server, NAS or Raspberry Pi. On a desktop it works
the same way, but only while the computer is on.

Two ways to run it:

- **Docker:** recommended for servers and NAS systems (Synology, Unraid, ...)
  and for anyone who already has Docker.
- **Python:** simplest on a desktop without Docker; needs Python 3.10 or newer.

After starting, open `http://<server>:7337` (on the same computer:
`http://localhost:7337`). Keyboard: `1` watchlist, `2` settings, `/` search.

### Docker

A ready-made image for x86 and ARM (Raspberry Pi, most NAS) is published at
`ghcr.io/kasbrot123/stockradar`. You only need two files:

```
mkdir stockradar && cd stockradar
curl -O https://raw.githubusercontent.com/kasbrot123/stockradar/main/docker-compose.yml
curl -o .env https://raw.githubusercontent.com/kasbrot123/stockradar/main/.env.example
```

Edit `.env` before the first start, then run `docker compose up -d`:

- `STOCKRADAR_PASSWORD`: replace the example password `changepassword1`.
  As long as it is in use, the web UI shows a red warning. The user name is
  `broker` (`STOCKRADAR_USER`).
- `TZ`: your time zone.
- `PUID` / `PGID` (Linux/NAS): the user that should own the files in `./data`.
  `id` shows yours; the default 1000 is the first user on most Linux systems.
- `STOCKRADAR_PORT`: the port on this machine, if 7337 is already taken.

Your settings live only in `.env`, so `docker-compose.yml` can be replaced by a
newer version without losing them. Keep `.env` private: it contains your password.
In a clone of this repository, `.env` is ignored by git.

Database and cache are stored in the folder `data` next to `docker-compose.yml`.
They survive updates and `docker compose down`; back up this folder to keep
your stocks and settings.

Update to a new version:

```
docker compose pull
docker compose up -d
```

Every change on `main` becomes a new version automatically (1.0.0, 1.0.1, ...),
but only if the image passed a smoke test: it must start, answer, create its
database and accept the login. `latest` always points to the newest version
that passed. To stay on a version, use its number in `docker-compose.yml`, e.g.
`ghcr.io/kasbrot123/stockradar:1.0.3`. The settings page shows the running version.

To build the image yourself instead, clone the repository and run
`docker compose up -d --build` in it.

Logs: `docker compose logs -f`

**Notification URL:** `http://0.0.0.0:3030/send` in `.env` is
only an example; enter the IP address of the machine running your notification
service (e.g. `http://192.168.1.20:3030/send`), there or later on the settings
page. Inside the container, `127.0.0.1` and `localhost` mean the container
itself, not your computer. Telegram and other internet services work unchanged.

**Importing an old `aktien_config.json`:** copy it into the `data` folder
before the first start (or later, while the watchlist is still empty, followed
by `docker compose restart`).

### Python

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python stockradar.py
```

On Windows use `.venv\Scripts\pip` and `.venv\Scripts\python` instead.

An existing `aktien_config.json` in the same folder is imported on first start.

### Notes for both

The old `aktien_config.json` is only imported while the database is still empty;
after that it is not used anymore. Databases from older versions are migrated
automatically.

### Environment variables

Only needed for things that must be known before the web UI runs:

| Variable              | Default         |                                       |
|-----------------------|-----------------|---------------------------------------|
| `STOCKRADAR_PORT`     | `7337`          | web UI port                           |
| `STOCKRADAR_HOST`     | `0.0.0.0`       | `127.0.0.1` = only local access       |
| `STOCKRADAR_PASSWORD` | *(empty)*       | password for the web UI; empty = no login |
| `STOCKRADAR_USER`     | `broker`        | user name for the web UI              |
| `STOCKRADAR_DB`       | `stockradar.db` | database file                         |

`STOCKRADAR_NOTIFY_URL`, `STOCKRADAR_RECIPIENT` and `STOCKRADAR_INTERVAL` only
set the initial values of the settings page. In Docker, `PUID` and `PGID` set
the owner of the files in `./data` (default `1000`).

Set a password if the server is reachable by others, and do not expose the UI
to the internet directly.

With Docker, set them in `.env` (see `.env.example`).

### systemd service (Linux without Docker)

To start Stockradar automatically on a Linux server without Docker,
create `/etc/systemd/system/stockradar.service`:

```
[Unit]
Description=Stockradar
After=network-online.target

[Service]
WorkingDirectory=/opt/stockradar
ExecStart=/opt/stockradar/.venv/bin/python stockradar.py
Environment=STOCKRADAR_PASSWORD=change-me
Restart=always

[Install]
WantedBy=multi-user.target
```

```
sudo systemctl enable --now stockradar
```

## Code

- `stockradar.py`: entry point, starts the check loop and the web server
- `radar/monitor.py`: Yahoo prices, exchange rates, rule evaluation, alerts
- `radar/notify.py`: message templates, HTTP request, retry
- `radar/settings.py`: settings stored in the database, defaults, validation
- `radar/db.py`: SQLite schema, migrations, JSON import
- `radar/web.py`: JSON API
- `radar/static/`: web UI (`index.html`, `app.css`, `app.js`)
- `Dockerfile`, `docker-compose.yml`, `docker-entrypoint.sh`, `.env.example`: container setup
- `.github/workflows/docker.yml`: on every push to `main`: build, smoke test,
  then publish as the next version and `latest`
- `scripts/smoke-test.sh`: the smoke test; runs locally too:
  `docker build -t stockradar:smoke . && bash scripts/smoke-test.sh stockradar:smoke`
