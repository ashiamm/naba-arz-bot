import argparse
import asyncio
import calendar
import hashlib
import html
import io
import json
import os
import re
import sys
import time
from difflib import SequenceMatcher
from urllib.parse import urlsplit
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

import feedparser
import requests
import schedule
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

import dashboard
import engage
import prices

try:
    from google.colab import userdata
    IN_COLAB = True
except ImportError:
    userdata = None
    IN_COLAB = False

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS = (
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
)

SEEN_FILE = "seen_news.json"
CHECK_INTERVAL_MINUTES = 15
MAX_POSTS_PER_RUN = 2
MIN_NEWS_GAP_MINUTES = 10
MIN_IMPORTANCE = 6
MAX_NEWS_AGE_HOURS = 36
SAME_TOPIC_GAP_HOURS = 2
MIN_SUMMARY_CHARS = 30
MAX_POSTS_PER_DAY = 16
POST_DELAY_SECONDS = 3
TITLE_SIMILARITY_THRESHOLD = 0.85
MAX_STORED_TITLES = 500
MAX_PHOTO_CAPTION_LEN = 1000

RSS_FEEDS = [
    # Persian-language coverage for the Iranian financial markets.
    "https://donya-e-eqtesad.com/feeds/",
    "https://poollnews.ir/category/بازارهای-مالی/feed/",
    "https://news.google.com/rss/search?q=دلار+OR+طلا+OR+سکه+OR+بورس+OR+تتر+OR+بانک+مرکزی+when%3A1d&hl=fa&gl=IR&ceid=IR:fa",
    "https://news.google.com/rss/search?q=اقتصاد+ایران+OR+تورم+OR+نرخ+ارز+OR+نرخ+بهره+when%3A1d&hl=fa&gl=IR&ceid=IR:fa",
    "https://www.federalreserve.gov/feeds/press_all.xml",
    "https://oilprice.com/rss/main",
    "https://cointelegraph.com/rss",
    "https://www.cnbc.com/id/10000664/device/rss/rss.html",
    "https://www.cnbc.com/id/15839069/device/rss/rss.html",
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258",
    "https://feeds.marketwatch.com/marketwatch/topstories/",
    "https://feeds.marketwatch.com/marketwatch/bulletins/",
    "https://feeds.bbci.co.uk/news/business/rss.xml",
    # Google News topic feeds broaden coverage when individual publishers are quiet.
    "https://news.google.com/rss/search?q=gold+OR+oil+OR+bitcoin+OR+forex+OR+stocks+OR+Federal+Reserve+OR+inflation+when%3A1d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=Iran+economy+OR+Iran+oil+OR+OPEC+OR+sanctions+OR+currency+when%3A1d&hl=en-US&gl=US&ceid=US:en",
    "https://news.google.com/rss/search?q=central+bank+OR+interest+rates+OR+treasury+yields+OR+CPI+OR+GDP+when%3A1d&hl=en-US&gl=US&ceid=US:en",
]

FINANCIAL_EXACT_KEYWORDS = (
    "tariff", "tariffs", "trade truce", "trade war", "trade deal", "sanctions", "opec", "iran",
    "economy", "economic", "inflation", "cpi", "ppi", "gdp", "recession",
    "fed", "federal reserve", "ecb", "boe", "boj", "pboc",
    "interest rate", "rate cut", "rate hike", "monetary policy", "fiscal",
    "stocks", "wall street", "s&p", "nasdaq", "dow", "equities", "ipo", "earnings",
    "forex", "dollar", "usd", "euro", "eur", "yen", "yuan", "currency", "currencies",
    "gold", "silver", "crude oil", "brent", "commodities", "commodity",
    "crypto", "bitcoin", "tariff", "tariffs", "unemployment", "payroll", "retail sales",
    "treasury", "yield", "yields", "bonds", "central bank", "stock market",
    # Persian market vocabulary for local RSS feeds.
    "دلار", "دلار آزاد", "نرخ دلار", "بازار ارز", "نرخ ارز", "ارز", "یورو", "درهم", "یوان",
    "طلا", "طلای ۱۸", "طلای ۲۴", "سکه", "سکه امامی", "اونس", "نقره",
    "بورس", "بورس تهران", "شاخص کل", "شاخص بورس", "فرابورس", "سهام", "بازار سرمایه",
    "بانک مرکزی", "فدرال رزرو", "نرخ بهره", "تورم", "نقدینگی", "پایه پولی",
    "اقتصاد ایران", "رشد اقتصادی", "تولید ناخالص داخلی", "بودجه", "اوراق بدهی",
    "نفت", "اوپک", "پتروشیمی", "انرژی", "صادرات", "واردات", "تجارت خارجی",
    "بیت کوین", "بیت‌کوین", "رمزارز", "ارز دیجیتال", "اتریوم", "تتر", "کریپتو",
    "صندوق طلا", "عرضه اولیه", "بازار مسکن",
)

NON_FINANCIAL_NOISE = (
    "gen z", "millennials", "boomers", "adulthood", "turning 30", "dating",
    "relationship", "celebrity", "movie", "tv show", "fashion", "recipe", "horoscope",
    "top picks", "tech picks", "stock picks", "options trade", "cramer", "poll",
    "sports", "football", "basketball", "tennis", "wedding",
    "television", "tv prices", "consumer electronics", "farm bill", "agriculture bill",
    "spacex", "space x", "rocket launch", "space exploration",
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


def extract_entry_summary(entry) -> str:
    """Use the richest summary text exposed by an RSS entry, including content:encoded."""
    candidates = [entry.get("summary"), entry.get("description")]
    for item in entry.get("content") or []:
        if isinstance(item, dict):
            candidates.append(item.get("value"))
    cleaned = [clean_html_text(value) for value in candidates if value]
    return max(cleaned, key=len, default="")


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


WAR_PATTERN = re.compile(
    r"\b(wars?|warfare|military|missiles?|drones?|air ?strikes?|troops|army|navy|bomb\w*|blockade|invasion|"
    r"attacks?|ceasefire|nuclear|weapons?)\b"
)


def is_war_news(title: str) -> bool:
    """The channel covers finance, not war. A trade or price war is an economic story."""
    text = re.sub(r"\b(trade|price|currency|tariff) wars?\b|\bcyber ?attacks?\b", "", title.lower())
    return bool(WAR_PATTERN.search(text))


def is_financial_news(title: str, summary: str, link: str) -> bool:
    if is_war_news(title):
        return False
    haystack = f"{title} {summary} {link}".lower()
    if any(_has_term(haystack, noise) for noise in NON_FINANCIAL_NOISE):
        return False
    if any(_has_term(title.lower(), kw) for kw in FINANCIAL_EXACT_KEYWORDS):
        return True
    # RSS summaries often mention only one concrete market term; the AI editor
    # performs the stricter importance and duplicate checks before publication.
    return any(_has_term(summary.lower(), kw) for kw in FINANCIAL_EXACT_KEYWORDS)


def pick_important(candidates, seen_state, api_key: str):
    """Keep only important news about events not posted before, best first."""
    recent = [x.get("src_title") or x["title"] for x in seen_state.get("archive", [])[-40:]]
    listing = "\n".join(f"{i}. {n['title'][:160]} | {n['summary'][:200]}" for i, n in enumerate(candidates))
    prompt = (
        "You are the editor of a financial markets channel read by Iranians. Score each candidate from 1 to 10 for "
        "market importance (central banks, inflation, major moves in gold, oil, currencies, crypto or stock indexes, "
        "sanctions and Iran-related economy score high; opinion, stock tips, single small companies and lifestyle "
        "score low). Score 1 for anything mainly about war, military action or armed conflict, even if it moves "
        "markets: this channel covers finance only. Set duplicate to true if it reports the same event as a posted headline or as an earlier "
        'candidate. Reply with JSON only: [{"i":0,"score":8,"duplicate":false}]\n\n'
        "POSTED:\n" + "\n".join(recent) + "\n\nCANDIDATES:\n" + listing
    )
    for model_name in GROQ_MODELS:
        try:
            resp = requests.post(
                GROQ_API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model_name, "messages": [{"role": "user", "content": prompt}],
                      "temperature": 0, "max_tokens": 3000, "reasoning_effort": "low"},
                timeout=60,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            scores = json.loads(re.search(r"\[.*\]", content, re.S).group(0))
            break
        except Exception as exc:
            print(f"[SELECT ERROR] {model_name}: {type(exc).__name__}", file=sys.stderr)
    else:
        return []  # Better to post nothing than to post unfiltered news.

    chosen, judged = [], set()
    for row in scores:
        i = row.get("i")
        if not isinstance(i, int) or not 0 <= i < len(candidates):
            continue
        judged.add(i)
        if row.get("score", 0) >= MIN_IMPORTANCE and not row.get("duplicate"):
            chosen.append((row["score"], i))
    for i in judged - {i for _, i in chosen}:
        n = candidates[i]
        mark_news_seen(seen_state, n["link"], n["title"], n["summary"])
    save_seen(seen_state)
    print(f"[SELECT] {len(chosen)} of {len(candidates)} passed")
    return [candidates[i] for _, i in sorted(chosen, key=lambda c: -c[0])]


def to_jalali(gy: int, gm: int, gd: int):
    month_days = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = 355666 + 365 * gy + (gy2 + 3) // 4 - (gy2 + 99) // 100 + (gy2 + 399) // 400 + gd + month_days[gm - 1]
    jy = -1595 + 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        return jy, 1 + days // 31, 1 + days % 31
    return jy, 7 + (days - 186) // 30, 1 + (days - 186) % 30


def source_line(news) -> str:
    host = urlsplit(news.get("link", "")).netloc.replace("www.", "")
    stamp = news.get("published")
    if not stamp:
        return f"🗞 {html.escape(host)}"
    local = time.gmtime(stamp + TEHRAN_OFFSET)
    jy, jm, jd = to_jalali(local.tm_year, local.tm_mon, local.tm_mday)
    return f"🕒 {jy}/{jm:02d}/{jd:02d} ساعت {local.tm_hour:02d}:{local.tm_min:02d} تهران | {html.escape(host)}"


def daily_overview(items, api_key: str) -> str:
    if not api_key:
        return ""
    headlines = "\n".join(f"- {x['title']}" for x in items)
    prompt = (
        "بر اساس فقط این تیترهای امروز، در حداکثر سه خط کوتاه فارسی بنویس. خط اول با «تصویر امروز:»، خط دوم با "
        "«چرا مهم است:» و خط سوم با «زیر نظر داشته باشید:» شروع شود. عدد یا رویداد تازه اضافه نکن، پیش‌بینی قیمت "
        "و سیگنال خرید و فروش نده و از مارک‌داون استفاده نکن.\n\n" + headlines
    )
    for model_name in GROQ_MODELS:
        try:
            resp = requests.post(
                GROQ_API_URL,
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model_name, "messages": [{"role": "user", "content": prompt}],
                      "temperature": 0.2, "max_tokens": 900, "reasoning_effort": "low"},
                timeout=40,
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()[:700]
        except Exception as exc:
            print(f"[OVERVIEW ERROR] {model_name}: {type(exc).__name__}", file=sys.stderr)
    return ""


def _published_ts(entry):
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    return calendar.timegm(stamp) if stamp else None


def is_stale(entry, now=None) -> bool:
    stamp = entry.get("published_parsed") or entry.get("updated_parsed")
    if not stamp:
        return False
    return (now or time.time()) - calendar.timegm(stamp) > MAX_NEWS_AGE_HOURS * 3600


def has_real_summary(title: str, summary: str) -> bool:
    # A sufficiently descriptive financial headline can be screened on its own.
    # It is later published as a headline-only brief, never expanded with invented facts.
    if len(summary) < MIN_SUMMARY_CHARS:
        return len(title.strip()) >= 20
    return SequenceMatcher(None, title.lower(), summary.lower()).ratio() < 0.8


def is_news_gap_open(last_news_ts: float, now=None) -> bool:
    """Return True only when the configured interval has elapsed since the last news post."""
    current = time.time() if now is None else now
    return current - float(last_news_ts or 0) >= MIN_NEWS_GAP_MINUTES * 60


def topic_posted_recently(seen_state, news, now=None) -> bool:
    since = (now or time.time()) - SAME_TOPIC_GAP_HOURS * 3600
    tag = categorize(news)
    return any(x["tag"] == tag and x["ts"] >= since for x in seen_state.get("archive", []))


def get_unseen_news_batch(seen_state, limit: int = MAX_POSTS_PER_RUN):
    found = []
    batch_links = set()
    batch_fps = set()
    metrics = {
        "feeds_ok": 0, "feeds_error": 0, "entries": 0, "scanned": 0,
        "stale": 0, "short_summary": 0, "duplicate": 0,
        "non_financial": 0, "candidates": 0,
    }

    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url, agent=HTTP_HEADERS["User-Agent"])
            entries = getattr(feed, "entries", None) or []
            if getattr(feed, "bozo", False) and not entries:
                metrics["feeds_error"] += 1
                print(f"[RSS WARNING] Invalid or unreachable feed: {url}")
                continue

            metrics["feeds_ok"] += 1
            metrics["entries"] += len(entries)
            print(f"[RSS] {urlsplit(url).netloc}: {len(entries)} entries")
            for entry in entries[:50]:
                metrics["scanned"] += 1
                raw_link = (entry.get("link") or "").strip()
                norm_link = normalize_link(raw_link)
                title = clean_html_text(entry.get("title", ""))
                summary = extract_entry_summary(entry)
                if not title and not summary:
                    continue
                if is_stale(entry):
                    metrics["stale"] += 1
                    continue
                if not has_real_summary(title, summary):
                    metrics["short_summary"] += 1
                    continue

                fp = make_content_fingerprint(title, summary)
                if (norm_link and norm_link in batch_links) or (fp in batch_fps):
                    metrics["duplicate"] += 1
                    continue
                if is_duplicate_news(seen_state, raw_link, title, summary):
                    metrics["duplicate"] += 1
                    continue

                if not is_financial_news(title, summary, raw_link):
                    metrics["non_financial"] += 1
                    print(f"[SKIPPED NON-FINANCIAL] {title[:70]}")
                    mark_news_seen(seen_state, raw_link, title, summary)
                    continue

                image_url = extract_image_url(entry, base_link=raw_link)
                found.append({
                    "link": raw_link,
                    "published": _published_ts(entry),
                    "title": title,
                    "summary": summary,
                    "image_url": image_url,
                })
                metrics["candidates"] += 1
                if norm_link:
                    batch_links.add(norm_link)
                batch_fps.add(fp)

                if len(found) >= limit:
                    break
        except Exception as exc:
            metrics["feeds_error"] += 1
            print(f"[RSS ERROR] {url}: {type(exc).__name__}")

        if len(found) >= limit:
            break

    print("[RSS SUMMARY] " + " | ".join(f"{key}={value}" for key, value in metrics.items()))
    if metrics["non_financial"]:
        save_seen(seen_state)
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

    persian = len(re.findall(r"[\u0600-\u06FF]", first_line))
    if persian <= len(re.findall(r"[A-Za-z]", first_line)):
        raise ValueError("Headline is not in Persian.")

    body_lines = []
    why = ""
    for ln in raw_lines[1:]:
        if ln.startswith("چرا مهم است"):
            why = re.sub(r"^چرا مهم است\s*[:：؟?]?\s*(زیرا|چون)?\s*", "", ln)
        else:
            body_lines.append(ln)

    sections = [headline_html]
    if body_lines:
        sections.append(html.escape(" ".join(body_lines)))
    if why:
        sections.append(f"📌 <b>چرا مهم است:</b> {html.escape(why)}")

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
    summary_fa = _translate_to_persian_fallback(raw_summary[:550]) if len(raw_summary) >= MIN_SUMMARY_CHARS else ""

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
    return f"""خبر زیر را به فارسی روان و دقیق برای کانال تلگرام بنویس.

خروجی دقیقاً سه خط باشد:
۱. تیتر فارسی کوتاه (حداکثر ۱۲ کلمه).
۲. خلاصه‌ی خبر در حداکثر دو جمله.
۳. با «چرا مهم است:» شروع شود و در یک جمله اهمیت خبر را بگوید.

قوانین قطعی:
- فقط از اطلاعات متن زیر استفاده کن. هیچ عدد، قیمت، نام یا رویدادی اضافه نکن.
- قیمت هیچ دارایی را پیش‌بینی نکن و سیگنال خرید یا فروش نده.
- تیتر و خلاصه باید دقیقاً یک چیز را بگویند و زمان فعل‌هایشان یکی باشد.
- فارسی طبیعی و روزمره بنویس، نه ترجمه‌ی کلمه‌به‌کلمه.
- این معادل‌ها را فقط وقتی همان عبارت انگلیسی در متن خبر هست به کار ببر: blockade = محاصره، trade truce = آتش‌بس تجاری، dovish = سیاست انبساطی، hawkish = سیاست انقباضی، bullish = مثبت برای رشد قیمت، bearish = منفی برای قیمت.
- اگر تیتر اصلی نتیجه‌ی قطعی و شرح خبر پیش‌بینی قبلی است، این دو را با هم قاطی نکن.
- از مارک‌داون و برچسب‌هایی مثل «تیتر:» استفاده نکن.

تیتر اصلی خبر: {short_title}
شرح خبر: {short_summary}"""


def verify_facts(news, text: str, model_name: str, api_key: str) -> bool:
    source = f"{clean_html_text(news.get('title', ''))}\n{clean_html_text(news.get('summary', ''))[:700]}"
    resp = requests.post(
        GROQ_API_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model_name,
            "messages": [
                {
                    "role": "user",
                    "content": "Compare the Persian post with the English source. Answer NO if the post adds or changes "
                    "a number, name, event or tense, or contradicts itself. A general sentence on why it matters is "
                    f"allowed. Answer only YES or NO.\n\nSOURCE:\n{source}\n\nPOST:\n{text}",
                }
            ],
            "temperature": 0,
            "max_tokens": 600,
            "reasoning_effort": "low",
        },
        timeout=35,
    )
    resp.raise_for_status()
    answer = (resp.json()["choices"][0]["message"].get("content") or "").strip().upper()
    return answer.startswith("YES")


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
                "content": "You are a careful Persian financial news editor. Report only facts found in the source.",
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

    if not verify_facts(news, content, model_name, api_key):
        raise ValueError(f"Fact check failed on {model_name}.")

    return polish_and_format_html(content, news)


def analyze_and_rewrite_smart(news, groq_api_key: str):
    if len(clean_html_text(news.get("summary", ""))) < MIN_SUMMARY_CHARS:
        print("[HEADLINE-ONLY] Publishing a source-linked brief without adding unsupported details.")
        return build_fallback_html(news), "Fallback (headline-only)"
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
    html_text = with_channel_footer(html_text, channel_id)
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
    ("#کریپتو", ("bitcoin", "crypto", "ethereum", "بیت کوین", "بیت‌کوین", "رمزارز", "ارز دیجیتال", "اتریوم", "تتر")),
    ("#طلا", ("gold", "silver", "طلا", "طلای ۱۸", "طلای ۲۴", "سکه", "اونس", "نقره")),
    ("#نفت_و_انرژی", ("diesel", "gasoline", "oil", "crude", "brent", "opec", "natural gas", "نفت", "اوپک", "پتروشیمی", "انرژی")),
    ("#بانک_مرکزی", ("fed", "federal reserve", "ecb", "boe", "boj", "central bank", "interest rate", "inflation", "cpi", "بانک مرکزی", "فدرال رزرو", "نرخ بهره", "تورم", "نقدینگی")),
    ("#ارز", ("forex", "dollar", "euro", "yen", "yuan", "currency", "currencies", "دلار", "ارز", "یورو", "درهم", "یوان", "نرخ ارز")),
    ("#بورس", ("stocks", "stock market", "wall street", "nasdaq", "dow", "s&p", "earnings", "ipo", "بورس", "شاخص کل", "فرابورس", "سهام", "بازار سرمایه")),
)
DEFAULT_CATEGORY = "#اقتصاد"
TEHRAN_OFFSET = 3 * 3600 + 30 * 60


def categorize(news) -> str:
    """The headline decides. The summary counts only when two of its terms agree."""
    title = news.get("title", "").lower()
    summary = news.get("summary", "").lower()
    for tag, words in CATEGORIES:
        if any(_has_term(title, word) for word in words):
            return tag
    for tag, words in CATEGORIES:
        if sum(_has_term(summary, word) for word in words) >= 2:
            return tag
    return DEFAULT_CATEGORY


def archive_post(seen_state, news, message_html: str, channel_id: str, message_id):
    headline = html.unescape(re.sub(r"<[^>]+>", "", message_html.split("\n")[0]))
    headline = re.sub(r"^[^\w\u0600-\u06FF]+", "", headline).strip()
    link = news.get("link", "")
    username = dashboard.channel_username(channel_id, os.environ.get("CHANNEL_URL", ""))
    if username and message_id:
        link = f"https://t.me/{username}/{message_id}"
    seen_state.setdefault("archive", []).append(
        {
            "ts": int(time.time()),
            "title": headline,
            "tag": categorize(news),
            "link": link,
            "src_title": news.get("title", ""),
            "source": news.get("link", ""),
            "published": news.get("published"),
        }
    )


def build_digest(seen_state, heading: str, hours: int, per_category: int, now=None) -> str:
    since = (now or time.time()) - hours * 3600
    items = [
        x for x in seen_state.get("archive", [])
        if x["ts"] >= since
        and len(re.findall(r"[\u0600-\u06FF]", x["title"])) > len(re.findall(r"[A-Za-z]", x["title"]))
    ]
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


QUIET_START_HOUR, QUIET_END_HOUR = 23, 8
MAX_CRYPTO_PER_DAY = 2


def is_quiet_time(now=None) -> bool:
    hour = time.gmtime((time.time() if now is None else now) + TEHRAN_OFFSET).tm_hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def crypto_limit_reached(seen_state, news, now=None) -> bool:
    if categorize(news) != "#کریپتو":
        return False
    since = (now or time.time()) - 86400
    posted = sum(x["tag"] == "#کریپتو" and x["ts"] >= since for x in seen_state.get("archive", []))
    return posted >= MAX_CRYPTO_PER_DAY


def with_channel_footer(text: str, channel_id: str) -> str:
    username = dashboard.channel_username(channel_id, os.environ.get("CHANNEL_URL", ""))
    if not username:
        return text
    return f"{text}\n\n📲 نبض ارز | @{username}"


def tehran_time(now=None):
    """Return a UTC struct_time shifted to Iran's UTC+03:30 clock."""
    current = time.time() if now is None else now
    return time.gmtime(current + TEHRAN_OFFSET)

def tehran_date(now=None):
    """Return the calendar date in Tehran, not the runner's UTC date."""
    return time.strftime("%Y-%m-%d", tehran_time(now))


def send_due_digests(seen_state, token: str, channel_id: str, keyboard):
    local = tehran_time()
    today = time.strftime("%Y-%m-%d", local)
    due = []
    if local.tm_hour >= 15 and local.tm_wday != 4:  # Friday has the weekly review
        due.append(("daily", "جمع‌بندی امروز بازار", 24, 6))
    if local.tm_wday == 4 and local.tm_hour >= 16:
        due.append(("weekly", "مرور اخبار هفته", 168, 5))

    for name, heading, hours, per_category in due:
        sent = seen_state.setdefault("digests", {})
        if sent.get(name) == today:
            continue
        text = build_digest(seen_state, heading, hours, per_category)
        if not text:
            continue
        if name == "daily":
            today_items = [x for x in seen_state.get("archive", []) if x["ts"] >= time.time() - 86400]
            overview = daily_overview(today_items, os.environ.get("GROQ_API_KEY", "").strip())
            if overview and len(text) + len(overview) < 4000:
                first, _, rest = text.partition("\n\n")
                text = f"{first}\n\n{html.escape(overview)}\n\n{rest}"
        if name == "daily":
            market = prices.market_snapshot()
            if market and len(text) + len(market) < 4000:
                first, _, rest = text.partition("\n\n")
                text = f"{first}\n\n{market}\n\n{rest}"
        try:
            asyncio.run(send_to_telegram(token, channel_id, text, reply_markup=keyboard))
            sent[name] = today
            save_seen(seen_state)
            print(f"[DIGEST SENT] type={name} date={today}")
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
    engage.run(seen_state, token, channel_id)
    save_seen(seen_state)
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

    today = tehran_date()
    daily = seen_state.get("daily") or {}
    posted_today = daily.get("count", 0) if daily.get("date") == today else 0
    if posted_today >= MAX_POSTS_PER_DAY:
        print("Daily post limit reached.")
        return

    if is_quiet_time():
        print("Quiet hours: no news.")
        return

    last_news = max((x["ts"] for x in seen_state.get("archive", [])), default=0)
    if not is_news_gap_open(last_news):
        print("Too soon after the last news post.")
        return

    news_batch = get_unseen_news_batch(seen_state, limit=30)
    if news_batch:
        news_batch = pick_important(news_batch, seen_state, os.environ.get("GROQ_API_KEY", "").strip())
    if not news_batch:
        print("No new financial news found.")
        return

    sent_any = False
    sent_now = 0

    for news in news_batch:
        if sent_now >= MAX_POSTS_PER_RUN or posted_today >= MAX_POSTS_PER_DAY:
            break
        if crypto_limit_reached(seen_state, news) or topic_posted_recently(seen_state, news):
            mark_news_seen(seen_state, news["link"], news["title"], news["summary"])
            save_seen(seen_state)
            continue
        print(f"Found: {news['title']}")
        start_time = time.time()
        try:
            full_message, engine_used = analyze_and_rewrite_smart(news, groq_api_key)
            elapsed = round(time.time() - start_time, 1)
            print(f"Done via {engine_used} in {elapsed}s. Sending to Telegram...")

            full_message += f"\n{source_line(news)}\n\n{categorize(news)}"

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
            sent_now += 1
            last_news = seen_state["archive"][-1]["ts"]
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
