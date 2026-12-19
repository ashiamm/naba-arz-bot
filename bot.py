import argparse
import asyncio
import hashlib
import html
import io
import json
import os
import re
import time
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlsplit, urlunsplit

import feedparser
import requests
import schedule
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

try:
    from google.colab import userdata
    IN_COLAB = True
except ImportError:
    userdata = None
    IN_COLAB = False

GROQ_MODEL = "openai/gpt-oss-20b"
GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_COOLDOWN_SECONDS = 300

SEEN_FILE = "seen_news.json"
CHECK_INTERVAL_MINUTES = 15
MAX_POSTS_PER_RUN = 2
POST_DELAY_SECONDS = 3
TITLE_SIMILARITY_THRESHOLD = 0.85
MAX_STORED_TITLES = 500
MAX_PHOTO_CAPTION_LEN = 1000

RSS_FEEDS = [
    "https://www.cnbc.com/id/10000664/device/rss/rss.html",
    "https://www.cnbc.com/id/15839069/device/rss/rss.html",
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    "https://feeds.marketwatch.com/marketwatch/topstories/",
    "https://feeds.marketwatch.com/marketwatch/bulletins/",
    "https://feeds.bbci.co.uk/news/business/rss.xml",
    "https://news.google.com/rss/search?q=when:24h+(forex+OR+currency+OR+dollar+OR+gold+OR+crude+oil+OR+central+bank+OR+interest+rate+OR+inflation+OR+stock+market+OR+crypto)&hl=en-US&gl=US&ceid=US:en",
]

FINANCIAL_EXACT_KEYWORDS = (
    "economy", "economic", "inflation", "cpi", "ppi", "gdp", "recession",
    "fed", "federal reserve", "ecb", "boe", "boj", "pboc",
    "interest rate", "rate cut", "rate hike", "monetary policy", "fiscal",
    "stocks", "wall street", "s&p", "nasdaq", "dow", "equities", "ipo", "earnings",
    "forex", "dollar", "usd", "euro", "eur", "yen", "yuan", "currency", "currencies",
    "gold", "silver", "crude oil", "brent", "commodities", "commodity",
    "crypto", "bitcoin", "tariff", "tariffs", "unemployment", "payroll", "retail sales",
    "treasury", "yield", "yields", "bonds", "central bank", "stock market"
)

NON_FINANCIAL_NOISE = (
    "gen z", "millennials", "boomers", "adulthood", "turning 30", "dating",
    "relationship", "celebrity", "movie", "tv show", "fashion", "recipe", "horoscope",
    "sports", "football", "basketball", "tennis", "wedding"
)

groq_disabled_until = 0.0


def _get_secret(key):
    if IN_COLAB and userdata is not None:
        try:
            val = userdata.get(key)
            if val is not None and str(val).strip():
                return str(val).strip()
        except Exception:
            pass
    return os.environ.get(key, "").strip()


def load_tokens():
    token = _get_secret("TELEGRAM_BOT_TOKEN") or _get_secret("TELEGRAM_TOKEN")
    channel_id = _get_secret("TELEGRAM_CHAT_ID") or _get_secret("CHANNEL_ID")
    channel_url = _get_secret("CHANNEL_URL")
    groq_api_key = _get_secret("GROQ_API_KEY")

    if token.count(":") != 1:
        raise ValueError("TELEGRAM_BOT_TOKEN format is wrong! It must contain exactly one ':'")
    if not channel_id:
        raise ValueError("TELEGRAM_CHAT_ID is empty!")

    if not channel_url and channel_id.startswith("@"):
        channel_url = f"https://t.me/{channel_id[1:]}"

    return token, channel_id, channel_url, groq_api_key


def normalize_link(link):
    if not link:
        return ""
    parts = urlsplit(link.strip())
    clean_path = re.sub(r"/+$", "", parts.path)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), clean_path, "", ""))


def make_content_fingerprint(title, summary):
    normalized = re.sub(r"\W+", " ", f"{title} {summary}".lower()).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def load_seen():
    default_state = {"links": [], "fingerprints": [], "titles": []}
    if not os.path.exists(SEEN_FILE):
        return default_state
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return {"links": [normalize_link(x) for x in data if x], "fingerprints": [], "titles": []}
        if isinstance(data, dict):
            return {
                "links": [normalize_link(x) for x in data.get("links", []) if x],
                "fingerprints": list(data.get("fingerprints", [])),
                "titles": list(data.get("titles", [])),
            }
    except Exception:
        pass
    return default_state


def save_seen(seen_state):
    trimmed = {
        "links": list(dict.fromkeys(seen_state.get("links", [])))[-2000:],
        "fingerprints": list(dict.fromkeys(seen_state.get("fingerprints", [])))[-2000:],
        "titles": list(dict.fromkeys(seen_state.get("titles", [])))[-MAX_STORED_TITLES:],
    }
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def is_duplicate_news(seen_state, link, title, summary):
    norm_link = normalize_link(link)
    fp = make_content_fingerprint(title, summary)
    clean_title = re.sub(r"\W+", " ", (title or "").lower()).strip()

    if norm_link and norm_link in set(seen_state.get("links", [])):
        return True
    if fp in set(seen_state.get("fingerprints", [])):
        return True
    if clean_title:
        for old_title in seen_state.get("titles", [])[-200:]:
            if SequenceMatcher(None, clean_title, old_title).ratio() >= TITLE_SIMILARITY_THRESHOLD:
                return True
    return False


def mark_news_seen(seen_state, link, title, summary):
    norm_link = normalize_link(link)
    fp = make_content_fingerprint(title, summary)
    clean_title = re.sub(r"\W+", " ", (title or "").lower()).strip()
    if norm_link:
        seen_state.setdefault("links", []).append(norm_link)
    if fp:
        seen_state.setdefault("fingerprints", []).append(fp)
    if clean_title:
        seen_state.setdefault("titles", []).append(clean_title)


def extract_image_url(entry, base_link=""):
    for field in ("media_content", "media_thumbnail"):
        items = entry.get(field)
        if isinstance(items, list):
            for item in items:
                u = (item.get("url") or "").strip()
                if u:
                    return urljoin(base_link, u) if base_link else u

    for lk in entry.get("links") or []:
        rel = (lk.get("rel") or "").lower()
        mtype = (lk.get("type") or "").lower()
        href = (lk.get("href") or "").strip()
        if href and (mtype.startswith("image/") or rel == "enclosure"):
            if not mtype or mtype.startswith("image/"):
                return urljoin(base_link, href) if base_link else href

    raw_html = entry.get("summary") or entry.get("description") or ""
    if raw_html:
        unescaped = html.unescape(raw_html)
        match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', unescaped, flags=re.IGNORECASE)
        if match:
            u = match.group(1).strip()
            if u and not u.startswith("data:"):
                return urljoin(base_link, u) if base_link else u

    return ""


def fetch_og_image(article_url):
    if not article_url:
        return ""
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = requests.get(article_url, headers=headers, timeout=10)
        if resp.status_code != 200:
            return ""
        m = re.search(
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            resp.text,
            flags=re.IGNORECASE,
        )
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
                resp.text,
                flags=re.IGNORECASE,
            )
        return urljoin(article_url, html.unescape(m.group(1).strip())) if m else ""
    except Exception:
        return ""


def clean_html_text(raw_text):
    if not raw_text:
        return ""
    text = html.unescape(raw_text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _has_term(text, term):
    pattern = r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)"
    return re.search(pattern, text) is not None


def is_financial_news(title, summary, link):
    haystack = f"{title} {summary} {link}".lower()
    if any(_has_term(haystack, noise) for noise in NON_FINANCIAL_NOISE):
        return False
    return any(_has_term(haystack, kw) for kw in FINANCIAL_EXACT_KEYWORDS)


def get_unseen_news_batch(seen_state, limit=MAX_POSTS_PER_RUN):
    found = []
    batch_links = set()
    batch_fps = set()

    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            if getattr(feed, "bozo", False) and not getattr(feed, "entries", None):
                print(f"[RSS WARNING] Invalid or unreachable feed: {url}")
                continue

            for entry in feed.entries[:15]:
                raw_link = (entry.get("link") or "").strip()
                norm_link = normalize_link(raw_link)
                title = clean_html_text(entry.get("title", ""))
                raw_summary = entry.get("summary", entry.get("description", ""))
                summary = clean_html_text(raw_summary)
                if not title and not summary:
                    continue

                fp = make_content_fingerprint(title, summary)
                if (norm_link and norm_link in batch_links) or (fp in batch_fps):
                    continue
                if is_duplicate_news(seen_state, raw_link, title, summary):
                    continue

                if not is_financial_news(title, summary, raw_link):
                    print(f"[SKIPPED NON-FINANCIAL] {title[:70]}")
                    mark_news_seen(seen_state, raw_link, title, summary)
                    save_seen(seen_state)
                    continue

                image_url = extract_image_url(entry, base_link=raw_link)
                found.append({
                    "link": raw_link,
                    "title": title,
                    "summary": summary,
                    "image_url": image_url,
                })
                if norm_link:
                    batch_links.add(norm_link)
                batch_fps.add(fp)

                if len(found) >= limit:
                    return found
        except Exception as e:
            print(f"[RSS ERROR] {url}: {e}")

    return found


def pick_topic_emoji(news, rewritten_text=""):
    text = f"{news.get('title', '')} {news.get('summary', '')} {rewritten_text}".lower()
    if any(k in text for k in ("fraud", "convicted", "court", "lawsuit", "sec", "fine", "تقلب", "دادگاه", "حکم", "جریمه")):
        return "⚖️"
    if any(k in text for k in ("bitcoin", "crypto", "ethereum", "token", "رمزارز", "بیت‌کوین", "کریپتو")):
        return "🪙"
    if any(k in text for k in ("gold", "silver", "طلا", "نقره", "انس")):
        return "🥇"
    if any(k in text for k in ("oil", "gas", "energy", "crude", "brent", "نفت", "گاز", "انرژی")):
        return "⚡"
    if any(k in text for k in ("inflation", "cpi", "rate", "fed", "ecb", "central bank", "dollar", "currency", "تورم", "نرخ بهره", "بانک مرکزی", "دلار", "ارز")):
        return "🏦"
    if any(k in text for k in ("stock", "market", "rally", "soar", "surge", "gain", "jumps", "rises", "رشد", "صعود", "بورس")):
        return "📈"
    if any(k in text for k in ("drop", "fall", "slump", "loss", "recession", "tariff", "plunges", "کاهش", "افت", "رکود")):
        return "📉"
    return "📊"


def _format_asset_line(line):
    clean = re.sub(r"^[🟢🔴🟡🥇💵💶🪙•\-*]+\s*", "", line).strip()
    if ":" in clean:
        label, desc = clean.split(":", 1)
        label, desc = label.strip(), desc.strip()
    elif "：" in clean:
        label, desc = clean.split("：", 1)
        label, desc = label.strip(), desc.strip()
    else:
        return html.escape(clean)

    icon = "🔸"
    if "طلا" in label:
        icon = "🥇"
    elif "دلار" in label:
        icon = "💵"
    elif "یورو" in label:
        icon = "💶"
    elif any(k in label for k in ("کریپتو", "بیت", "رمزارز")):
        icon = "🪙"

    if any(w in desc for w in ("نزولی", "کاهش", "افت", "تضعیف", "تحت‌فشار", "فشار فروش", "منفی", "پایین")):
        trend = "🔴"
    elif any(w in desc for w in ("صعودی", "رشد", "افزایش", "تقویت", "مثبت", "بالا")):
        trend = "🟢"
    else:
        trend = "🟡"

    return f"{icon} <b>{html.escape(label)}:</b> {trend} {html.escape(desc)}"


def polish_and_format_html(text, news):
    text = re.sub(r"#+\s*", "", text or "")
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"^\s*(تیتر|خلاصه|تحلیل|متن|سردبیر)\s*[:：]\s*", "", text, flags=re.MULTILINE)

    replacements = {
        "تاثیر": "تأثیر",
        "اقتصادهای": "اقتصادها",
        "مهمتری": "مهم‌تری",
        "میکند": "می‌کند",
        "میشود": "می‌شود",
        "میدهند": "می‌دهند",
        "میگذارند": "می‌گذارند",
        "میبرد": "می‌برد",
        "میدهد": "می‌دهد",
        "میتواند": "می‌تواند",
        "میشوند": "می‌شوند",
        "به صورت": "به‌صورت",
        "به دلیل": "به‌دلیل",
        "به خاطر": "به‌خاطر",
        "امن تر": "امن‌تر",
    }
    for wrong, right in replacements.items():
        text = text.replace(wrong, right)

    raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    if not raw_lines:
        raise ValueError("Empty content returned after polishing.")

    emoji = pick_topic_emoji(news, text)
    first_line = re.sub(r"^[^\w\u0600-\u06FF]+\s*", "", raw_lines[0]).strip()
    headline_html = f"{emoji} <b>{html.escape(first_line)}</b>"

    body_lines = []
    analysis_items = []
    in_analysis = False

    for ln in raw_lines[1:]:
        if any(tag in ln.lower() for tag in ("تحلیل تخصصی nabz arz", "تحلیل تخصصی naba arz", "تحلیل nabz_arz", "تحلیل naba arz", "تحلیل نبض ارز")):
            in_analysis = True
            continue
        if in_analysis:
            if any(k in ln for k in ("طلا", "دلار", "یورو", "کریپتو", "بیت‌کوین", "بیت کوین", "رمزارز")):
                analysis_items.append(_format_asset_line(ln))
        else:
            body_lines.append(ln)

    body_text = " ".join(body_lines).strip()
    body_html = html.escape(body_text) if body_text else ""
    separator = "━━━━━━━━━━━━━━━━"

    sections = [headline_html]
    if body_html:
        sections.append(body_html)

    if analysis_items:
        analysis_block = "📊 <b>تحلیل تخصصی NABZ ARZ طبق همین خبر:</b>\n" + "\n".join(analysis_items)
        sections.append(f"{separator}\n{analysis_block}\n{separator}")

    if news.get("link"):
        link_html = f"🔗 <a href=\"{html.escape(news['link'], quote=True)}\">مطالعه منبع اصلی خبر</a>"
        sections.append(link_html)

    return "\n\n".join(sections)


def _fit_caption_length(html_text, max_len=MAX_PHOTO_CAPTION_LEN):
    if len(html_text) <= max_len:
        return html_text
    cut = max_len - 25
    trimmed = html_text[:cut].rsplit(" ", 1)[0]
    return f"{trimmed}..."


def build_editor_prompt(news):
    return f"""به عنوان سردبیر ارشد و تحلیلگر کلان بازارهای مالی، خبر زیر را به فارسی روان، دقیق، جذاب و کاملاً حرفه‌ای (با رعایت کامل نیم‌فاصله و املای صحیح) بنویس.

ساختار خروجی دقیقاً سه بخش باشد:
۱. خط اول: یک تیتر خبری کوتاه و دقیق (حداکثر ۱۰ تا ۱۲ کلمه).
۲. پاراگراف دوم (پس از یک خط خالی): یک شرح کامل و منسجم (۲ جمله بدون بریدگی) درباره همین خبر، آمار یا رویداد اصلی آن و اهمیتش برای بازار.
۳. پاراگراف سوم (پس از یک خط خالی): دقیقاً با این عنوان شروع شود:
تحلیل تخصصی NABZ ARZ طبق همین خبر:
و بلافاصله در ۴ خط مجزا، تحلیلِ اختصاصاً وابسته به همین خبر منتشرشده را (نه تحلیل عمومی یا جدا از خبر) بنویسد:
طلا: [جهت + توضیح کوتاهِ دقیقاً مبتنی بر همین خبر]
دلار: [جهت + توضیح کوتاهِ دقیقاً مبتنی بر همین خبر]
یورو: [جهت + توضیح کوتاهِ دقیقاً مبتنی بر همین خبر]
کریپتو: [جهت + توضیح کوتاهِ دقیقاً مبتنی بر همین خبر]

قوانین قطعی:
- تمام این تحلیل صرفاً برای همین خبر است؛ دلیل اثر را مستقیماً به محتوای همین خبر گره بزن و از کلی‌گوییِ جدا از خبر خودداری کن.
- از هیچ نشانه مارک‌داون مثل ** یا # یا تکرار لینک استفاده نکن.
- برچسب‌های اضافی مثل «تیتر:» یا «خلاصه:» نیاور (فقط «تحلیل تخصصی NABZ ARZ طبق همین خبر:» در ابتدای بخش سوم باشد).
- کل متن را کوتاه و منظم بنویس تا زیر ۹۵۰ کاراکتر بماند.

تیتر اصلی خبر: {news['title']}
شرح و خلاصه خبر: {news['summary']}"""


def rewrite_with_groq(news, api_key):
    if not api_key:
        raise ValueError("GROQ_API_KEY is missing.")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are an elite Persian financial news editor and macro strategist. "
                    "Write crisp, engaging, grammatically flawless Persian posts with accurate half-spaces (ZWNJ), "
                    "a sharp headline, a complete summary of this exact news item, and a 4-line news-specific impact analysis "
                    "for Gold, Dollar, Euro, and Crypto under 'تحلیل تخصصی NABZ ARZ طبق همین خبر:'."
                ),
            },
            {"role": "user", "content": build_editor_prompt(news)},
        ],
        "temperature": 0.25,
        "max_tokens": 900,
        "reasoning_effort": "low",
    }

    resp = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=45)
    if resp.status_code == 429:
        raise RuntimeError("Groq quota/rate limit reached (HTTP 429).")
    resp.raise_for_status()

    data = resp.json()
    message = data["choices"][0]["message"]
    content = (message.get("content") or "").strip()
    if not content:
        finish_reason = data["choices"][0].get("finish_reason")
        raise ValueError(f"Groq returned empty content (finish_reason={finish_reason}).")
    return polish_and_format_html(content, news)


def analyze_and_rewrite_smart(news, groq_api_key):
    global groq_disabled_until
    now = time.time()

    if groq_api_key and now >= groq_disabled_until:
        try:
            print(f"Trying Groq ({GROQ_MODEL})...")
            return rewrite_with_groq(news, groq_api_key), f"Groq ({GROQ_MODEL})"
        except Exception as e:
            print(f"[GROQ FALLBACK] {e}")
            groq_disabled_until = time.time() + GROQ_COOLDOWN_SECONDS
            print(f"Groq cooldown for {GROQ_COOLDOWN_SECONDS // 60} minutes; skipping local Ollama in cloud.")

    raise RuntimeError("Groq unavailable or in cooldown, and local Ollama is disabled in cloud mode.")


def build_channel_keyboard(channel_url):
    if not channel_url:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🚀 ورود به کانال NABZ ARZ", url=channel_url)]]
    )


async def send_to_telegram(token, channel_id, html_text, image_url="", article_url="", reply_markup=None):
    bot = Bot(token=token)
    if not image_url and article_url:
        image_url = fetch_og_image(article_url)

    if image_url:
        try:
            headers = {"User-Agent": "Mozilla/5.0"}
            img_resp = requests.get(image_url, headers=headers, timeout=15)
            img_resp.raise_for_status()
            photo_bytes = io.BytesIO(img_resp.content)
            photo_bytes.name = "news.jpg"

            caption = _fit_caption_length(html_text)
            await bot.send_photo(
                chat_id=channel_id,
                photo=photo_bytes,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
            return
        except Exception as e:
            print(f"[PHOTO FALLBACK] Could not send photo ({image_url}): {e}")

    await bot.send_message(
        chat_id=channel_id,
        text=html_text,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=reply_markup,
    )


def job():
    print("\n--- Checking for new news ---")
    try:
        token, channel_id, channel_url, groq_api_key = load_tokens()
    except Exception as e:
        print(f"[CONFIG ERROR] {e}")
        return

    seen_state = load_seen()
    news_batch = get_unseen_news_batch(seen_state, limit=MAX_POSTS_PER_RUN)
    if not news_batch:
        print("No new financial news found.")
        return

    keyboard = build_channel_keyboard(channel_url)

    for news in news_batch:
        print(f"Found: {news['title']}")
        start_time = time.time()
        try:
            full_message, engine_used = analyze_and_rewrite_smart(news, groq_api_key)
            elapsed = round(time.time() - start_time, 1)
            print(f"Done via {engine_used} in {elapsed}s. Sending to Telegram...")

            asyncio.run(
                send_to_telegram(
                    token,
                    channel_id,
                    full_message,
                    image_url=news.get("image_url", ""),
                    article_url=news.get("link", ""),
                    reply_markup=keyboard,
                )
            )
            mark_news_seen(seen_state, news["link"], news["title"], news["summary"])
            save_seen(seen_state)
            print("[SUCCESS] Posted to Telegram channel!")
            time.sleep(POST_DELAY_SECONDS)
        except Exception as e:
            print(f"[ERROR] {e}")


def main():
    parser = argparse.ArgumentParser(description="NABZ ARZ News Bot")
    parser.add_argument("--once", action="store_true", help="Run a single check-and-post cycle")
    args = parser.parse_args()

    if args.once:
        job()
        return

    print(f"NewsBot started (Groq {GROQ_MODEL}, cloud mode without Ollama)")
    print(f"Schedule: every {CHECK_INTERVAL_MINUTES} minutes (up to {MAX_POSTS_PER_RUN} posts per run).")
    job()
    schedule.every(CHECK_INTERVAL_MINUTES).minutes.do(job)
    while True:
        schedule.run_pending()
        time.sleep(10)


if __name__ == "__main__":
    main()
