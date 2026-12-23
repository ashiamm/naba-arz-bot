"""Opt-in live test against a dedicated Telegram TEST bot and private chat.

Requires TEST_TELEGRAM_BOT_TOKEN, TEST_TELEGRAM_CHAT_ID and GROQ_API_KEY.
Does not read production Telegram credentials or chat destination.
"""
import asyncio
import os
import sys
from telegram import Bot
import bot
import safe_runner


def config():
    chat = os.environ.get('TEST_TELEGRAM_CHAT_ID', '').strip()
    token = os.environ.get('TEST_TELEGRAM_BOT_TOKEN', '').strip()
    key = os.environ.get('GROQ_API_KEY', '').strip()
    if not chat or not token or not key:
        raise RuntimeError('Missing TEST_TELEGRAM_CHAT_ID, TEST_TELEGRAM_BOT_TOKEN, or GROQ_API_KEY')
    production_token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    if production_token and token == production_token:
        raise RuntimeError('Test bot token must differ from production bot token')
    return chat, token, key


async def telegram_check(token, chat):
    async with Bot(token=token) as api:
        me = await api.get_me()
        target = await api.get_chat(chat)
        print('Test bot authenticated; target type:', target.type, 'test bot ID:', me.id)
        if target.type not in ('channel', 'supergroup', 'group', 'private'):
            raise RuntimeError('Unsupported test target')
    sample = ('🧪 <b>NABZ ARZ | تست نسخه جدید</b>\n\n'
              'این پیام فقط برای بررسی اتصال و فرمت انتشار در محیط آزمایشی است.\n'
              'ℹ️ این مطلب توصیهٔ سرمایه‌گذاری نیست.')
    await safe_runner.safe_send(token, chat, sample)
    print('Test message sent')


def groq_check(key):
    response = bot.requests.post(bot.GROQ_API_URL,
        headers={'Authorization': f'Bearer {key}'},
        json={'model': bot.GROQ_MODELS[0],
              'messages': [{'role': 'user', 'content': 'فقط بنویس: تست موفق بود'}],
              'reasoning_effort': 'low', 'max_tokens': 100}, timeout=35)
    response.raise_for_status()
    text = (response.json()['choices'][0]['message'].get('content') or '').strip()
    if not text:
        raise RuntimeError('Groq returned empty result')
    print('Groq response received, characters:', len(text))


def main():
    chat, token, key = config()
    groq_check(key)
    asyncio.run(telegram_check(token, chat))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('INTEGRATION TEST FAILED:', error, file=sys.stderr)
        sys.exit(1)
