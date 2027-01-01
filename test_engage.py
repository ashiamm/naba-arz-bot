import calendar
import os
import unittest
from unittest import mock

import engage


class EngagementTests(unittest.TestCase):
    def test_friday_share_post_is_sent_once(self):
        # 2027-01-01 14:30 UTC = 18:00 in Tehran.
        now = calendar.timegm((2027, 1, 1, 14, 30, 0, 0, 0, 0))
        state = {"digests": {"welcome": 827, "poll": "2027-01-01"}}
        with mock.patch.dict(os.environ, {"CHANNEL_URL": "https://t.me/nabz_bours_arz"}):
            with mock.patch.object(engage, "_api", return_value={"message_id": 900}) as api:
                engage.run(state, "test-token", "-1005948269137", now=now)
        self.assertEqual(state["digests"]["share_week"], "2026-W53")
        api.assert_called_once()
        self.assertEqual(api.call_args.args[1], "sendMessage")
        self.assertIsNotNone(api.call_args.kwargs["reply_markup"])


if __name__ == "__main__":
    unittest.main()
