"""Exercise the static archive's copy-button feedback without a clipboard."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "site" / "site.js"


@unittest.skipUnless(shutil.which("node"), "copy interaction needs Node.js")
class CopyFeedbackTests(unittest.TestCase):
    def test_latest_attempt_owns_the_result_and_reset(self):
        harness = """
const assert = require('node:assert/strict');
const {runInNewContext} = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const code = {textContent: 'example', parentElement: {before() {}}};
const button = {setAttribute(k, v) {this[k] = v;}, addEventListener(k, v) {this[k] = v;}};
const requests = [], timers = new Map();
let now = 0, nextId = 0;
function advance(ms) {
  now += ms;
  for (const [id, timer] of timers) if (timer.due <= now) {timers.delete(id); timer.run();}
}
runInNewContext(source, {
  document: {
    querySelectorAll: s => s === 'pre > code' ? [code] : [],
    getElementById: () => null,
    createElement: tag => tag === 'button' ? button : {append() {}},
  },
  location: new URL('https://example.invalid/'), URL, window: {addEventListener() {}},
  navigator: {clipboard: {writeText: () => new Promise((ok, fail) => requests.push({ok, fail}))}},
  console: {error() {}},
  setTimeout(fn, ms) {const id = ++nextId; timers.set(id, {due: now + ms, run: fn}); return id;},
  clearTimeout(id) {timers.delete(id);},
});
function feedback(text, aria) {
  assert.equal(button.textContent, text);
  assert.equal(button['aria-label'], aria);
}
(async () => {
  const first = button.click();
  requests.shift().ok(); await first;
  advance(2000);
  const next = button.click();
  requests.shift().fail(new Error('denied')); await next;
  advance(500); // The previous success reached its timeout.
  feedback('请选中文本复制', '复制失败，请选中文本复制');
  advance(2000);
  feedback('复制', '复制这段代码');
  const older = button.click(), newer = button.click();
  const slow = requests.shift();
  requests.shift().fail(new Error('denied')); await newer;
  slow.ok(); await older; // The stale promise resolves after the newer denial.
  feedback('请选中文本复制', '复制失败，请选中文本复制');
})().catch(error => {console.error(error); process.exitCode = 1;});
"""
        result = subprocess.run(["node", "-e", harness], input=SCRIPT.read_text(encoding="utf-8"),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
