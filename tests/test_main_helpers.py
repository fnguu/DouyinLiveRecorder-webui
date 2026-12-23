# -*- coding: utf-8 -*-
"""Unit tests for main.py refactored helpers (AST-extracted, no recorder startup)."""
import ast
import io
import os
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(ROOT, 'main.py')


def load_main(names=(), assigns=()):
    src = io.open(MAIN, encoding='utf-8').read()
    tree = ast.parse(src)
    names = set(names)
    assigns = set(assigns)
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            body.append(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if getattr(target, 'id', '') in assigns:
                    body.append(node)
                    break
    return ast.Module(body=body, type_ignores=[])


class FakeTime:
    def __init__(self, fixed):
        self.fixed = fixed

    def strftime(self, fmt, _localtime=None):
        return self.fixed

    def localtime(self):
        return None

    def time(self):
        return 0.0


class RecordTargetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ns = {'SEGMENT_TIME_FMT': '%Y-%m-%d_%H-%M-%S'}
        mod = load_main(names={'segment_template', 'prepare_record_target', 'segment_prefix'},
                        assigns={'SEGMENT_TIME_FMT'})
        exec(compile(mod, 'main_helpers', 'exec'), ns)
        cls.ns = ns
        cls.prepare = staticmethod(ns['prepare_record_target'])

    def _call(self, save_type, split, audio=False, now='2026-12-24_04-00-00',
              title='标题_', ext_now='2026-12-24_05-00-00'):
        self.ns['time'] = FakeTime(ext_now)
        return self.prepare('/d/抖音直播/示例主播', '示例主播', title, now, save_type, split, audio=audio)

    def test_ts_split_refreshes_now_and_template(self):
        path, filename, dm, used = self._call('TS', True)
        self.assertEqual(path, '/d/抖音直播/示例主播/示例主播_标题_%Y-%m-%d_%H-%M-%S.ts')
        self.assertEqual(filename, '示例主播_标题_2026-12-24_05-00-00.ts')
        self.assertEqual(dm, '/d/抖音直播/示例主播/示例主播_标题_2026-12-24_05-00-00.ts')
        self.assertEqual(used, '2026-12-24_05-00-00')

    def test_video_non_split_keeps_now_and_dm_base_none(self):
        path, filename, dm, used = self._call('MP4', False)
        self.assertEqual(path, '/d/抖音直播/示例主播/示例主播_标题_2026-12-24_04-00-00.mp4')
        self.assertEqual(filename, '示例主播_标题_2026-12-24_04-00-00.mp4')
        self.assertIsNone(dm)
        self.assertEqual(used, '2026-12-24_04-00-00')

    def test_video_extensions(self):
        self.assertTrue(self._call('FLV', False)[0].endswith('.flv'))
        self.assertTrue(self._call('MKV', False)[0].endswith('.mkv'))
        self.assertTrue(self._call('MP4', False)[0].endswith('.mp4'))
        self.assertTrue(self._call('TS', False)[0].endswith('.ts'))

    def test_audio_always_refreshes_now(self):
        path, filename, dm, used = self._call('MP3音频', False, audio=True)
        self.assertEqual(path, '/d/抖音直播/示例主播/示例主播_标题_2026-12-24_05-00-00.mp3')
        self.assertIsNone(dm)
        self.assertEqual(used, '2026-12-24_05-00-00')

    def test_audio_m4a_and_platform_fallback_extension(self):
        path = self._call('M4A音频', True, audio=True)[0]
        self.assertTrue(path.endswith('%Y-%m-%d_%H-%M-%S.m4a'))
        # 历史行为：only_audio 平台但全局格式是 MP4 时仍按 MP3 扩展名 + AAC 参数
        path = self._call('MP4', False, audio=True)[0]
        self.assertTrue(path.endswith('.mp3'), path)


class FfmpegArgsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ns = {}
        exec(compile(load_main(names={'build_record_ffmpeg_args'}), 'main_args', 'exec'), ns)
        cls.args = staticmethod(ns['build_record_ffmpeg_args'])

    def test_ts_split(self):
        a = self.args('TS', True, '3600', '/tmp/x_%Y.ts')
        self.assertIn('-segment_format', a)
        self.assertEqual(a[a.index('-segment_format') + 1], 'mpegts')
        self.assertEqual(a[-1], '/tmp/x_%Y.ts')
        self.assertNotIn('-tag:v', a)

    def test_ts_non_split(self):
        a = self.args('TS', False, '3600', '/tmp/x.ts')
        self.assertEqual(a, ['-c:v', 'copy', '-c:a', 'copy', '-map', '0', '-f', 'mpegts', '/tmp/x.ts'])

    def test_mp4_h265_tag_only_for_h265(self):
        a = self.args('MP4', False, '3600', '/tmp/x.mp4', record_h265=True)
        self.assertEqual(a[-3:], ['-tag:v', 'hvc1', '/tmp/x.mp4'])
        self.assertEqual(a[:8], ['-map', '0', '-c:v', 'copy', '-c:a', 'copy', '-f', 'mp4'])
        b = self.args('MP4', False, '3600', '/tmp/x.mp4')
        self.assertNotIn('-tag:v', b)
        c = self.args('MP4', True, '3600', '/tmp/x_%Y.mp4', record_h265=True)
        self.assertEqual(c[-2:], ['hvc1', '/tmp/x_%Y.mp4'])
        self.assertEqual(c[c.index('-segment_format') + 1], 'mp4')

    def test_flv_and_mkv(self):
        f = self.args('FLV', False, '3600', '/tmp/x.flv')
        self.assertEqual(f, ['-map', '0', '-c:v', 'copy', '-c:a', 'copy',
                             '-bsf:a', 'aac_adtstoasc', '-f', 'flv', '/tmp/x.flv'])
        fs = self.args('FLV', True, '60', '/tmp/x_%Y.flv')
        self.assertEqual(fs[fs.index('-segment_format') + 1], 'flv')
        self.assertIn('-bsf:a', fs)
        m = self.args('MKV', False, '3600', '/tmp/x.mkv')
        self.assertEqual(m[0:2], ['-flags', 'global_header'])
        self.assertEqual(m[-2:], ['matroska', '/tmp/x.mkv'])
        ms = self.args('MKV', True, '60', '/tmp/x_%Y.mkv')
        self.assertEqual(ms[ms.index('-segment_format') + 1], 'matroska')
        self.assertEqual(ms[ms.index('-c:a') + 1], 'aac')

    def test_audio_mp3_and_aac(self):
        mp3 = self.args('MP3音频', False, '60', '/tmp/a.mp3', audio=True)
        self.assertEqual(mp3, ['-map', '0:a', '-c:a', 'libmp3lame', '-ab', '320k', '/tmp/a.mp3'])
        mp3s = self.args('MP3音频', True, '60', '/tmp/a_%Y.mp3', audio=True)
        self.assertEqual(mp3s[mp3s.index('-f') + 1], 'segment')
        m4a = self.args('M4A音频', False, '60', '/tmp/a.m4a', audio=True)
        self.assertIn('aac_adtstoasc', m4a)
        self.assertIn('+faststart', m4a)
        m4as = self.args('M4A音频', True, '60', '/tmp/a_%Y.m4a', audio=True)
        self.assertEqual(m4as[m4as.index('-segment_format') + 1], 'mpegts')


class ConvertTsTests(unittest.TestCase):
    def test_split_only_converts_current_session_ts(self):
        calls = []
        ns = {
            'os': os, 'time': __import__('time'), 'threading': __import__('threading'),
            'converts_to_mp4': True, 'delete_origin_file': True,
            '_CONVERT_THREADS': set(), '_CONVERT_LOCK': __import__('threading').Lock(),
            'utils': types.SimpleNamespace(get_file_paths=lambda d: [os.path.join(d, f) for f in os.listdir(d)]),
        }
        mod = load_main(names={'convert_recorded_ts', 'segment_prefix'},
                        assigns={'_CONVERT_THREADS', '_CONVERT_LOCK'})
        exec(compile(mod, 'main_convert', 'exec'), ns)
        ns['_start_conversion'] = lambda path, delete: calls.append((path, delete))
        tmp = tempfile.mkdtemp(prefix='ts_sel_')
        self.addCleanup(lambda: __import__('shutil').rmtree(tmp, ignore_errors=True))
        now = 2000000.0
        cases = {
            'a_old.ts': now - 1000,
            'a_new.ts': now,
            'a_new.xml': now,
            'b_new.ts': now,
        }
        for name, mtime in cases.items():
            p = os.path.join(tmp, name)
            with open(p, 'wb') as fh:
                fh.write(b'x')
            os.utime(p, (mtime, mtime))
        tmpl = os.path.join(tmp, 'a_%Y-%m-%d_%H-%M-%S.ts')
        ns['convert_recorded_ts'](tmpl, True, now)
        self.assertEqual([os.path.basename(p) for p, _ in calls], ['a_new.ts'])
        calls.clear()
        ns['convert_recorded_ts'](os.path.join(tmp, 'a_new.ts'), False, now)
        self.assertEqual([os.path.basename(p) for p, _ in calls], ['a_new.ts'])

    def test_disabled_does_nothing(self):
        calls = []
        ns = {'os': os, 'time': __import__('time'), 'threading': __import__('threading'),
              'converts_to_mp4': False, 'delete_origin_file': True,
              '_CONVERT_THREADS': set(), '_CONVERT_LOCK': __import__('threading').Lock(),
              'utils': types.SimpleNamespace(get_file_paths=lambda d: [])}
        mod = load_main(names={'convert_recorded_ts', 'segment_prefix'},
                        assigns={'_CONVERT_THREADS', '_CONVERT_LOCK'})
        exec(compile(mod, 'main_convert', 'exec'), ns)
        ns['_start_conversion'] = lambda path, delete: calls.append(path)
        ns['convert_recorded_ts']('/tmp/not-exist.ts', False, 0)
        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
