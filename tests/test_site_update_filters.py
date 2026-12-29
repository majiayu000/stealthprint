"""Exercise the published update filters with a capped archive and no network."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "site" / "site.js"


@unittest.skipUnless(shutil.which("node"), "site filter interaction needs Node.js")
class UpdateFilterTests(unittest.TestCase):
    def test_filtering_and_history_restoration_keep_the_archive_summary(self):
        # Run the page script unchanged with only the DOM hooks this page uses.
        harness = """
const assert = require('node:assert/strict');
const { runInNewContext } = require('node:vm');
const rows = Array.from({length: 200}, (_, index) => ({
  dataset: {search: index === 0 ? 'Needle Café Andre\\u0301' : 'Other', kind: 'blue', signals: 'change'},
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
// Controls can already have restored values when the deferred script starts.
kind.value = 'amber';
const listeners = {}, timers = [];
const script = require('node:fs').readFileSync(0, 'utf8');
function start() {
  runInNewContext(script, {
    document, window: {addEventListener(name, fn) { listeners[name] = fn; }},
    location: new URL('https://example.invalid/'), URL, setTimeout(fn) { timers.push(fn); },
  });
}
start();
function check(matches) {
  assert.equal(rows.filter(row => !row.hidden).length, matches);
  assert.equal(empty.hidden, matches !== 0);
  assert.ok(count.textContent.includes(summary), count.textContent);
  assert.ok(count.textContent.includes('本页匹配 ' + matches + ' 组'), count.textContent);
}
check(0);
// A history traversal may restore form state after pageshow, without change/input.
listeners.pageshow({persisted: false});
kind.value = ''; search.value = 'Needle';
while (timers.length) timers.shift()();
check(1);
search.value = 'Cafe\\u0301'; search.input(); check(1);
search.value = 'ANDRÉ'; search.input(); check(1);
search.value = 'cafe'; search.input(); check(0);
search.value = 'NEEDLE'; search.input(); check(1);
kind.value = 'amber'; kind.change(); check(0);
kind.value = ''; kind.change(); check(1);
search.value = ''; search.input();
assert.equal(count.textContent, summary);
signal.value = 'change'; signal.change(); check(200);
signal.value = ''; signal.change();
assert.equal(count.textContent, summary);
// An unfiltered, empty archive already has its own baseline notice.
rows.length = 0;
count.textContent = '0 / 0 组记录 · 完整历史可下载';
start();
assert.equal(empty.hidden, true);
search.value = 'needle'; search.input(); assert.equal(empty.hidden, false);
search.value = ''; search.input(); assert.equal(empty.hidden, true);
"""
        result = subprocess.run(["node", "-e", harness], input=SCRIPT.read_text(encoding="utf-8"),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
