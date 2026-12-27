"""Toman price board: twice a day."""
import datetime
import html
import sys
import time

import requests

PRICES_URL = "https://iran-market.github.io/data/popular.json"
TEHRAN_OFFSET = 3 * 3600 + 30 * 60
MAX_AGE_HOURS = 6
ROWS = (
    ("USD_IRR_FREE", "💵 دلار آزاد"),
    ("EUR_IRR_FREE", "💶 یورو"),
    ("GBP_IRR_FREE", "💷 پوند"),
    ("USDT_IRR", "🪙 تتر"),
    ("GOLD_18K_IRR", "🥇 طلای ۱۸ عیار (گرم)"),
    ("COIN_EMAMI_IRR", "🟡 سکه امامی"),
)


def build_price_post(payload: dict, now=None) -> str:
    published = datetime.datetime.fromisoformat(payload["meta"]["published_at"].replace("Z", "+00:00"))
    if (now or time.time()) - published.timestamp() > MAX_AGE_HOURS * 3600:
        return ""
    items = {x["symbol"]: x for x in payload["data"]}
    lines = []
    for symbol, label in ROWS:
        item = items.get(symbol)
        if not item or item.get("stale") or not item.get("price"):
            continue
        change = item.get("change_pct") or 0
        trend = "🟢" if change > 0 else "🔴" if change < 0 else "⚪️"
        lines.append(f"{label}\n<b>{item['price']:,.0f}</b> تومان  {trend} {abs(change):.2f}٪")
    if not lines:
        return ""
    stamp = time.strftime("%H:%M", time.gmtime(published.timestamp() + TEHRAN_OFFSET))
    return "\n\n".join(
        ["💰 <b>تابلوی قیمت بازار</b>", *lines, f"⏱ به‌روزرسانی {stamp} به وقت تهران\nمنبع: {html.escape('iran-market.github.io')}"]
    )


def market_snapshot() -> str:
    """Three headline prices for the nightly round-up; empty if the data is old or unreachable."""
    try:
        payload = requests.get(PRICES_URL, timeout=20).json()
        if not build_price_post(payload):
            return ""
        items = {x["symbol"]: x for x in payload["data"]}
        lines = []
        for symbol, label in (ROWS[0], ROWS[4], ROWS[5]):
            item = items.get(symbol)
            if not item or item.get("stale") or not item.get("price"):
                continue
            change = item.get("change_pct") or 0
            trend = "🟢" if change > 0 else "🔴" if change < 0 else "⚪️"
            lines.append(f"{label}: <b>{item['price']:,.0f}</b> تومان {trend} {abs(change):.2f}٪")
        return "\n".join(lines)
    except Exception as exc:
        print(f"[PRICES ERROR] {type(exc).__name__}", file=sys.stderr)
        return ""


def due_slot(now=None):
    local = time.gmtime((now or time.time()) + TEHRAN_OFFSET)
    if 9 <= local.tm_hour < 15:
        return time.strftime("%Y-%m-%d", local) + "-am"
    if 17 <= local.tm_hour:
        return time.strftime("%Y-%m-%d", local) + "-pm"
    return None


def maybe_post(state: dict, send):
    slot = due_slot()
    sent = state.setdefault("digests", {})
    if (not slot or sent.get("prices") == slot):
        return
    if time.time() - sent.get("prices_at", 0) < 3 * 3600:
        return
    try:
        text = build_price_post(requests.get(PRICES_URL, timeout=20).json())
        if not text:
            print("[PRICES] data is missing or old; skipped")
            return
        send(text)
        sent["prices_at"] = int(time.time())
        if slot:
            sent["prices"] = slot
        print("[PRICES] posted")
    except Exception as exc:
        print(f"[PRICES ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
