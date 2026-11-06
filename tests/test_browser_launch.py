"""Security checks for the gateway-owned interactive browser launch."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from copilot.browser import BrowserCopilot


class BrowserLaunchTests(unittest.TestCase):
    @patch("copilot.browser.sync_playwright")
    @patch.object(BrowserCopilot, "_restore_session_cookies")
    def test_edge_login_keeps_chromium_sandbox_enabled(self, _restore, playwright_start):
        playwright = playwright_start.return_value.start.return_value
        context = playwright.chromium.launch_persistent_context.return_value
        context.pages = [MagicMock()]

        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"COPILOT_BROWSER_CHANNEL": "msedge"}):
                browser = BrowserCopilot(profile_dir=folder, headless=False).start()
            browser.close()

        kwargs = playwright.chromium.launch_persistent_context.call_args.kwargs
        self.assertEqual(kwargs["channel"], "msedge")
        self.assertFalse(kwargs["headless"])
        self.assertIs(kwargs["chromium_sandbox"], True)
        self.assertNotIn("args", kwargs)
        self.assertNotIn("ignore_default_args", kwargs)


if __name__ == "__main__":
    unittest.main()
