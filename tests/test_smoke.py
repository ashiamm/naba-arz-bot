import unittest
import bot

class SmokeTests(unittest.TestCase):
    def test_models(self):
        self.assertIn('openai/gpt-oss-120b', bot.GROQ_MODELS)
        self.assertIn('openai/gpt-oss-20b', bot.GROQ_MODELS)

if __name__ == '__main__':
    unittest.main()
