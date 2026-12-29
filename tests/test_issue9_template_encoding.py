"""The offline report's UTF-8 file format must not depend on the OS locale."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "issue9_templates.py"
RUN = """
import runpy, sys
from pathlib import Path
from unittest.mock import Mock, patch
with patch.dict(sys.modules, {"jinja2": Mock(), "transformers": Mock()}):
    main = runpy.run_path(sys.argv[1])["main"]
main.__globals__["ROOT"] = Path(sys.argv[2])
with patch("importlib.metadata.version", return_value="test"):
    main()
"""


class TemplateFileEncodingTests(unittest.TestCase):
    def test_unicode_json_round_trips_in_a_non_utf8_locale(self):
        env = dict(os.environ, LC_ALL="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs, data = root / "docs", root / "stealthprint" / "data"
            docs.mkdir()
            data.mkdir(parents=True)
            config = {"fixed_template_date": "test", "unavailable": ["待确认"], "models": []}
            probes = {"base": "base: ", "probes": [["zh_long", "中文"]]}
            for cfg_esc, probe_esc in ((False, True), (True, False), (True, True)):
                with self.subTest(config_escaped=cfg_esc, probes_escaped=probe_esc):
                    (docs / "issue9-template-inputs.json").write_text(json.dumps(config, ensure_ascii=cfg_esc), encoding="utf-8")
                    (data / "probes.json").write_text(json.dumps(probes, ensure_ascii=probe_esc), encoding="utf-8")
                    result = subprocess.run([sys.executable, "-c", RUN, str(SCRIPT), tmp],
                                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    report = (docs / "issue9-template-results.json").read_text(encoding="utf-8")
                    self.assertIn("中文", report)
                    self.assertEqual(json.loads(report)["unavailable_official_tokenizers"], ["待确认"])
                    self.assertEqual(json.loads(report)["fixtures"]["base_zh"][0]["content"], "base: 中文")
