# Avito Urgent Monitor

Telegram bot that checks public Avito car listings across Russia via API.SH and sends matching listings to Telegram.

## Features

- Searches the `avtomobili` category across `rossiya`.
- Uses the Avito search keyword `срочно` and checks returned listing badges/title/short description.
- Sends new matching listings to Telegram.
- Stores sent listing IDs and subscribed chat IDs in SQLite to avoid duplicates.
- `/start`, `/status`, and `/check` commands.
- Default scan interval: 8 hours.

## Environment variables

- `BOT_TOKEN` — token from @BotFather.
- `APISH_KEY` — API key from API.SH.
- `POLL_INTERVAL_MINUTES` — scan interval, default `480`.
- `SEARCH_QUERY` — default `срочно`.
- `AVITO_LOCATION` — default `rossiya`.
- `AVITO_CATEGORY` — default `avtomobili`.
- `DB_PATH` — SQLite database path.

## Run locally

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt

# Set BOT_TOKEN and APISH_KEY in your environment, then:
python bot.py
```

Open the bot in Telegram and send `/start`.

## Deploy

Use a persistent Python worker/container (not a short-lived serverless function). Set `BOT_TOKEN` and `APISH_KEY` as secret environment variables. Set a persistent disk/volume for `data.sqlite3`; otherwise the duplicate database may be lost on redeploy/restart.

## API credits

API.SH documents 5 credits per Avito search call. Each cycle makes two calls: one keyword search (`срочно`) and one newest-listings scan for the dedicated urgency badge. At an 8-hour interval this is about 180 calls / 900 credits in a 30-day month. Manual `/check` calls use 10 additional credits each.

## Matching note

The bot makes two searches per cycle: (1) keyword search for `срочно`, which Avito applies to listing text; (2) the newest general car listings, checking their `badges` for the dedicated urgency mark. It does not request full listing details for every result, to avoid spending another 5 credits per listing. The badge scan inspects the first 50 newest listings; a very high volume of new listings between scans could push some older badge-only listings off that page.

## Important

Keep API keys and Telegram tokens in deployment secrets. Never commit `.env` or paste keys into chat.
