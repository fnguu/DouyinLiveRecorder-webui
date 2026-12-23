# -*- coding: utf-8 -*-
import os
import shutil
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from webui import runtime as rt


class DownloadIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='dl_idx_')
        self.old_dir = rt.DEFAULT_DOWNLOAD_DIR
        self.old_scan = rt._scan_download_dir
        rt.DEFAULT_DOWNLOAD_DIR = self.tmp
        rt._DOWNLOAD_INDEX.update(root='', ts=0.0, media=None, assets=None)

    def tearDown(self):
        rt.DEFAULT_DOWNLOAD_DIR = self.old_dir
        rt._scan_download_dir = self.old_scan
        rt._DOWNLOAD_INDEX.update(root='', ts=0.0, media=None, assets=None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, rel, data=b'x'):
        path = os.path.join(self.tmp, *rel.split('/'))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def test_single_scan_prune_and_filter(self):
        self.put('plat1/anchorA/anchorA_2026-12-24_01-00-00.mp4')
        self.put('plat1/anchorA/anchorA_2026-12-24_01-00-00.xml', b'<i/>')
        self.put('plat2/anchorA/anchorA_2026-12-24_02-00-00.mp4')
        self.put('plat1/anchorA/2026-12-24/extra/deep.mp4')
        calls = [0]
        orig = rt._scan_download_dir

        def counted(*a, **k):
            calls[0] += 1
            return orig(*a, **k)

        rt._scan_download_dir = counted
        media, assets = rt._download_index(force=True)
        self.assertEqual(len(media), 2)
        self.assertEqual(len(assets), 1)
        self.assertEqual(calls[0], 1)
        self.assertTrue(all('extra' not in p for p, _n, _st in media))

        files1 = rt.files_for_names(['anchorA'], folder='plat1')
        files2 = rt.files_for_names(['anchorA'], folder='plat2')
        assets1 = rt.assets_for_names(['anchorA'], folder='plat1')
        recent = rt.recent_files(10)
        self.assertEqual([f['name'] for f in files1], ['anchorA_2026-12-24_01-00-00.mp4'])
        self.assertEqual([f['name'] for f in files2], ['anchorA_2026-12-24_02-00-00.mp4'])
        self.assertEqual(len(assets1), 1)
        self.assertEqual(len(recent), 2)
        self.assertEqual(calls[0], 1)

    def test_ttl_cache_and_invalidate(self):
        self.put('plat1/anchorA/anchorA_2026-12-24_01-00-00.mp4')
        calls = [0]
        orig = rt._scan_download_dir

        def counted(*a, **k):
            calls[0] += 1
            return orig(*a, **k)

        rt._scan_download_dir = counted
        self.assertEqual(len(rt.recent_files(10)), 1)
        self.put('plat1/anchorA/anchorA_2026-12-24_03-00-00.mp4')
        self.assertEqual(len(rt.recent_files(10)), 1)
        self.assertEqual(calls[0], 1)
        rt.invalidate_download_index()
        self.assertEqual(len(rt.recent_files(10)), 2)
        self.assertEqual(calls[0], 2)

    def test_force_refresh(self):
        self.put('plat1/anchorA/a.mp4')
        rt._download_index(force=True)
        self.put('plat1/anchorA/b.mp4')
        rt._download_index(force=True)
        self.assertEqual(len(rt.files_for_names(['anchorA'], folder='plat1')), 2)


if __name__ == '__main__':
    unittest.main()
