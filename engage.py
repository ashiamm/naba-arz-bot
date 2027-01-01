"""Channel engagement: pinned welcome, evening poll, and a weekly shareable introduction."""
import os
import sys
import time
from urllib.parse import urlencode

import requests
import dashboard

TEHRAN_OFFSET = 3 * 3600 + 30 * 60
WELCOME = """📌 <b>به نبض ارز خوش آمدید</b>

اینجا هر روز می‌فهمید در بازار چه گذشت و چرا مهم است.

💰 تابلوی قیمت دلار، طلا و سکه: صبح و عصر
📰 فقط خبرهای مهم، کوتاه و با لینک منبع
🗞 جمع‌بندی هر شب و مرور هر جمعه
🗳 نظرسنجی عصرگاهی

⚠️ مطالب کانال توصیه‌ی خرید و فروش نیست."""
POLLS = (
    ("به نظر شما دلار فردا چه می‌کند؟", ["بالا می‌رود", "پایین می‌آید", "تقریباً ثابت می‌ماند"]),
    ("کدام بازار را بیشتر دنبال می‌کنید؟", ["دلار", "طلا و سکه", "کریپتو", "بورس"]),
    ("به نظر شما طلا تا آخر هفته چه می‌کند؟", ["رشد", "افت", "نوسان کم"]),
)

SHARE_TEXT = """📊 <b>نبض ارز؛ یک نگاه سریع به اتفاقات بازار</b>

اگر پیگیر طلا، دلار، بورس و رمزارزها هستی، نبض ارز کمک می‌کند خبرهای مهم اقتصادی را یک‌جا دنبال کنی:

📰 خبرهای منتخب با لینک منبع
💰 تابلوهای قیمت و تغییرات بازار
🌍 رویدادهای مهم اقتصاد ایران و جهان
🗳 نظرسنجی و جمع‌بندی روزانه

این پیام را برای دوستانی بفرست که بازارهای مالی را دنبال می‌کنند.

⚠️ محتوای کانال آموزشی و خبری است و توصیه خرید یا فروش نیست.

🔗 @nabz_bours_arz"""


def _api(token, method, **params):
    data = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=20).json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description"))
    return data["result"]


def build_share_keyboard(channel_id: str, public_channel_url: str = ""):
    username = dashboard.channel_username(channel_id, public_channel_url)
    if not username:
        return None
    channel_url = f"https://t.me/{username}"
    share_url = "https://t.me/share/url?" + urlencode({
        "url": channel_url,
        "text": "اخبار منتخب و تحولات بازارهای مالی را در نبض ارز دنبال کن.",
    })
    return {"inline_keyboard": [[{"text": "📤 معرفی نبض ارز به دوستان", "url": share_url}]]}


def run(state: dict, token: str, channel_id: str, now=None):
    now = time.time() if now is None else now
    sent = state.setdefault("digests", {})
    local = time.gmtime(now + TEHRAN_OFFSET)
    today = time.strftime("%Y-%m-%d", local)
    try:
        if not sent.get("welcome"):
            message = _api(token, "sendMessage", chat_id=channel_id, text=WELCOME, parse_mode="HTML")
            sent["welcome"] = message["message_id"]
            _api(token, "pinChatMessage", chat_id=channel_id, message_id=message["message_id"],
                 disable_notification=True)
        if 17 <= local.tm_hour < 23 and sent.get("poll") != today:
            question, options = POLLS[local.tm_yday % len(POLLS)]
            _api(token, "sendPoll", chat_id=channel_id, question=question,
                 options=[{"text": option} for option in options])
            sent["poll"] = today

        # A single shareable channel-introduction post every Friday after 18:00 Tehran.
        # The state key prevents repeated posts during the 15-minute workflow schedule.
        week_key = time.strftime("%G-W%V", local)
        if local.tm_wday == 4 and local.tm_hour >= 18 and sent.get("share_week") != week_key:
            _api(token, "sendMessage", chat_id=channel_id, text=SHARE_TEXT, parse_mode="HTML",
                 disable_web_page_preview=True, reply_markup=build_share_keyboard(channel_id, os.environ.get("CHANNEL_URL", "")))
            sent["share_week"] = week_key
    except Exception as exc:
        # Do not print the request URL: it holds the token.
        print(f"[ENGAGE ERROR] {type(exc).__name__}: {exc if isinstance(exc, RuntimeError) else ''}", file=sys.stderr)
