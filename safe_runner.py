"""Safer entry point for scheduled NABZ ARZ publishing."""
import argparse
import asyncio
import html
import json
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import bot as core
from telegram import Bot

_original_send = core.send_to_telegram


def plain_text(value):
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = re.sub(r"</(?:p|div)>", "\n", value, flags=re.I)
    return html.unescape(re.sub(r"<[^>]*>", "", value))


def chunks(text, size=3500):
    while text:
        if len(text) <= size:
            yield text
            return
        cut = text.rfind("\n", 0, size)
        if cut < size // 3:
            cut = text.rfind(" ", 0, size)
        if cut < size // 3:
            cut = size
        yield text[:cut].strip()
        text = text[cut:].strip()


async def safe_send(token, channel_id, html_text, image_url="", article_url="", reply_markup=None):
    text = plain_text(html_text)
    if len(text) <= 1000:
        try:
            return await _original_send(token, channel_id, html_text, image_url, article_url, reply_markup)
        except Exception as exc:
            print(f"[DELIVERY] Rich-text failed; retrying plain text: {exc}")
    client = Bot(token=token)
    picture = image_url or (core.fetch_og_image(article_url) if article_url else "")
    if picture:
        try:
            await client.send_photo(chat_id=channel_id, photo=picture,
                                    caption="📰 NABZ ARZ | متن کامل خبر در پیام بعدی")
        except Exception as exc:
            print(f"[DELIVERY] Image unavailable: {exc}")
    parts = list(chunks(text))
    for idx, part in enumerate(parts):
        await client.send_message(chat_id=channel_id, text=part,
                                  disable_web_page_preview=True,
                                  reply_markup=reply_markup if idx == len(parts) - 1 else None)


def state_date():
    return datetime.now(ZoneInfo("Asia/Tehran")).date().isoformat()


def digest():
    token, chat_id, channel_url, groq_key = core.load_tokens()
    state = core.load_seen()
    cur_date = state_date()
    marker_file = "digest_state.json"
    try:
        with open(marker_file, encoding="utf-8") as file:
            last_date = json.load(file).get("last_digest_date")
    except (OSError, ValueError, AttributeError):
        last_date = None
    if last_date == cur_date:
        print(f"[DIGEST] Already sent on {cur_date} Tehran date")
        return
    recent = [p for p in state.get("posted", [])
              if isinstance(p, dict) and p.get("time", 0) >= time.time() - 86400]
    if not recent:
        print("[DIGEST] No posted news to summarize")
        return
    body = ""
    if len(recent) >= 3 and groq_key:
        from requests import post
        prompt = ("فقط براساس خبرهای داده‌شده، حداکثر پنج خبر مهم بازار ارز، طلا و رمزارز را "
                  "به فارسی در خطوط کوتاه با 🔹 خلاصه کن. عدد یا پیش‌بینی تازه نساز:\n" +
                  "\n".join(f"- {p.get('title','')}: {p.get('summary','')}" for p in recent[-30:]))
        for model in core.GROQ_MODELS:
            try:
                response = post(core.GROQ_API_URL,
                                headers={"Authorization": f"Bearer {groq_key}"},
                                json={"model": model, "messages": [{"role": "user", "content": prompt}],
                                      "temperature": 0.2, "max_tokens": 1500,
                                      "reasoning_effort": "low"}, timeout=35)
                response.raise_for_status()
                body = (response.json()["choices"][0]["message"].get("content") or "").strip()
                if body:
                    break
            except Exception as exc:
                print(f"[DIGEST] {model}: {exc}")
    if not body:
        selections = recent[-5:]
        body = "\n".join("🔹 " + str(p.get("title", "خبر بازار")) for p in selections)
    msg = ("☀️ <b>خلاصهٔ صبحگاهی NABZ ARZ</b>\n\n" +
           html.escape(body) + "\n\n" + core.DISCLAIMER)
    asyncio.run(safe_send(token, chat_id, msg,
                          reply_markup=core.build_channel_keyboard(channel_url)))
    with open(marker_file, "w", encoding="utf-8") as file:
        json.dump({"last_digest_date": cur_date}, file)
    print(f"[DIGEST] Posted and recorded: {cur_date}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--digest", action="store_true")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    core.send_to_telegram = safe_send
    if args.digest:
        digest()
    elif args.once:
        core.job()
    else:
        parser.error("Specify --once or --digest")


if __name__ == "__main__":
    main()
