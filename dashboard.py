"""Channel dashboard: /stats command and a morning report for the admin."""
import html
import os
import re
import time
from urllib.parse import urlsplit

import requests

TEHRAN_OFFSET = 3 * 3600 + 30 * 60


def _api(token, method, **params):
    resp = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=20)
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"{method}: {data.get('description')}")
    return data["result"]


def _day(offset_days=0):
    return time.strftime("%Y-%m-%d", time.gmtime(time.time() + TEHRAN_OFFSET - offset_days * 86400))


def channel_username(channel_id: str, channel_url: str = "") -> str:
    """Resolve a public channel username from either @username or its public URL."""
    value = str(channel_id or "").strip()
    if value.startswith("@"):
        return value[1:]
    candidate = (channel_url or os.environ.get("CHANNEL_URL", "")).strip()
    if not candidate:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    try:
        parsed = urlsplit(candidate)
        if parsed.netloc.lower() not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}:
            return ""
        parts = [part for part in parsed.path.split("/") if part]
        if parts and parts[0] == "s":
            parts = parts[1:]
        username = parts[0] if parts else ""
        if not username or username.startswith("+") or username.lower() == "joinchat":
            return ""
        return username
    except Exception:
        return ""


def parse_views(page: str) -> dict:
    """Return {message_id: views} from a public t.me/s/<channel> page."""
    views = {}
    for block in page.split('data-post="')[1:]:
        post = re.match(r'[^"/]+/(\d+)"', block)
        count = re.search(r'tgme_widget_message_views">([\d.]+)([KM]?)<', block)
        if post and count:
            scale = {"": 1, "K": 1000, "M": 1000000}[count.group(2)]
            views[int(post.group(1))] = int(float(count.group(1)) * scale)
    return views


def fetch_views(channel_id: str, channel_url: str = "") -> dict:
    username = channel_username(channel_id, channel_url)
    if not username:
        return {}
    try:
        resp = requests.get(f"https://t.me/s/{username}", timeout=15)
        return parse_views(resp.text)
    except Exception as exc:
        print(f"[DASHBOARD] views unavailable: {exc}")
        return {}


def _change(history, members, days):
    old = history.get(_day(days))
    return "—" if old is None else f"{members - old:+d}"


def build_report(state, members, views, channel_id) -> str:
    history = state.get("dash", {}).get("members", {})
    archive = state.get("archive", [])
    week = [x for x in archive if x["ts"] >= time.time() - 7 * 86400]
    day = [x for x in week if x["ts"] >= time.time() - 86400]

    lines = [
        "📊 <b>داشبورد کانال</b>",
        "",
        f"👥 اعضا: <b>{members}</b>",
        f"   تغییر ۱ روزه: {_change(history, members, 1)} | ۷ روزه: {_change(history, members, 7)}",
        f"📝 پست خبری: ۲۴ ساعت {len(day)} | ۷ روز {len(week)}",
    ]

    if views:
        average = sum(views.values()) // len(views)
        lines.append(f"👁 میانگین بازدید {len(views)} پست آخر: <b>{average}</b>")
        if members:
            lines.append(f"📈 نسبت بازدید به عضو: {average * 100 // members}٪")
    else:
        lines.append("👁 بازدید: در دسترس نیست (کانال باید عمومی باشد)")

    by_id = {}
    for item in archive:
        match = re.search(r"/(\d+)$", item.get("link", ""))
        if match and item["link"].startswith("https://t.me/"):
            by_id[int(match.group(1))] = item

    username = channel_username(channel_id)
    top = sorted(views.items(), key=lambda pair: pair[1], reverse=True)[:3]
    if top and username:
        lines += ["", "🏆 <b>پربازدیدترین‌های اخیر</b>"]
        for number, (message_id, count) in enumerate(top, 1):
            title = by_id.get(message_id, {}).get("title") or f"پست {message_id}"
            link = f"https://t.me/{username}/{message_id}"
            lines.append(f'{number}. <a href="{link}">{html.escape(title[:70])}</a> ({count})')

    tags = {}
    for item in week:
        tags.setdefault(item["tag"], []).append(item)
    if tags:
        lines += ["", "🗂 <b>دسته‌ها در ۷ روز</b>"]
        most = max(len(v) for v in tags.values())
        for tag, items in sorted(tags.items(), key=lambda pair: len(pair[1]), reverse=True):
            bar = "▇" * max(1, len(items) * 8 // most)
            seen = [views[i] for i, x in by_id.items() if i in views and x["tag"] == tag]
            extra = f" | 👁 {sum(seen) // len(seen)}" if seen else ""
            lines.append(f"{tag} {bar} {len(items)}{extra}")

    fallback = sum(1 for x in week if x.get("ai") is False)
    lines += ["", f"🤖 پست بدون هوش مصنوعی در ۷ روز: {fallback}"]
    return "\n".join(lines)


def run(state, token: str, channel_id: str):
    admin = os.environ.get("ADMIN_CHAT_ID", "").strip()
    dash = state.setdefault("dash", {})

    updates = _api(token, "getUpdates", offset=dash.get("offset", 0), timeout=0, allowed_updates=["message"])
    wants_report = False
    for update in updates:
        dash["offset"] = update["update_id"] + 1
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        command = (message.get("text") or "").split("@")[0].strip()
        if chat.get("type") != "private" or not command.startswith("/"):
            continue
        if not admin:
            _api(token, "sendMessage", chat_id=chat["id"],
                 text=f"شناسه‌ی شما: {chat['id']}\nآن را در Secret با نام ADMIN_CHAT_ID ذخیره کنید.")
        elif str(chat["id"]) == admin:
            if command == "/stats":
                wants_report = True
            else:
                _api(token, "sendMessage", chat_id=admin, text="برای دیدن داشبورد /stats را بفرستید.")

    if not admin:
        return

    members = _api(token, "getChatMemberCount", chat_id=channel_id)
    history = dash.setdefault("members", {})
    history[_day()] = members
    for old in sorted(history)[:-60]:
        del history[old]

    local = time.gmtime(time.time() + TEHRAN_OFFSET)
    morning = local.tm_hour >= 9 and dash.get("reported") != _day()
    if wants_report or morning:
        text = build_report(state, members, fetch_views(channel_id, os.environ.get("CHANNEL_URL", "")), channel_id)
        _api(token, "sendMessage", chat_id=admin, text=text, parse_mode="HTML",
             disable_web_page_preview=True)
        if morning:
            dash["reported"] = _day()
