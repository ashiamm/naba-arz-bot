"""Channel engagement: one pinned welcome post and one poll every evening."""
import sys
import time

import requests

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


def _api(token, method, **params):
    data = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=20).json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description"))
    return data["result"]


def run(state: dict, token: str, channel_id: str, now=None):
    now = now or time.time()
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
                 options=[{"text": o} for o in options])
            sent["poll"] = today
    except Exception as exc:
        # Do not print the request URL: it holds the token.
        print(f"[ENGAGE ERROR] {type(exc).__name__}: {exc if isinstance(exc, RuntimeError) else ''}", file=sys.stderr)
