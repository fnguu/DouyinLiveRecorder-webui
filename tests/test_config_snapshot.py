# -*- coding: utf-8 -*-
"""Tests for main.py config snapshot and read/write helpers."""
import ast
import configparser
import io
import os
import tempfile
import threading
import types
import unittest
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN = os.path.join(ROOT, 'main.py')


def load_config_helpers(config_file):
    src = io.open(MAIN, encoding='utf-8').read()
    tree = ast.parse(src)
    wanted = {'read_config_value', 'save_config_value_in_place',
              'normalize_save_type', '_load_config_snapshot'}
    assigns = {'SAVE_TYPE_VALUES', '_config_write_lock'}
    body = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            body.append(node)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if getattr(target, 'id', '') in assigns:
                    body.append(node)
                    break
    ns = {
        'os': os, 'threading': threading, 'Any': Any, 'configparser': configparser,
        'config_file': config_file, 'text_encoding': 'utf-8',
        'logger': types.SimpleNamespace(error=lambda s: None),
    }
    exec(compile(ast.Module(body=body, type_ignores=[]), 'main_config', 'exec'), ns)
    return ns


class ConfigSnapshotTests(unittest.TestCase):
    def setUp(self):
        fd, self.cfg = tempfile.mkstemp(prefix='cfg_', suffix='.ini')
        os.close(fd)
        io.open(self.cfg, 'w', encoding='utf-8', newline='\n').write(
            '[录制设置]\n'
            '语言 = zh_cn\n'
            '视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频 = mp4\n'
            '将被删除 = 1\n')
        self.ns = load_config_helpers(self.cfg)
        self.addCleanup(lambda: os.path.exists(self.cfg) and os.remove(self.cfg))

    def test_old_snapshot_does_not_reread_file(self):
        snap = self.ns['_load_config_snapshot']()
        io.open(self.cfg, 'w', encoding='utf-8', newline='\n').write(
            '[录制设置]\n视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频 = flv\n')
        val = self.ns['read_config_value'](
            snap, '录制设置', '视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频', 'ts')
        self.assertEqual(val, 'mp4')

    def test_new_snapshot_reflects_changes_and_removed_keys(self):
        snap = self.ns['_load_config_snapshot']()
        self.assertIn('将被删除', snap['录制设置'])
        io.open(self.cfg, 'w', encoding='utf-8', newline='\n').write(
            '[录制设置]\n视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频 = flv\n')
        snap2 = self.ns['_load_config_snapshot']()
        self.assertEqual(self.ns['read_config_value'](
            snap2, '录制设置', '视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频', 'ts'), 'flv')
        self.assertNotIn('将被删除', snap2['录制设置'])

    def test_missing_key_writes_default_once(self):
        snap = self.ns['_load_config_snapshot']()
        read = self.ns['read_config_value']
        self.assertEqual(read(snap, '录制设置', '新配置项', '默认'), '默认')
        self.assertEqual(read(snap, '录制设置', '新配置项', '默认'), '默认')
        text = io.open(self.cfg, encoding='utf-8').read()
        self.assertEqual(text.count('新配置项'), 1, text)
        self.assertIn('新配置项 = 默认', text)

    def test_normalize_save_type(self):
        norm = self.ns['normalize_save_type']
        self.assertEqual(norm('mp4'), 'MP4')
        self.assertEqual(norm(' TS '), 'TS')
        self.assertEqual(norm('m4a音频'), 'M4A音频')
        self.assertEqual(norm('unknown'), 'TS')
        self.assertEqual(norm(''), 'TS')


if __name__ == '__main__':
    unittest.main()
