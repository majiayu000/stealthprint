"""Check the downloader's file ownership on synthetic success and failure."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class DownloadStagingTests(unittest.TestCase):
    def test_refresh_preserves_neighboring_files(self):
        script = Path(__file__).resolve().parents[1] / 'fetch_tokenizers.sh'
        # Run the exact embedded Python entry point, using a fixture lock and no network.
        source = script.read_text(encoding='utf-8').split("<<'PY'\n", 1)[1].rsplit('\nPY\n', 1)[0]
        with TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'tok'
            output.mkdir()
            raw = b'{}'
            lock = root / 'tokenizers.lock'
            lock.write_text(json.dumps({'glm5': {'repo': 'zai-org/GLM-5', 'revision': 'offline',
                                                  'sha256': sha256(raw).hexdigest()}}), encoding='utf-8')
            expected = {'glm5.download': b'other download', 'glm53.download': b'unrelated notes',
                        'sources.lock.tmp': b'other manifest', 'glm53.json': b'previous copy'}
            for name, value in expected.items():
                (output / name).write_bytes(value)

            def offline(url, **kwargs):
                if url == 'https://huggingface.co/zai-org/GLM-5/resolve/offline/tokenizer.json':
                    return BytesIO(raw)
                raise OSError('offline fixture')

            with patch.object(sys, 'argv', ['-', str(output), str(lock)]), \
                    patch('urllib.request.urlopen', side_effect=offline), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as stopped:
                    exec(compile(source, str(script), 'exec'), {'__name__': '__main__'})
            self.assertEqual(stopped.exception.code, 1)  # Other fixture downloads failed.
            self.assertEqual((output / 'glm5.json').read_bytes(), raw)
            self.assertEqual(json.loads((output / 'sources.lock').read_bytes()),
                             json.loads(lock.read_bytes()))
            for name, value in expected.items():
                with self.subTest(name=name):
                    self.assertTrue((output / name).is_file())
                    self.assertEqual((output / name).read_bytes(), value)
            self.assertEqual({p.name for p in output.iterdir()},
                             set(expected) | {'glm5.json', 'sources.lock'})
