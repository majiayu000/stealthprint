"""Check Back and Forward in a single static archive case without a server."""
from pathlib import Path
import shutil
import subprocess
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "site" / "site.js"


@unittest.skipUnless(shutil.which("node"), "case history needs Node.js")
class CandidateHistoryTests(unittest.TestCase):
    def test_same_document_history_restores_the_table(self):
        harness = """
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(0, 'utf8');
const {runInNewContext} = require('node:vm');
function check(previous) {
  const url = new URL('https://example.invalid/case/#timeline');
  if (previous) url.searchParams.set('candidate', previous);
  const events = {}, scrolls = [];
  const element = id => ({
    dataset: {}, children: [], parentElement: {closest: () => null}, closest: () => null,
    classList: {toggle() {}}, append(node) {this.children.push(node);},
    replaceChildren() {this.children = [];}, scrollIntoView() {scrolls.push(id);},
    setAttribute(k, v) {this[k] = v;}, addEventListener(k, fn) {this[k] = fn;},
  });
  const ids = Object.fromEntries(['probe-data', 'probe-rows', 'probe-selection', 'probe-details',
    'timeline', 'archive'].map(id => [id, element(id)]));
  ids['probe-data'].textContent = JSON.stringify({
    A: [{probe: 'alpha', api: 1, local: 1}], B: [{probe: 'beta', api: 2, local: 2}],
  });
  ids['probe-selection'].textContent = 'Choose a row';
  const buttons = ['A','B'].map(name => {
    const button = element(name); button.dataset.candidate = name;
    button.setAttribute('aria-pressed', 'false'); return button;
  });
  runInNewContext(source, {URL, location: url, matchMedia: () => ({matches: true}),
    document: {getElementById: id => ids[id], createElement: element,
      querySelectorAll: selector => selector === '[data-candidate]' ? buttons : []},
    window: {addEventListener(k, fn) {events[k] = fn;}},
    history: {replaceState(_state, _title, next) {url.href = next.href;}},
  });
  const first = url.href;
  url.hash = 'archive'; events.hashchange();
  buttons[1].click();
  const second = url.href;
  assert.equal(url.searchParams.get('candidate'), 'B');
  function traverse(href) {
    url.href = href;
    if (events.popstate) events.popstate();
    events.hashchange();
  }
  function verify(selected, probes, label) {
    assert.deepEqual(buttons.filter(b => b['aria-pressed'] === 'true').map(b => b.dataset.candidate), selected);
    assert.deepEqual(ids['probe-rows'].children.map(tr => tr.children[0].textContent), probes);
    assert.equal(ids['probe-selection'].textContent, label);
  }
  traverse(first);
  if (previous === 'A') verify(['A'], ['alpha'], 'A · 1 条探针');
  else verify([], [], 'Choose a row');
  assert.equal(scrolls.at(-1), 'timeline');
  traverse(second);
  verify(['B'], ['beta'], 'B · 1 条探针');
}
for (const previous of ['A', null, 'unknown']) check(previous);
"""
        result = subprocess.run(
            ["node", "-e", harness], input=SCRIPT.read_text(encoding="utf-8"),
            encoding="utf-8", capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
