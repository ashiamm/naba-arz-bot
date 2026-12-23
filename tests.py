import time
import unittest

import bot


class BotTests(unittest.TestCase):
    def test_old_news_is_stale(self):
        now = time.time()
        self.assertTrue(bot.is_stale({"published_parsed": time.gmtime(now - 30 * 3600)}, now))
        self.assertFalse(bot.is_stale({"published_parsed": time.gmtime(now - 3600)}, now))
        self.assertFalse(bot.is_stale({}, now))

    def test_relevance(self):
        self.assertTrue(bot.is_financial_news("Gold hits record", "", ""))
        self.assertTrue(bot.is_financial_news("Markets today", "Inflation and the dollar rose", ""))
        self.assertFalse(bot.is_financial_news("A new movie", "gold dollar", ""))

    def test_english_headline_is_rejected(self):
        with self.assertRaises(ValueError):
            bot.polish_and_format_html("Meta headlines today\nمتن", {})

    def test_caption_keeps_tags_whole(self):
        text = "<b>x</b>\n" + "word " * 400 + "\n<a href=\"https://e.com\">src</a>"
        short = bot._fit_caption_length(text)
        self.assertLessEqual(len(short), bot.MAX_PHOTO_CAPTION_LEN)
        self.assertIn("src</a>", short)

    def test_headline_only_entries_are_skipped(self):
        title = "Gold price forecast for 2027 - Morningstar"
        self.assertFalse(bot.has_real_summary(title, title))
        self.assertTrue(bot.has_real_summary(title, "Analysts expect central bank buying to slow next year as yields rise."))

    def test_same_topic_is_spaced_out(self):
        state = {"archive": [{"tag": "#طلا", "ts": 1000}]}
        self.assertTrue(bot.topic_posted_recently(state, {"title": "Gold falls"}, now=2000))
        self.assertFalse(bot.topic_posted_recently(state, {"title": "Gold falls"}, now=20000))


if __name__ == "__main__":
    unittest.main()
