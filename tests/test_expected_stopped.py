"""Services that may be stopped on purpose: the page and the widget must agree on which ones (spec 2 follow-up,
30 Nov 2026, after Minecraft was stopped for a while and both read it as a failure)."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class ExpectedStoppedTests(unittest.TestCase):
    def catalog_list(self):
        text = (ROOT / 'src' / 'catalog.mjs').read_text(encoding='utf-8')
        m = re.search(r"export const expectedStopped=\[([^\]]*)\]", text)
        self.assertIsNotNone(m, 'src/catalog.mjs must export expectedStopped')
        return re.findall(r"'([^']+)'", m.group(1))

    def widget_list(self):
        text = (ROOT / 'backend' / 'backend_patch.py').read_text(encoding='utf-8')
        m = re.search(r"expected_stopped = \{([^}]*)\}", text)
        self.assertIsNotNone(m, 'the widget summary must carry its own expected_stopped set')
        return re.findall(r"'([^']+)'", m.group(1))

    def test_page_and_widget_list_the_same_services(self):
        page, widget = self.catalog_list(), self.widget_list()
        self.assertEqual(sorted(page), sorted(widget), 'catalog.mjs and the widget disagree about stopped services')
        self.assertEqual(page, sorted(set(page)), 'no id twice')

    def test_the_alerts_list_uses_container_names_and_keeps_the_minecraft_server(self):
        # The alert works on Unraid container names, not catalog ids, so it is checked separately.
        text = (ROOT / 'alerts' / 'homelab_alerts.py').read_text(encoding='utf-8')
        m = re.search(r"INTENTIONALLY_STOPPED = \{([^}]*)\}", text)
        self.assertIsNotNone(m)
        self.assertIn('itzg-minecraft-server', m.group(1))


if __name__ == '__main__':
    unittest.main()
