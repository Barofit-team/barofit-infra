import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("discord_alerts", Path(__file__).resolve().parents[1] / "configure-discord-alerts.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class WebhookValidationTest(unittest.TestCase):
    def test_only_discord_https_webhooks_are_accepted(self):
        self.assertTrue(module.valid_webhook("https://discord.com/api/webhooks/123/fake_test_token"))
        for value in ("http://discord.com/api/webhooks/123/fake", "https://discord.com.evil.test/api/webhooks/123/fake", "https://example.com/api/webhooks/123/fake", "https://discord.com/api/webhooks/123/fake?wait=true"):
            self.assertFalse(module.valid_webhook(value))

if __name__ == "__main__":
    unittest.main()
