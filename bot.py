import asyncio
import html
import logging
import os
from datetime import datetime, timezone

import requests
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

from database import Database

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("avito-monitor")

BOT_TOKEN = os.environ["BOT_TOKEN"]
APISH_KEY = os.environ["APISH_KEY"]
POLL_INTERVAL_MINUTES = int(os.getenv("POLL_INTERVAL_MINUTES", "480"))
SEARCH_QUERY = os.getenv("SEARCH_QUERY", "срочно")
LOCATION = os.getenv("AVITO_LOCATION", "rossiya")
CATEGORY = os.getenv("AVITO_CATEGORY", "avtomobili")
DB_PATH = os.getenv("DB_PATH", "data.sqlite3")

API_URL = "https://api.api.sh/avito/v1/search"
db = Database(DB_PATH)



def _search_avito(query=None):
    params = {
        "location": LOCATION,
        "category": CATEGORY,
        "sort": "newest",
        "page": 1,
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
        filters = payload.get("filters", [])
    for f in filters:
        name = str(f.get("name") or "").casefold()
        if "год" in name or "пробег" in name:
            log.info(
                "AUTO_FILTER_SCHEMA: %s",
                {
                    "id": f.get("id"),
                    "name": f.get("name"),
                    "type": f.get("type"),
                    "values": f.get("values"),
                },
            )
    if payload.get("success") is False:
        raise RuntimeError(payload.get("error", "API.SH returned an error"))
    return payload


def _badge_text(badges):
    parts = []
    if isinstance(badges, list):
        for badge in badges:
            if isinstance(badge, str):
                parts.append(badge)
            elif isinstance(badge, dict):
                parts.extend(str(v) for v in badge.values() if isinstance(v, (str, int, float)))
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
    # API.SH currently documents the result array as "listings".
    listings = payload.get("listings")
    if isinstance(listings, list):
        return listings
    # Defensive fallback in case the response wrapper changes.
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



async def run_scan(app: Application):
    # Search by the word "срочно" in the title/description.
    keyword_payload = await asyncio.to_thread(_search_avito, SEARCH_QUERY)
    # Also inspect the newest general car listings for the dedicated urgency badge.
    badge_payload = await asyncio.to_thread(_search_avito, None)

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

    for listing_id, item in merged.items():
        if db.was_sent(listing_id):
            continue

        if not recipients:
            log.info("No Telegram chats registered yet; skipping notification for %s", listing_id)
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

    credits = int(keyword_payload.get("credits_used", 5) or 5) + int(badge_payload.get("credits_used", 5) or 5)
    log.info(
        "Scan complete: %s keyword results + badge scan, %s notifications, %s credits",
        len(_extract_listings(keyword_payload)), sent_count, credits
    )
    return len(merged), sent_count, credits


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    db.add_chat(chat_id)
    await update.message.reply_text(
        "Готово, этот чат подключён к мониторингу.\n\n"
        "Ищу объявления в категории «Автомобили» по всей России, "
        "где встречается «срочно» или есть соответствующая пометка.\n\n"
        "/check — проверить сейчас\n"
        "/status — настройки мониторинга"
    )


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Мониторинг активен.\n"
        f"Регион: {LOCATION}\n"
        f"Категория: {CATEGORY}\n"
        f"Поисковое слово: {SEARCH_QUERY}\n"
        f"Интервал: {POLL_INTERVAL_MINUTES} мин."
    )


async def check_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
        await update.message.reply_text(f"Не удалось проверить Авито: {html.escape(str(exc)[:700])}")


async def background_scanner(app: Application):
    # First scan begins immediately after the bot starts.
    while True:
        try:
            await run_scan(app)
        except Exception:
            log.exception("Background scan failed")
        await asyncio.sleep(max(5, POLL_INTERVAL_MINUTES) * 60)


async def post_init(app: Application):
    app.bot_data["scanner_task"] = asyncio.create_task(background_scanner(app))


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
