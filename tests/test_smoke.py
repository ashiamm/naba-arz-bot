"""Offline behavior tests. No messages or network calls are made."""
import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import bot
import safe_runner


class SmokeTests(unittest.TestCase):
    def test_models(self):
        self.assertIn('openai/gpt-oss-120b', bot.GROQ_MODELS)
        self.assertIn('openai/gpt-oss-20b', bot.GROQ_MODELS)

    def test_html_conversion(self):
        self.assertEqual(safe_runner.plain_text('<b>سلام</b><br>طلا &amp; ارز'), 'سلام\nطلا & ارز')

    def test_chunks_reassemble_within_limit(self):
        text = ' '.join(['بازار'] * 2400)
        parts = list(safe_runner.chunks(text, size=3500))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(0 < len(part) <= 3500 for part in parts))
        self.assertEqual(' '.join(parts), text)

    def test_long_message_uses_safe_plain_text(self):
        message = '<b>' + ('گزارش بازار ' * 450) + '</b>'
        client = unittest.mock.Mock()
        client.send_message = AsyncMock()
        client.send_photo = AsyncMock()
        with patch.object(safe_runner, 'Bot', return_value=client), patch.object(safe_runner, '_original_send', new_callable=AsyncMock) as legacy:
            asyncio.run(safe_runner.safe_send('token', '@test', message))
            self.assertFalse(legacy.called)
            self.assertTrue(client.send_message.called)
            for call in client.send_message.call_args_list:
                self.assertNotIn('<b>', call.kwargs['text'])
                self.assertLessEqual(len(call.kwargs['text']), 3500)

    def test_long_message_preserves_picture(self):
        client = unittest.mock.Mock()
        client.send_message = AsyncMock()
        client.send_photo = AsyncMock()
        message = '<b>' + ('سلام بازار ' * 450) + '</b>'
        with patch.object(safe_runner, 'Bot', return_value=client):
            asyncio.run(safe_runner.safe_send('token', '@test', message, image_url='https://<scrubbed-url-domain>/photo.jpg'))
        client.send_photo.assert_awaited_once()
        self.assertTrue(client.send_message.called)

    def test_digest_fallback_once_per_day(self):
        with tempfile.TemporaryDirectory() as path:
            previous = os.getcwd()
            try:
                os.chdir(path)
                posted = [{'time': 9999999999, 'title': 'خبر طلا', 'summary': 'خلاصه'}]
                with patch.object(safe_runner.core, 'load_tokens', return_value=('123:abc', '@test', '', '')), \
                     patch.object(safe_runner.core, 'load_seen', return_value={'posted': posted}), \
                     patch.object(safe_runner, 'safe_send', new_callable=AsyncMock) as sender, \
                     patch.object(safe_runner, 'state_date', return_value='2026-12-22'):
                    safe_runner.digest()
                    safe_runner.digest()
                    self.assertEqual(sender.await_count, 1)
                with open('digest_state.json', encoding='utf-8') as file:
                    self.assertEqual(json.load(file)['last_digest_date'], '2026-12-22')
            finally:
                os.chdir(previous)


if __name__ == '__main__':
    unittest.main()
