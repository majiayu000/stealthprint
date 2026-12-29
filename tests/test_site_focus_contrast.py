"""Check the shared keyboard focus ring against the site's surface palette."""
from pathlib import Path
import re
import unittest

CSS = Path(__file__).resolve().parents[1] / "site" / "styles.css"


def luminance(color):
    rgb = color.lstrip("#")
    if len(rgb) == 3:
        rgb = "".join(digit * 2 for digit in rgb)
    components = [int(rgb[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in components]
    return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


class FocusContrastTests(unittest.TestCase):
    def test_shared_outline_contrasts_with_light_and_dark_surfaces(self):
        css = CSS.read_text(encoding="utf-8")
        root = re.search(r":root\s*\{([^}]+)", css).group(1)
        palette = dict(re.findall(r"(--[\w-]+):\s*(#[\da-fA-F]+);", root))
        shared = re.search(r"summary:focus-visible\s*\{([^}]+)", css).group(1)
        token = re.search(r"outline:[^;]*var\((--[\w-]+)\)", shared).group(1)
        ring = luminance(palette[token])
        for name in ("--surface", "--paper", "--wash", "--dark"):
            with self.subTest(surface=name):
                light, dark = sorted((ring, luminance(palette[name])), reverse=True)
                self.assertGreaterEqual((light + 0.05) / (dark + 0.05), 3.0)
