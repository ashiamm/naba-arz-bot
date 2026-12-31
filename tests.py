import time
import unittest
from unittest import mock

import bot
import dashboard
import engage


class BotTests(unittest.TestCase):
    def test_old_news_is_stale(self):
        now = time.time()
        self.assertTrue(bot.is_stale({"published_parsed": time.gmtime(now - 40 * 3600)}, now))
        self.assertFalse(bot.is_stale({"published_parsed": time.gmtime(now - 3600)}, now))
        self.assertFalse(bot.is_stale({}, now))

    def test_relevance(self):
        self.assertTrue(bot.is_financial_news("Gold hits record", "", ""))
        self.assertTrue(bot.is_financial_news("Markets today", "Inflation and the dollar rose", ""))
        self.assertTrue(bot.is_financial_news("Markets mixed", "Bitcoin and oil prices moved during the session.", ""))
        self.assertFalse(bot.is_financial_news("A new movie", "gold dollar", ""))
        self.assertTrue(bot.is_financial_news("قیمت دلار آزاد افزایش یافت", "بازار ارز امروز نوسان داشت", ""))
        self.assertTrue(bot.is_financial_news("رشد قیمت طلای ۱۸ عیار", "قیمت سکه نیز تغییر کرد", ""))
        self.assertTrue(bot.is_financial_news("شاخص کل بورس تهران", "بازار سرمایه با رشد همراه شد", ""))

    def test_english_headline_is_rejected(self):
        with self.assertRaises(ValueError):
            bot.polish_and_format_html("Meta headlines today\nمتن", {})

    def test_caption_keeps_tags_whole(self):
        text = "<b>x</b>\n" + "word " * 400 + "\n<a href=\"https://e.com\">src</a>"
        short = bot._fit_caption_length(text)
        self.assertLessEqual(len(short), bot.MAX_PHOTO_CAPTION_LEN)
        self.assertIn("src</a>", short)

    def test_rss_summary_uses_longest_available_content(self):
        entry = {
            "summary": "Short text",
            "description": "Short description.",
            "content": [{"type": "text/html", "value": "<p>Full article excerpt about central bank policy and the gold market.</p>"}],
        }
        self.assertIn("Full article excerpt", bot.extract_entry_summary(entry))
        self.assertTrue(bot.has_real_summary("Central bank policy update", bot.extract_entry_summary(entry)))

    def test_headline_only_entries_are_allowed_for_screening(self):
        title = "Gold price forecast for 2027 - Morningstar"
        self.assertFalse(bot.has_real_summary(title, title))
        self.assertTrue(bot.has_real_summary(title, ""))
        self.assertFalse(bot.has_real_summary("Gold rises", ""))
        self.assertTrue(bot.has_real_summary("Gold prices fall after Fed update", ""))
        self.assertTrue(bot.has_real_summary(title, "Analysts expect central bank buying to slow next year as yields rise."))

    def test_headline_only_post_does_not_invent_details(self):
        news = {"title": "Gold price forecast for 2027 - Morningstar", "summary": "", "link": "https://example.com/news"}
        with mock.patch.object(bot, "_translate_to_persian_fallback", return_value="پیش‌بینی قیمت طلا برای سال ۲۰۲۷"):
            post = bot.build_fallback_html(news)
        self.assertIn("پیش‌بینی قیمت طلا", post)
        self.assertIn("مطالعه منبع اصلی خبر", post)

    def test_same_topic_is_spaced_out(self):
        state = {"archive": [{"tag": "#طلا", "ts": 1000}]}
        self.assertTrue(bot.topic_posted_recently(state, {"title": "Gold falls"}, now=2000))
        self.assertFalse(bot.topic_posted_recently(state, {"title": "Gold falls"}, now=20000))

    def test_jalali_date(self):
        self.assertEqual(bot.to_jalali(2026, 12, 24), (1405, 10, 3))
        self.assertEqual(bot.to_jalali(2026, 3, 21), (1405, 1, 1))

    def test_only_important_new_events_are_kept(self):
        news = [{"link": f"https://e.com/{i}", "title": f"t{i}", "summary": "s"} for i in range(3)]
        answer = '[{"i":0,"score":9,"duplicate":false},{"i":1,"score":9,"duplicate":true},{"i":2,"score":3}]'
        reply = mock.Mock()
        reply.json.return_value = {"choices": [{"message": {"content": answer}}]}
        with mock.patch.object(bot.requests, "post", return_value=reply), mock.patch.object(bot, "save_seen"):
            state = {"links": [], "fingerprints": [], "titles": []}
            self.assertEqual(bot.pick_important(news, state, "key"), [news[0]])

    def test_consumer_and_off_topic_stories_are_excluded(self):
        self.assertFalse(bot.is_financial_news("TV prices stay below inflation", "", ""))
        self.assertFalse(bot.is_financial_news("Trump signs farm bill", "Markets react to policy", ""))
        self.assertFalse(bot.is_financial_news("SpaceX rocket launch succeeds", "Investors watch markets", ""))

    def test_persian_categories(self):
        self.assertEqual(bot.categorize({"title": "قیمت دلار آزاد افزایش یافت", "summary": ""}), "#ارز")
        self.assertEqual(bot.categorize({"title": "طلای ۱۸ عیار رکورد زد", "summary": ""}), "#طلا")
        self.assertEqual(bot.categorize({"title": "شاخص کل بورس تهران رشد کرد", "summary": ""}), "#بورس")
        self.assertEqual(bot.categorize({"title": "بانک مرکزی نرخ بهره را تغییر داد", "summary": ""}), "#بانک_مرکزی")
        self.assertEqual(bot.categorize({"title": "قیمت بیت‌کوین افزایش یافت", "summary": ""}), "#کریپتو")

    def test_publishing_cadence_configuration(self):
        self.assertEqual(bot.MIN_NEWS_GAP_MINUTES, 10)
        self.assertEqual(bot.MAX_POSTS_PER_DAY, 16)
        self.assertEqual(bot.MAX_POSTS_PER_RUN, 2)
        self.assertEqual(bot.MAX_NEWS_AGE_HOURS, 36)

    def test_news_gap_is_enforced(self):
        gap = bot.MIN_NEWS_GAP_MINUTES * 60
        self.assertFalse(bot.is_news_gap_open(1000, now=1000 + gap - 1))
        self.assertTrue(bot.is_news_gap_open(1000, now=1000 + gap))

    def test_war_news_is_excluded(self):
        self.assertFalse(bot.is_financial_news("Iran's oil blockade could reignite the war", "", ""))
        self.assertTrue(bot.is_financial_news("US and China trade war hits stocks", "", ""))
        self.assertFalse(bot.is_war_news("Software company earnings rise"))

    def test_tehran_clock_uses_utc_plus_330(self):
        self.assertEqual(bot.tehran_time(0).tm_hour, 3)
        self.assertEqual(bot.tehran_time(0).tm_min, 30)

    def test_tehran_date_rolls_over_at_tehran_midnight(self):
        self.assertEqual(bot.tehran_date(20 * 3600), "1970-01-01")
        self.assertEqual(bot.tehran_date(21 * 3600), "1970-01-02")

    def test_dashboard_resolves_public_channel_username_from_url(self):
        self.assertEqual(
            dashboard.channel_username(-1005948269137, "https://t.me/nabz_bours_arz"),
            "nabz_bours_arz",
        )
        self.assertEqual(dashboard.channel_username("@nabz_bours_arz"), "nabz_bours_arz")
        self.assertEqual(
            dashboard.channel_username(-1005948269137, "https://t.me/+privateinvite"),
            "",
        )

    def test_share_keyboard_works_with_numeric_channel_id(self):
        keyboard = engage.build_share_keyboard(
            -1005948269137,
            "https://t.me/nabz_bours_arz",
        )
        self.assertIn("https://t.me/share/url?", keyboard["inline_keyboard"][0][0]["url"])

    def test_quiet_hours(self):
        self.assertTrue(bot.is_quiet_time(0))  # 03:30 Tehran
        self.assertFalse(bot.is_quiet_time(8 * 3600))  # 11:30 Tehran

    def test_crypto_limit(self):
        state = {"archive": [{"tag": "#کریپتو", "ts": 90000}, {"tag": "#کریپتو", "ts": 95000}]}
        self.assertTrue(bot.crypto_limit_reached(state, {"title": "Bitcoin jumps"}, now=100000))
        self.assertFalse(bot.crypto_limit_reached(state, {"title": "Gold jumps"}, now=100000))


if __name__ == "__main__":
    unittest.main()
