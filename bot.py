import asyncio
import html
import json
import logging
import os

import requests
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from database import Database

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# Telegram's HTTP client logs full request URLs, which contain the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

log = logging.getLogger("avito-monitor")

BOT_TOKEN = os.environ["BOT_TOKEN"]
APISH_KEY = os.environ["APISH_KEY"]
POLL_INTERVAL_MINUTES = int(os.getenv("POLL_INTERVAL_MINUTES", "480"))
SEARCH_QUERY = os.getenv("SEARCH_QUERY", "срочно")
LOCATION = os.getenv("AVITO_LOCATION", "rossiya")
CATEGORY = os.getenv("AVITO_CATEGORY", "avtomobili")
DB_PATH = os.getenv("DB_PATH", "data.sqlite3")
DEBUG_RESPONSE_PATH = os.getenv("DEBUG_RESPONSE_PATH", "debug_response.json")
ENABLE_API_SCANS = os.getenv("ENABLE_API_SCANS", "false").casefold() in {
    "1", "true", "yes", "on"
}

# Filter IDs discovered in the user's API.SH response.
YEAR_FILTER_ID = "164669"
MILEAGE_FILTER_ID = "2687"
MIN_YEAR = "2021"
MAX_MILEAGE = "160000"

API_URL = "https://api.api.sh/avito/v1/search"
db = Database(DB_PATH)


def _log_filter_schema(payload):
    """Log filter metadata returned by API.SH; does not assume filter IDs."""
    containers = [("root", payload)]

    # Some APIs wrap the actual response inside "data".
    nested = payload.get("data")
    if isinstance(nested, dict):
        containers.append(("data", nested))

    found_any = False
    for container_name, container in containers:
        filters = container.get("filters")
        if filters is None:
            log.info(
                "API_FILTER_SCHEMA: container=%s filters field is absent; keys=%s",
                container_name,
                sorted(str(key) for key in container.keys()),
            )
            continue

        if not isinstance(filters, list):
            log.info(
                "API_FILTER_SCHEMA: container=%s filters_type=%s",
                container_name,
                type(filters).__name__,
            )
            continue

        log.info(
            "API_FILTER_SCHEMA: container=%s filters_count=%s",
            container_name,
            len(filters),
        )
        for item in filters:
            if not isinstance(item, dict):
                continue

            name = str(
                item.get("name")
                or item.get("title")
                or item.get("label")
                or ""
            )
            normalized = name.casefold()
            if any(word in normalized for word in ("год", "пробег", "year", "mileage")):
                found_any = True
                # Log only schema metadata, not the full listing response.
                log.info(
                    "AUTO_FILTER_SCHEMA: %s",
                    {
                        "id": item.get("id"),
                        "name": item.get("name"),
                        "title": item.get("title"),
                        "label": item.get("label"),
                        "type": item.get("type"),
                        "values": item.get("values"),
                        "value": item.get("value"),
                        "min": item.get("min"),
                        "max": item.get("max"),
                    },
                )

    if not found_any:
        log.info(
            "AUTO_FILTER_SCHEMA: no year/mileage filter names found in returned filter lists"
        )


def _search_avito(query=None):
    params = {
        "location": LOCATION,
        "category": CATEGORY,
        "sort": "newest",
        "page": 1,
        # Avito numeric ranges: "2021-" = 2021 and newer;
        # "-160000" = mileage up to 160,000 km.
        f"params[{YEAR_FILTER_ID}]": f"{MIN_YEAR}-",
        f"params[{MILEAGE_FILTER_ID}]": f"-{MAX_MILEAGE}",
    }
    if query:
        params["q"] = query

    response = requests.get(
        API_URL,
        params=params,
        headers={"x-api-key": APISH_KEY},
        timeout=90,
    )
    response.raise_for_status()
    payload = response.json()

    if not isinstance(payload, dict):
        raise RuntimeError("API.SH returned an unexpected response format")

    if payload.get("success") is False:
        raise RuntimeError(payload.get("error", "API.SH returned an error"))

    # Temporary diagnostic: tells us whether the API exposes year/mileage filters.
    _log_filter_schema(payload)
    return payload


def _badge_text(badges):
    parts = []
    if isinstance(badges, list):
        for badge in badges:
            if isinstance(badge, str):
                parts.append(badge)
            elif isinstance(badge, dict):
                parts.extend(
                    str(value)
                    for value in badge.values()
                    if isinstance(value, (str, int, float))
                )
    elif isinstance(badges, str):
        parts.append(badges)
    return " ".join(parts)


def _is_urgent(item):
    title = str(item.get("title") or "")
    description = str(item.get("description") or "")
    badges = _badge_text(item.get("badges"))
    text = f"{title}\n{description}\n{badges}".casefold()
    return "срочно" in text or "urgent" in text


def _extract_listings(payload):
    listings = payload.get("listings")
    if isinstance(listings, list):
        return listings

    for key in ("items", "results", "data"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict) and isinstance(value.get("listings"), list):
            return value["listings"]
    return []


def _format_listing(item):
    title = html.escape(str(item.get("title") or "Объявление Авито"))
    price = html.escape(str(item.get("price_text") or item.get("price") or "Цена не указана"))
    location = html.escape(str(item.get("location") or item.get("address") or "Место не указано"))

    description = str(item.get("description") or "").strip()
    if len(description) > 500:
        description = description[:497] + "..."
    description = html.escape(description)

    url = str(item.get("url") or "")
    safe_url = html.escape(url, quote=True)
    badges = html.escape(_badge_text(item.get("badges"))[:250])
    published = html.escape(str(item.get("published") or item.get("published_text") or ""))

    lines = [f"<b>{title}</b>", f"💰 {price}", f"📍 {location}"]
    if published:
        lines.append(f"🕒 {published}")
    if badges:
        lines.append(f"🏷 {badges}")
    if description:
        lines.append(description)
    if safe_url.startswith("https://www.avito.ru/"):
        lines.append(f'<a href="{safe_url}">Открыть на Авито</a>')
    return "\n".join(lines)


def _save_debug_response(keyword_payload, badge_payload):
    """Save raw API.SH responses for local inspection after an explicitly enabled scan."""
    try:
        debug_data = {
            "keyword_response": keyword_payload,
            "badge_response": badge_payload,
        }
        with open(DEBUG_RESPONSE_PATH, "w", encoding="utf-8") as file:
            json.dump(debug_data, file, ensure_ascii=False, indent=2, default=str)
        log.info("Saved API.SH debug response to %s", DEBUG_RESPONSE_PATH)
    except Exception:
        log.exception("Could not save API.SH debug response")


async def run_scan(app: Application):
    keyword_payload = await asyncio.to_thread(_search_avito, SEARCH_QUERY)
    badge_payload = await asyncio.to_thread(_search_avito, None)
    _save_debug_response(keyword_payload, badge_payload)

    merged = {}
    for source, payload in (("keyword", keyword_payload), ("badge", badge_payload)):
        for item in _extract_listings(payload):
            listing_id = str(item.get("id") or item.get("url") or "")
            if not listing_id:
                continue
            if source == "keyword" or _is_urgent(item):
                merged[listing_id] = item

    sent_count = 0
    recipients = db.get_chat_ids()
    log.info("Telegram recipients registered: %s", len(recipients))

    for listing_id, item in merged.items():
        if db.was_sent(listing_id):
            continue

        if not recipients:
            log.info(
                "No Telegram chats registered yet; skipping notification for %s",
                listing_id,
            )
            continue

        message = _format_listing(item)
        delivered = False
        for chat_id in recipients:
            try:
                await app.bot.send_message(
                    chat_id=chat_id,
                    text=message,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=False,
                )
                delivered = True
            except Exception:
                log.exception("Could not send listing %s to chat %s", listing_id, chat_id)

        if delivered:
            db.mark_sent(listing_id, str(item.get("url") or ""))
            sent_count += 1

    credits = int(keyword_payload.get("credits_used", 5) or 5) + int(
        badge_payload.get("credits_used", 5) or 5
    )
    log.info(
        "Scan complete: %s keyword results + badge scan, %s notifications, %s credits",
        len(_extract_listings(keyword_payload)),
        sent_count,
        credits,
    )
    return len(merged), sent_count, credits


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat is None or update.message is None:
        return

    chat_id = update.effective_chat.id
    db.add_chat(chat_id)
    recipients = db.get_chat_ids()
    log.info(
        "Telegram /start received; chat_id=%s; registered_chats=%s",
        chat_id,
        len(recipients),
    )

    await update.message.reply_text(
        "Готово, этот чат подключён к мониторингу.\n\n"
        "Ищу объявления в категории «Автомобили» по всей России, "
        "где встречается «срочно» или есть соответствующая пометка.\n\n"
        "/check — проверить сейчас\n"
        "/status — настройки мониторинга"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    recipients = db.get_chat_ids()
    scans_state = "ВКЛЮЧЕНЫ" if ENABLE_API_SCANS else "ОТКЛЮЧЕНЫ"
    await update.message.reply_text(
        "Мониторинг активен.\\n"
        f"Регион: {LOCATION}\\n"
        f"Категория: {CATEGORY}\\n"
        f"Поисковое слово: {SEARCH_QUERY}\\n"
        f"Интервал: {POLL_INTERVAL_MINUTES} мин.\\n"
        f"Зарегистрировано чатов: {len(recipients)}\\n"
        f"Год выпуска: от {MIN_YEAR}\\n"
        f"Пробег: до {int(MAX_MILEAGE):,} км\\n"
        f"Запросы API.SH: {scans_state}"
    )


async def check_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ENABLE_API_SCANS:
        await update.message.reply_text(
            "Запросы к API.SH сейчас отключены — кредиты не расходуются. "
            "Для включения нужно установить ENABLE_API_SCANS=true в настройках хостинга."
        )
        return

    await update.message.reply_text("Запускаю проверку Авито…")
    try:
        total, sent, credits = await run_scan(context.application)
        await update.message.reply_text(
            f"Проверка завершена.\n"
            f"Получено объявлений: {total}\n"
            f"Отправлено новых уведомлений: {sent}\n"
            f"Кредитов потрачено: {credits}"
        )
    except Exception as exc:
        log.exception("Manual scan failed")
        await update.message.reply_text(
            f"Не удалось проверить Авито: {html.escape(str(exc)[:700])}"
        )


async def background_scanner(app: Application):
    while True:
        try:
            await run_scan(app)
        except Exception:
            log.exception("Background scan failed")
        await asyncio.sleep(max(5, POLL_INTERVAL_MINUTES) * 60)


async def post_init(app: Application):
    if ENABLE_API_SCANS:
        app.bot_data["scanner_task"] = asyncio.create_task(background_scanner(app))
        log.info("API.SH scans enabled; background scanner started")
    else:
        log.info("API.SH scans disabled; no credits will be spent")


async def post_shutdown(app: Application):
    task = app.bot_data.get("scanner_task")
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def main():
    db.initialize()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("check", check_now))
    log.info("Bot starting; interval=%s minutes", POLL_INTERVAL_MINUTES)
    app.run_polling()


if __name__ == "__main__":
    main()
