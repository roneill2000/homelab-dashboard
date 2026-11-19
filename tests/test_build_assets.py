"""Build output (build.mjs, SPEC 2026-11-19 Part B): index.html is the small telemetry shell that
links the hashed, immutable bundles under static/; each bundle's 12-char hash is the SHA-256 prefix
of its own bytes, and the page keeps no inline copy of the app. Rebuilding with the old
inline-asset build.mjs breaks every assertion here."""
import hashlib
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class BuildAssetsTests(unittest.TestCase):
    def test_shell_references_existing_hashed_bundles(self):
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        self.assertLess(len(html), 20_000, 'index.html must stay the ~2 KiB telemetry shell, not a 600 KiB inline page')
        js = re.search(r'<script src="/static/app\.([a-f0-9]{12})\.js"></script>', html)
        css = re.search(r'<link rel="stylesheet" href="/static/app\.([a-f0-9]{12})\.css">', html)
        self.assertIsNotNone(js, 'index.html must load the hashed JS bundle')
        self.assertIsNotNone(css, 'index.html must load the hashed CSS bundle')
        for ref in (js.group(1) + '.js', css.group(1) + '.css'):
            bundle = ROOT / 'static' / ('app.' + ref)
            self.assertTrue(bundle.is_file(), 'missing bundle ' + ref)
            digest = hashlib.sha256(bundle.read_bytes()).hexdigest()[:12]
            self.assertEqual(ref[:12], digest, ref + ' name is not the SHA-256 prefix of its bytes')

    def test_no_inline_copy_of_the_app(self):
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        inline_scripts = re.findall(r'<script(?![^>]*src=)[^>]*>(.*?)</script>', html, flags=re.S)
        self.assertEqual(len(inline_scripts), 1, 'only the telemetry slot may be an inline <script>')
        self.assertIn('/*__INITIAL_TELEMETRY_SLOT__*/', inline_scripts[0])
        inline_style = ''.join(re.findall(r'<style[^>]*>(.*?)</style>', html, flags=re.S))
        self.assertLess(len(inline_style), 8_000, 'the inline <style> holds only @font-face, not the app CSS')


if __name__ == '__main__':
    unittest.main()
