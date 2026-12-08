import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import hashlib

SCRIPT = Path(__file__).parents[1] / 'scripts/update.sh'
CODE = SCRIPT.read_text().split("<<'PY_RELEASE'\n", 1)[1].split('\nPY_RELEASE', 1)[0]

class ReleaseTests(unittest.TestCase):
    def execute_archive(self, name, body=b'ok', mismatch=False):
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode='w:gz') as tar:
            item = tarfile.TarInfo(name); item.size = len(body)
            tar.addfile(item, io.BytesIO(body))
        data = blob.getvalue()
        digest = '0'*64 if mismatch else hashlib.sha256(data).hexdigest()
        release = {'draft':False,'prerelease':True,'tag_name':'beta-v0.7.8-1','assets':[
            {'name':'SHA256SUMS','browser_download_url':'https://example.test/sums'},
            {'name':'amnezia-control-beta-v0.7.8-1.tar.gz','browser_download_url':'https://example.test/archive'}]}
        def urlopen(request, timeout):
            url = request.full_url
            return io.BytesIO(data if url.endswith('/archive') else (digest+'  amnezia-control-beta-v0.7.8-1.tar.gz\n').encode() if url.endswith('/sums') else json.dumps([{'draft':False,'prerelease':False,'tag_name':'v0.7.7'}, release]).encode())
        with tempfile.TemporaryDirectory() as temp:
            output=Path(temp)/'source'
            with patch('sys.argv',['download',str(output),'']), patch('urllib.request.urlopen',side_effect=urlopen):
                exec(compile(CODE,'release-downloader','exec'),{})
            self.assertEqual((output/name).read_bytes(), body)

    def test_verified_archive(self): self.execute_archive('backend/manage.py')
    def test_checksum_rejected(self):
        with self.assertRaises(ValueError): self.execute_archive('backend/manage.py',mismatch=True)
    def test_traversal_rejected(self):
        with self.assertRaises(ValueError): self.execute_archive('../escape')
    def test_absolute_rejected(self):
        with self.assertRaises(ValueError): self.execute_archive('/escape')
