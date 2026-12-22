"""Safety wrapper for NABZ ARZ scheduled and manually dispatched jobs."""
import argparse
import asyncio
from datetime import datetime
import html
import re
from zoneinfo import ZoneInfo

import requests
from telegram import Bot
from telegram.constants import ParseMode

import bot as newsbot

DIGEST_PREFIX = "__NABZ_DIGEST__"


def plain_text(value):
    return html.unescape(re.sub(r"<[^>]*>", "", value))


def pieces(value, limit=3900):
    """Split exceptionally long posts as safe plain-text chunks, never inside HTML."""
    value = plain_text(value)
    chunks = []
    while value:
        if len(value) <= limit:
            chunks.append(value)
            break
        pos = value.rfind("\n", 0, limit)
        if pos < limit // 2:
            pos = value.rfind(" ", 0, limit)
        if pos < limit // 2:
            pos = limit
        chunks.append(value[:pos].strip())
        value = value[pos:].strip()
    return [chunk for chunk in chunks if chunk]


async def safe_send(token, channel_id, html_text, image_url="", article_url="", reply_markup=None):
    """Keep full post, with image when available; never truncate HTML markup."""
    client = Bot(token=token)
    visible = plain_text(html_text)
    image = (image_url or "").strip()
    if not image and article_url:
        image = newsbot.fetch_og_image(article_url)
    image_sent = False
    if image:
        try:
            response = requests.get(image, headers=newsbot.HTTP_HEADERS, timeout=15)
            response.raise_for_status()
            if response.content and (response.headers.get("Content-Type", "").lower().startswith("image/") or not response.headers.get("Content-Type")):
                import io
                stream = io.BytesIO(response.content)
                stream.name = "news.jpg"
                if len(visible) <= 1000:
                    await client.send_photo(chat_id=channel_id, photo=stream, caption=html_text,
                                            parse_mode=ParseMode.HTML, reply_markup=reply_markup)
                    return
                headline = visible.split("\n", 1)[0][:200]
                await client.send_photo(chat_id=channel_id, photo=stream, caption=headline)
                image_sent = True
        except Exception as exc:
            print(f"[PHOTO WARNING] {exc}")
    if len(visible) <= 3900:
        await client.send_message(chat_id=channel_id, text=html_text, parse_mode=ParseMode.HTML,
                                  disable_web_page_preview=True, reply_markup=reply_markup)
    else:
        for index, part in enumerate(pieces(html_text)):
            await client.send_message(chat_id=channel_id, text=part,
                                      disable_web_page_preview=True,
                                      reply_markup=reply_markup if index == 0 else None)


def digest_once():
    from time import time
    token, chat, url, key = newsbot.load_tokens()
    state = newsbot.load_seen()
    today = datetime.now(ZoneInfo("Asia/Tehran")).date().isoformat()
    marker = DIGEST_PREFIX + today
    posted = state.get("posted", [])
    if any(item.get("title") == marker for item in posted if isinstance(item, dict)):
        print("[DIGEST] Already sent today; skipping.")
        return
    cutoff = time() - 24 * 3600
    items = [p for p in posted if isinstance(p, dict) and
             isinstance(p.get("time"), (int, float)) and p["time"] >= cutoff and
             not str(p.get("title", "")).startswith(DIGEST_PREFIX) and p.get("title")][-30:]
    if not items:
        print("[DIGEST] No posted news in the last 24 hours; skipping.")
        return
    selected = items[-5:]
    generated = ""
    if key:
        prompt = ("از این خبرها حداکثر پنج تیتر کوتاه فارسی بساز؛ فقط بر اساس متن منبع، "
                  "بدون پیش‌بینی، بدون اعداد ساختگی، هر خط با 🔹 شروع شود:\n" +
                  "\n".join(f"- {p['title']}: {p.get('summary', '')}" for p in items))
        for model in newsbot.GROQ_MODELS:
            try:
                result = requests.post(newsbot.GROQ_API_URL,
                                       headers={"Authorization": f"Bearer {key}"},
                                       json={"model": model, "messages": [{"role": "user", "content": prompt}],
                                             "temperature": 0.2, "max_tokens": 1200,
                                             "reasoning_effort": "low"}, timeout=35)
                result.raise_for_status()
                generated = (result.json().get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
                if generated:
                    break
            except Exception as exc:
                print(f"[DIGEST MODEL WARNING] {model}: {exc}")
    if not generated:
        generated = "\n".join("🔹 " + newsbot._translate_to_persian_fallback(p["title"]) for p in selected)
    message = "☀️ <b>خلاصهٔ صبحگاهی NABZ ARZ</b>\n\n" + html.escape(generated[:3500]) + "\n\n" + newsbot.DISCLAIMER
    asyncio.run(safe_send(token, chat, message, reply_markup=newsbot.build_channel_keyboard(url)))
    state.setdefault("posted", []).append({"time": int(time()), "title": marker, "summary": ""})
    newsbot.save_seen(state)
    print("[DIGEST] Published and recorded.")


def main():
    parser = argparse.ArgumentParser()
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--once", action="store_true")
    action.add_argument("--digest", action="store_true")
    args = parser.parse_args()
    newsbot.send_to_telegram = safe_send
    if args.digest:
        digest_once()
    else:
        newsbot.job()


if __name__ == "__main__":
    main()
