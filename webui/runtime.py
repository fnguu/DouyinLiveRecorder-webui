# -*- encoding: utf-8 -*-
"""运行时状态读取：录制进程心跳、日志、磁盘。"""
import json
import os
import re
import threading
import time
from collections import deque

from .paths import DEFAULT_DOWNLOAD_DIR, LOG_DIR, RUNTIME_FILE

_cache = {'ts': 0.0, 'data': None}
LOG_FILES = {
    'console': ('recorder.log', '运行输出'),
    'play': ('PlayURL.log', '直播状态'),
    'debug': ('streamget.log', '调试日志'),
}


def read_runtime(force: bool = False) -> dict:
    now = time.time()
    if not force and _cache['data'] is not None and now - _cache['ts'] < 1.0:
        return _cache['data']
    data = {'alive': False, 'running': [], 'threads': [], 'monitoring': 0,
            'error_count': 0, 'updated_at': '', 'pid': 0, 'version': ''}
    try:
        if os.path.exists(RUNTIME_FILE):
            with open(RUNTIME_FILE, 'r', encoding='utf-8') as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data.update(raw)
            beat = raw.get('beat', 0) if isinstance(raw, dict) else 0
            data['alive'] = bool(beat) and (now - float(beat) < 25)
    except (OSError, ValueError):
        pass
    _cache.update(ts=now, data=data)
    return data


def thread_map() -> dict:
    """{norm_url: {status,name,file}}，供主播列表叠加实时状态。"""
    from .paths import norm_url
    rt = read_runtime()
    result = {}
    for t in rt.get('threads', []):
        url = t.get('url') or ''
        if url:
            result[norm_url(url)] = t
    return result


def disk_info(path: str = '') -> dict:
    target = path or DEFAULT_DOWNLOAD_DIR
    try:
        usage = os.statvfs(target) if hasattr(os, 'statvfs') else None
    except OSError:
        usage = None
    try:
        if usage is not None:
            total = usage.f_blocks * usage.f_frsize
            free = usage.f_bavail * usage.f_frsize
        else:  # Windows / 不支持 statvfs
            import shutil
            total, _, free = shutil.disk_usage(target)
        used = total - free
        return {
            'path': target,
            'total': total, 'free': free, 'used': used,
            'percent': round(used / total * 100, 1) if total else 0,
        }
    except OSError:
        return {'path': target, 'total': 0, 'free': 0, 'used': 0, 'percent': 0}


def _log_path(name: str) -> str:
    fname = LOG_FILES.get(name, LOG_FILES['console'])[0]
    return os.path.join(LOG_DIR, fname)


def tail_log(name: str = 'console', lines: int = 300) -> dict:
    path = _log_path(name)
    lines = max(20, min(int(lines or 300), 3000))
    if not os.path.exists(path):
        return {'name': name, 'path': path, 'lines': [], 'size': 0, 'exists': False}
    size = os.path.getsize(path)
    with open(path, 'r', encoding='utf-8', errors='replace') as f:
        buf = deque(f, maxlen=lines)
    return {'name': name, 'path': path, 'lines': [l.rstrip('\n') for l in buf],
            'size': size, 'exists': True, 'files': list(LOG_FILES.keys())}


MEDIA_EXTS = ('.ts', '.mp4', '.mkv', '.flv', '.m4a', '.mp3', '.mov', '.webm')
# 弹幕与字幕产物（不能播放，只提供下载）
SUBTITLE_EXTS = ('.xml', '.srt', '.ass', '.jsonl')
_NAME_STRIP = re.compile(r'[\\/:*?"<>|&#.。,， ~！·]')


def clean_anchor_name(name: str) -> str:
    """按录制器的文件名规则清洗主播名，用于和磁盘上的文件比对。"""
    if not name:
        return ''
    return _NAME_STRIP.sub('_', name.strip()).strip('_')


# ---------------------------------------------------------------- 录像目录索引
# 概览「最近文件」、主播录像/弹幕列表、最后直播时间统计原先各自 os.walk 整棵
# downloads，NAS 上一次约 4 秒且概览每 10 秒就扫一遍。统一成一份带 TTL 的
# 索引：扫一次同时收集媒体与字幕，后台线程定时刷新，请求只读内存立即返回。
_DOWNLOAD_INDEX = {'root': '', 'ts': 0.0, 'media': None, 'assets': None}
_DOWNLOAD_INDEX_LOCK = threading.RLock()
_DOWNLOAD_INDEX_SCAN_LOCK = threading.Lock()
_DOWNLOAD_INDEX_THREAD = None
DOWNLOAD_INDEX_TTL = 30.0
DOWNLOAD_INDEX_MAX_DEPTH = 3


def _scan_download_dir(max_depth: int = DOWNLOAD_INDEX_MAX_DEPTH):
    """遍历一次 downloads：返回 (media_entries, asset_entries)，元素为 (path, name, stat)。"""
    media, assets = [], []
    root = DEFAULT_DOWNLOAD_DIR
    if not os.path.isdir(root):
        return media, assets
    for cur_dir, dirs, names in os.walk(root):
        depth = cur_dir[len(root):].count(os.sep)
        if depth >= max_depth:
            dirs[:] = []   # 到深度上限直接剪枝，不继续往下走
        for n in names:
            ext = os.path.splitext(n)[1].lower()
            if ext in MEDIA_EXTS:
                bucket = media
            elif ext in SUBTITLE_EXTS:
                bucket = assets
            else:
                continue
            p = os.path.join(cur_dir, n)
            try:
                st = os.stat(p)
            except OSError:
                continue
            bucket.append((p, n, st))
    return media, assets


def _download_index(force: bool = False):
    """取录像目录索引 (media, assets)。TTL 内直接返回；force=True 立即重扫。"""
    root = DEFAULT_DOWNLOAD_DIR
    with _DOWNLOAD_INDEX_LOCK:
        fresh = (_DOWNLOAD_INDEX['media'] is not None
                 and _DOWNLOAD_INDEX['root'] == root
                 and time.time() - _DOWNLOAD_INDEX['ts'] < DOWNLOAD_INDEX_TTL)
        if fresh and not force:
            return _DOWNLOAD_INDEX['media'], _DOWNLOAD_INDEX['assets']
    # 同一时刻只让一个线程扫盘，其余等待后直接复用新结果
    with _DOWNLOAD_INDEX_SCAN_LOCK:
        with _DOWNLOAD_INDEX_LOCK:
            fresh = (_DOWNLOAD_INDEX['media'] is not None
                     and _DOWNLOAD_INDEX['root'] == root
                     and time.time() - _DOWNLOAD_INDEX['ts'] < DOWNLOAD_INDEX_TTL)
            if fresh and not force:
                return _DOWNLOAD_INDEX['media'], _DOWNLOAD_INDEX['assets']
        media, assets = _scan_download_dir()
        with _DOWNLOAD_INDEX_LOCK:
            _DOWNLOAD_INDEX.update(root=root, ts=time.time(), media=media, assets=assets)
            return media, assets


def invalidate_download_index() -> None:
    """Clear the TTL so the next access rescans."""
    with _DOWNLOAD_INDEX_LOCK:
        _DOWNLOAD_INDEX['ts'] = 0.0


def start_download_index_refresher(interval: float = DOWNLOAD_INDEX_TTL) -> None:
    """Start one daemon thread that rescans downloads every interval seconds."""
    global _DOWNLOAD_INDEX_THREAD
    with _DOWNLOAD_INDEX_LOCK:
        if _DOWNLOAD_INDEX_THREAD is not None and _DOWNLOAD_INDEX_THREAD.is_alive():
            return

        def _loop():
            while True:
                try:
                    _download_index(force=True)
                except Exception:
                    pass
                time.sleep(max(5.0, float(interval or DOWNLOAD_INDEX_TTL)))

        _DOWNLOAD_INDEX_THREAD = threading.Thread(
            target=_loop, name='webui-download-index', daemon=True)
        _DOWNLOAD_INDEX_THREAD.start()


def _iter_media(max_depth: int = 3):
    """从共享索引里迭代媒体文件；max_depth 参数保留兼容，索引固定扫 3 层。"""
    media, _assets = _download_index()
    yield from media


MEDIA_TS_RE = re.compile(
    r'^(?P<name>.+?)_(?P<date>\d{4}-\d{2}-\d{2})_(?P<time>\d{2}-\d{2}-\d{2})'
    r'(?:_(?:\d{2,4}|%03d))?$')

# 磁盘上最新录像的扫描结果缓存。
# 结构：{'by_name': {平台目录(小写): {主播名(小写): 'YYYY-MM-DD HH:MM'}},
#        'by_room': {平台目录(小写): {主播名(小写): {房间号: 'YYYY-MM-DD HH:MM'}}}}
# 按平台目录分开存，否则同名主播（抖音 + B站、或同平台多个同名号）会互相串时间。
# 同平台还有多个同名号时，光靠名字分不出是哪一间在直播，改看同场录像旁
# .xml 里的 RecordInfo/@roomid 认领（只对这类同名组去读 xml，其它不读）。
# 遍历录像目录在 NAS 上可能要好几秒，所以只在后台线程里定时重扫，
# 请求路径只读缓存，不卡界面。
_DISK_LIVE_CACHE = {'ts': 0.0, 'sig': frozenset(), 'map': None}
DISK_LIVE_TTL = 300.0
XML_ROOM_RE = re.compile(r'roomid="([^"]+)"|<chatid>\s*(\d+)\s*</chatid>')


def _live_stamp(p: str, name: str, mtime: float) -> tuple:
    """从一个录像文件推出 (名字, 直播时间)。优先文件名里的开始时间，老文件退回 mtime。"""
    stem = os.path.splitext(name)[0]
    m = MEDIA_TS_RE.match(stem)
    if m:
        hhmm = m.group('time')[:5].replace('-', ':')
        return m.group('name'), f"{m.group('date')} {hhmm}"
    return stem, time.strftime('%Y-%m-%d %H:%M', time.localtime(mtime))


def _xml_room_id(path: str) -> str:
    """读录像同名 xml 头部里的房间号（RecordInfo@roomid 或 chatid）。"""
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            head = f.read(4096)
    except OSError:
        return ''
    m = XML_ROOM_RE.search(head)
    if not m:
        return ''
    return (m.group(1) or m.group(2) or '').strip()


def _scan_latest_live(ambiguous=frozenset()) -> dict:
    by_name: dict = {}
    by_room: dict = {}
    for p, n, st in _iter_media():
        stem, stamp = _live_stamp(p, n, st.st_mtime)
        rel = os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/')
        top = rel.split('/', 1)[0].lower() if '/' in rel else ''
        bucket = by_name.setdefault(top, {})
        keys = []
        for raw in (stem, os.path.basename(os.path.dirname(p))):
            key = clean_anchor_name(raw).lower()
            if key and key not in keys:
                keys.append(key)
        for key in keys:
            if stamp > bucket.get(key, ''):
                bucket[key] = stamp
        if not ambiguous or not any((top, k) in ambiguous for k in keys):
            continue
        base = os.path.splitext(n)[0]
        folder = os.path.dirname(p)
        room = ''
        for cand in (base + '.xml', base + '.danmaku.xml'):
            xp = os.path.join(folder, cand)
            if os.path.exists(xp):
                room = _xml_room_id(xp)
                if room:
                    break
        if not room:
            continue
        for key in keys:
            if (top, key) in ambiguous:
                rooms = by_room.setdefault(top, {}).setdefault(key, {})
                if stamp > rooms.get(room, ''):
                    rooms[room] = stamp
    return {'by_name': by_name, 'by_room': by_room}


def latest_live_by_name(ambiguous=None, max_age: float = DISK_LIVE_TTL) -> dict:
    """从录像目录推出每个平台下每个主播最近一次直播时间。

    ambiguous 是同平台同名的 (平台目录, 主播名) 小写集合，传入后会额外读这些组
    录像 xml 里的 roomid，生成 by_room 按房间号认领。
    缓存过期才重扫（较慢），适合后台线程调用。
    """
    sig = frozenset(ambiguous or ())
    cache = _DISK_LIVE_CACHE
    data = cache['map']
    if data is not None and cache['sig'] == sig and time.time() - cache['ts'] < max_age:
        return data
    data = _scan_latest_live(sig)
    _DISK_LIVE_CACHE.update(ts=time.time(), sig=sig, map=data)
    return data


def cached_live_by_name(ambiguous=None) -> dict:
    """不阻塞：缓存签名一致就直接用；同名组变化（很少见）或还没扫过才重扫。"""
    sig = frozenset(ambiguous or ())
    cache = _DISK_LIVE_CACHE
    data = cache['map']
    if data is not None and cache['sig'] == sig:
        return data
    data = _scan_latest_live(sig)
    _DISK_LIVE_CACHE.update(ts=time.time(), sig=sig, map=data)
    return data


def recent_files(limit: int = 8) -> list:
    """最近生成的录像文件，用于首页概览。"""
    files = []
    for p, n, st in _iter_media():
        files.append({
            'name': n,
            'path': os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/'),
            'size': st.st_size,
            'mtime': time.strftime('%m-%d %H:%M', time.localtime(st.st_mtime)),
            'mtime_ts': st.st_mtime,
        })
    files.sort(key=lambda x: x['mtime_ts'], reverse=True)
    return files[:limit]


def _iter_assets(max_depth: int = 3):
    """弹幕与字幕产物（来自共享索引）。"""
    _media, assets = _download_index()
    yield from assets


def assets_for_names(names, limit: int = 200, folder: str = '') -> list:
    """某个主播的弹幕/字幕文件（srt / ass / jsonl）。

    folder 非空时只认该一级目录（如「B站直播」）下的文件，避免同名主播跨平台串台。
    """
    keys = []
    for n in names or []:
        k = clean_anchor_name(n)
        if k and k not in keys:
            keys.append(k)
    if not keys:
        return []

    matched = []
    for p, n, st in _iter_assets():
        rel = os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/')
        if folder and not rel.startswith(folder + '/'):
            continue
        dir_name = clean_anchor_name(os.path.basename(os.path.dirname(p)) or '')
        base = n
        for ext in SUBTITLE_EXTS:
            if base.lower().endswith(ext):
                base = base[: -len(ext)]
                break
        base = base.replace('.danmaku', '')
        stem = clean_anchor_name(base)
        hit = dir_name in keys or any(
            stem == k or stem.startswith(k + '_') or stem.startswith(k + '-') for k in keys
        )
        if not hit:
            continue
        matched.append({
            'name': n,
            'path': os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/'),
            'size': st.st_size,
            'mtime': time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)),
            'mtime_ts': st.st_mtime,
            'ext': os.path.splitext(n)[1].lower().lstrip('.'),
            'kind': 'danmaku' if '.danmaku' in n.lower() else 'subtitle',
        })
    matched.sort(key=lambda x: x['mtime_ts'], reverse=True)
    return matched[:limit]


def files_for_names(names, limit: int = 400, folder: str = '') -> list:
    """找出属于某个主播的录像：目录名匹配，或文件名以「主播名_」开头。

    folder 非空时只认该一级目录（如「B站直播」）下的文件，避免同名主播跨平台串台。
    """
    keys = []
    for n in names or []:
        k = clean_anchor_name(n)
        if k and k not in keys:
            keys.append(k)
    if not keys:
        return []

    matched = []
    for p, n, st in _iter_media():
        rel = os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/')
        if folder and not rel.startswith(folder + '/'):
            continue
        dir_name = clean_anchor_name(os.path.basename(os.path.dirname(p)) or '')
        stem = clean_anchor_name(os.path.splitext(n)[0])
        hit = dir_name in keys or any(
            stem == k or stem.startswith(k + '_') or stem.startswith(k + '-') for k in keys
        )
        if not hit:
            continue
        matched.append({
            'name': n,
            'path': os.path.relpath(p, DEFAULT_DOWNLOAD_DIR).replace('\\', '/'),
            'size': st.st_size,
            'mtime': time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime)),
            'mtime_ts': st.st_mtime,
            'ext': os.path.splitext(n)[1].lower().lstrip('.'),
        })
    matched.sort(key=lambda x: x['mtime_ts'], reverse=True)
    return matched[:limit]
