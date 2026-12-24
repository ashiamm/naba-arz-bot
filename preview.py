"""Send sample posts to the admin only. Nothing is posted to the channel or saved."""
import asyncio
import os

import bot


def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"].strip()
    admin = os.environ["ADMIN_CHAT_ID"].strip()
    bot.save_seen = lambda state: None
    state = {"links": [], "fingerprints": [], "titles": [], "archive": bot.load_seen().get("archive", [])}
    candidates = bot.get_unseen_news_batch(state, limit=30)
    chosen = bot.pick_important(candidates, state, os.environ.get("GROQ_API_KEY", "").strip())
    for news in chosen[:3]:
        try:
            text, engine = bot.analyze_and_rewrite_smart(news, os.environ.get("GROQ_API_KEY", "").strip())
            text += f"\n{bot.source_line(news)}\n\n{bot.categorize(news)}"
            print(f"--- PREVIEW ({engine}) | {news['title']}\n{news['summary'][:300]}\n>>>\n{text}")
            asyncio.run(bot.send_to_telegram(token, admin, "🧪 پیش‌نمایش\n\n" + text, news.get("image_url")))
        except Exception as exc:
            print(f"[PREVIEW ERROR] {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
