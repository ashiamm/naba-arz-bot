import argparse
import asyncio
import hashlib
import html
import io
import json
import os
import re
import sys
import time
from difflib import SequenceMatcher
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import feedparser
import requests
import schedule
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

import dashboard
import prices

try:
    from google.colab import userdata
    IN_COLAB = True
except ImportError:
    userdata = None
    IN_COLAB = False

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = (
    "openai/gpt-oss-20b",
)

SEEN_FILE = "seen_news.json"
CHECK_INTERVAL_MINUTES = 15
MAX_POSTS_PER_RUN = 1
MAX_POSTS_PER_DAY = 20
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
    "treasury", "yield", "yields", "bonds", "central bank", "stock market",
)

NON_FINANCIAL_NOISE = (
    "gen z", "millennials", "boomers", "adulthood", "turning 30", "dating",
    "relationship", "celebrity", "movie", "tv show", "fashion", "recipe", "horoscope",
    "sports", "football", "basketball", "tennis", "wedding",
)

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


def _get_secret(key: str) -> str:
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
        raise ValueError("TELEGRAM_BOT_TOKEN format is invalid; expected '<id>:<hash>'.")
    if not channel_id:
        raise ValueError("TELEGRAM_CHAT_ID is empty.")

    if not channel_url and channel_id.startswith("@"):
        channel_url = f"https://t.me/{channel_id[1:]}"

    return token, channel_id, channel_url, groq_api_key


def normalize_link(link: str) -> str:
    if not link:
        return ""
    try:
        parts = urlsplit(link.strip())
        clean_path = re.sub(r"/+$", "", parts.path)
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), clean_path, "", ""))
    except Exception:
        return link.strip()


def make_content_fingerprint(title: str, summary: str) -> str:
    normalized = re.sub(r"\W+", " ", f"{title} {summary}".lower()).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def load_seen():
    default_state = {"links": [], "fingerprints": [], "titles": [], "daily": {}, "archive": [], "digests": {}, "dash": {}}
    if not os.path.exists(SEEN_FILE):
        return default_state
    try:
        with open(SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return {
                "links": [normalize_link(x) for x in data if x],
                "fingerprints": [],
                "titles": [],
            }
        if isinstance(data, dict):
            return {
                "links": [normalize_link(x) for x in data.get("links", []) if x],
                "fingerprints": [str(x) for x in data.get("fingerprints", []) if x],
                "titles": [str(x) for x in data.get("titles", []) if x],
                "daily": data.get("daily") or {},
                "archive": data.get("archive") or [],
                "digests": data.get("digests") or {},
                "dash": data.get("dash") or {},
            }
    except Exception as exc:
        print(f"[STATE WARNING] Could not read {SEEN_FILE}: {exc}", file=sys.stderr)
    return default_state


def save_seen(seen_state):
    trimmed = {
        "links": list(dict.fromkeys(seen_state.get("links", [])))[-2000:],
        "fingerprints": list(dict.fromkeys(seen_state.get("fingerprints", [])))[-2000:],
        "titles": list(dict.fromkeys(seen_state.get("titles", [])))[-MAX_STORED_TITLES:],
        "daily": seen_state.get("daily", {}),
        "archive": seen_state.get("archive", [])[-200:],
        "digests": seen_state.get("digests", {}),
        "dash": seen_state.get("dash", {}),
    }
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def is_duplicate_news(seen_state, link: str, title: str, summary: str) -> bool:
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


def mark_news_seen(seen_state, link: str, title: str, summary: str):
    norm_link = normalize_link(link)
    fp = make_content_fingerprint(title, summary)
    clean_title = re.sub(r"\W+", " ", (title or "").lower()).strip()
    if norm_link:
        seen_state.setdefault("links", []).append(norm_link)
    if fp:
        seen_state.setdefault("fingerprints", []).append(fp)
    if clean_title:
        seen_state.setdefault("titles", []).append(clean_title)


def clean_html_text(raw_text: str) -> str:
    if not raw_text:
        return ""
    text = html.unescape(str(raw_text))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def extract_image_url(entry, base_link: str = "") -> str:
    for field in ("media_content", "media_thumbnail"):
        items = entry.get(field)
        if isinstance(items, list):
            for item in items:
                u = (item.get("url") or "").strip()
                if u and not u.startswith("data:"):
                    return urljoin(base_link, u) if base_link else u

    for lk in entry.get("links") or []:
        rel = (lk.get("rel") or "").lower()
        mtype = (lk.get("type") or "").lower()
        href = (lk.get("href") or "").strip()
        if href and not href.startswith("data:") and (mtype.startswith("image/") or rel == "enclosure"):
            if not mtype or mtype.startswith("image/"):
                return urljoin(base_link, href) if base_link else href

    raw_html = entry.get("summary") or entry.get("description") or ""
    if raw_html:
        unescaped = html.unescape(str(raw_html))
        match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', unescaped, flags=re.IGNORECASE)
        if match:
            u = match.group(1).strip()
            if u and not u.startswith("data:"):
                return urljoin(base_link, u) if base_link else u

    return ""


def fetch_og_image(article_url: str) -> str:
    if not article_url:
        return ""
    try:
        resp = requests.get(article_url, headers=HTTP_HEADERS, timeout=10)
        if resp.status_code != 200:
            return ""
        patterns = [
            r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        ]
        for pat in patterns:
            m = re.search(pat, resp.text, flags=re.IGNORECASE)
            if m:
                u = html.unescape(m.group(1).strip())
                if u and not u.startswith("data:"):
                    return urljoin(article_url, u)
    except Exception:
        pass
    return ""


def _has_term(text: str, term: str) -> bool:
    pattern = r"(?<!\w)" + re.escape(term.lower()) + r"(?!\w)"
    return re.search(pattern, text) is not None


def is_financial_news(title: str, summary: str, link: str) -> bool:
    haystack = f"{title} {summary} {link}".lower()
    if any(_has_term(haystack, noise) for noise in NON_FINANCIAL_NOISE):
        return False
    return any(_has_term(haystack, kw) for kw in FINANCIAL_EXACT_KEYWORDS)


def get_unseen_news_batch(seen_state, limit: int = MAX_POSTS_PER_RUN):
    found = []
    batch_links = set()
    batch_fps = set()

    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url, agent=HTTP_HEADERS["User-Agent"])
            if getattr(feed, "bozo", False) and not getattr(feed, "entries", None):
                print(f"[RSS WARNING] Invalid or unreachable feed: {url}")
                continue

            for entry in (getattr(feed, "entries", None) or [])[:15]:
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
        except Exception as exc:
            print(f"[RSS ERROR] {url}: {exc}")

    return found


def pick_topic_emoji(news, rewritten_text: str = "") -> str:
    text = f"{news.get('title', '')} {news.get('summary', '')} {rewritten_text}".lower()

    def has(words):
        return any(
            _has_term(text, k) or _has_term(text, k + "s") if k.isascii() else k in text
            for k in words
        )

    if has(("fraud", "convicted", "court", "lawsuit", "sec", "fine", "تقلب", "دادگاه", "حکم", "جریمه")):
        return "⚖️"
    if has(("bitcoin", "crypto", "ethereum", "token", "رمزارز", "بیت‌کوین", "کریپتو")):
        return "🪙"
    if has(("gold", "silver", "طلا", "نقره", "انس")):
        return "🥇"
    if has(("oil", "gas", "energy", "crude", "brent", "نفت", "گاز", "انرژی")):
        return "⚡"
    if has(("inflation", "cpi", "rate", "fed", "ecb", "central bank", "dollar", "currency", "تورم", "نرخ بهره", "بانک مرکزی", "دلار", "ارز")):
        return "🏦"
    if has(("stock", "market", "rally", "soar", "surge", "gain", "jumps", "rises", "رشد", "صعود", "بورس")):
        return "📈"
    if has(("drop", "fall", "slump", "loss", "recession", "tariff", "plunges", "کاهش", "افت", "رکود")):
        return "📉"
    return "📊"


def _format_asset_line(line: str) -> str:
    clean = re.sub(r"^[🟢🔴🟡🥇💵💶🪙🔸•\-*]+\s*", "", line).strip()
    if ":" in clean:
        label, desc = clean.split(":", 1)
    elif "：" in clean:
        label, desc = clean.split("：", 1)
    else:
        return html.escape(clean)

    label, desc = label.strip(), desc.strip()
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


def _normalize_persian_orthography(text: str) -> str:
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
        "در بی این خبر": "در پی این خبر",
        "امن تر": "امن‌تر",
    }
    out = text or ""
    for wrong, right in replacements.items():
        out = out.replace(wrong, right)
    return out


def polish_and_format_html(text: str, news) -> str:
    cleaned = re.sub(r"#+\s*", "", text or "")
    cleaned = cleaned.replace("**", "").replace("__", "").replace("`", "")
    cleaned = re.sub(
        r"^\s*(تیتر|خلاصه|تحلیل|متن|سردبیر)\s*[:：]\s*",
        "",
        cleaned,
        flags=re.MULTILINE,
    )
    cleaned = _normalize_persian_orthography(cleaned)

    raw_lines = [re.sub(r"\s+", " ", ln).strip() for ln in cleaned.splitlines() if ln.strip()]
    if not raw_lines:
        raise ValueError("Empty content returned after polishing.")

    emoji = pick_topic_emoji(news, cleaned)
    first_line = re.sub(r"^[^\w\u0600-\u06FF]+\s*", "", raw_lines[0]).strip()
    headline_html = f"{emoji} <b>{html.escape(first_line)}</b>"

    body_lines = []
    analysis_items = []
    in_analysis = False

    for ln in raw_lines[1:]:
        if any(
            tag in ln.lower()
            for tag in (
                "تحلیل تخصصی nabz arz",
                "تحلیل تخصصی naba arz",
                "تحلیل nabz_arz",
                "تحلیل naba arz",
                "تحلیل نبض ارز",
            )
        ):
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

    article_link = (news.get("link") or "").strip()
    if article_link:
        sections.append(f'🔗 <a href="{html.escape(article_link, quote=True)}">مطالعه منبع اصلی خبر</a>')

    return "\n\n".join(sections)


def _translate_to_persian_fallback(text: str) -> str:
    clean_src = clean_html_text(text)[:600].strip()
    if not clean_src:
        return ""

    # 1) Google Translate public endpoint
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single"
            f"?client=gtx&sl=en&tl=fa&dt=t&q={quote(clean_src)}"
        )
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list) and data and isinstance(data[0], list):
                translated = "".join(part[0] for part in data[0] if part and part[0]).strip()
                if translated:
                    return _normalize_persian_orthography(translated)
    except Exception:
        pass

    # 2) MyMemory translation fallback
    try:
        url = f"https://api.mymemory.translated.net/get?q={quote(clean_src[:450])}&langpair=en|fa"
        resp = requests.get(url, headers=HTTP_HEADERS, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            translated = ((data.get("responseData") or {}).get("translatedText") or "").strip()
            if translated and "MYMEMORY WARNING" not in translated.upper():
                return _normalize_persian_orthography(translated)
    except Exception:
        pass

    return _normalize_persian_orthography(clean_src)


def build_fallback_html(news) -> str:
    raw_title = clean_html_text(news.get("title", "")) or "گزارش خبری بازارهای مالی"
    raw_summary = clean_html_text(news.get("summary", ""))

    title_fa = _translate_to_persian_fallback(raw_title) or raw_title
    summary_fa = _translate_to_persian_fallback(raw_summary[:550]) if raw_summary else ""

    if not re.search(r"[\u0600-\u06FF]", title_fa):
        raise ValueError("Translation failed; skipping untranslated post.")

    emoji = pick_topic_emoji(news, f"{title_fa} {summary_fa}")
    sections = [f"{emoji} <b>{html.escape(title_fa)}</b>"]
    if summary_fa:
        sections.append(html.escape(summary_fa))

    article_link = (news.get("link") or "").strip()
    if article_link:
        sections.append(f'🔗 <a href="{html.escape(article_link, quote=True)}">مطالعه منبع اصلی خبر</a>')

    return "\n\n".join(sections)


def _fit_caption_length(html_text: str, max_len: int = MAX_PHOTO_CAPTION_LEN) -> str:
    """Shorten the longest plain-text line, so that no HTML tag is ever cut."""
    excess = len(html_text) - max_len
    if excess <= 0:
        return html_text
    lines = html_text.split("\n")
    plain = [i for i, line in enumerate(lines) if "<" not in line]
    if plain:
        longest = max(plain, key=lambda i: len(lines[i]))
        keep = len(lines[longest]) - excess - 3
        if keep > 0:
            lines[longest] = lines[longest][:keep].rsplit(" ", 1)[0] + "..."
    return "\n".join(lines)


def build_editor_prompt(news) -> str:
    short_summary = clean_html_text(news.get("summary", ""))[:700]
    short_title = clean_html_text(news.get("title", ""))[:240]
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
- کل متن را کوتاه و منظم بنویس تا زیر ۹۰۰ کاراکتر بماند.

تیتر اصلی خبر: {short_title}
شرح و خلاصه خبر: {short_summary}"""


def _call_groq_model(model_name: str, news, api_key: str) -> str:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model_name,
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
        "max_tokens": 750,
    }
    if "gpt-oss" in model_name:
        payload["reasoning_effort"] = "low"

    resp = requests.post(GROQ_API_URL, headers=headers, json=payload, timeout=35)
    if resp.status_code == 429:
        raise RuntimeError(f"HTTP 429 rate limit on {model_name}")
    resp.raise_for_status()

    data = resp.json()
    choices = data.get("choices") or []
    if not choices:
        raise ValueError(f"Groq returned no choices for {model_name}.")

    message = choices[0].get("message") or {}
    content = (message.get("content") or "").strip()
    if not content:
        finish_reason = choices[0].get("finish_reason")
        raise ValueError(f"Groq returned empty content on {model_name} (finish_reason={finish_reason}).")

    return polish_and_format_html(content, news)


def analyze_and_rewrite_smart(news, groq_api_key: str):
    if groq_api_key:
        for idx, model_name in enumerate(GROQ_MODELS):
            try:
                print(f"Trying Groq ({model_name})...")
                formatted = _call_groq_model(model_name, news, groq_api_key)
                return formatted, f"Groq ({model_name})"
            except Exception as exc:
                msg = str(exc)
                print(f"[GROQ WARNING] {model_name}: {msg}")
                if "429" in msg and idx < len(GROQ_MODELS) - 1:
                    time.sleep(2)
                    continue

    print("[FALLBACK] Using translated Persian fallback template.")
    return build_fallback_html(news), "Fallback (translated Persian)"


def build_channel_keyboard(channel_url: str):
    if not channel_url:
        return None
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🚀 ورود به کانال NABZ ARZ", url=channel_url)]]
    )


async def send_to_telegram(token: str, channel_id: str, html_text: str, image_url: str = "", article_url: str = "", reply_markup=None):
    bot = Bot(token=token)
    resolved_image = (image_url or "").strip()
    if not resolved_image and article_url:
        resolved_image = fetch_og_image(article_url)

    if resolved_image:
        try:
            img_resp = requests.get(resolved_image, headers=HTTP_HEADERS, timeout=15)
            img_resp.raise_for_status()
            content_type = (img_resp.headers.get("Content-Type") or "").lower()
            if img_resp.content and ("image/" in content_type or not content_type):
                photo_bytes = io.BytesIO(img_resp.content)
                photo_bytes.name = "news.jpg"

                caption = _fit_caption_length(html_text)
                return await bot.send_photo(
                    chat_id=channel_id,
                    photo=photo_bytes,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
        except Exception as exc:
            print(f"[PHOTO FALLBACK] Could not send photo ({resolved_image}): {exc}")

    text_payload = html_text[:4090] if len(html_text) > 4090 else html_text
    return await bot.send_message(
        chat_id=channel_id,
        text=text_payload,
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=reply_markup,
    )


CATEGORIES = (
    ("#کریپتو", ("bitcoin", "crypto", "ethereum")),
    ("#طلا", ("gold", "silver")),
    ("#نفت_و_انرژی", ("oil", "crude", "brent", "opec", "natural gas")),
    ("#بانک_مرکزی", ("fed", "federal reserve", "ecb", "boe", "boj", "central bank", "interest rate", "inflation", "cpi")),
    ("#ارز", ("forex", "dollar", "euro", "yen", "yuan", "currency", "currencies")),
    ("#بورس", ("stocks", "stock market", "wall street", "nasdaq", "dow", "s&p", "earnings", "ipo")),
)
DEFAULT_CATEGORY = "#اقتصاد"
TEHRAN_OFFSET = 3 * 3600 + 30 * 60


def categorize(news) -> str:
    text = f"{news.get('title', '')} {news.get('summary', '')}".lower()
    for tag, words in CATEGORIES:
        if any(_has_term(text, word) for word in words):
            return tag
    return DEFAULT_CATEGORY


def archive_post(seen_state, news, message_html: str, channel_id: str, message_id):
    headline = html.unescape(re.sub(r"<[^>]+>", "", message_html.split("\n")[0]))
    headline = re.sub(r"^[^\w\u0600-\u06FF]+", "", headline).strip()
    link = news.get("link", "")
    if channel_id.startswith("@") and message_id:
        link = f"https://t.me/{channel_id[1:]}/{message_id}"
    seen_state.setdefault("archive", []).append(
        {"ts": int(time.time()), "title": headline, "tag": categorize(news), "link": link}
    )


def build_digest(seen_state, heading: str, hours: int, per_category: int, now=None) -> str:
    since = (now or time.time()) - hours * 3600
    items = [x for x in seen_state.get("archive", []) if x["ts"] >= since]
    if len(items) < 3:
        return ""
    text = f"🗞 <b>{heading}</b>"
    for tag in [c[0] for c in CATEGORIES] + [DEFAULT_CATEGORY]:
        group = [x for x in items if x["tag"] == tag][-per_category:]
        if not group:
            continue
        block = f"\n\n<b>{tag}</b>"
        for x in group:
            block += f'\n▫️ <a href="{html.escape(x["link"], quote=True)}">{html.escape(x["title"])}</a>'
        if len(text) + len(block) > 3900:
            break
        text += block
    return text


def send_due_digests(seen_state, token: str, channel_id: str, keyboard):
    local = time.gmtime(time.time() + TEHRAN_OFFSET - 6 * 3600)
    today = time.strftime("%Y-%m-%d", local)
    due = []
    if local.tm_hour >= 15:
        due.append(("daily", "خلاصه اخبار امروز", 24, 6))
    if local.tm_wday == 4 and local.tm_hour >= 16:
        due.append(("weekly", "مرور اخبار هفته", 168, 5))

    for name, heading, hours, per_category in due:
        sent = seen_state.setdefault("digests", {})
        if sent.get(name) == today:
            continue
        text = build_digest(seen_state, heading, hours, per_category)
        if not text:
            continue
        try:
            asyncio.run(send_to_telegram(token, channel_id, text, reply_markup=keyboard))
            sent[name] = today
            save_seen(seen_state)
        except Exception as exc:
            print(f"[DIGEST ERROR] {exc}", file=sys.stderr)


def job():
    print("\n--- Checking for new news ---")
    try:
        token, channel_id, channel_url, groq_api_key = load_tokens()
    except Exception as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        return

    seen_state = load_seen()
    keyboard = build_channel_keyboard(channel_url)
    send_due_digests(seen_state, token, channel_id, keyboard)
    prices.maybe_post(
        seen_state,
        lambda text: asyncio.run(send_to_telegram(token, channel_id, text, reply_markup=keyboard)),
    )
    try:
        dashboard.run(seen_state, token, channel_id)
    except Exception as exc:
        # The dashboard must never stop news posting. Do not print the URL: it holds the token.
        print(f"[DASHBOARD ERROR] {type(exc).__name__}", file=sys.stderr)
    save_seen(seen_state)

    today = time.strftime("%Y-%m-%d", time.gmtime())
    daily = seen_state.get("daily") or {}
    posted_today = daily.get("count", 0) if daily.get("date") == today else 0
    if posted_today >= MAX_POSTS_PER_DAY:
        print("Daily post limit reached.")
        return

    news_batch = get_unseen_news_batch(seen_state, limit=MAX_POSTS_PER_RUN)
    if not news_batch:
        print("No new financial news found.")
        return

    sent_any = False

    for news in news_batch:
        print(f"Found: {news['title']}")
        start_time = time.time()
        try:
            full_message, engine_used = analyze_and_rewrite_smart(news, groq_api_key)
            elapsed = round(time.time() - start_time, 1)
            print(f"Done via {engine_used} in {elapsed}s. Sending to Telegram...")

            full_message += f"\n\n{categorize(news)}"

            message = asyncio.run(
                send_to_telegram(
                    token=token,
                    channel_id=channel_id,
                    html_text=full_message,
                    image_url=news.get("image_url", ""),
                    article_url=news.get("link", ""),
                    reply_markup=keyboard,
                )
            )
            mark_news_seen(seen_state, news["link"], news["title"], news["summary"])
            archive_post(seen_state, news, full_message, channel_id, getattr(message, "message_id", None))
            seen_state["archive"][-1]["ai"] = not engine_used.startswith("Fallback")
            sent_any = True
            posted_today += 1
            seen_state["daily"] = {"date": today, "count": posted_today}
            print("[SUCCESS] Posted to Telegram channel!")
            time.sleep(POST_DELAY_SECONDS)
        except Exception as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            if "Translation failed" in str(exc):
                # Do not let one untranslatable item block the queue.
                mark_news_seen(seen_state, news["link"], news["title"], news["summary"])
                save_seen(seen_state)

    if sent_any:
        save_seen(seen_state)


def main():
    parser = argparse.ArgumentParser(description="NABZ ARZ News Bot")
    parser.add_argument("--once", action="store_true", help="Run a single check-and-post cycle")
    args = parser.parse_args()

    if args.once:
        job()
        return

    print(f"NewsBot started (models: {', '.join(GROQ_MODELS)})")
    print(f"Schedule: every {CHECK_INTERVAL_MINUTES} minutes (up to {MAX_POSTS_PER_RUN} posts per run).")
    job()
    schedule.every(CHECK_INTERVAL_MINUTES).minutes.do(job)
    while True:
        schedule.run_pending()
        time.sleep(10)


if __name__ == "__main__":
    main()
