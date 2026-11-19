"""Dead-code cleanup (SPEC 2026-11-19 Part D.3): the big-ux overhaul left selectors nothing renders
any more (.infra-summary, .section-jump, .ai-local-model, .ai-hist, .m3-search-view__results,
.ov-status__body, .ov-status__note, .ai-summary, .ai-summary-model). Their CSS rules were removed
from src/*.css and .section-jump left the m3.jsx pressable list. This test pins the removal;
restoring any of the old CSS files fails it.
Note the word boundaries: .ai-history* and .section-jumps-lookalikes are live and allowed."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Exact dead class tokens (regex; \b keeps .ai-history and friends matching-free).
DEAD = (
    r'\.infra-summary\b',
    r'\.section-jump\b',
    r'\.section-jumps\b',
    r'\.ai-local-model\b',
    r'\.ai-hist\b',
    r'\.m3-search-view__results\b',
    r'\.ov-status__body\b',
    r'\.ov-status__note\b',
    r'\.ai-summary\b',
    r'\.ai-summary-model\b',
)


class DeadCssTests(unittest.TestCase):
    def test_dead_selectors_are_gone_from_sources(self):
        import re
        files = [p for p in (ROOT / 'src').rglob('*') if p.suffix in ('.css', '.jsx', '.mjs')]
        self.assertTrue(files)
        for pattern in DEAD:
            for path in files:
                text = path.read_text(encoding='utf-8')
                self.assertIsNone(re.search(pattern, text), f'{pattern} survived in {path.name}')


if __name__ == '__main__':
    unittest.main()
