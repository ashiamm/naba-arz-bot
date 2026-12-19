import argparse
import json
import os
import sys
import time
from pathlib import Path

import feedparser
import requests
import schedule

STATE_FILE = Path("seen_news.json")

# منابع RSS نمونه؛ در صورت نیاز می‌توانید آدرس‌های خودتان را اضافه یا تغییر دهید
RSS_FEEDS = [
    "https://cointelegraph.com/rss",
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
]

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "llama-3.1-8b-instant"


def load_seen_news() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {str(item) for item in raw}
        if isinstance(raw, dict) and isinstance(raw.get("seen"), list):
            return {str(item) for item in raw["seen"]}
    except Exception as exc:
        print(f"Warning: could not read {STATE_FILE}: {exc}", file=sys.stderr)
    return set()


def save_seen_news(seen: set[str]) -> None:
    # نگه داشتن حداکثر ۵۰۰ شناسه آخر برای سبک ماندن فایل وضعیت
    trimmed = list(seen)[-500:]
    STATE_FILE.write_text(
        json.dumps(trimmed, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def summarize_with_groq(title: str, summary: str, api_key: str) -> str:
    if not api_key:
        clean_summary = summary.strip()
        return f"📰 {title}\n\n{clean_summary[:500]}" if clean_summary else f"📰 {title}"

    prompt = (
        "خبر زیر را به زبان فارسی روان، دقیق و کوتاه برای یک کانال خبری حوزه‌ی ارز و بازار "
        "خلاصه و تنظیم کن. فقط متن خبر را برگردان و از مقدمه‌های اضافه استفاده نکن:\n\n"
        f"عنوان: {title}\n"
        f"متن: {summary[:1200]}"
    )

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": "You are a concise Persian financial and crypto news editor."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 350,
    }

    try:
        resp = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"].strip()
        if content:
            return content
    except Exception as exc:
        print(f"Warning: Groq summarization failed: {exc}", file=sys.stderr)

    return f"📰 {title}\n\n{summary.strip()[:400]}".strip()


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    channel_url: str = "",
) -> bool:
    final_text = text
    if channel_url:
        final_text = f"{final_text}\n\n📢 {channel_url}"

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": final_text[:4096],
        "disable_web_page_preview": False,
    }

    try:
        resp = requests.post(url, json=payload, timeout=20)
        resp.raise_for_status()
        result = resp.json()
        if not result.get("ok"):
            print(f"Telegram API error: {result}", file=sys.stderr)
            return False
        return True
    except Exception as exc:
        print(f"Error sending Telegram message: {exc}", file=sys.stderr)
        return False


def get_entry_id(entry: dict) -> str:
    return str(
        entry.get("id")
        or entry.get("guid")
        or entry.get("link")
        or entry.get("title")
        or ""
    ).strip()


def run_cycle() -> None:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    groq_api_key = os.getenv("GROQ_API_KEY", "").strip()
    channel_url = os.getenv("CHANNEL_URL", "").strip()

    if not bot_token or not chat_id:
        print("Error: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required.", file=sys.stderr)
        sys.exit(1)

    seen = load_seen_news()
    updated = False
    new_count = 0

    for feed_url in RSS_FEEDS:
        parsed = feedparser.parse(feed_url)
        entries = getattr(parsed, "entries", []) or []

        # بررسی از قدیمی‌تر به جدیدتر برای حفظ ترتیب زمانی در کانال
        for entry in reversed(entries[:10]):
            entry_id = get_entry_id(entry)
            if not entry_id or entry_id in seen:
                continue

            title = str(entry.get("title", "")).strip()
            summary = str(entry.get("summary", "") or entry.get("description", "")).strip()
            link = str(entry.get("link", "")).strip()

            formatted_news = summarize_with_groq(title, summary, groq_api_key)
            if link:
                formatted_news = f"{formatted_news}\n🔗 {link}"

            if send_telegram_message(bot_token, chat_id, formatted_news, channel_url):
                seen.add(entry_id)
                updated = True
                new_count += 1
                time.sleep(1.5)

            # محدودیت تعداد ارسال در هر چرخه برای جلوگیری از اسپم یا طولانی شدن اجرا
            if new_count >= 5:
                break

        if new_count >= 5:
            break

    if updated or not STATE_FILE.exists():
        save_seen_news(seen)

    print(f"Cycle finished. Sent {new_count} new item(s).")


def main() -> None:
    parser = argparse.ArgumentParser(description="NABZ ARZ News Bot")
    parser.add_argument("--once", action="store_true", help="Run a single fetch-and-send cycle")
    args = parser.parse_args()

    if args.once:
        run_cycle()
        return

    run_cycle()
    schedule.every(15).minutes.do(run_cycle)
    while True:
        schedule.run_pending()
        time.sleep(1)


if __name__ == "__main__":
    main()
