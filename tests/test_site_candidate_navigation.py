"""Offline interaction test for restoring a selected candidate on case pages."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "site" / "site.js"


@unittest.skipUnless(shutil.which("node"), "case navigation needs Node.js")
class CandidateNavigationTests(unittest.TestCase):
    def test_section_anchor_wins_while_candidate_is_restored(self):
        harness = """
const assert = require('node:assert/strict');
const { runInNewContext } = require('node:vm');
const script = require('node:fs').readFileSync(0, 'utf8');

function openCase(suffix) {
  const location = new URL('https://example.invalid/case/?candidate=A' + suffix);
  const scrolls = [];
  function element(id) {
    return {
      dataset: {}, classList: {toggle() {}}, parentElement: {closest() {return null;}},
      closest() {return null;}, append() {}, replaceChildren() {},
      addEventListener(name, fn) {this[name] = fn;},
      setAttribute(name, value) {this[name] = value;},
      scrollIntoView() {scrolls.push(id);},
    };
  }
  const ids = Object.fromEntries(['probe-data', 'probe-rows', 'probe-selection', 'probe-details', 'timeline']
    .map(id => [id, element(id)]));
  ids['probe-data'].textContent = JSON.stringify({A: [{probe: 'tiny', api: 2, local: 2}]});
  ids['probe-details'].closest = () => ids['probe-details'];
  const button = element('button');
  button.dataset.candidate = 'A';
  const document = {
    getElementById: id => ids[id],
    createElement: tag => element(tag),
    querySelectorAll: selector => selector === '[data-candidate]' ? [button] : [],
  };
  runInNewContext(script, {
    document, location, URL, window: {addEventListener() {}}, matchMedia: () => ({matches: true}),
    history: {replaceState(_a, _b, url) {location.href = url.href;}},
  });
  assert.equal(button['aria-pressed'], 'true');
  assert.equal(ids['probe-details'].open, true);
  return {scrolls, button, location};
}
const deepLink = openCase('#timeline');
assert.deepEqual(deepLink.scrolls, ['timeline']);
assert.equal(deepLink.location.hash, '#timeline');
deepLink.button.click();
assert.equal(deepLink.location.hash, '#probe-details');
assert.equal(deepLink.scrolls.at(-1), 'probe-details');
assert.deepEqual(openCase('').scrolls, ['probe-details']);
assert.deepEqual(openCase('#probe-details').scrolls, ['probe-details']);
"""
        result = subprocess.run(["node", "-e", harness], input=SCRIPT.read_text(encoding="utf-8"),
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
