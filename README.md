# NABZ ARZ | ربات خبر بازارهای مالی

رباتی که خبرهای اقتصادی را از RSS می‌خواند، به فارسی بازنویسی می‌کند و در کانال تلگرام می‌فرستد.

## امکانات
- جمع‌آوری خبر از CNBC، MarketWatch، BBC و Google News
- بازنویسی و تحلیل با هوش مصنوعی (Groq)، و ترجمه‌ی ساده در صورت خطا
- جلوگیری از خبر تکراری
- حداکثر ۲۰ پست در روز
- دسته‌بندی خبرها با هشتگ
- خلاصه‌ی روزانه بعد از ساعت ۲۱ و هفتگی جمعه‌ها بعد از ساعت ۲۲ (به وقت تهران)
- اجرای خودکار با GitHub Actions

## راه‌اندازی
در Settings → Secrets and variables → Actions این موارد را بسازید:

| نام | توضیح |
|---|---|
| `TELEGRAM_BOT_TOKEN` | توکن ربات از BotFather |
| `TELEGRAM_CHAT_ID` | آیدی کانال، مثل `@channel` |
| `GROQ_API_KEY` | اختیاری |
| `CHANNEL_URL` | اختیاری، لینک دکمه‌ی کانال |

## اجرای محلی
```bash
pip install feedparser requests python-telegram-bot schedule
python bot.py --once
```

> تحلیل‌ها خودکار تولید می‌شوند و توصیه‌ی مالی یا سرمایه‌گذاری نیستند.
