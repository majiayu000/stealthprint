"""Exercise the published update filters with a capped archive and no network."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "site" / "site.js"


@unittest.skipUnless(shutil.which("node"), "site filter interaction needs Node.js")
class UpdateFilterTests(unittest.TestCase):
    def test_filters_keep_the_full_archive_total_and_download_notice(self):
        # Run the page script unchanged with only the DOM hooks this page uses.
        harness = """
const assert = require('node:assert/strict');
const { runInNewContext } = require('node:vm');
const rows = Array.from({length: 200}, (_, index) => ({
  dataset: {search: index === 0 ? 'Needle' : 'Other', kind: 'blue', signals: 'change'},
}));
function control() {
  return {value: '', addEventListener(name, fn) { this[name] = fn; }};
}
const summary = '200 / 237 组记录 · 完整历史可下载';
const search = control(), kind = control(), signal = control();
const count = {textContent: summary}, empty = {};
const elements = {'update-search': search, 'update-kind': kind, 'update-signal': signal,
                  'update-count': count, 'update-empty': empty};
const document = {
  querySelectorAll: selector => selector === '[data-update]' ? rows : [],
  getElementById: id => elements[id] || null,
};
runInNewContext(require('node:fs').readFileSync(0, 'utf8'), {
  document, window: {addEventListener() {}}, location: new URL('https://example.invalid/'), URL,
});
function check(matches) {
  assert.equal(rows.filter(row => !row.hidden).length, matches);
  assert.equal(empty.hidden, matches !== 0);
  assert.ok(count.textContent.includes(summary), count.textContent);
  assert.ok(count.textContent.includes('本页匹配 ' + matches + ' 组'), count.textContent);
}
search.value = 'NEEDLE'; search.input(); check(1);
kind.value = 'amber'; kind.change(); check(0);
kind.value = ''; kind.change(); check(1);
search.value = ''; search.input();
assert.equal(count.textContent, summary);
signal.value = 'change'; signal.change(); check(200);
signal.value = ''; signal.change();
assert.equal(count.textContent, summary);
"""
        result = subprocess.run(["node", "-e", harness], input=SCRIPT.read_text(encoding="utf-8"),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
