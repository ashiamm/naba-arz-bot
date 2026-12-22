"""Safety layer for NABZ ARZ delivery. Keeps the existing RSS/editor pipeline intact."""
import argparse
import asyncio
import html
import re
import time

import bot


async def safe_send(token, channel_id, html_text, image_url="", article_url="", reply_markup=None):
    """Avoid chopping HTML; keep the picture even when the post needs separate text."""
    client = bot.Bot(token=token)
    # Existing pipeline generates escaped Telegram HTML. For oversized posts,
    # deliberately send plain text chunks rather than risking unbalanced tags.
    visible = html.unescape(re.sub(r"<[^>]*>", "", html_text))
    if image_url or article_url:
        image = (image_url or "").strip()
        if not image and article_url:
            image = bot.fetch_og_image(article_url)
        if image:
            try:
                import io
                import requests
                response = requests.get(image, headers=bot.HTTP_HEADERS, timeout=15)
                response.raise_for_status()
                if response.content and (response.headers.get("Content-Type", "").startswith("image/") or not response.headers.get("Content-Type")):
                    data = io.BytesIO(response.content)
                    data.name = "news.jpg"
                    if len(visible) <= 950:
                        await client.send_photo(chat_id=channel_id, photo=data, caption=html_text, parse_mode=bot.ParseMode.HTML, reply_markup=reply_markup)
                        return
                    title = visible.splitlines()[0][:180]
                    await client.send_photo(chat_id=channel_id, photo=data, caption=title)
            except Exception as error:
                print(f"[PHOTO WARNING] {error}")

    # Preserve original clickable link and formatting for reasonably sized posts.
    if len(visible) <= 3900:
        await client.send_message(chat_id=channel_id, text=html_text, parse_mode=bot.ParseMode.HTML, disable_web_page_preview=True, reply_markup=reply_markup)
        return

    # Only unusually long posts lose HTML formatting, not content.
    remaining = visible
    while remaining:
        if len(remaining) <= 3500:
            chunk, remaining = remaining, ""
        else:
            boundary = remaining.rfind("\n", 0, 3500)
            if boundary < 1000:
                boundary = remaining.rfind(" ", 0, 3500)
            if boundary < 1000:
                boundary = 3500
            chunk, remaining = remaining[:boundary], remaining[boundary:].lstrip()
        await client.send_message(chat_id=channel_id, text=chunk, disable_web_page_preview=True, reply_markup=reply_markup if not remaining else None)


def safe_digest():
    token, channel_id, channel_url, groq_key = bot.load_tokens()
    state = bot.load_seen()
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 12600))
    if state.get("last_digest_date") == today:
        print("[DIGEST] Already posted for Tehran date", today)
        return
    since = time.time() - 86400
    items = [p for p in state.get("posted", []) if isinstance(p, dict) and p.get("time", 0) >= since][-30:]
    if not items:
        print("[DIGEST] No posted news in prior 24h; no empty digest sent.")
        return

    body = None
    if groq_key:
        listing = "\n".join(f"- {p.get('title', '')}: {p.get('summary', '')}" for p in items)
        prompt = "این خبرها را در حداکثر پنج خط، دقیق و به فارسی خلاصه کن. فقط از داده‌های موجود استفاده کن و آمار یا پیش‌بینی تازه نساز:\n" + listing
        for model in bot.GROQ_MODELS:
            try:
                response = bot.requests.post(bot.GROQ_API_URL, headers={"Authorization": f"Bearer {groq_key}"}, json={"model": model, "messages": [{"role": "user", "content": prompt}], "reasoning_effort": "low", "max_tokens": 1200}, timeout=35)
                response.raise_for_status()
                body = (response.json()["choices"][0]["message"].get("content") or "").strip()
                if body:
                    break
            except Exception as error:
                print(f"[DIGEST MODEL WARNING] {model}: {error}")
    if not body:
        # Fallback reports headlines verbatim, without invented analysis.
        body = "\n".join("🔹 " + str(p.get("title", "")) for p in items[-5:])
    message = "☀️ <b>خلاصهٔ صبحگاهی NABZ ARZ</b>\n\n" + html.escape(body) + "\n\n" + bot.DISCLAIMER
    asyncio.run(safe_send(token, channel_id, message, reply_markup=bot.build_channel_keyboard(channel_url)))
    state["last_digest_date"] = today
    # Preserve digest flag when saving; bot.save_seen trims known keys.
    # Write both state and digest marker atomically as a single JSON file.
    import json
    import os
    import tempfile
    path = bot.SEEN_FILE
    state["posted"] = state.get("posted", [])[-100:]
    fd, temporary = tempfile.mkstemp(prefix=".news-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(state, file, ensure_ascii=False, indent=2)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    print("[DIGEST] Posted for", today)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--digest", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    bot.send_to_telegram = safe_send
    if args.digest:
        safe_digest()
    else:
        bot.job()


if __name__ == "__main__":
    main()
