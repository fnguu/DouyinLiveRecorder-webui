# -*- encoding: utf-8 -*-

"""
Author: Hmily
GitHub: https://github.com/ihmily
Date: 2023-07-17 23:52:05
Update: 2025-10-23 19:48:05
Copyright (c) 2023-2025 by Hmily, All Rights Reserved.
Function: Record live stream video.
"""
import asyncio
import os
import sys
import builtins
import subprocess
import signal
import threading
import time
import datetime
import re
import shutil
import random
import uuid
from pathlib import Path
import urllib.request
from urllib.error import URLError, HTTPError
from typing import Any
import configparser
import httpx
from src import spider, stream, danmaku, danmaku_bili
from src.proxy import ProxyDetector
from src.utils import logger
from src import utils
from msg_push import (
    dingtalk, xizhi, tg_bot, send_email, bark, ntfy, pushplus
)
from ffmpeg_install import (
    check_ffmpeg, ffmpeg_path, current_env_path
)

version = "v4.1.0"
platforms = ("\n国内站点：抖音|快手|虎牙|斗鱼|YY|B站|小红书|bigo|blued|网易CC|千度热播|猫耳FM|Look|TwitCasting|百度|微博|"
             "酷狗|花椒|流星|Acfun|畅聊|映客|音播|知乎|嗨秀|VV星球|17Live|浪Live|漂漂|六间房|乐嗨|花猫|淘宝|京东|咪咕|连接|来秀"
             "\n海外站点：TikTok|SOOP|PandaTV|WinkTV|FlexTV|PopkonTV|TwitchTV|LiveMe|ShowRoom|CHZZK|Shopee|"
             "Youtube|Faceit|Picarto")

recording = set()
error_count = 0
pre_max_request = 10
max_request_lock = threading.Lock()
error_window = []
error_window_size = 10
error_threshold = 5
monitoring = 0
running_list = []
url_tuples_list = []
url_comments = []
text_no_repeat_url = []
create_var = locals()
first_start = True
exit_recording = False
need_update_line_list = []
first_run = True
not_record_list = []
start_display_time = datetime.datetime.now()
global_proxy = False
# 抖音弹幕录制：配置在主循环读取，check_subprocess 里与 ffmpeg 并行启停
danmaku_enabled = False
danmaku_formats = 'xml,ass'
danmaku_room_ids = {}
# B 站弹幕单独一个开关：两个平台的抓取协议完全不同，出问题可以只关一边
bili_danmaku_enabled = False
# B 站开播快速检测：用 room_init 探活，让开播到录制的延迟不受整个轮询间隔拖累
bili_fast_check = True
bili_fast_interval = 45

# ASS 字幕排版默认值，对齐 DanmakuFactory 默认预设；WebUI「弹幕字幕」里可改
subtitle_font_size = 42
subtitle_alpha = 75            # 不透明度 180 → 透明度 255-180
subtitle_outline = 0
subtitle_shadow = 1
subtitle_scroll_duration = 12.0
subtitle_fixed_duration = 5.0
subtitle_max_lines = 0         # 0 = 按画面高度自动铺满
subtitle_mode = 'scroll'
privilege_layout = '左下角'     # 礼物/SC/上舰：左下角(消息框) / 滚动 / 关闭
privilege_max = 0              # 0 = 按消息框高度自动决定堆几条
privilege_cap = 0.0            # 0 = 不封顶，用消息自带的显示时长
msg_duration = 0.0             # >0 时所有消息统一停留这么久（DanmakuFactory 的 --msgboxduration）
msg_source = 'price'           # 消息框时长来源：price=按金额分档 / time=用消息自带时长
# 抖音匿名探活：轮询时只问「开没开播」，不带用户的 Cookie；开播了再用 Cookie 取流
douyin_anon_probe = True
# 录制中「一个字节都不再写」超过这个秒数，就认为直播流卡死，主动收尾并重开一段
stream_stall_timeout = 90
subtitle_show_user = True      # 弹幕前是否显示「用户名:」
recording_time_list = {}
# 刚刚因为「直播流卡死」而中止的地址：下一轮不用等满整个循环时间，10 秒后就重试
stream_stalled = set()
script_path = os.path.split(os.path.realpath(sys.argv[0]))[0]
config_file = f'{script_path}/config/config.ini'
url_config_file = f'{script_path}/config/URL_config.ini'
backup_dir = f'{script_path}/backup_config'
text_encoding = 'utf-8-sig'
rstr = r"[\/\\\:\*\？?\"\<\>\|&#.。,， ~！· ]"
default_path = f'{script_path}/downloads'
os.makedirs(default_path, exist_ok=True)
file_update_lock = threading.Lock()
os_type = os.name
clear_command = "cls" if os_type == 'nt' else "clear"
color_obj = utils.Color()
os.environ['PATH'] = ffmpeg_path + os.pathsep + current_env_path

# ---- WebUI 集成（不依赖 Web 框架，缺失时自动降级为无 UI 行为） ----
try:
    from webui import bridge as webui_bridge
except Exception:  # pragma: no cover
    webui_bridge = None

NO_CLEAR = os.environ.get('DLR_NO_CLEAR') == '1'
NONINTERACTIVE = os.environ.get('DLR_NONINTERACTIVE') == '1' or not sys.stdin or not sys.stdin.isatty()


def ui_mark(url: str, **kwargs) -> None:
    if webui_bridge:
        try:
            webui_bridge.mark(url, **kwargs)
        except Exception:
            pass


def ui_unmark(url: str) -> None:
    if webui_bridge:
        try:
            webui_bridge.unmark(url)
        except Exception:
            pass


def ui_notify_ok(url: str) -> bool:
    """单个主播的推送开关（在 WebUI 里逐个配置）。"""
    if not webui_bridge:
        return True
    try:
        return webui_bridge.is_notify_enabled(url)
    except Exception:
        return True


def ui_danmaku_ok(url: str) -> bool:
    """单个主播是否录制弹幕（在 WebUI 里逐个配置，未登记时跟随全局开关）。"""
    if not webui_bridge:
        return True
    try:
        return webui_bridge.is_danmaku_enabled(url)
    except Exception:
        return True


# ---------------------------------------------------------------- 开播推送去重
# 「已推送过开播通知」原来只是个线程局部变量（start_pushed），而这个线程的外层
# while 一旦因为异常重来，局部变量就被重置 —— 开播那一刻只要取流/建目录出了岔子，
# 同一个直播就会被推送两次（用户实测就是这样）。
# 改成按直播间的进程级登记：检测到关播才清掉，线程怎么重进都不会重复推。
LIVE_PUSH_COOLDOWN = 1800.0     # 兜底：登记未清除时，半小时内不重复推
_live_push_lock = threading.Lock()
_live_pushed: dict = {}
_live_offline_hits: dict = {}   # 连续检测到「关播」的次数：偶发抖动不能算下播


def live_push_once(live_url: str) -> bool:
    """登记「这个直播间已经处理过开播」。返回 True 表示本次该推送。"""
    now = time.time()
    with _live_push_lock:
        prev = _live_pushed.get(live_url)
        if prev is not None and now - prev < LIVE_PUSH_COOLDOWN:
            return False
        _live_pushed[live_url] = now
        return True


def live_push_reset(live_url: str) -> None:
    """检测到关播/不再监控时清掉登记，下次开播还能正常推送。"""
    with _live_push_lock:
        _live_pushed.pop(live_url, None)
        _live_offline_hits.pop(live_url, None)


def live_push_done(live_url: str) -> bool:
    with _live_push_lock:
        return live_url in _live_pushed


def live_push_live(live_url: str) -> None:
    """看到「在直播」就把下播计数清零。"""
    with _live_push_lock:
        _live_offline_hits.pop(live_url, None)


def live_push_confirm_offline(live_url: str) -> bool:
    """连续两次检测到关播才认为真的下播，返回 True 表示可以收尾。

    平台接口偶尔会抽风给一次「未开播」（风控限流、CDN 抖动），只凭一次判断
    就把推送登记清掉的话，下一轮又看到直播会再推一条开播通知——两次推送
    很多时候就是这么来的。
    """
    with _live_push_lock:
        hits = _live_offline_hits.get(live_url, 0) + 1
        _live_offline_hits[live_url] = hits
        if hits < 2:
            return False
        _live_offline_hits.pop(live_url, None)
        had = _live_pushed.pop(live_url, None)
    if had:
        logger.info(f'{live_url} 连续两次检测到关播，清除开播推送登记')
    return True


def subtitle_style_kwargs() -> dict:
    """配置里的 ASS 排版参数 -> start_danmaku 的关键字参数（抖音、B站共用）。"""
    return {
        'subtitle_font_size': subtitle_font_size,
        'subtitle_alpha': subtitle_alpha,
        'subtitle_outline': subtitle_outline,
        'subtitle_shadow': subtitle_shadow,
        'subtitle_scroll_duration': subtitle_scroll_duration,
        'subtitle_max_lines': subtitle_max_lines,
        'subtitle_duration': subtitle_fixed_duration,
        'subtitle_mode': subtitle_mode,
        'privilege_layout': privilege_layout,
        'privilege_max': privilege_max,
        'privilege_cap': privilege_cap,
        'msg_duration': msg_duration,
        'msg_source': msg_source,
        'show_user': subtitle_show_user,
    }


def danmaku_formats_list() -> list:
    """配置里是「xml,ass」这种逗号串，统一成列表并过滤掉已经不支持的旧格式。"""
    raw = str(danmaku_formats).replace('，', ',').split(',')
    exts = [x.strip().lower() for x in raw if x.strip()]
    keep = [x for x in exts if x in ('xml', 'ass')]
    return keep or ['xml', 'ass']


def stop_danmaku_by_key(key) -> None:
    """两个模块各管自己的会话，挨个调一遍即可，没登记的会直接返回。"""
    if not key:
        return
    for mod in (danmaku, danmaku_bili):
        try:
            mod.stop_danmaku(key)
        except Exception:
            pass


# ---------------------------------------------------------------- 只录弹幕（不录视频）
# 「只推送通知不录制」以前是纯睡觉：开播提醒照发，但弹幕也不抓。现在这条路
# 会把弹幕照常抓下来（受「录制弹幕」全局开关 + 主播的弹幕开关控制），
# 只是不起 ffmpeg、不落视频；关播时自动收尾。
_danmaku_only: dict = {}            # 直播间地址 -> 弹幕文件前缀（不含扩展名）
_danmaku_only_retry: dict = {}      # 起不来时记一笔，5 分钟内不再反复试（避免一秒一个空文件）
_danmaku_only_lock = threading.Lock()


def build_save_folder(platform: str, anchor_name: str, title: str = '', now: str = '') -> str:
    """保存目录：保存路径 + 平台 +（主播 / 日期 / 标题）规则，顺手建好目录。"""
    now = now or datetime.datetime.today().strftime("%Y-%m-%d_%H-%M-%S")
    full_path = f'{default_path}/{platform}'
    try:
        if len(video_save_path) > 0:
            if not video_save_path.endswith(('/', '\\')):
                full_path = f'{video_save_path}/{platform}'
            else:
                full_path = f'{video_save_path}{platform}'
        full_path = full_path.replace("\\", '/')
        if folder_by_author:
            full_path = f'{full_path}/{anchor_name}'
        if folder_by_time:
            full_path = f'{full_path}/{now[:10]}'
        if folder_by_title and title:
            if folder_by_time:
                full_path = f'{full_path}/{title}_{anchor_name}'
            else:
                full_path = f'{full_path}/{now[:10]}_{title}'
        if not os.path.exists(full_path):
            os.makedirs(full_path)
    except Exception as e:
        logger.error(f"建目录失败: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
    return full_path


def start_danmaku_only(record_name: str, record_url: str, platform: str, anchor_name: str,
                       title: str = '') -> None:
    """不开 ffmpeg、只抓弹幕。同一个直播间只起一条连接，重复调用直接返回。"""
    with _danmaku_only_lock:
        if record_url in _danmaku_only:
            return
        if time.time() - _danmaku_only_retry.get(record_url, 0) < 300:
            return
    if not ui_danmaku_ok(record_url):
        return
    now = datetime.datetime.today().strftime("%Y-%m-%d_%H-%M-%S")
    folder = build_save_folder(platform, anchor_name, title, now)
    base = f'{folder}/{anchor_name}_{now}'
    formats = danmaku_formats_list()
    sync_start = datetime.datetime.now()
    started = False
    if danmaku_enabled and 'douyin.com' in record_url:
        room_id = danmaku_room_ids.get(record_url)
        if not room_id:
            # 匿名探活拿到的是「已开播」，没有走完整取流那一步，这里补一次房号解析
            try:
                room_id, _anchor = danmaku.resolve_room_id(record_url)
            except Exception as exc:
                logger.debug(f'[{record_name}] 解析抖音 room_id 失败: {exc}')
                room_id = None
        if room_id:
            started = danmaku.start_danmaku(
                room_id=room_id, save_file_path=base + '.mp4', anchor_name=anchor_name,
                cookie=dy_cookie, formats=formats, sync_start=sync_start,
                **subtitle_style_kwargs())
    elif bili_danmaku_enabled and 'bilibili.com' in record_url:
        match = re.search(r'bilibili\.com/(?:blanc/)?(\d+)', record_url)
        if match:
            started = danmaku_bili.start_danmaku(
                room_id=match.group(1), save_file_path=base + '.mp4', anchor_name=anchor_name,
                cookie=bili_cookie, formats=formats, sync_start=sync_start,
                **subtitle_style_kwargs())
    if started:
        with _danmaku_only_lock:
            _danmaku_only[record_url] = base
            _danmaku_only_retry.pop(record_url, None)
        logger.info(f'{anchor_name} 未录制视频，仅录制弹幕 -> {base}.xml')
    else:
        with _danmaku_only_lock:
            _danmaku_only_retry[record_url] = time.time()
        logger.debug(f'[{record_name}] 仅弹幕模式：本平台/本主播未开启弹幕录制')


def stop_danmaku_only(record_url: str) -> None:
    """关播或不再监控时收掉「只录弹幕」的会话。"""
    with _danmaku_only_lock:
        base = _danmaku_only.pop(record_url, None)
        _danmaku_only_retry.pop(record_url, None)
    if base:
        stop_danmaku_by_key(base)
        logger.info(f'{os.path.basename(base)} 仅弹幕录制已结束')


def signal_handler(_signal, _frame):
    """容器 stop / kill 时先让 ffmpeg 安全收尾，避免录像文件损坏。"""
    global exit_recording
    if exit_recording:
        sys.exit(0)
    exit_recording = True
    try:
        if recording:
            print('收到停止信号，正在安全结束录制（最长等待 15 秒）...', flush=True)
    except Exception:
        pass
    deadline = time.time() + 15
    while time.time() < deadline and recording:
        time.sleep(0.5)
    # ffmpeg 已收尾后，可能还有 ts -> mp4 的转码线程在跑，等它们把 .part 写完改名
    # （15 + 20 秒给 supervisord 的 stopwaitsecs=40 留出余量）
    try:
        wait_for_conversions(20)
    except Exception:
        pass
    # 弹幕连接也要正常关闭，否则 jsonl 里最后一批消息会丢
    for _mod in (danmaku, danmaku_bili):
        try:
            _mod.stop_all_danmaku()
        except Exception:
            pass
    sys.exit(0)


signal.signal(signal.SIGTERM, signal_handler)


def display_info() -> None:
    global start_display_time
    time.sleep(5)
    tick = 0
    while True:
        try:
            sys.stdout.flush()
            time.sleep(5)
            tick += 1

            # 把运行时状态同步给 WebUI（心跳 + 每个线程的实时状态）
            if webui_bridge:
                try:
                    webui_bridge.flush(
                        running=running_list, monitoring=monitoring,
                        error_count=error_count, version=version, recording=recording
                    )
                except Exception:
                    pass

            if NO_CLEAR:
                # 容器模式：不清屏，每 60 秒输出一行摘要，避免把日志刷爆
                if tick % 12 == 0:
                    now = time.strftime("%H:%M:%S", time.localtime())
                    print(f"[{now}] 监测 {monitoring} 个直播间 | 录制 {len(set(recording))} 路 | "
                          f"瞬时错误 {error_count} | 格式 {video_save_type} | 画质 {video_record_quality}",
                          flush=True)
                continue

            if Path(sys.executable).name != 'pythonw.exe':
                os.system(clear_command)
            print(f"\r共监测{monitoring}个直播中", end=" | ")
            print(f"同一时间访问网络的线程数: {max_request}", end=" | ")
            print(f"是否开启代理录制: {'是' if use_proxy else '否'}", end=" | ")
            if split_video_by_time:
                print(f"录制分段开启: {split_time}秒", end=" | ")
            else:
                print("录制分段开启: 否", end=" | ")
            if create_time_file:
                print("是否生成时间文件: 是", end=" | ")
            print(f"录制视频质量为: {video_record_quality}", end=" | ")
            print(f"录制视频格式为: {video_save_type}", end=" | ")
            print(f"目前瞬时错误数为: {error_count}", end=" | ")
            now = time.strftime("%H:%M:%S", time.localtime())
            print(f"当前时间: {now}")

            if len(recording) == 0:
                time.sleep(5)
                if monitoring == 0:
                    print("\r没有正在监测和录制的直播")
                else:
                    print(f"\r没有正在录制的直播 循环监测间隔时间：{delay_default}秒")
            else:
                now_time = datetime.datetime.now()
                print("x" * 60)
                no_repeat_recording = list(set(recording))
                print(f"正在录制{len(no_repeat_recording)}个直播: ")
                for recording_live in no_repeat_recording:
                    rt, qa = recording_time_list[recording_live]
                    have_record_time = now_time - rt
                    print(f"{recording_live}[{qa}] 正在录制中 {str(have_record_time).split('.')[0]}")

                # print('\n本软件已运行：'+str(now_time - start_display_time).split('.')[0])
                print("x" * 60)
                start_display_time = now_time
        except Exception as e:
            logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")


def update_file(file_path: str, old_str: str, new_str: str, start_str: str = None) -> str | None:
    if old_str == new_str and start_str is None:
        return old_str
    with file_update_lock:
        file_data = []
        with open(file_path, "r", encoding=text_encoding) as f:
            try:
                for text_line in f:
                    if old_str in text_line:
                        text_line = text_line.replace(old_str, new_str)
                        if start_str:
                            text_line = f'{start_str}{text_line}'
                    if text_line not in file_data:
                        file_data.append(text_line)
            except RuntimeError as e:
                logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                if ini_URL_content:
                    with open(file_path, "w", encoding=text_encoding) as f2:
                        f2.write(ini_URL_content)
                    return old_str
        if file_data:
            with open(file_path, "w", encoding=text_encoding) as f:
                f.write(''.join(file_data))
        return new_str


def delete_line(file_path: str, del_line: str, delete_all: bool = False) -> None:
    with file_update_lock:
        with open(file_path, 'r+', encoding=text_encoding) as f:
            lines = f.readlines()
            f.seek(0)
            f.truncate()
            skip_line = False
            for txt_line in lines:
                if del_line in txt_line:
                    if delete_all or not skip_line:
                        skip_line = True
                        continue
                else:
                    skip_line = False
                f.write(txt_line)


def get_startup_info(system_type: str):
    if system_type == 'nt':
        startup_info = subprocess.STARTUPINFO()
        startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    else:
        startup_info = None
    return startup_info


SEGMENT_TIME_FMT = '%Y-%m-%d_%H-%M-%S'


def segment_template(full_path: str, anchor_name: str, title_in_name: str, ext: str) -> str:
    """分段录制的输出模板：按「这一段的开始时间」命名（配合 ffmpeg 的 -strftime 1）。

    例：Borusushi狩司司_2026-11-23_17-27-57.mp4，一小时后自动变成
    Borusushi狩司司_2026-11-23_18-27-57.mp4，不再出现 _000/_001 这种序号。
    """
    return f"{full_path}/{anchor_name}_{title_in_name}%Y-%m-%d_%H-%M-%S.{ext}"


def segment_prefix(video_path: str) -> str:
    """从分段模板/文件名里取出「主播_标题」前缀，用于找出同一次录制的所有分段。"""
    base = os.path.basename(str(video_path))
    return base.split('%Y-%m-%d', 1)[0]


def align_danmaku_with_video(video_template: str, danmaku_base: str) -> str:
    """把弹幕文件改成和「第一段视频」同名。

    -strftime 的时间取自 ffmpeg 段落盘那一刻，可能和脚本记下的 now 差一两秒；
    录完对一次名字，保证 xxx.mp4 / xxx.xml / xxx.ass 前缀完全一致。
    """
    try:
        folder = os.path.dirname(video_template) or '.'
        prefix = segment_prefix(video_template)
        ext = os.path.splitext(video_template)[1]
        if not prefix or not os.path.isdir(folder):
            return danmaku_base
        names = sorted(n for n in os.listdir(folder)
                       if n.startswith(prefix) and n.lower().endswith(ext.lower()))
        if not names:
            return danmaku_base
        first_base = os.path.join(folder, os.path.splitext(names[0])[0])
        if os.path.abspath(first_base) == os.path.abspath(danmaku_base):
            return danmaku_base
        for suffix in ('.xml', '.ass'):
            src = danmaku_base + suffix
            if os.path.exists(src):
                try:
                    os.replace(src, first_base + suffix)
                except OSError:
                    pass
        logger.debug(f'弹幕文件已对齐第一段视频: {os.path.basename(first_base)}')
        return first_base
    except Exception as exc:
        logger.debug(f'弹幕文件改名失败（不影响录制）: {exc}')
        return danmaku_base


def rename_segments_by_time(template_path: str, start_time: str, segment_time) -> None:
    """把 ffmpeg 写出的 _000/_001 分段改名为每段的开始时间（后处理转码时用）。"""
    try:
        folder = os.path.dirname(template_path) or '.'
        base = os.path.basename(template_path)
        prefix, _, ext = base.partition('%03d')
        start = datetime.datetime.strptime(start_time, SEGMENT_TIME_FMT)
        seconds = int(float(str(segment_time).split('.')[0] or 0))
        for name in sorted(os.listdir(folder)):
            if not (name.startswith(prefix) and name.endswith(ext)):
                continue
            index = name[len(prefix):len(name) - len(ext)]
            if not index.isdigit():
                continue
            stamp = (start + datetime.timedelta(seconds=int(index) * seconds)).strftime(SEGMENT_TIME_FMT)
            os.replace(os.path.join(folder, name), os.path.join(folder, f'{prefix}{stamp}{ext}'))
    except Exception as exc:
        logger.error(f'分段改名失败: {exc}')


def segment_video(converts_file_path: str, segment_save_file_path: str, segment_format: str, segment_time: str,
                  is_original_delete: bool = True, start_time: str | None = None) -> None:
    try:
        if os.path.exists(converts_file_path) and os.path.getsize(converts_file_path) > 0:
            ffmpeg_command = [
                "ffmpeg",
                "-i", converts_file_path,
                "-c:v", "copy",
                "-c:a", "copy",
                "-map", "0",
                "-f", "segment",
                "-segment_time", segment_time,
                "-segment_format", segment_format,
                "-reset_timestamps", "1",
                "-movflags", "+frag_keyframe+empty_moov",
                segment_save_file_path,
            ]
            _output = subprocess.check_output(
                ffmpeg_command, stderr=subprocess.STDOUT, startupinfo=get_startup_info(os_type)
            )
            if start_time:
                rename_segments_by_time(segment_save_file_path, start_time, segment_time)
            if is_original_delete:
                time.sleep(1)
                if os.path.exists(converts_file_path):
                    os.remove(converts_file_path)
    except subprocess.CalledProcessError as e:
        logger.error(f'Error occurred during conversion: {e}')
    except Exception as e:
        logger.error(f'An unknown error occurred: {e}')


_CONVERT_THREADS = set()
_CONVERT_LOCK = threading.Lock()


def converts_mp4(converts_file_path: str, is_original_delete: bool = True) -> None:
    """把 ts/flv 等容器转成 mp4：先写 .part，成功后再原子改名。

    源文件只有在成片生成并校验后才按配置删除，进程被中断最多留下一个 .part，
    不会出现“原 ts 已删、mp4 只写了一半”的情况。
    """
    tmp_path = ''
    try:
        if not os.path.exists(converts_file_path) or os.path.getsize(converts_file_path) <= 0:
            return
        out_path = converts_file_path.rsplit('.', maxsplit=1)[0] + '.mp4'
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            # 已有成片：不重复转，只按配置清理源文件
            if is_original_delete:
                os.remove(converts_file_path)
            return
        tmp_path = out_path + '.part'
        if converts_to_h264:
            color_obj.print_colored("正在转码为MP4格式并重新编码为h264\n", color_obj.YELLOW)
            ffmpeg_command = [
                "ffmpeg", "-y", "-nostdin", "-i", converts_file_path,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", "23",
                "-vf", "format=yuv420p",
                "-c:a", "copy",
                "-f", "mp4", tmp_path,
            ]
        else:
            color_obj.print_colored("正在转码为MP4格式\n", color_obj.YELLOW)
            ffmpeg_command = [
                "ffmpeg", "-y", "-nostdin", "-i", converts_file_path,
                "-c:v", "copy",
                "-c:a", "copy",
                "-f", "mp4", tmp_path,
            ]
        _output = subprocess.check_output(
            ffmpeg_command, stderr=subprocess.STDOUT, startupinfo=get_startup_info(os_type)
        )
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) <= 0:
            raise RuntimeError('转码结果为空')
        os.replace(tmp_path, out_path)
        if is_original_delete and os.path.exists(converts_file_path):
            os.remove(converts_file_path)
    except subprocess.CalledProcessError as e:
        logger.error(f'Error occurred during conversion: {e}')
    except Exception as e:
        logger.error(f'An unknown error occurred: {e}')
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _start_conversion(path: str, delete_origin: bool) -> None:
    """后台转封装，并登记线程，容器停止时能等到它写完。"""
    def _run():
        try:
            converts_mp4(path, delete_origin)
        finally:
            with _CONVERT_LOCK:
                _CONVERT_THREADS.discard(threading.current_thread())

    th = threading.Thread(target=_run, name=f'convert_{os.path.basename(path)}', daemon=True)
    with _CONVERT_LOCK:
        _CONVERT_THREADS.add(th)
    th.start()


def wait_for_conversions(timeout: float = 25.0) -> None:
    """停止时给正在转的 mp4 一段收尾时间（有上限，不会卡死容器）。"""
    deadline = time.time() + timeout
    while True:
        with _CONVERT_LOCK:
            alive = [t for t in _CONVERT_THREADS if t.is_alive()]
        if not alive or time.time() >= deadline:
            return
        for th in alive:
            th.join(timeout=max(0.05, min(0.5, deadline - time.time())))


def convert_recorded_ts(save_file_path: str, split: bool, since: float = 0.0) -> None:
    """录制收尾统一走这里：正常下播 / 卡死 / 出错 / 被停止都把 ts 转成 mp4。

    split 时按“主播_标题”前缀找本场分段，只处理 .ts，避免把 xml/ass 当视频转；
    since 用来排除同目录里上一场的旧分段。
    """
    if not converts_to_mp4:
        return
    if not split:
        _start_conversion(save_file_path, delete_origin_file)
        return
    prefix = segment_prefix(save_file_path)
    for path in utils.get_file_paths(os.path.dirname(save_file_path)):
        if prefix not in path or not path.lower().endswith('.ts'):
            continue
        if since:
            try:
                if os.path.getmtime(path) < since - 5:
                    continue
            except OSError:
                continue
        _start_conversion(path, delete_origin_file)


def converts_m4a(converts_file_path: str, is_original_delete: bool = True) -> None:
    try:
        if os.path.exists(converts_file_path) and os.path.getsize(converts_file_path) > 0:
            _output = subprocess.check_output([
                "ffmpeg", "-i", converts_file_path,
                "-n", "-vn",
                "-c:a", "aac", "-bsf:a", "aac_adtstoasc", "-ab", "320k",
                converts_file_path.rsplit('.', maxsplit=1)[0] + ".m4a",
            ], stderr=subprocess.STDOUT, startupinfo=get_startup_info(os_type))
            if is_original_delete:
                time.sleep(1)
                if os.path.exists(converts_file_path):
                    os.remove(converts_file_path)
    except subprocess.CalledProcessError as e:
        logger.error(f'Error occurred during conversion: {e}')
    except Exception as e:
        logger.error(f'An unknown error occurred: {e}')


def generate_subtitles(record_name: str, ass_filename: str, sub_format: str = 'srt') -> None:
    index_time = 0
    today = datetime.datetime.now()
    re_datatime = today.strftime('%Y-%m-%d %H:%M:%S')

    def transform_int_to_time(seconds: int) -> str:
        m, s = divmod(seconds, 60)
        h, m = divmod(m, 60)
        return f"{h:02d}:{m:02d}:{s:02d}"

    while True:
        index_time += 1
        txt = str(index_time) + "\n" + transform_int_to_time(index_time) + ',000 --> ' + transform_int_to_time(
            index_time + 1) + ',000' + "\n" + str(re_datatime) + "\n\n"

        with open(f"{ass_filename}.{sub_format.lower()}", 'a', encoding=text_encoding) as f:
            f.write(txt)

        if record_name not in recording:
            return
        time.sleep(1)
        today = datetime.datetime.now()
        re_datatime = today.strftime('%Y-%m-%d %H:%M:%S')


def adjust_max_request() -> None:
    global max_request, error_count, pre_max_request, error_window
    preset = max_request

    while True:
        time.sleep(5)
        with max_request_lock:
            if error_window:
                error_rate = sum(error_window) / len(error_window)
            else:
                error_rate = 0

            if error_rate > error_threshold:
                max_request = max(1, max_request - 1)
            elif error_rate < error_threshold / 2 and max_request < preset:
                max_request += 1
            else:
                pass

            if pre_max_request != max_request:
                pre_max_request = max_request
                print(f"\r同一时间访问网络的线程数动态改为 {max_request}")

        error_window.append(error_count)
        if len(error_window) > error_window_size:
            error_window.pop(0)
        error_count = 0


def push_message(record_name: str, live_url: str, content: str) -> None:
    msg_title = push_message_title.strip() or "直播间状态更新通知"
    push_functions = {
        '微信': lambda: xizhi(xizhi_api_url, msg_title, content),
        '钉钉': lambda: dingtalk(dingtalk_api_url, content, dingtalk_phone_num, dingtalk_is_atall),
        '邮箱': lambda: send_email(
            email_host, login_email, email_password, sender_email, sender_name,
            to_email, msg_title, content, smtp_port, open_smtp_ssl
        ),
        'TG': lambda: tg_bot(tg_chat_id, tg_token, content),
        'BARK': lambda: bark(
            bark_msg_api, title=msg_title, content=content, level=bark_msg_level, sound=bark_msg_ring
        ),
        'NTFY': lambda: ntfy(
            ntfy_api, title=msg_title, content=content, tags=ntfy_tags, action_url=live_url, email=ntfy_email
        ),
        'PUSHPLUS': lambda: pushplus(pushplus_token, msg_title, content),
    }

    for platform, func in push_functions.items():
        if platform in live_status_push.upper():
            try:
                result = func()
                # 单独打一条日志：stdout 那边和循环打印混在一起，排查重复推送时不好 grep
                logger.info(f'{record_name} 直播状态推送 -> {platform}'
                            f'（成功{len(result["success"])} 失败{len(result["error"])}）')
                print(f'提示信息：已经将[{record_name}]直播状态消息推送至你的{platform},'
                      f' 成功{len(result["success"])}, 失败{len(result["error"])}')
            except Exception as e:
                color_obj.print_colored(f"直播消息推送到{platform}失败: {e}", color_obj.RED)


def run_script(command: str) -> None:
    try:
        process = subprocess.Popen(
            command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, startupinfo=get_startup_info(os_type)
        )
        stdout, stderr = process.communicate()
        stdout_decoded = stdout.decode('utf-8')
        stderr_decoded = stderr.decode('utf-8')
        if stdout_decoded.strip():
            print(stdout_decoded)
        if stderr_decoded.strip():
            print(stderr_decoded)
    except PermissionError as e:
        logger.error(e)
        logger.error('脚本无执行权限!, 若是Linux环境, 请先执行:chmod +x your_script.sh 授予脚本可执行权限')
    except OSError as e:
        logger.error(e)
        logger.error('Please add `#!/bin/bash` at the beginning of your bash script file.')


def clear_record_info(record_name: str, record_url: str) -> None:
    global monitoring
    recording.discard(record_name)
    if record_url in url_comments and record_url in running_list:
        running_list.remove(record_url)
        monitoring -= 1
        color_obj.print_colored(f"[{record_name}]已经从录制列表中移除\n", color_obj.YELLOW)


def direct_download_stream(source_url: str, save_path: str, record_name: str, live_url: str, platform: str) -> bool:
    try:
        with open(save_path, 'wb') as f:
            client = httpx.Client(timeout=None)

            headers = {}
            header_params = get_record_headers(platform, live_url)
            if header_params:
                key, value = header_params.split(":", 1)
                headers[key] = value

            with client.stream('GET', source_url, headers=headers, follow_redirects=True) as response:
                if response.status_code != 200:
                    logger.error(f"请求直播流失败，状态码: {response.status_code}")
                    return False

                downloaded = 0
                chunk_size = 1024 * 16

                for chunk in response.iter_bytes(chunk_size):
                    if live_url in url_comments or exit_recording:
                        color_obj.print_colored(f"[{record_name}]录制时已被注释或请求停止,下载中断", color_obj.YELLOW)
                        clear_record_info(record_name, live_url)
                        return False

                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                print()
                return True
    except Exception as e:
        logger.error(f"FLV下载错误: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
        return False


def stream_is_stalled(size: int, last_size: int, last_grow: float, timeout: int,
                      now: float | None = None) -> bool:
    """输出文件大小没再变、且已经超过 timeout 秒 -> 判定直播流卡死。"""
    if timeout <= 0:
        return False
    now = time.time() if now is None else now
    return size == last_size and now - last_grow >= timeout


def ffmpeg_quit(process) -> None:
    """让 ffmpeg 正常收尾（写完文件头再退），Windows 下走 stdin 的 q。"""
    try:
        if os.name == 'nt':
            if process.stdin:
                process.stdin.write(b'q')
                process.stdin.close()
        else:
            process.send_signal(signal.SIGINT)
    except Exception:
        pass
    try:
        process.wait(timeout=30)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def check_subprocess(record_name: str, record_url: str, ffmpeg_command: list, save_type: str,
                     script_command: str | None = None, danmaku_base: str | None = None) -> bool:
    save_file_path = ffmpeg_command[-1]
    session_started = time.time()
    # 分段录制时输出是 xxx%Y-%m-%d_%H-%M-%S.mp4 这样的模板，弹幕文件得用「本段开始时间」
    # 那个真实前缀，调用方会把它作为 danmaku_base 传进来
    dm_base = str(danmaku_base or save_file_path)
    ui_mark(record_url, status='recording', name=record_name,
            file=os.path.basename(str(save_file_path)))

    # 弹幕：与 ffmpeg 录制并行，录制结束时一起收尾。
    # 抖音走 webcast IM（protobuf），B站走自己的二进制协议，两条路互不影响。
    danmaku_key = None
    # 分段录制时弹幕也跟着一段一份：把「第一段视频的预期路径」交给抓取器，
    # 它盯这个目录就能知道每一段什么时候开始（文件名里带时间）
    seg_recording = '%' in os.path.basename(str(save_file_path))
    seg_video = dm_base if seg_recording else ''
    if ui_danmaku_ok(record_url):
        _formats = danmaku_formats_list()
        _anchor = record_name.split(' ', maxsplit=1)[-1]
        _sync = datetime.datetime.now()
        if danmaku_enabled and 'douyin.com' in record_url:
            _room_id = danmaku_room_ids.get(record_url)
            if _room_id:
                danmaku_key = dm_base
                threading.Thread(
                    target=danmaku.start_danmaku,
                    kwargs={
                        'room_id': _room_id,
                        'save_file_path': danmaku_key,
                        'anchor_name': _anchor,
                        'cookie': dy_cookie,
                        'formats': _formats,
                        'sync_start': _sync,
                        'segment_video': seg_video,
                        **subtitle_style_kwargs(),
                    },
                    name=f'danmaku_{record_name}',
                    daemon=True,
                ).start()
            else:
                logger.debug(f'[{record_name}] 未取到 room_id，跳过抖音弹幕抓取')
        elif bili_danmaku_enabled and 'bilibili.com' in record_url:
            _m = re.search(r'bilibili\.com/(?:blanc/)?(\d+)', record_url)
            if _m:
                danmaku_key = dm_base
                threading.Thread(
                    target=danmaku_bili.start_danmaku,
                    kwargs={
                        'room_id': _m.group(1),
                        'save_file_path': danmaku_key,
                        'anchor_name': _anchor,
                        'cookie': bili_cookie,
                        'formats': _formats,
                        'sync_start': _sync,
                        'segment_video': seg_video,
                        **subtitle_style_kwargs(),
                    },
                    name=f'bili_danmaku_{record_name}',
                    daemon=True,
                ).start()
            else:
                logger.debug(f'[{record_name}] B站地址里没解析出房号，跳过弹幕抓取: {record_url}')

    process = subprocess.Popen(
        ffmpeg_command, stdin=subprocess.PIPE, stderr=subprocess.STDOUT, startupinfo=get_startup_info(os_type)
    )

    subs_file_path = save_file_path.rsplit('.', maxsplit=1)[0]
    subs_thread_name = f'subs_{Path(subs_file_path).name}'
    if create_time_file and not split_video_by_time and '音频' not in save_type:
        create_var[subs_thread_name] = threading.Thread(
            target=generate_subtitles, args=(record_name, subs_file_path)
        )
        create_var[subs_thread_name].daemon = True
        create_var[subs_thread_name].start()

    # 直播流卡死检测：抖音的 FLV 连接会「半死」——TCP 还在、数据不再来，ffmpeg 就干等
    # （实测兔娘 2026-11-19 那场：20:08 起一个字节没写，21:17 连接被 RST 才报 I/O error，
    #  中间 69 分钟全丢）。这里盯输出文件大小，连续 stream_stall_timeout 秒不增长就
    # 主动结束本段，让外层重新检测、开新分段继续录。
    last_size = -1
    last_grow = time.time()
    stalled = False
    watch_file = str(save_file_path)
    watch_dir = watch_prefix = watch_ext = ''
    if '%' in watch_file:
        # 分段录制的输出是模板（xxx%Y-%m-%d_%H-%M-%S.mp4），没法直接 stat，
        # 改成盯目录里「当前最新的那一段」
        watch_dir = os.path.dirname(watch_file) or '.'
        watch_prefix = segment_prefix(watch_file)
        watch_ext = os.path.splitext(watch_file)[1].lower()
        watch_file = ''

    while process.poll() is None:
        if record_url in url_comments or exit_recording:
            color_obj.print_colored(f"[{record_name}]录制时已被注释,本条线程将会退出", color_obj.YELLOW)
            clear_record_info(record_name, record_url)
            ffmpeg_quit(process)
            stop_danmaku_by_key(danmaku_key)
            if save_type == 'TS':
                convert_recorded_ts(save_file_path, split_video_by_time, session_started)
            ui_unmark(record_url)
            return True
        time.sleep(1)
        if stream_stall_timeout > 0 and (watch_file or watch_dir):
            target = watch_file
            if not target and watch_dir:
                try:
                    names = [n for n in os.listdir(watch_dir)
                             if n.startswith(watch_prefix) and n.lower().endswith(watch_ext)]
                    if names:
                        target = os.path.join(watch_dir, max(names))
                except OSError:
                    target = ''
            if not target:
                continue
            try:
                size = os.path.getsize(target)
            except OSError:
                size = last_size
            if size != last_size:
                last_size = size
                last_grow = time.time()
            elif stream_is_stalled(size, last_size, last_grow, stream_stall_timeout):
                stalled = True
                stream_stalled.add(record_url)
                logger.warning(
                    f'{record_name} 直播流 {stream_stall_timeout} 秒没有新数据'
                    f'（文件停在 {max(size, 0) / 1024 / 1024:.0f} MB），结束本段并准备重新取流'
                )
                ffmpeg_quit(process)
                break

    return_code = process.returncode
    stop_time = time.strftime('%Y-%m-%d %H:%M:%S')

    # 弹幕必须先收尾：xml 的收尾标签和 ass 都是连接关闭时才落盘的
    stop_danmaku_by_key(danmaku_key)
    # 分段录制时弹幕已经跟着一段一份命名了；只有整场一个文件的旧路径才需要事后对齐
    if seg_recording and dm_base and not (danmaku_key and seg_video):
        dm_base = align_danmaku_with_video(str(save_file_path), dm_base)
    if return_code == 0:
        print(f"\n{record_name} {stop_time} 直播录制完成\n")

        if script_command:
            logger.debug("开始执行脚本命令!")
            if "python" in script_command:
                params = [
                    f'--record_name "{record_name}"',
                    f'--save_file_path "{save_file_path}"',
                    f'--save_type {save_type}',
                    f'--split_video_by_time {split_video_by_time}',
                    f'--converts_to_mp4 {converts_to_mp4}',
                ]
            else:
                params = [
                    f'"{record_name.split(" ", maxsplit=1)[-1]}"',
                    f'"{save_file_path}"',
                    save_type,
                    f'split_video_by_time:{split_video_by_time}',
                    f'converts_to_mp4:{converts_to_mp4}'
                ]
            script_command = script_command.strip() + ' ' + ' '.join(params)
            run_script(script_command)
            logger.debug("脚本命令执行结束!")

    elif stalled:
        color_obj.print_colored(
            f"\n{record_name} {stop_time} 直播流卡住，已结束本段（会自动重新取流续录）\n", color_obj.YELLOW)
    else:
        color_obj.print_colored(f"\n{record_name} {stop_time} 直播录制出错,返回码: {return_code}\n", color_obj.RED)

    # 只要是 TS 录的、开了自动转 mp4，不管怎么结束（正常下播 / 卡死 / 出错 / 被停）
    # 都走同一个入口转封装：先写 .part，成功再改名并按配置删除原 ts。
    if save_type == 'TS':
        convert_recorded_ts(save_file_path, split_video_by_time, session_started)

    recording.discard(record_name)
    ui_mark(record_url, status='live', name=record_name, file='')
    return False


def clean_name(input_text):
    cleaned_name = re.sub(rstr, "_", input_text.strip()).strip('_')
    cleaned_name = cleaned_name.replace("（", "(").replace("）", ")")
    if clean_emoji:
        cleaned_name = utils.remove_emojis(cleaned_name, '_').strip('_')
    return cleaned_name or '空白昵称'


def get_quality_code(qn):
    QUALITY_MAPPING = {
        "原画": "OD",
        "蓝光": "BD",
        "超清": "UHD",
        "高清": "HD",
        "标清": "SD",
        "流畅": "LD"
    }
    return QUALITY_MAPPING.get(qn)


def get_record_headers(platform, live_url):
    live_domain = '/'.join(live_url.split('/')[0:3])
    record_headers = {
        'PandaTV': 'origin:https://www.pandalive.co.kr',
        'WinkTV': 'origin:https://www.winktv.co.kr',
        'PopkonTV': 'origin:https://www.popkontv.com',
        'FlexTV': 'origin:https://www.flextv.co.kr',
        '千度热播': 'referer:https://qiandurebo.com',
        '17Live': 'referer:https://17.live/en/live/6302408',
        '浪Live': 'referer:https://www.lang.live',
        'B站直播': 'referer:https://live.bilibili.com',
        'shopee': f'origin:{live_domain}',
        'Blued直播': 'referer:https://app.blued.cn'
    }
    return record_headers.get(platform)


def is_flv_preferred_platform(link):
    return any(i in link for i in ["douyin", "tiktok"])


def select_source_url(link, stream_info):
    if is_flv_preferred_platform(link):
        codec = utils.get_query_params(stream_info.get('flv_url'), "codec")
        if codec and codec[0] == 'h265':
            logger.warning("FLV is not supported for h265 codec, use HLS source instead")
        else:
            return stream_info.get('flv_url')

    return stream_info.get('record_url')


def bili_quick_live(record_url: str) -> bool:
    """B 站开播探活：只问一次 room_init，回答「现在是不是直播中」。

    这是 B 站最轻的公开接口——一个 GET、不带 Cookie、短号也能直接查
    （live.bilibili.com/213 传 213 就行），所以可以放在两次完整检测之间高频调用，
    把「开播 -> 开始录制」的延迟从整个轮询间隔压到几十秒。

    任何异常都按「没开播」返回，让调用方照旧按正常间隔轮询：
    探测本身出问题只会变慢，不会漏录。
    """
    match = re.search(r'bilibili\.com/(?:blanc/)?(\d+)', record_url or '')
    if not match:
        return False
    room = match.group(1)
    try:
        with httpx.Client(timeout=6.0, follow_redirects=True) as client:
            data = client.get(
                'https://api.live.bilibili.com/room/v1/Room/room_init',
                params={'id': room},
                headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                                  '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
                    'Referer': f'https://live.bilibili.com/{room}',
                },
            ).json()
        return int((data.get('data') or {}).get('live_status') or 0) == 1
    except Exception:
        return False


def start_record(url_data: tuple, count_variable: int = -1) -> None:
    global error_count

    while True:
        try:
            record_finished = False
            run_once = False
            start_pushed = False
            new_record_url = ''
            count_time = time.time()
            retry = 0
            record_quality_zh, record_url, anchor_name = url_data
            # 外层 while 重进时，用进程级登记恢复「本场是否已经推过开播」
            start_pushed = live_push_done(record_url)
            record_quality = get_quality_code(record_quality_zh)
            ui_mark(record_url, status='waiting', name=anchor_name or '')
            proxy_address = proxy_addr
            platform = '未知平台'
            live_domain = '/'.join(record_url.split('/')[0:3])

            if proxy_addr:
                proxy_address = None
                for platform in enable_proxy_platform_list:
                    if platform and platform.strip() in record_url:
                        proxy_address = proxy_addr
                        break

            if not proxy_address:
                if extra_enable_proxy_platform_list:
                    for pt in extra_enable_proxy_platform_list:
                        if pt and pt.strip() in record_url:
                            proxy_address = proxy_addr_bak or None

            # print(f'\r代理地址:{proxy_address}')
            # print(f'\r全局代理:{global_proxy}')
            # 抖音匿名探活的状态（每个主播线程各自一份）
            douyin_probe_cooldown = 0.0    # 探活被风控时暂停多久
            douyin_verify_at = 0.0         # 下一次强制走完整检测的时间
            douyin_direct_url = ('v.douyin.com' not in record_url and '/user/' not in record_url)
            while True:
                try:
                    port_info = []
                    dm_base = None      # 本段视频的前缀（分段时用来给弹幕文件命名）
                    if record_url.find("douyin.com/") > -1:
                        platform = '抖音直播'
                        with semaphore:
                            # 先匿名探活：只问开没开播，不带用户的 Cookie。
                            # 明确没开播就直接跳过，连拉流地址都不解析；探活被风控挡住
                            # 或者判定不确定时才退回带 Cookie 的完整检测。
                            skip_full_check = False
                            if douyin_anon_probe and douyin_direct_url and time.time() >= douyin_probe_cooldown:
                                _probe = asyncio.run(spider.get_douyin_live_status(
                                    url=record_url, proxy_addr=proxy_address))
                                if _probe.get('unknown'):
                                    douyin_probe_cooldown = time.time() + 600
                                    logger.debug(f'{anchor_name} 抖音匿名探活失败（{_probe.get("error", "")}），'
                                                 f'10 分钟内改走带 Cookie 的完整检测')
                                elif _probe.get('live') is False:
                                    if time.time() >= douyin_verify_at:
                                        douyin_verify_at = time.time() + 1800
                                        logger.debug(f'{anchor_name} 抖音匿名探活：未开播，'
                                                     f'按 30 分钟一次做完整复核')
                                    else:
                                        skip_full_check = True
                                else:
                                    logger.info(f'{anchor_name} 抖音匿名探活到开播，改用 Cookie 取流地址')

                            if skip_full_check:
                                json_data = None
                            elif douyin_direct_url:
                                json_data = asyncio.run(spider.get_douyin_web_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=dy_cookie))
                            else:
                                json_data = asyncio.run(spider.get_douyin_app_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=dy_cookie))
                            if json_data and danmaku_enabled:
                                # 弹幕 WebSocket 要的是 enter 接口返回的真实 room_id，
                                # 网址里那串短数字（web_rid）直接连上去收不到消息
                                try:
                                    _rid = (json_data.get('id_str') or json_data.get('room_id')
                                            or json_data.get('web_rid') or '')
                                    if _rid:
                                        danmaku_room_ids[record_url] = str(_rid)
                                    else:
                                        logger.warning(f'未取到直播间 room_id，本场不抓弹幕: {record_url}')
                                except Exception:
                                    pass
                            if json_data:
                                port_info = asyncio.run(
                                    stream.get_douyin_stream_url(json_data, record_quality, proxy_address))

                    elif record_url.find("https://www.tiktok.com/") > -1:
                        platform = 'TikTok直播'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_tiktok_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=tiktok_cookie))
                                port_info = asyncio.run(
                                    stream.get_tiktok_stream_url(json_data, record_quality, proxy_address))
                            else:
                                logger.error("错误信息: 网络异常，请检查网络是否能正常访问TikTok平台")

                    elif record_url.find("https://live.kuaishou.com/") > -1:
                        platform = '快手直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_kuaishou_stream_data(
                                url=record_url,
                                proxy_addr=proxy_address,
                                cookies=ks_cookie))
                            port_info = asyncio.run(stream.get_kuaishou_stream_url(json_data, record_quality))

                    elif record_url.find("https://www.huya.com/") > -1:
                        platform = '虎牙直播'
                        with semaphore:
                            if record_quality not in ['OD', 'BD', 'UHD']:
                                json_data = asyncio.run(spider.get_huya_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=hy_cookie))
                                port_info = asyncio.run(stream.get_huya_stream_url(json_data, record_quality))
                            else:
                                port_info = asyncio.run(spider.get_huya_app_stream_url(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=hy_cookie
                                ))

                    elif record_url.find("https://www.douyu.com/") > -1:
                        platform = '斗鱼直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_douyu_info_data(
                                url=record_url, proxy_addr=proxy_address, cookies=douyu_cookie))
                            port_info = asyncio.run(stream.get_douyu_stream_url(
                                json_data, video_quality=record_quality, cookies=douyu_cookie, proxy_addr=proxy_address
                            ))

                    elif record_url.find("https://www.yy.com/") > -1:
                        platform = 'YY直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_yy_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=yy_cookie))
                            port_info = asyncio.run(stream.get_yy_stream_url(json_data))

                    elif record_url.find("https://live.bilibili.com/") > -1:
                        platform = 'B站直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_bilibili_room_info(
                                url=record_url, proxy_addr=proxy_address, cookies=bili_cookie))
                            port_info = asyncio.run(stream.get_bilibili_stream_url(
                                json_data, video_quality=record_quality, cookies=bili_cookie, proxy_addr=proxy_address))

                    elif record_url.find("http://xhslink.com/") > -1 or \
                            record_url.find("https://www.xiaohongshu.com/") > -1:
                        platform = '小红书直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_xhs_stream_url(
                                record_url, proxy_addr=proxy_address, cookies=xhs_cookie))
                            retry += 1

                    elif record_url.find("www.bigo.tv/") > -1 or record_url.find("slink.bigovideo.tv/") > -1:
                        platform = 'Bigo直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_bigo_stream_url(
                                record_url, proxy_addr=proxy_address, cookies=bigo_cookie))

                    elif record_url.find("https://app.blued.cn/") > -1:
                        platform = 'Blued直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_blued_stream_url(
                                record_url, proxy_addr=proxy_address, cookies=blued_cookie))

                    elif record_url.find("sooplive.co.kr/") > -1 or record_url.find("sooplive.com/") > -1:
                        platform = 'SOOP'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_sooplive_stream_data(
                                    url=record_url, proxy_addr=proxy_address,
                                    cookies=sooplive_cookie,
                                    username=sooplive_username,
                                    password=sooplive_password
                                ))
                                if json_data and json_data.get('new_cookies'):
                                    utils.update_config(
                                        config_file, 'Cookie', 'sooplive_cookie', json_data['new_cookies']
                                    )
                                port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问SOOP平台")

                    elif record_url.find("cc.163.com/") > -1:
                        platform = '网易CC直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_netease_stream_data(
                                url=record_url, cookies=netease_cookie))
                            port_info = asyncio.run(stream.get_netease_stream_url(json_data, record_quality))

                    elif record_url.find("qiandurebo.com/") > -1:
                        platform = '千度热播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_qiandurebo_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=qiandurebo_cookie))

                    elif record_url.find("www.pandalive.co.kr/") > -1:
                        platform = 'PandaTV'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_pandatv_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=pandatv_cookie
                                ))
                                port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问PandaTV直播平台")

                    elif record_url.find("fm.missevan.com/") > -1:
                        platform = '猫耳FM直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_maoerfm_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=maoerfm_cookie))

                    elif record_url.find("www.winktv.co.kr/") > -1:
                        platform = 'WinkTV'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_winktv_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=winktv_cookie))
                                port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问WinkTV直播平台")

                    elif record_url.find("www.flextv.co.kr/") > -1 or record_url.find("www.ttinglive.com/") > -1:
                        platform = 'FlexTV'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_flextv_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=flextv_cookie,
                                    username=flextv_username,
                                    password=flextv_password
                                ))
                                if json_data and json_data.get('new_cookies'):
                                    utils.update_config(
                                        config_file, 'Cookie', 'flextv_cookie', json_data['new_cookies']
                                    )
                                if 'play_url_list' in json_data:
                                    port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                                else:
                                    port_info = json_data
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问FlexTV直播平台")

                    elif record_url.find("look.163.com/") > -1:
                        platform = 'Look直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_looklive_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=look_cookie
                            ))

                    elif record_url.find("www.popkontv.com/") > -1:
                        platform = 'PopkonTV'
                        with semaphore:
                            if global_proxy or proxy_address:
                                port_info = asyncio.run(spider.get_popkontv_stream_url(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    access_token=popkontv_access_token,
                                    username=popkontv_username,
                                    password=popkontv_password,
                                    partner_code=popkontv_partner_code
                                ))
                                if port_info and port_info.get('new_token'):
                                    utils.update_config(
                                        file_path=config_file, section='Authorization', key='popkontv_token',
                                        new_value=port_info['new_token']
                                    )

                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问PopkonTV直播平台")

                    elif record_url.find("twitcasting.tv/") > -1:
                        platform = 'TwitCasting'
                        with semaphore:
                            json_data = asyncio.run(spider.get_twitcasting_stream_url(
                                url=record_url,
                                proxy_addr=proxy_address,
                                cookies=twitcasting_cookie,
                                account_type=twitcasting_account_type,
                                username=twitcasting_username,
                                password=twitcasting_password
                            ))
                            port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=False))

                            if port_info and port_info.get('new_cookies'):
                                utils.update_config(
                                    file_path=config_file, section='Cookie', key='twitcasting_cookie',
                                    new_value=port_info['new_cookies']
                                )

                    elif record_url.find("live.baidu.com/") > -1:
                        platform = '百度直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_baidu_stream_data(
                                url=record_url,
                                proxy_addr=proxy_address,
                                cookies=baidu_cookie))
                            port_info = asyncio.run(stream.get_stream_url(json_data, record_quality))

                    elif record_url.find("weibo.com/") > -1:
                        platform = '微博直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_weibo_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=weibo_cookie))
                            port_info = asyncio.run(stream.get_stream_url(
                                json_data, record_quality, hls_extra_key='m3u8_url'))

                    elif record_url.find("kugou.com/") > -1:
                        platform = '酷狗直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_kugou_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=kugou_cookie))

                    elif record_url.find("www.twitch.tv/") > -1:
                        platform = 'TwitchTV'
                        with semaphore:
                            if global_proxy or proxy_address:
                                json_data = asyncio.run(spider.get_twitchtv_stream_data(
                                    url=record_url,
                                    proxy_addr=proxy_address,
                                    cookies=twitch_cookie
                                ))
                                port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问TwitchTV直播平台")

                    elif record_url.find("www.liveme.com/") > -1:
                        if global_proxy or proxy_address:
                            platform = 'LiveMe'
                            with semaphore:
                                port_info = asyncio.run(spider.get_liveme_stream_url(
                                    url=record_url, proxy_addr=proxy_address, cookies=liveme_cookie))
                        else:
                            logger.error("错误信息: 网络异常，请检查本网络是否能正常访问LiveMe直播平台")

                    elif record_url.find("www.huajiao.com/") > -1:
                        platform = '花椒直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_huajiao_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=huajiao_cookie))

                    elif record_url.find("7u66.com/") > -1:
                        platform = '流星直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_liuxing_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=liuxing_cookie))

                    elif record_url.find("showroom-live.com/") > -1:
                        platform = 'ShowRoom'
                        with semaphore:
                            json_data = asyncio.run(spider.get_showroom_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=showroom_cookie))
                            port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))

                    elif record_url.find("live.acfun.cn/") > -1 or record_url.find("m.acfun.cn/") > -1:
                        platform = 'Acfun'
                        with semaphore:
                            json_data = asyncio.run(spider.get_acfun_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=acfun_cookie))
                            port_info = asyncio.run(stream.get_stream_url(
                                json_data, record_quality, url_type='flv', flv_extra_key='url'))

                    elif record_url.find("live.tlclw.com/") > -1:
                        platform = '畅聊直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_changliao_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=changliao_cookie))

                    elif record_url.find("ybw1666.com/") > -1:
                        platform = '音播直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_yinbo_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=yinbo_cookie))

                    elif record_url.find("www.inke.cn/") > -1:
                        platform = '映客直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_yingke_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=yingke_cookie))

                    elif record_url.find("www.zhihu.com/") > -1:
                        platform = '知乎直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_zhihu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=zhihu_cookie))

                    elif record_url.find("chzzk.naver.com/") > -1:
                        platform = 'CHZZK'
                        with semaphore:
                            json_data = asyncio.run(spider.get_chzzk_stream_data(
                                url=record_url, proxy_addr=proxy_address, cookies=chzzk_cookie))
                            port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))

                    elif record_url.find("www.haixiutv.com/") > -1:
                        platform = '嗨秀直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_haixiu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=haixiu_cookie))

                    elif record_url.find("vvxqiu.com/") > -1:
                        platform = 'VV星球'
                        with semaphore:
                            port_info = asyncio.run(spider.get_vvxqiu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=vvxqiu_cookie))

                    elif record_url.find("17.live/") > -1:
                        platform = '17Live'
                        with semaphore:
                            port_info = asyncio.run(spider.get_17live_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=yiqilive_cookie))

                    elif record_url.find("www.lang.live/") > -1:
                        platform = '浪Live'
                        with semaphore:
                            port_info = asyncio.run(spider.get_langlive_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=langlive_cookie))

                    elif record_url.find("m.pp.weimipopo.com/") > -1:
                        platform = '漂漂直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_pplive_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=pplive_cookie))

                    elif record_url.find(".6.cn/") > -1:
                        platform = '六间房直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_6room_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=six_room_cookie))

                    elif record_url.find("lehaitv.com/") > -1:
                        platform = '乐嗨直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_haixiu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=lehaitv_cookie))

                    elif record_url.find("h.catshow168.com/") > -1:
                        platform = '花猫直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_pplive_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=huamao_cookie))

                    elif record_url.find("live.shopee") > -1 or record_url.find("shp.ee/") > -1:
                        platform = 'shopee'
                        with semaphore:
                            port_info = asyncio.run(spider.get_shopee_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=shopee_cookie))
                            if port_info.get('uid'):
                                new_record_url = record_url.split('?')[0] + '?' + str(port_info['uid'])

                    elif record_url.find("www.youtube.com/") > -1 or record_url.find("youtu.be/") > -1:
                        platform = 'Youtube'
                        with semaphore:
                            json_data = asyncio.run(spider.get_youtube_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=youtube_cookie))
                            port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))

                    elif record_url.find("tb.cn") > -1:
                        platform = '淘宝直播'
                        with semaphore:
                            json_data = asyncio.run(spider.get_taobao_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=taobao_cookie))
                            port_info = asyncio.run(stream.get_stream_url(
                                json_data, record_quality,
                                url_type='all', hls_extra_key='hlsUrl', flv_extra_key='flvUrl'
                            ))

                    elif record_url.find("3.cn") > -1 or record_url.find("m.jd.com") > -1:
                        platform = '京东直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_jd_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=jd_cookie))

                    elif record_url.find("faceit.com/") > -1:
                        platform = 'faceit'
                        with semaphore:
                            if global_proxy or proxy_address:
                                with semaphore:
                                    json_data = asyncio.run(spider.get_faceit_stream_data(
                                        url=record_url, proxy_addr=proxy_address, cookies=faceit_cookie))
                                    port_info = asyncio.run(stream.get_stream_url(json_data, record_quality, spec=True))
                            else:
                                logger.error("错误信息: 网络异常，请检查本网络是否能正常访问faceit直播平台")

                    elif record_url.find("www.miguvideo.com") > -1 or record_url.find("m.miguvideo.com") > -1:
                        platform = '咪咕直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_migu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=migu_cookie))

                    elif record_url.find("show.lailianjie.com") > -1:
                        platform = '连接直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_lianjie_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=lianjie_cookie))

                    elif record_url.find("www.imkktv.com") > -1:
                        platform = '来秀直播'
                        with semaphore:
                            port_info = asyncio.run(spider.get_laixiu_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=laixiu_cookie))

                    elif record_url.find("www.picarto.tv") > -1:
                        platform = 'Picarto'
                        with semaphore:
                            port_info = asyncio.run(spider.get_picarto_stream_url(
                                url=record_url, proxy_addr=proxy_address, cookies=picarto_cookie))

                    elif record_url.find(".m3u8") > -1 or record_url.find(".flv") > -1:
                        platform = '自定义录制直播'
                        port_info = {
                            "anchor_name": platform + '_' + str(uuid.uuid4())[:8],
                            "is_live": True,
                            "record_url": record_url,
                        }
                        if '.flv' in record_url:
                            port_info['flv_url'] = record_url
                        else:
                            port_info['m3u8_url'] = record_url

                    else:
                        logger.error(f'{record_url} {platform}直播地址')
                        return

                    if anchor_name:
                        if '主播:' in anchor_name:
                            anchor_split: list = anchor_name.split('主播:')
                            if len(anchor_split) > 1 and anchor_split[1].strip():
                                anchor_name = anchor_split[1].strip()
                            else:
                                anchor_name = port_info.get("anchor_name", '')
                    else:
                        anchor_name = port_info.get("anchor_name", '')

                    if not port_info.get("anchor_name", ''):
                        print(f'序号{count_variable} 网址内容获取失败,进行重试中...获取失败的地址是:{url_data}')
                        ui_mark(record_url, status='error', name=anchor_name or '')
                        with max_request_lock:
                            error_count += 1
                            error_window.append(1)
                    else:
                        anchor_name = clean_name(anchor_name)
                        record_name = f'序号{count_variable} {anchor_name}'

                        if record_url in url_comments:
                            print(f"[{anchor_name}]已被注释,本条线程将会退出")
                            ui_unmark(record_url)
                            clear_record_info(record_name, record_url)
                            live_push_reset(record_url)   # 不再监控，下次重新添加要能再推
                            stop_danmaku_only(record_url)  # 只录弹幕的会话也一并收掉
                            return

                        if not url_data[-1] and run_once is False:
                            if new_record_url:
                                need_update_line_list.append(
                                    f'{record_url}|{new_record_url},主播: {anchor_name.strip()}')
                                not_record_list.append(new_record_url)
                            else:
                                need_update_line_list.append(f'{record_url}|{record_url},主播: {anchor_name.strip()}')
                            run_once = True

                        push_at = datetime.datetime.today().strftime('%Y-%m-%d %H:%M:%S')
                        if port_info['is_live'] is False:
                            print(f"\r{record_name} 等待直播... ")
                            ui_mark(record_url, status='idle', name=record_name, platform=platform)
                            # 关播了：把「只录弹幕」的会话收尾（视频模式下这是空操作）
                            stop_danmaku_only(record_url)

                            # 连续两次检测到关播才算真的下播：平台接口偶发一次
                            # 「未开播」时既不该发关播通知，也不该清掉开播登记，
                            # 否则下一轮看到直播又会推一条开播通知
                            if live_push_confirm_offline(record_url) and start_pushed:
                                if over_show_push and ui_notify_ok(record_url):
                                    push_content = "直播间状态更新：[直播间名称] 直播已结束！时间：[时间]"
                                    if over_push_message_text:
                                        push_content = over_push_message_text

                                    push_content = (push_content.replace('[直播间名称]', record_name).
                                                    replace('[时间]', push_at))
                                    threading.Thread(
                                        target=push_message,
                                        args=(record_name, record_url, push_content.replace(r'\n', '\n')),
                                        daemon=True
                                    ).start()
                                start_pushed = False

                        else:
                            content = f"\r{record_name} 正在直播中..."
                            print(content)
                            ui_mark(record_url, status='live', name=record_name, platform=platform)
                            live_push_live(record_url)   # 在直播，清掉下播计数

                            if live_status_push and not start_pushed and ui_notify_ok(record_url):
                                # 同一场直播只推一次：线程因异常重进、或同一房间被起了
                                # 两个线程，都不会再推第二条
                                first_seen = live_push_once(record_url)
                                if not first_seen:
                                    logger.debug(f'{record_name} 开播通知已推送过，跳过重复推送')
                                elif begin_show_push:
                                    push_content = "直播间状态更新：[直播间名称] 正在直播中，时间：[时间]"
                                    if begin_push_message_text:
                                        push_content = begin_push_message_text

                                    push_content = (push_content.replace('[直播间名称]', record_name).
                                                    replace('[时间]', push_at))
                                    threading.Thread(
                                        target=push_message,
                                        args=(record_name, record_url, push_content.replace(r'\n', '\n')),
                                        daemon=True
                                    ).start()
                                start_pushed = True

                            if disable_record:
                                # 不录视频：开播提醒上面已经发过，弹幕照常抓
                                start_danmaku_only(record_name, record_url, platform, anchor_name,
                                                   port_info.get('title') or '')
                                time.sleep(push_check_seconds)
                                continue

                            # 要录视频了：先把「只录弹幕」的会话收掉，
                            # 免得同一个房间同时挂两条弹幕连接（视频模式这里是空操作）
                            stop_danmaku_only(record_url)
                            real_url = select_source_url(record_url, port_info)
                            full_path = f'{default_path}/{platform}'
                            if real_url:
                                now = datetime.datetime.today().strftime("%Y-%m-%d_%H-%M-%S")
                                live_title = port_info.get('title')
                                title_in_name = ''
                                if live_title:
                                    live_title = clean_name(live_title)
                                    title_in_name = live_title + '_' if filename_by_title else ''
                                # 目录规则和「只录弹幕」共用一份实现，别让两边跑偏
                                full_path = build_save_folder(platform, anchor_name, live_title or '', now)

                                if platform != '自定义录制直播':
                                    if enable_https_recording and real_url.startswith("http://"):
                                        real_url = real_url.replace("http://", "https://")

                                    http_record_list = ['shopee', "migu"]
                                    if platform in http_record_list:
                                        real_url = real_url.replace("https://", "http://")

                                user_agent = ("Mozilla/5.0 (Linux; Android 11; SAMSUNG SM-G973U) AppleWebKit/537.36 ("
                                              "KHTML, like Gecko) SamsungBrowser/14.2 Chrome/87.0.4280.141 Mobile "
                                              "Safari/537.36")
                                # B 站 CDN 校验 UA：移动端 UA 拉 web 直播流会被拒(403)，
                                # 必须用桌面浏览器 UA（配合 -headers 里的 Referer）
                                if platform == 'B站直播':
                                    user_agent = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                                                  '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36')

                                rw_timeout = "15000000"
                                analyzeduration = "20000000"
                                probesize = "10000000"
                                bufsize = "8000k"
                                max_muxing_queue_size = "1024"
                                for pt_host in overseas_platform_host:
                                    if pt_host in record_url:
                                        rw_timeout = "50000000"
                                        analyzeduration = "40000000"
                                        probesize = "20000000"
                                        bufsize = "15000k"
                                        max_muxing_queue_size = "2048"
                                        break

                                ffmpeg_command = [
                                    'ffmpeg', "-y",
                                    "-v", "verbose",
                                    "-rw_timeout", rw_timeout,
                                    "-loglevel", "error",
                                    "-hide_banner",
                                    "-user_agent", user_agent,
                                    "-protocol_whitelist", "rtmp,crypto,file,http,https,tcp,tls,udp,rtp,httpproxy",
                                    "-thread_queue_size", "1024",
                                    "-analyzeduration", analyzeduration,
                                    "-probesize", probesize,
                                    "-fflags", "+discardcorrupt",
                                    "-re", "-i", real_url,
                                    "-bufsize", bufsize,
                                    "-sn", "-dn",
                                    "-reconnect_delay_max", "60",
                                    "-reconnect_streamed", "-reconnect_at_eof",
                                    "-max_muxing_queue_size", max_muxing_queue_size,
                                    "-correct_ts_overflow", "1",
                                    "-avoid_negative_ts", "1"
                                ]

                                headers = get_record_headers(platform, record_url)
                                if headers:
                                    ffmpeg_command.insert(11, "-headers")
                                    ffmpeg_command.insert(12, headers)

                                if proxy_address:
                                    ffmpeg_command.insert(1, "-http_proxy")
                                    ffmpeg_command.insert(2, proxy_address)

                                recording.add(record_name)
                                start_record_time = datetime.datetime.now()
                                recording_time_list[record_name] = [start_record_time, record_quality_zh]
                                rec_info = f"\r{anchor_name} 准备开始录制视频: {full_path}"
                                if show_url:
                                    re_plat = ('WinkTV', 'PandaTV', 'ShowRoom', 'CHZZK', 'Youtube')
                                    if platform in re_plat:
                                        logger.info(
                                            f"{platform} | {anchor_name} | 直播源地址: {port_info.get('m3u8_url')}")
                                    else:
                                        logger.info(
                                            f"{platform} | {anchor_name} | 直播源地址: {real_url}")

                                only_flv_record = False
                                only_flv_platform_list = ['shopee', '花椒直播']
                                if platform in only_flv_platform_list:
                                    logger.debug(f"提示: {platform} 将强制使用FLV格式录制")
                                    only_flv_record = True

                                only_audio_record = False
                                only_audio_platform_list = ['猫耳FM直播', 'Look直播']
                                if platform in only_audio_platform_list:
                                    only_audio_record = True

                                record_save_type = normalize_save_type(video_save_type)
                                record_h265 = False

                                if is_flv_preferred_platform(record_url) and port_info.get('flv_url'):
                                    codec = utils.get_query_params(port_info['flv_url'], "codec")
                                    if codec and codec[0] == 'h265':
                                        if record_save_type == "MP4":
                                            # 抖音/TikTok 的 H265 流走 HLS 源，本来会被降级成 TS 再事后转封
                                            # 装；MP4 容器本身支持 H265（hev1），直接录成 MP4 更省事，
                                            # 也不会因为异常结束留下转不掉的 ts。
                                            logger.info("H265 流直接以 MP4 格式录制")
                                            record_h265 = True
                                        else:
                                            logger.warning("FLV is not supported for h265 codec, use TS format instead")
                                            record_save_type = "TS"

                                if only_audio_record or any(i in record_save_type for i in ['MP3', 'M4A']):
                                    try:
                                        now = time.strftime(SEGMENT_TIME_FMT, time.localtime())
                                        extension = "mp3" if "m4a" not in record_save_type.lower() else "m4a"
                                        if split_video_by_time:
                                            save_file_path = segment_template(
                                                full_path, anchor_name, title_in_name, extension)
                                            dm_base = f"{full_path}/{anchor_name}_{title_in_name}{now}.{extension}"
                                        else:
                                            save_file_path = (f"{full_path}/{anchor_name}_{title_in_name}{now}"
                                                              f".{extension}")

                                        if split_video_by_time:
                                            print(f'\r{anchor_name} 准备开始录制音频: {save_file_path}')

                                            if "MP3" in record_save_type:
                                                command = [
                                                    "-map", "0:a",
                                                    "-c:a", "libmp3lame",
                                                    "-ab", "320k",
                                                    "-f", "segment",
                                                    "-segment_time", split_time,
                                                    "-strftime", "1",
                                                    "-reset_timestamps", "1",
                                                    save_file_path,
                                                ]
                                            else:
                                                command = [
                                                    "-map", "0:a",
                                                    "-c:a", "aac",
                                                    "-bsf:a", "aac_adtstoasc",
                                                    "-ab", "320k",
                                                    "-f", "segment",
                                                    "-segment_time", split_time,
                                                    "-strftime", "1",
                                                    "-segment_format", 'mpegts',
                                                    "-reset_timestamps", "1",
                                                    save_file_path,
                                                ]

                                        else:
                                            if "MP3" in record_save_type:
                                                command = [
                                                    "-map", "0:a",
                                                    "-c:a", "libmp3lame",
                                                    "-ab", "320k",
                                                    save_file_path,
                                                ]

                                            else:
                                                command = [
                                                    "-map", "0:a",
                                                    "-c:a", "aac",
                                                    "-bsf:a", "aac_adtstoasc",
                                                    "-ab", "320k",
                                                    "-movflags", "+faststart",
                                                    save_file_path,
                                                ]

                                        ffmpeg_command.extend(command)
                                        comment_end = check_subprocess(
                                            record_name,
                                            record_url,
                                            ffmpeg_command,
                                            record_save_type,
                                            custom_script,
                                            danmaku_base=dm_base
                                        )
                                        if comment_end:
                                            return

                                    except subprocess.CalledProcessError as e:
                                        logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                        with max_request_lock:
                                            error_count += 1
                                            error_window.append(1)

                                if only_flv_record:
                                    logger.info(f"Use Direct Downloader to Download FLV Stream: {record_url}")
                                    filename = anchor_name + f'_{title_in_name}' + now + '.flv'
                                    save_file_path = f'{full_path}/{filename}'
                                    print(f'{rec_info}/{filename}')

                                    subs_file_path = save_file_path.rsplit('.', maxsplit=1)[0]
                                    subs_thread_name = f'subs_{Path(subs_file_path).name}'
                                    if create_time_file:
                                        create_var[subs_thread_name] = threading.Thread(
                                            target=generate_subtitles, args=(record_name, subs_file_path)
                                        )
                                        create_var[subs_thread_name].daemon = True
                                        create_var[subs_thread_name].start()

                                    try:
                                        flv_url = port_info.get('flv_url')
                                        if flv_url:
                                            recording.add(record_name)
                                            start_record_time = datetime.datetime.now()
                                            recording_time_list[record_name] = [start_record_time, record_quality_zh]

                                            download_success = direct_download_stream(
                                                flv_url, save_file_path, record_name, record_url, platform
                                            )

                                            if download_success:
                                                record_finished = True
                                                print(
                                                    f"\n{anchor_name} {time.strftime('%Y-%m-%d %H:%M:%S')} 直播录制完成\n")

                                            recording.discard(record_name)
                                        else:
                                            logger.debug("未找到FLV直播流，跳过录制")
                                    except Exception as e:
                                        clear_record_info(record_name, record_url)
                                        color_obj.print_colored(
                                            f"\n{anchor_name} {time.strftime('%Y-%m-%d %H:%M:%S')} 直播录制出错,请检查网络\n",
                                            color_obj.RED)
                                        logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                        with max_request_lock:
                                            error_count += 1
                                            error_window.append(1)

                                elif record_save_type == "FLV":
                                    filename = anchor_name + f'_{title_in_name}' + now + ".flv"
                                    print(f'{rec_info}/{filename}')
                                    save_file_path = full_path + '/' + filename

                                    try:
                                        if split_video_by_time:
                                            now = time.strftime(SEGMENT_TIME_FMT, time.localtime())
                                            save_file_path = segment_template(
                                                full_path, anchor_name, title_in_name, 'flv')
                                            dm_base = f"{full_path}/{anchor_name}_{title_in_name}{now}.flv"
                                            command = [
                                                "-map", "0",
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-bsf:a", "aac_adtstoasc",
                                                "-f", "segment",
                                                "-segment_time", split_time,
                                                "-strftime", "1",
                                                "-segment_format", "flv",
                                                "-reset_timestamps", "1",
                                                save_file_path
                                            ]

                                        else:
                                            command = [
                                                "-map", "0",
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-bsf:a", "aac_adtstoasc",
                                                "-f", "flv",
                                                "{path}".format(path=save_file_path),
                                            ]
                                        ffmpeg_command.extend(command)

                                        comment_end = check_subprocess(
                                            record_name,
                                            record_url,
                                            ffmpeg_command,
                                            record_save_type,
                                            custom_script,
                                            danmaku_base=dm_base
                                        )
                                        if comment_end:
                                            return

                                    except subprocess.CalledProcessError as e:
                                        logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                        with max_request_lock:
                                            error_count += 1
                                            error_window.append(1)

                                    try:
                                        if converts_to_mp4:
                                            seg_file_path = f"{full_path}/{anchor_name}_{title_in_name}%03d.mp4"
                                            if split_video_by_time:
                                                segment_video(
                                                    save_file_path, seg_file_path,
                                                    segment_format='mp4', segment_time=split_time,
                                                    is_original_delete=delete_origin_file,
                                                    start_time=now,
                                                )
                                            else:
                                                _start_conversion(save_file_path, delete_origin_file)

                                        else:
                                            seg_file_path = f"{full_path}/{anchor_name}_{title_in_name}%03d.flv"
                                            if split_video_by_time:
                                                segment_video(
                                                    save_file_path, seg_file_path,
                                                    segment_format='flv', segment_time=split_time,
                                                    is_original_delete=delete_origin_file,
                                                    start_time=now,
                                                )
                                    except Exception as e:
                                        logger.error(f"转码失败: {e} ")

                                elif record_save_type == "MKV":
                                    filename = anchor_name + f'_{title_in_name}' + now + ".mkv"
                                    print(f'{rec_info}/{filename}')
                                    save_file_path = full_path + '/' + filename

                                    try:
                                        if split_video_by_time:
                                            now = time.strftime(SEGMENT_TIME_FMT, time.localtime())
                                            save_file_path = segment_template(
                                                full_path, anchor_name, title_in_name, 'mkv')
                                            dm_base = f"{full_path}/{anchor_name}_{title_in_name}{now}.mkv"
                                            command = [
                                                "-flags", "global_header",
                                                "-c:v", "copy",
                                                "-c:a", "aac",
                                                "-map", "0",
                                                "-f", "segment",
                                                "-segment_time", split_time,
                                                "-strftime", "1",
                                                "-segment_format", "matroska",
                                                "-reset_timestamps", "1",
                                                save_file_path,
                                            ]

                                        else:
                                            command = [
                                                "-flags", "global_header",
                                                "-map", "0",
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-f", "matroska",
                                                "{path}".format(path=save_file_path),
                                            ]
                                        ffmpeg_command.extend(command)

                                        comment_end = check_subprocess(
                                            record_name,
                                            record_url,
                                            ffmpeg_command,
                                            record_save_type,
                                            custom_script,
                                            danmaku_base=dm_base
                                        )
                                        if comment_end:
                                            return

                                    except subprocess.CalledProcessError as e:
                                        logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                        with max_request_lock:
                                            error_count += 1
                                            error_window.append(1)

                                elif record_save_type == "MP4":
                                    filename = anchor_name + f'_{title_in_name}' + now + ".mp4"
                                    print(f'{rec_info}/{filename}')
                                    save_file_path = full_path + '/' + filename

                                    try:
                                        if split_video_by_time:
                                            now = time.strftime(SEGMENT_TIME_FMT, time.localtime())
                                            save_file_path = segment_template(
                                                full_path, anchor_name, title_in_name, 'mp4')
                                            dm_base = f"{full_path}/{anchor_name}_{title_in_name}{now}.mp4"
                                            command = [
                                                "-c:v", "copy",
                                                "-c:a", "aac",
                                                "-map", "0",
                                                "-f", "segment",
                                                "-segment_time", split_time,
                                                "-strftime", "1",
                                                "-segment_format", "mp4",
                                                "-reset_timestamps", "1",
                                                "-movflags", "+frag_keyframe+empty_moov",
                                            ]
                                            if record_h265:
                                                # Apple 生态只认 hvc1 标签，ffmpeg 默认写 hev1
                                                command += ["-tag:v", "hvc1"]
                                            command.append(save_file_path)

                                        else:
                                            command = [
                                                "-map", "0",
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-f", "mp4",
                                            ]
                                            if record_h265:
                                                command += ["-tag:v", "hvc1"]
                                            command.append(save_file_path)

                                        ffmpeg_command.extend(command)
                                        comment_end = check_subprocess(
                                            record_name,
                                            record_url,
                                            ffmpeg_command,
                                            record_save_type,
                                            custom_script,
                                            danmaku_base=dm_base
                                        )
                                        if comment_end:
                                            return

                                    except subprocess.CalledProcessError as e:
                                        logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                        with max_request_lock:
                                            error_count += 1
                                            error_window.append(1)

                                else:
                                    if split_video_by_time:
                                        now = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime())
                                        filename = anchor_name + f'_{title_in_name}' + now + ".ts"
                                        print(f'{rec_info}/{filename}')

                                        try:
                                            save_file_path = segment_template(
                                                full_path, anchor_name, title_in_name, 'ts')
                                            dm_base = f"{full_path}/{anchor_name}_{title_in_name}{now}.ts"
                                            command = [
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-map", "0",
                                                "-f", "segment",
                                                "-segment_time", split_time,
                                                "-strftime", "1",
                                                "-segment_format", 'mpegts',
                                                "-reset_timestamps", "1",
                                                save_file_path,
                                            ]

                                            ffmpeg_command.extend(command)
                                            comment_end = check_subprocess(
                                                record_name,
                                                record_url,
                                                ffmpeg_command,
                                                record_save_type,
                                                custom_script,
                                                danmaku_base=dm_base
                                            )
                                            if comment_end:
                                                return

                                        except subprocess.CalledProcessError as e:
                                            logger.error(
                                                f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                            with max_request_lock:
                                                error_count += 1
                                                error_window.append(1)

                                    else:
                                        filename = anchor_name + f'_{title_in_name}' + now + ".ts"
                                        print(f'{rec_info}/{filename}')
                                        save_file_path = full_path + '/' + filename

                                        try:
                                            command = [
                                                "-c:v", "copy",
                                                "-c:a", "copy",
                                                "-map", "0",
                                                "-f", "mpegts",
                                                save_file_path,
                                            ]

                                            ffmpeg_command.extend(command)
                                            comment_end = check_subprocess(
                                                record_name,
                                                record_url,
                                                ffmpeg_command,
                                                record_save_type,
                                                custom_script,
                                                danmaku_base=dm_base
                                            )
                                            if comment_end:
                                                return

                                        except subprocess.CalledProcessError as e:
                                            logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                                            with max_request_lock:
                                                error_count += 1
                                                error_window.append(1)

                                count_time = time.time()

                except Exception as e:
                    logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
                    with max_request_lock:
                        error_count += 1
                        error_window.append(1)

                num = random.randint(-5, 5) + delay_default
                if num < 0:
                    num = 0
                x = num

                # 刚卡死过：别等满一个循环周期，10 秒后就重新取流接着录
                if record_url in stream_stalled:
                    stream_stalled.discard(record_url)
                    x = 10
                    logger.info(f'{anchor_name} 上一段因直播流卡住中断，10 秒后重新取流')

                if error_count > 20:
                    x = x + 60
                    color_obj.print_colored("\r瞬时错误太多,延迟加60秒", color_obj.YELLOW)

                # 这里是.如果录制结束后,循环时间会暂时变成30s后检测一遍. 这样一定程度上防止主播卡顿造成少录
                # 当30秒过后检测一遍后. 会回归正常设置的循环秒数
                if record_finished:
                    count_time_end = time.time() - count_time
                    if count_time_end < 60:
                        x = 30
                    record_finished = False

                else:
                    x = num

                # 这里是正常循环
                # B 站额外插一层轻量探活：等待期间每「B站快速检测间隔」秒问一次 room_init，
                # 一旦开播就立刻结束等待、马上去做完整检测（取流地址、起 ffmpeg），
                # 不必等满整个轮询间隔。完整检测的频率不变，不会因此被风控。
                probe_countdown = bili_fast_interval if (bili_fast_check and platform == 'B站直播') else 0
                while x:
                    x = x - 1
                    if loop_time:
                        if NO_CLEAR:
                            # 容器模式：几十个线程每秒各打一条 \r 进度会把 20MB 日志几小时刷满，
                            # 改成每分钟（倒计时跨 60 的整数倍）报一条
                            if x % 60 == 0:
                                print(f'{anchor_name}循环等待{x}秒', flush=True)
                        else:
                            print(f'\r{anchor_name}循环等待{x}秒 ', end="")
                    time.sleep(1)
                    if probe_countdown > 0:
                        probe_countdown -= 1
                        if probe_countdown == 0:
                            probe_countdown = bili_fast_interval
                            if bili_quick_live(record_url):
                                logger.info(f'{anchor_name} 探到已开播，提前结束等待并开始检测')
                                x = 0
                                break
                if loop_time and not NO_CLEAR:
                    print('\r检测直播间中...', end="")
        except Exception as e:
            logger.error(f"错误信息: {e} 发生错误的行数: {e.__traceback__.tb_lineno}")
            with max_request_lock:
                error_count += 1
                error_window.append(1)
            time.sleep(2)


def backup_file(file_path: str, backup_dir_path: str, limit_counts: int = 6) -> None:
    try:
        if not os.path.exists(backup_dir_path):
            os.makedirs(backup_dir_path)

        timestamp = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
        backup_file_name = os.path.basename(file_path) + '_' + timestamp
        backup_file_path = os.path.join(backup_dir_path, backup_file_name).replace("\\", "/")
        shutil.copy2(file_path, backup_file_path)

        files = os.listdir(backup_dir_path)
        _files = [f for f in files if f.startswith(os.path.basename(file_path))]
        _files.sort(key=lambda x: os.path.getmtime(os.path.join(backup_dir_path, x)))

        while len(_files) > limit_counts:
            oldest_file = _files[0]
            os.remove(os.path.join(backup_dir_path, oldest_file))
            _files = _files[1:]

    except Exception as e:
        logger.error(f'\r备份配置文件 {file_path} 失败：{str(e)}')


def backup_file_start() -> None:
    config_md5 = ''
    url_config_md5 = ''

    while True:
        try:
            if os.path.exists(config_file):
                new_config_md5 = utils.check_md5(config_file)
                if new_config_md5 != config_md5:
                    backup_file(config_file, backup_dir)
                    config_md5 = new_config_md5

            if os.path.exists(url_config_file):
                new_url_config_md5 = utils.check_md5(url_config_file)
                if new_url_config_md5 != url_config_md5:
                    backup_file(url_config_file, backup_dir)
                    url_config_md5 = new_url_config_md5
            time.sleep(600)
        except Exception as e:
            logger.error(f"备份配置文件失败, 错误信息: {e}")


def check_ffmpeg_existence() -> bool:
    try:
        result = subprocess.run(['ffmpeg', '-version'], check=True, capture_output=True, text=True)
        if result.returncode == 0:
            lines = result.stdout.splitlines()
            version_line = lines[0]
            built_line = lines[1]
            print(version_line)
            print(built_line)
    except subprocess.CalledProcessError as e:
        logger.error(e)
    except FileNotFoundError:
        pass
    finally:
        if check_ffmpeg():
            time.sleep(1)
            return True
    return False


# --------------------------初始化程序-------------------------------------
print("-----------------------------------------------------")
print("|                DouyinLiveRecorder                 |")
print("-----------------------------------------------------")

print(f"版本号: {version}")
print("GitHub: https://github.com/ihmily/DouyinLiveRecorder")
print(f'支持平台: {platforms}')
print('.....................................................')
if not check_ffmpeg_existence():
    logger.error("缺少ffmpeg无法进行录制，程序退出")
    sys.exit(1)
os.makedirs(os.path.dirname(config_file), exist_ok=True)
t3 = threading.Thread(target=backup_file_start, args=(), daemon=True)
t3.start()
utils.remove_duplicate_lines(url_config_file)


_config_write_lock = threading.Lock()


def save_config_value_in_place(section: str, option: str, value: str) -> None:
    """把缺失的配置项按键原位补进 config.ini。

    这里绝对不能用 configparser.write()：
      1. 它会把整个文件重排，注释、空行、原有顺序全部丢失；
      2. 它的 optionxform 默认把键名转小写，「是否录制B站弹幕」会变成
         「是否录制b站弹幕」，WebUI 那边按原名去找就找不到，界面上会多出一条
         认不出来的配置项（大写键由 WebUI 再补一次，于是同一项出现两条）。
    所以按行编辑：命中同名键（忽略大小写）就改值，否则插到该节末尾。
    """
    with _config_write_lock:
        try:
            with open(config_file, 'r', encoding=text_encoding, newline='') as f:
                raw = f.read()
        except OSError:
            raw = ''
        nl = '\r\n' if '\r\n' in raw else '\n'
        lines = raw.split(nl)
        if lines and lines[-1] == '':
            lines.pop()

        header = f'[{section}]'
        start = next((i for i, line in enumerate(lines) if line.strip() == header), None)
        entry = f'{option} = {value}'

        if start is None:
            if lines and lines[-1].strip():
                lines.append('')
            lines.extend([header, entry])
        else:
            end = len(lines)
            for j in range(start + 1, len(lines)):
                if lines[j].lstrip().startswith('['):
                    end = j
                    break
            hit = None
            for j in range(start + 1, end):
                body = lines[j].strip()
                if not body or body.startswith('#') or '=' not in body:
                    continue
                if body.split('=', 1)[0].strip().casefold() == option.casefold():
                    hit = j
                    break
            if hit is not None:
                lines[hit] = entry
            else:
                at = end
                while at - 1 > start and not lines[at - 1].strip():
                    at -= 1
                lines.insert(at, entry)

        try:
            with open(config_file, 'w', encoding=text_encoding, newline='') as f:
                f.write(nl.join(lines) + nl)
        except OSError as err:
            logger.error(f'写入配置项失败: {err}')


def read_max_lines_setting(config_parser: configparser.RawConfigParser) -> int:
    """弹幕字幕同屏行数。

    老版本这个键叫 `弹幕字幕同屏行数(0=自动)`——键名里带等号，configparser 会从
    第一个等号切开：键成 `弹幕字幕同屏行数(0`、值成 `自动) = 5`，所以按原名永远读
    不到（一直落到默认值 0）。现在键名去掉了等号，老配置也兼容着读。
    """
    for option in ('弹幕字幕同屏行数', '弹幕字幕同屏行数(0'):
        try:
            raw = config_parser.get('录制设置', option)
        except (configparser.NoSectionError, configparser.NoOptionError):
            continue
        match = re.search(r'(\d+)\s*$', str(raw))
        if match:
            return int(match.group(1))
    return 0


SAVE_TYPE_VALUES = ("FLV", "MKV", "TS", "MP4", "MP3音频", "M4A音频", "MP3", "M4A")


def normalize_save_type(value) -> str:
    """把配置里的保存格式统一成录制分支用的写法。

    配置写的是小写 `mp4`，而各处分支比较的是 `"MP4"`；之前是在外层循环读配置后
    隔了一段才 .upper()，另一个线程在中间读到的是未规范化的 `mp4`——结果既不进
    `record_save_type == "MP4"` 分支、又不满足 `save_type == "TS"` 的转封装条件，
    直接掉进 TS 兜底分支并留下转不掉的 .ts。现在读到就规范化。
    """
    v = str(value or '').strip().upper()
    return v if v in SAVE_TYPE_VALUES else "TS"


def read_config_value(config_parser: configparser.RawConfigParser, section: str, option: str, default_value: Any) \
        -> Any:
    """从本轮配置快照里读一个键。

    文件只在每轮开头读一次（见 _load_config_snapshot），不要在这里再
    config_parser.read()：几十个个键每个都读一次文件，既慢又会在录制线程
    面前形成“读到一半”的竞态窗口。
    """
    try:
        if '录制设置' not in config_parser.sections():
            config_parser.add_section('录制设置')
        if '推送配置' not in config_parser.sections():
            config_parser.add_section('推送配置')
        if 'Cookie' not in config_parser.sections():
            config_parser.add_section('Cookie')
        if 'Authorization' not in config_parser.sections():
            config_parser.add_section('Authorization')
        if '账号密码' not in config_parser.sections():
            config_parser.add_section('账号密码')
        return config_parser.get(section, option)
    except (configparser.NoSectionError, configparser.NoOptionError):
        save_config_value_in_place(section, option, str(default_value))
        return default_value


options = {"是": True, "否": False}
# strict=False：同一节里出现重复键（历史上 configparser 重写导致的大小写变体、
# 或用户手改）时不再直接抛 DuplicateOptionError 崩掉整个录制进程
def _load_config_snapshot() -> configparser.RawConfigParser:
    """读一次 config.ini，形成这一轮使用的配置快照。

    每轮都新建解析器：键被删掉时不会残留旧值；read_config_value 只读快照，
    不再逐键重复读文件。
    """
    parser = configparser.RawConfigParser(strict=False)
    parser.read(config_file, encoding=text_encoding)
    return parser


config = _load_config_snapshot()
language = read_config_value(config, '录制设置', 'language(zh_cn/en)', "zh_cn")
skip_proxy_check = options.get(read_config_value(config, '录制设置', '是否跳过代理检测(是/否)', "否"), False)
if language and 'en' not in language.lower():
    from i18n import translated_print

    builtins.print = translated_print

try:
    if skip_proxy_check:
        global_proxy = True
    else:
        print('系统代理检测中，请耐心等待...')
        response_g = urllib.request.urlopen("https://www.google.com/", timeout=15)
        global_proxy = True
        print('\r全局/规则网络代理已开启√')
        pd = ProxyDetector()
        if pd.is_proxy_enabled():
            proxy_info = pd.get_proxy_info()
            print("System Proxy: http://{}:{}".format(proxy_info.ip, proxy_info.port))
except HTTPError as err:
    print(f"HTTP error occurred: {err.code} - {err.reason}")
except URLError:
    color_obj.print_colored("INFO：未检测到全局/规则网络代理，请检查代理配置（若无需录制海外直播请忽略此条提示）",
                            color_obj.YELLOW)
except Exception as err:
    print("An unexpected error occurred:", err)

while True:
    try:
        if not os.path.isfile(config_file):
            with open(config_file, 'w', encoding=text_encoding) as file:
                pass
        config = _load_config_snapshot()

        ini_URL_content = ''
        if os.path.isfile(url_config_file):
            with open(url_config_file, 'r', encoding=text_encoding) as file:
                ini_URL_content = file.read().strip()

        if not ini_URL_content.strip():
            if NONINTERACTIVE:
                # 容器里没有可交互终端：不要卡在 input()，等 WebUI 添加主播即可
                time.sleep(1)
            else:
                input_url = input('请输入要录制的主播直播间网址（尽量使用PC网页端的直播间地址）:\n')
                with open(url_config_file, 'w', encoding=text_encoding) as file:
                    file.write(input_url)
    except OSError as err:
        logger.error(f"发生 I/O 错误: {err}")

    video_save_path = read_config_value(config, '录制设置', '直播保存路径(不填则默认)', "")
    folder_by_author = options.get(read_config_value(config, '录制设置', '保存文件夹是否以作者区分', "是"), False)
    folder_by_time = options.get(read_config_value(config, '录制设置', '保存文件夹是否以时间区分', "否"), False)
    folder_by_title = options.get(read_config_value(config, '录制设置', '保存文件夹是否以标题区分', "否"), False)
    filename_by_title = options.get(read_config_value(config, '录制设置', '保存文件名是否包含标题', "否"), False)
    clean_emoji = options.get(read_config_value(config, '录制设置', '是否去除名称中的表情符号', "是"), True)
    video_save_type = normalize_save_type(read_config_value(config, '录制设置', '视频保存格式ts|mkv|flv|mp4|mp3音频|m4a音频', "ts"))
    video_record_quality = read_config_value(config, '录制设置', '原画|超清|高清|标清|流畅', "原画")
    use_proxy = options.get(read_config_value(config, '录制设置', '是否使用代理ip(是/否)', "是"), False)
    proxy_addr_bak = read_config_value(config, '录制设置', '代理地址', "")
    proxy_addr = None if not use_proxy else proxy_addr_bak
    max_request = int(read_config_value(config, '录制设置', '同一时间访问网络的线程数', 3))
    semaphore = threading.Semaphore(max_request)
    delay_default = int(read_config_value(config, '录制设置', '循环时间(秒)', 120))
    local_delay_default = int(read_config_value(config, '录制设置', '排队读取网址时间(秒)', 0))
    loop_time = options.get(read_config_value(config, '录制设置', '是否显示循环秒数', "否"), False)
    show_url = options.get(read_config_value(config, '录制设置', '是否显示直播源地址', "否"), False)
    split_video_by_time = options.get(read_config_value(config, '录制设置', '分段录制是否开启', "否"), False)
    enable_https_recording = options.get(read_config_value(config, '录制设置', '是否强制启用https录制', "否"), False)
    disk_space_limit = float(read_config_value(config, '录制设置', '录制空间剩余阈值(gb)', 1.0))
    split_time = str(read_config_value(config, '录制设置', '视频分段时间(秒)', 1800))
    converts_to_mp4 = options.get(read_config_value(config, '录制设置', '录制完成后自动转为mp4格式', "否"), False)
    converts_to_h264 = options.get(read_config_value(config, '录制设置', 'mp4格式重新编码为h264', "否"), False)
    delete_origin_file = options.get(read_config_value(config, '录制设置', '追加格式后删除原文件', "否"), False)
    create_time_file = options.get(read_config_value(config, '录制设置', '生成时间字幕文件', "否"), False)
    danmaku_enabled = options.get(read_config_value(config, '录制设置', '是否录制弹幕(是/否)', "否"), False)
    danmaku_formats = read_config_value(config, '录制设置', '弹幕保存格式(逗号分隔)', "xml,ass")
    bili_danmaku_enabled = options.get(read_config_value(config, '录制设置', '是否录制B站弹幕(是/否)', "否"), False)
    bili_fast_check = options.get(read_config_value(config, '录制设置', 'B站开播快速检测(是/否)', "是"), True)
    try:
        bili_fast_interval = int(read_config_value(config, '录制设置', 'B站快速检测间隔(秒)', 45))
    except (TypeError, ValueError):
        bili_fast_interval = 45
    bili_fast_interval = max(15, min(300, bili_fast_interval))

    # 字幕排版：不透明度按 0-255 给人看，落盘要的是相反语义的 alpha
    try:
        subtitle_font_size = max(12, int(read_config_value(config, '录制设置', '弹幕字幕字号', 42)))
    except (TypeError, ValueError):
        subtitle_font_size = 42
    try:
        _opacity = int(read_config_value(config, '录制设置', '弹幕字幕不透明度(0-255)', 180))
    except (TypeError, ValueError):
        _opacity = 180
    subtitle_alpha = 255 - max(0, min(255, _opacity))
    try:
        subtitle_outline = max(0, int(read_config_value(config, '录制设置', '弹幕字幕描边宽度', 0)))
    except (TypeError, ValueError):
        subtitle_outline = 0
    try:
        subtitle_shadow = max(0, int(read_config_value(config, '录制设置', '弹幕字幕阴影大小', 1)))
    except (TypeError, ValueError):
        subtitle_shadow = 1
    try:
        subtitle_scroll_duration = max(1.0, float(read_config_value(
            config, '录制设置', '滚动弹幕通过时间(秒)', 12)))
    except (TypeError, ValueError):
        subtitle_scroll_duration = 12.0
    try:
        subtitle_fixed_duration = max(1.0, float(read_config_value(
            config, '录制设置', '固定弹幕停留时间(秒)', 5)))
    except (TypeError, ValueError):
        subtitle_fixed_duration = 5.0
    try:
        subtitle_max_lines = max(0, read_max_lines_setting(config))
    except (TypeError, ValueError):
        subtitle_max_lines = 0
    subtitle_mode = '固定' if str(read_config_value(
        config, '录制设置', '弹幕字幕显示方式(滚动/固定)', '滚动')).strip().startswith('固定') else '滚动'
    privilege_layout = str(read_config_value(
        config, '录制设置', '礼物弹幕显示方式(左下角/滚动/关闭)', '左下角')).strip() or '左下角'
    try:
        privilege_max = max(0, int(read_config_value(config, '录制设置', '礼物弹幕最多条数', 0)))
    except (TypeError, ValueError):
        privilege_max = 0
    try:
        privilege_cap = max(0.0, float(read_config_value(config, '录制设置', '礼物弹幕最长停留(秒)', 0)))
    except (TypeError, ValueError):
        privilege_cap = 0.0
    try:
        msg_duration = max(0.0, float(read_config_value(config, '录制设置', '礼物消息框统一停留(秒)', 0)))
    except (TypeError, ValueError):
        msg_duration = 0.0
    msg_source = ('time' if str(read_config_value(
        config, '录制设置', '礼物消息框时长来源(按金额/自带)', '按金额')).strip().startswith(('自带', 'time', '消息'))
        else 'price')
    subtitle_show_user = str(read_config_value(
        config, '录制设置', '弹幕字幕显示用户名(是/否)', '是')).strip() != '否'
    douyin_anon_probe = str(read_config_value(
        config, '录制设置', '抖音匿名探活(是/否)', '是')).strip() != '否'
    try:
        stream_stall_timeout = max(0, int(read_config_value(config, '录制设置', '直播流卡死超时(秒)', 90)))
    except (TypeError, ValueError):
        stream_stall_timeout = 90
    is_run_script = options.get(read_config_value(config, '录制设置', '是否录制完成后执行自定义脚本', "否"), False)
    custom_script = read_config_value(config, '录制设置', '自定义脚本执行命令', "") if is_run_script else None
    enable_proxy_platform = read_config_value(
        config, '录制设置', '使用代理录制的平台(逗号分隔)',
        'tiktok, soop, pandalive, winktv, flextv, popkontv, twitch, liveme, showroom, chzzk, shopee, shp, youtu, faceit'
    )
    enable_proxy_platform_list = enable_proxy_platform.replace('，', ',').split(',') if enable_proxy_platform else None
    extra_enable_proxy = read_config_value(config, '录制设置', '额外使用代理录制的平台(逗号分隔)', '')
    extra_enable_proxy_platform_list = extra_enable_proxy.replace('，', ',').split(',') if extra_enable_proxy else None
    live_status_push = read_config_value(config, '推送配置', '直播状态推送渠道', "")
    dingtalk_api_url = read_config_value(config, '推送配置', '钉钉推送接口链接', "")
    xizhi_api_url = read_config_value(config, '推送配置', '微信推送接口链接', "")
    bark_msg_api = read_config_value(config, '推送配置', 'bark推送接口链接', "")
    bark_msg_level = read_config_value(config, '推送配置', 'bark推送中断级别', "active")
    bark_msg_ring = read_config_value(config, '推送配置', 'bark推送铃声', "bell")
    dingtalk_phone_num = read_config_value(config, '推送配置', '钉钉通知@对象(填手机号)', "")
    dingtalk_is_atall = options.get(read_config_value(config, '推送配置', '钉钉通知@全体(是/否)', "否"), False)
    tg_token = read_config_value(config, '推送配置', 'tgapi令牌', "")
    tg_chat_id = read_config_value(config, '推送配置', 'tg聊天id(个人或者群组id)', "")
    email_host = read_config_value(config, '推送配置', 'SMTP邮件服务器', "")
    open_smtp_ssl = options.get(read_config_value(config, '推送配置', '是否使用SMTP服务SSL加密(是/否)', "是"), True)
    smtp_port = read_config_value(config, '推送配置', 'SMTP邮件服务器端口', "")
    login_email = read_config_value(config, '推送配置', '邮箱登录账号', "")
    email_password = read_config_value(config, '推送配置', '发件人密码(授权码)', "")
    sender_email = read_config_value(config, '推送配置', '发件人邮箱', "")
    sender_name = read_config_value(config, '推送配置', '发件人显示昵称', "")
    to_email = read_config_value(config, '推送配置', '收件人邮箱', "")
    ntfy_api = read_config_value(config, '推送配置', 'ntfy推送地址', "")
    ntfy_tags = read_config_value(config, '推送配置', 'ntfy推送标签', "tada")
    ntfy_email = read_config_value(config, '推送配置', 'ntfy推送邮箱', "")
    pushplus_token = read_config_value(config, '推送配置', 'pushplus推送token', "")
    push_message_title = read_config_value(config, '推送配置', '自定义推送标题', "直播间状态更新通知")
    begin_push_message_text = read_config_value(config, '推送配置', '自定义开播推送内容', "")
    over_push_message_text = read_config_value(config, '推送配置', '自定义关播推送内容', "")
    disable_record = options.get(read_config_value(config, '推送配置', '只推送通知不录制(是/否)', "否"), False)
    push_check_seconds = int(read_config_value(config, '推送配置', '直播推送检测频率(秒)', 1800))
    begin_show_push = options.get(read_config_value(config, '推送配置', '开播推送开启(是/否)', "是"), True)
    over_show_push = options.get(read_config_value(config, '推送配置', '关播推送开启(是/否)', "否"), False)
    sooplive_username = read_config_value(config, '账号密码', 'sooplive账号', '')
    sooplive_password = read_config_value(config, '账号密码', 'sooplive密码', '')
    flextv_username = read_config_value(config, '账号密码', 'flextv账号', '')
    flextv_password = read_config_value(config, '账号密码', 'flextv密码', '')
    popkontv_username = read_config_value(config, '账号密码', 'popkontv账号', '')
    popkontv_partner_code = read_config_value(config, '账号密码', 'partner_code', 'P-00001')
    popkontv_password = read_config_value(config, '账号密码', 'popkontv密码', '')
    twitcasting_account_type = read_config_value(config, '账号密码', 'twitcasting账号类型', 'normal')
    twitcasting_username = read_config_value(config, '账号密码', 'twitcasting账号', '')
    twitcasting_password = read_config_value(config, '账号密码', 'twitcasting密码', '')
    popkontv_access_token = read_config_value(config, 'Authorization', 'popkontv_token', '')
    dy_cookie = read_config_value(config, 'Cookie', '抖音cookie', '')
    ks_cookie = read_config_value(config, 'Cookie', '快手cookie', '')
    tiktok_cookie = read_config_value(config, 'Cookie', 'tiktok_cookie', '')
    hy_cookie = read_config_value(config, 'Cookie', '虎牙cookie', '')
    douyu_cookie = read_config_value(config, 'Cookie', '斗鱼cookie', '')
    yy_cookie = read_config_value(config, 'Cookie', 'yy_cookie', '')
    bili_cookie = read_config_value(config, 'Cookie', 'B站cookie', '')
    xhs_cookie = read_config_value(config, 'Cookie', '小红书cookie', '')
    bigo_cookie = read_config_value(config, 'Cookie', 'bigo_cookie', '')
    blued_cookie = read_config_value(config, 'Cookie', 'blued_cookie', '')
    sooplive_cookie = read_config_value(config, 'Cookie', 'sooplive_cookie', '')
    netease_cookie = read_config_value(config, 'Cookie', 'netease_cookie', '')
    qiandurebo_cookie = read_config_value(config, 'Cookie', '千度热播_cookie', '')
    pandatv_cookie = read_config_value(config, 'Cookie', 'pandatv_cookie', '')
    maoerfm_cookie = read_config_value(config, 'Cookie', '猫耳fm_cookie', '')
    winktv_cookie = read_config_value(config, 'Cookie', 'winktv_cookie', '')
    flextv_cookie = read_config_value(config, 'Cookie', 'flextv_cookie', '')
    look_cookie = read_config_value(config, 'Cookie', 'look_cookie', '')
    twitcasting_cookie = read_config_value(config, 'Cookie', 'twitcasting_cookie', '')
    baidu_cookie = read_config_value(config, 'Cookie', 'baidu_cookie', '')
    weibo_cookie = read_config_value(config, 'Cookie', 'weibo_cookie', '')
    kugou_cookie = read_config_value(config, 'Cookie', 'kugou_cookie', '')
    twitch_cookie = read_config_value(config, 'Cookie', 'twitch_cookie', '')
    liveme_cookie = read_config_value(config, 'Cookie', 'liveme_cookie', '')
    huajiao_cookie = read_config_value(config, 'Cookie', 'huajiao_cookie', '')
    liuxing_cookie = read_config_value(config, 'Cookie', 'liuxing_cookie', '')
    showroom_cookie = read_config_value(config, 'Cookie', 'showroom_cookie', '')
    acfun_cookie = read_config_value(config, 'Cookie', 'acfun_cookie', '')
    changliao_cookie = read_config_value(config, 'Cookie', 'changliao_cookie', '')
    yinbo_cookie = read_config_value(config, 'Cookie', 'yinbo_cookie', '')
    yingke_cookie = read_config_value(config, 'Cookie', 'yingke_cookie', '')
    zhihu_cookie = read_config_value(config, 'Cookie', 'zhihu_cookie', '')
    chzzk_cookie = read_config_value(config, 'Cookie', 'chzzk_cookie', '')
    haixiu_cookie = read_config_value(config, 'Cookie', 'haixiu_cookie', '')
    vvxqiu_cookie = read_config_value(config, 'Cookie', 'vvxqiu_cookie', '')
    yiqilive_cookie = read_config_value(config, 'Cookie', '17live_cookie', '')
    langlive_cookie = read_config_value(config, 'Cookie', 'langlive_cookie', '')
    pplive_cookie = read_config_value(config, 'Cookie', 'pplive_cookie', '')
    six_room_cookie = read_config_value(config, 'Cookie', '6room_cookie', '')
    lehaitv_cookie = read_config_value(config, 'Cookie', 'lehaitv_cookie', '')
    huamao_cookie = read_config_value(config, 'Cookie', 'huamao_cookie', '')
    shopee_cookie = read_config_value(config, 'Cookie', 'shopee_cookie', '')
    youtube_cookie = read_config_value(config, 'Cookie', 'youtube_cookie', '')
    taobao_cookie = read_config_value(config, 'Cookie', 'taobao_cookie', '')
    jd_cookie = read_config_value(config, 'Cookie', 'jd_cookie', '')
    faceit_cookie = read_config_value(config, 'Cookie', 'faceit_cookie', '')
    migu_cookie = read_config_value(config, 'Cookie', 'migu_cookie', '')
    lianjie_cookie = read_config_value(config, 'Cookie', 'lianjie_cookie', '')
    laixiu_cookie = read_config_value(config, 'Cookie', 'laixiu_cookie', '')
    picarto_cookie = read_config_value(config, 'Cookie', 'picarto_cookie', '')

    video_save_type = normalize_save_type(video_save_type)

    check_path = video_save_path or default_path
    if utils.check_disk_capacity(check_path, show=first_run) < disk_space_limit:
        exit_recording = True
        if not recording:
            logger.warning(f"Disk space remaining is below {disk_space_limit} GB. "
                           f"Exiting program due to the disk space limit being reached.")
            sys.exit(-1)


    def contains_url(string: str) -> bool:
        pattern = r"(https?://)?(www\.)?[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+(:\d+)?(/.*)?"
        return re.search(pattern, string) is not None


    try:
        url_comments, line_list, url_line_list = [[] for _ in range(3)]
        with (open(url_config_file, "r", encoding=text_encoding, errors='ignore') as file):
            for origin_line in file:
                if origin_line in line_list:
                    delete_line(url_config_file, origin_line)
                line_list.append(origin_line)
                line = origin_line.strip()
                if len(line) < 18:
                    continue

                line_spilt = line.split('主播: ')
                if len(line_spilt) > 2:
                    line = update_file(url_config_file, line, f'{line_spilt[0]}主播: {line_spilt[-1]}')

                is_comment_line = line.startswith("#")
                if is_comment_line:
                    line = line.lstrip('#')

                if re.search('[,，]', line):
                    split_line = re.split('[,，]', line)
                else:
                    split_line = [line, '']

                if len(split_line) == 1:
                    url = split_line[0]
                    quality, name = [video_record_quality, '']
                elif len(split_line) == 2:
                    if contains_url(split_line[0]):
                        quality = video_record_quality
                        url, name = split_line
                    else:
                        quality, url = split_line
                        name = ''
                else:
                    quality, url, name = split_line

                if quality not in ("原画", "蓝光", "超清", "高清", "标清", "流畅"):
                    quality = '原画'

                if url not in url_line_list:
                    url_line_list.append(url)
                else:
                    delete_line(url_config_file, origin_line)

                url = 'https://' + url if '://' not in url else url
                url_host = url.split('/')[2]

                platform_host = [
                    'live.douyin.com',
                    'v.douyin.com',
                    'www.douyin.com',
                    'live.kuaishou.com',
                    'www.huya.com',
                    'www.douyu.com',
                    'www.yy.com',
                    'live.bilibili.com',
                    'www.redelight.cn',
                    'www.xiaohongshu.com',
                    'xhslink.com',
                    'www.bigo.tv',
                    'slink.bigovideo.tv',
                    'app.blued.cn',
                    'cc.163.com',
                    'qiandurebo.com',
                    'fm.missevan.com',
                    'look.163.com',
                    'twitcasting.tv',
                    'live.baidu.com',
                    'weibo.com',
                    'fanxing.kugou.com',
                    'fanxing2.kugou.com',
                    'mfanxing.kugou.com',
                    'www.huajiao.com',
                    'www.7u66.com',
                    'wap.7u66.com',
                    'live.acfun.cn',
                    'm.acfun.cn',
                    'live.tlclw.com',
                    'wap.tlclw.com',
                    'live.ybw1666.com',
                    'wap.ybw1666.com',
                    'www.inke.cn',
                    'www.zhihu.com',
                    'www.haixiutv.com',
                    "h5webcdnp.vvxqiu.com",
                    "17.live",
                    'www.lang.live',
                    "m.pp.weimipopo.com",
                    "v.6.cn",
                    "m.6.cn",
                    'www.lehaitv.com',
                    'h.catshow168.com',
                    'e.tb.cn',
                    'huodong.m.taobao.com',
                    '3.cn',
                    'eco.m.jd.com',
                    'www.miguvideo.com',
                    'm.miguvideo.com',
                    'show.lailianjie.com',
                    'www.imkktv.com',
                    'www.picarto.tv'
                ]
                overseas_platform_host = [
                    'www.tiktok.com',
                    'play.sooplive.co.kr',
                    'm.sooplive.co.kr',
                    'www.sooplive.com',
                    'm.sooplive.com',
                    'www.pandalive.co.kr',
                    'www.winktv.co.kr',
                    'www.flextv.co.kr',
                    'www.ttinglive.com',
                    'www.popkontv.com',
                    'www.twitch.tv',
                    'www.liveme.com',
                    'www.showroom-live.com',
                    'chzzk.naver.com',
                    'm.chzzk.naver.com',
                    'live.shopee.',
                    '.shp.ee',
                    'www.youtube.com',
                    'youtu.be',
                    'www.faceit.com'
                ]

                platform_host.extend(overseas_platform_host)
                clean_url_host_list = (
                    "live.douyin.com",
                    "live.bilibili.com",
                    "www.huajiao.com",
                    "www.zhihu.com",
                    "www.huya.com",
                    "chzzk.naver.com",
                    "www.liveme.com",
                    "www.haixiutv.com",
                    "v.6.cn",
                    "m.6.cn",
                    'www.lehaitv.com'
                )

                if 'live.shopee.' in url_host or '.shp.ee' in url_host:
                    url_host = 'live.shopee.' if 'live.shopee.' in url_host else '.shp.ee'

                if url_host in platform_host or any(ext in url for ext in (".flv", ".m3u8")):
                    if url_host in clean_url_host_list:
                        url = update_file(url_config_file, old_str=url, new_str=url.split('?')[0])

                    if 'xiaohongshu' in url:
                        host_id = re.search('&host_id=(.*?)(?=&|$)', url)
                        if host_id:
                            new_url = url.split('?')[0] + f'?host_id={host_id.group(1)}'
                            url = update_file(url_config_file, old_str=url, new_str=new_url)

                    url_comments = [i for i in url_comments if url not in i]
                    if is_comment_line:
                        url_comments.append(url)
                    else:
                        new_line = (quality, url, name)
                        url_tuples_list.append(new_line)
                else:
                    if not origin_line.startswith('#'):
                        color_obj.print_colored(f"\r{origin_line.strip()} 本行包含未知链接.此条跳过", color_obj.YELLOW)
                        update_file(url_config_file, old_str=origin_line, new_str=origin_line, start_str='#')

        while len(need_update_line_list):
            a = need_update_line_list.pop()
            replace_words = a.split('|')
            if replace_words[0] != replace_words[1]:
                if replace_words[1].startswith("#"):
                    start_with = '#'
                    new_word = replace_words[1][1:]
                else:
                    start_with = None
                    new_word = replace_words[1]
                update_file(url_config_file, old_str=replace_words[0], new_str=new_word, start_str=start_with)

        # 去重但保持 URL_config.ini 里的顺序：set 会让序号/推送顺序每次重启都变
        text_no_repeat_url = list(dict.fromkeys(url_tuples_list))

        if len(text_no_repeat_url) > 0:
            for url_tuple in text_no_repeat_url:
                monitoring = len(running_list)

                if url_tuple[1] in not_record_list:
                    continue

                if url_tuple[1] not in running_list:
                    print(f"\r{'新增' if not first_start else '传入'}地址: {url_tuple[1]}")
                    monitoring += 1
                    args = [url_tuple, monitoring]
                    create_var[f'thread_{monitoring}'] = threading.Thread(target=start_record, args=args)
                    create_var[f'thread_{monitoring}'].daemon = True
                    create_var[f'thread_{monitoring}'].start()
                    running_list.append(url_tuple[1])
                    time.sleep(local_delay_default)
        url_tuples_list = []
        first_start = False

    except Exception as err:
        logger.error(f"错误信息: {err} 发生错误的行数: {err.__traceback__.tb_lineno}")

    if first_run:
        t = threading.Thread(target=display_info, args=(), daemon=True)
        t.start()
        t2 = threading.Thread(target=adjust_max_request, args=(), daemon=True)
        t2.start()
        first_run = False

    time.sleep(3)