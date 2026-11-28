#!/usr/bin/env python3
"""
ytdlp-fast — 长视频下载器（YouTube / 1000+ 站点）

解决三个核心问题：
  1. DNS 污染 / SNI 阻断  → 走本地代理，DNS 由代理解析
  2. 单连接速度慢         → aria2 多连接分段并发（10x+ 提速）
  3. ffmpeg 合并被截断    → -c copy 全程流复制，不重编码

用法:
  ./ytdlp-fast <URL>                     # 自动选最优画质
  ./ytdlp-fast <URL> -f 137+140          # 指定格式
  ./ytdlp-fast <URL> -o "我的视频"        # 指定输出名
  ./ytdlp-fast <URL> --proxy socks5://127.0.0.1:10808
  ./ytdlp-fast <URL> --audio-only         # 只要音频（转 mp3）
  ./ytdlp-fast <URL> --list               # 只看有哪些格式
"""

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import time

# ---------- 常量 ----------

DEFAULT_PROXY_PORTS = [
    "10808", "10809", "7890", "7891", "7892", "1080", "1081",
    "8888", "8080", "20171", "20172", "1087", "8118", "2080",
]
DEFAULT_PROXY_HOST = "127.0.0.1"

# 各画质对应的 format id（渐进式 mp4 单文件，兼容性最好）
QUALITY_MAP = {
    "best": "137+140",      # 1080p
    "1080": "137+140",
    "720": "136+140",       # 720p
    "480": "135+140",
    "360": "134+140",
    "240": "133+140",
}

WORKSPACE = "/var/minis/workspace"
ATTACHMENTS = "/var/minis/attachments"

# 网络调用、文件操作、子进程可能抛出的异常。
# 刻意不使用裸 Exception —— 单一视频失败不应中断整个批量任务。
NET_ERRORS = (RuntimeError, OSError, ValueError, subprocess.SubprocessError)

_PROXY_CACHE = {}


def cached_proxy():
    """代理探测结果缓存，避免多次 curl 验证拖慢流程。"""
    if "v" not in _PROXY_CACHE:
        _PROXY_CACHE["v"] = detect_proxy()
    return _PROXY_CACHE["v"]


# ---------- 工具函数 ----------

def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd, timeout=None, capture=False, check=True):
    """执行命令。capture=True 时返回 stdout 文本。"""
    try:
        r = subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            timeout=timeout,
            check=False,
        )
        if check and r.returncode != 0:
            err = (r.stderr or "")[-500:] if capture else ""
            raise RuntimeError(f"命令失败 ({r.returncode}): {err}")
        return r.stdout if capture else r.returncode
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"命令超时: {' '.join(cmd[:3])}") from e


def listening_ports():
    """
    从 /proc/net/tcp{,6} 读取本机监听端口。
    不用 connect 探测 —— 在 PRoot 里 connect 到关闭端口会挂死整个 shell。
    """
    found = set()
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(path) as f:
                next(f, None)
                for line in f:
                    p = line.split()
                    if len(p) < 4 or p[3] != "0A":   # 0A = LISTEN
                        continue
                    try:
                        found.add(int(p[1].split(":")[1], 16))
                    except (ValueError, IndexError):
                        continue
        except OSError:
            continue
    return found


def detect_proxy(host=DEFAULT_PROXY_HOST, ports=None, timeout=6):
    """
    自动探测本地代理端口，确认它支持 HTTP CONNECT。
    aria2 只认 HTTP 代理，所以必须是 http:// scheme。

    注意：不能用 socket connect 逐个探测 —— 在 PRoot 里连关闭的端口
    会挂死整个 shell。这里改用 curl 并行试探，严格超时。
    """
    ports = ports or DEFAULT_PROXY_PORTS

    def probe(p):
        url = f"http://{host}:{p}"
        try:
            r = subprocess.run(
                ["curl", "-s", "-o", "/dev/null", "--max-time", str(timeout),
                 "-x", url, "https://www.youtube.com/"],
                capture_output=True, text=True, timeout=timeout + 3,
                check=False,
            )
            return (p, r.returncode == 0)
        except NET_ERRORS:
            return (p, False)

    # 分批并行，避免同时开太多连接
    for i in range(0, len(ports), 7):
        batch = ports[i:i + 7]
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(batch)) as ex:
            for p, ok in ex.map(probe, batch):
                if ok:
                    return f"http://{host}:{p}"
    return None


def ytdlp_base(proxy=None):
    cmd = ["python3", "-m", "yt_dlp", "--js-runtimes", "node", "--no-warnings"]
    if proxy:
        cmd += ["--proxy", proxy]
    return cmd


def get_info(url, proxy=None):
    """取视频元信息 + 可用格式列表。"""
    cmd = ytdlp_base(proxy) + ["-J", "--no-playlist", url]
    out = run(cmd, timeout=300, capture=True)
    return json.loads(out)


def get_direct_urls(url, fmt, proxy=None):
    """拿指定格式的真实直链。返回 [(url, format_id, ext, filesize)]"""
    cmd = ytdlp_base(proxy) + ["-f", fmt, "-g", "--no-playlist", url]
    out = run(cmd, timeout=300, capture=True)
    urls = [line.strip() for line in out.strip().splitlines()
            if line.strip().startswith("http")]
    return urls


def remote_size(url, proxy=None):
    """取远程文件的 Content-Length（字节）。失败返回 None。"""
    try:
        cmd = ["curl", "-sIL", "--max-time", "15"]
        if proxy:
            cmd += ["-x", proxy]
        cmd.append(url)
        out = run(cmd, timeout=25, capture=True)
        sizes = re.findall(r"[Cc]ontent-[Ll]ength:\s*(\d+)", out)
        return int(sizes[-1]) if sizes else None
    except NET_ERRORS:
        return None


def aria2_download(url, out_path, proxy=None, connections=16, expect_size=None):
    """
    用 aria2 多连接下载。

    关键：aria2 的退出码不可信 —— 存在残留的 .aria2 状态文件时，
    它会认为文件已下载完而直接跳过（rc=0 但文件是残缺的）。
    所以必须用 Content-Length 校验实际大小。
    """
    args = [
        "aria2c",
        f"-x{connections}", f"-s{connections}", "-k1M",
        "--file-allocation=none",
        "--continue=true",
        "--max-tries=0", "--retry-wait=3",
        "--connect-timeout=20", "--timeout=60",
        "--summary-interval=15",
        "--console-log-level=warn",
        "-d", os.path.dirname(out_path),
        "-o", os.path.basename(out_path),
    ]
    if proxy:
        args.append(f"--all-proxy={proxy}")
    args.append(url)

    try:
        r = subprocess.run(args, capture_output=True, text=True,
                           timeout=7200, check=False)
        err = (r.stderr or "")[-400:]
        if r.returncode != 0:
            return False, err
    except subprocess.TimeoutExpired:
        return False, "aria2 超时"

    # 完整性校验
    if expect_size:
        actual = os.path.getsize(out_path) if os.path.exists(out_path) else 0
        if actual != expect_size:
            # 大小不符 → 清掉状态文件重下
            log(f"  大小不符 ({actual} != {expect_size})，重置后重下")
            for f in (out_path, out_path + ".aria2"):
                if os.path.exists(f):
                    os.remove(f)
            args2 = args[:-1] + [url]
            try:
                subprocess.run(args2, capture_output=True, text=True,
                             timeout=7200, check=False)
                actual = os.path.getsize(out_path) if os.path.exists(out_path) else 0
                if actual != expect_size:
                    return False, f"大小仍不符: {actual} != {expect_size}"
            except subprocess.TimeoutExpired:
                return False, "aria2 重试超时"

    return True, None


def remux(video, audio, out):
    """
    纯流复制封装 —— 关键：不重编码！
    -c:a aac 之类会触发转码，1.1GB 文件要跑 90 分钟；
    -c copy 只需几十秒。绝不要加 -movflags +faststart 的双遍重写之外的编码参数。
    """
    cmd = [
        "ffmpeg", "-y", "-nostdin",
        "-i", video, "-i", audio,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c", "copy",
        "-movflags", "+faststart",
        out,
    ]
    run(cmd, timeout=3600)
    return out


def safe_name(s):
    s = re.sub(r'[/\\:*?"<>|]', "_", s).strip()
    return s[:80] or "video"


# ---------- 批量模式 ----------

def list_playlist(url, proxy=None):
    """列出播放列表/频道的所有视频，返回 [(id, title, duration)]。"""
    cmd = ytdlp_base(proxy) + [
        "--flat-playlist", "--print", "%(id)s\t%(duration)s\t%(title)s",
        "--no-warnings", url,
    ]
    out = run(cmd, timeout=600, capture=True)
    items = []
    for line in out.strip().splitlines():
        parts = line.split("\t", 2)   # maxsplit: 标题本身可能含 tab
        if len(parts) >= 3 and parts[0].strip():
            try:
                dur = int(parts[1]) if parts[1].isdigit() else 0
            except ValueError:
                dur = 0
            items.append((parts[0].strip(), parts[2].strip(), dur))
    return items


def playlist_mode(args):
    """
    批量下载。逐条处理，中断后重跑会跳过已完成的文件。
    """
    log("批量模式启动")
    proxy = args.proxy or cached_proxy()
    if not proxy:
        log("尝试直连列播放列表…")
        try:
            items = list_playlist(args.url, None)
        except NET_ERRORS:
            log("直连失败，且未找到可用代理")
            return 2
    else:
        items = list_playlist(args.url, proxy)

    total = len(items)
    if total == 0:
        log("播放列表为空")
        return 1

    # 应用序号范围
    start = max(1, args.playlist_start)
    end = args.playlist_end or total
    items = items[start - 1:end]

    tot_dur = sum(d for _, _, d in items)
    log(f"共 {total} 个视频，本次处理第 {start}-{min(end, total)} 个 "
        f"({len(items)} 个，总时长 {tot_dur//3600} 小时 {tot_dur%3600//60} 分)")

    ok_count = skip_count = fail_count = 0
    for i, (vid, title, dur) in enumerate(items, start=1):
        log(f"──── [{i}/{len(items)}] {title} ({dur//60}分{dur%60}秒) ────")
        try:
            rc = download_one(
                f"https://www.youtube.com/watch?v={vid}",
                args, proxy, title_override=title,
            )
            if rc == 0:
                ok_count += 1
            elif rc == 99:
                skip_count += 1
            else:
                fail_count += 1
        except NET_ERRORS as e:
            log(f"  失败: {e}")
            fail_count += 1

        if args.sleep_interval and i < len(items):
            time.sleep(args.sleep_interval)

    log(f"批量完成: 成功 {ok_count} / 跳过 {skip_count} / 失败 {fail_count}")
    return 0 if fail_count == 0 else 1


def download_one(url, args, proxy, title_override=None):
    """下载单个视频。返回 0=成功, 99=已存在跳过, 1=失败。"""
    try:
        info = get_info(url, proxy)
    except NET_ERRORS as e:
        log(f"  获取信息失败: {e}")
        return 1

    title = safe_name(title_override or info.get("title", "video"))
    duration = info.get("duration", 0)
    final = os.path.join(args.dir, title + ".mp4")

    # 已完成则跳过（时长接近即视为完成）
    if os.path.exists(final) and os.path.getsize(final) > 0:
        try:
            d = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                           "-of", "default=noprint_wrappers=1:nokey=1", final],
                          timeout=60, capture=True).strip())
            if not duration or abs(d - duration) < 5:
                log(f"  已存在且完整 ({d:.0f}s)，跳过")
                return 99
            log(f"  已存在但时长不符 ({d:.0f}s vs {duration}s)，重下")
            os.remove(final)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            log(f"  已有文件无法校验，按需重下: {e}")

    fmt = args.format or QUALITY_MAP.get(args.quality, "137+140")

    try:
        urls = get_direct_urls(url, fmt, proxy)
    except NET_ERRORS as e:
        log(f"  获取直链失败: {e}")
        return 1
    if not urls:
        return 1

    base = os.path.join(args.dir, title)
    parts = []
    if len(urls) == 2:
        parts = [(urls[0], base + ".video.part"), (urls[1], base + ".audio.part")]
    else:
        parts = [(urls[0], base + ".video.part")]

    for u, dest in parts:
        exp = remote_size(u, proxy)
        ok, err = aria2_download(u, dest, proxy, args.connections, exp)
        if not ok:
            log(f"  下载失败: {err}")
            return 1

    if len(parts) == 2:
        try:
            remux(parts[0][1], parts[1][1], final)
        except NET_ERRORS as e:
            log(f"  封装失败: {e}")
            return 1
        if not args.keep_parts:
            for _, p in parts:
                for f in (p, p + ".aria2"):
                    if os.path.exists(f):
                        os.remove(f)
    else:
        os.rename(parts[0][1], final)

    try:
        d = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                       "-of", "default=noprint_wrappers=1:nokey=1", final],
                      timeout=60, capture=True).strip())
        if duration and abs(d - duration) > 5:
            log(f"  ⚠️ 时长不符 ({d:.0f}s vs {duration}s)")
            return 1
        log(f"  ✓ 完成 {d:.0f}秒 / {os.path.getsize(final)/1048576:.1f} MB")
    except NET_ERRORS as e:
        log(f"  校验失败: {e}")
    return 0


# ---------- 主流程 ----------

def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("url")
    ap.add_argument("-f", "--format", default=None,
                    help="格式，如 137+140；也可用 best/720/480/360")
    ap.add_argument("-o", "--output", default=None, help="输出文件名（不含扩展名）")
    ap.add_argument("-d", "--dir", default=ATTACHMENTS, help="输出目录")
    ap.add_argument("--proxy", default=None, help="代理，如 http://127.0.0.1:10808")
    ap.add_argument("--quality", default="best",
                    choices=list(QUALITY_MAP.keys()), help="画质档位")
    ap.add_argument("--audio-only", action="store_true", help="只下音频并转 mp3")
    ap.add_argument("--list", action="store_true", help="列出所有可用格式")
    ap.add_argument("--keep-parts", action="store_true", help="保留中间流文件")
    ap.add_argument("--connections", type=int, default=16, help="并发连接数")
    ap.add_argument("--playlist", action="store_true",
                    help="批量下载整个频道/播放列表")
    ap.add_argument("--playlist-start", type=int, default=1, help="批量模式起始序号")
    ap.add_argument("--playlist-end", type=int, default=None, help="批量模式结束序号")
    ap.add_argument("--sleep-interval", type=int, default=0,
                    help="批量模式每条之间的等待秒数（礼貌抓取）")
    args = ap.parse_args()

    os.makedirs(args.dir, exist_ok=True)

    # 0) 批量模式：整个频道 / 播放列表
    if args.playlist:
        return playlist_mode(args)

    # 1) 连接方式：直连优先，失败再找代理
    proxy = args.proxy
    if not proxy:
        log("尝试直连…")
        try:
            info = get_info(args.url, None)
            log("直连可用")
        except NET_ERRORS:
            log("直连失败，探测本地代理…")
            proxy = cached_proxy()
            if not proxy:
                log("未发现可用代理，且直连不通 —— 确认 V2Ray/代理已开启")
                return 2
            log(f"找到可用代理: {proxy}")
            info = get_info(args.url, proxy)

    # 2) 元信息
    if proxy and args.proxy:
        log("获取视频信息…")
        info = get_info(args.url, proxy)
    title = safe_name(info.get("title", "video"))
    duration = info.get("duration", 0)
    log(f"标题: {title}")
    log(f"时长: {duration // 60} 分 {duration % 60} 秒")
    log(f"UP主: {info.get('uploader', '-')}")

    if args.list:
        log("可用格式（video+audio 推荐组合）:")
        fmts = info.get("formats", [])
        vids = [f for f in fmts if f.get("vcodec") != "none" and f.get("acodec") == "none"]
        for f in sorted(vids, key=lambda x: -(x.get("height") or 0)):
            fs = f.get("filesize") or f.get("filesize_approx") or 0
            log(f"  {f['format_id']:>6}  {f.get('height')}p  {fs/1048576:8.1f} MB  {f.get('ext')}")
        return 0

    # 3) 音频模式
    if args.audio_only:
        # 优先挑 m4a(140) 或 opus(251)，它们体积小且兼容性好
        preferred = {"140", "251", "249", "250"}
        candidates = [
            f for f in info.get("formats", [])
            if f.get("acodec") != "none"
            and f.get("vcodec") == "none"
            and f.get("format_id") in preferred
        ]
        best_audio = "140"
        if candidates:
            best_audio = max(
                candidates,
                key=lambda f: f.get("filesize") or f.get("filesize_approx") or 0,
            )["format_id"]
        out_base = args.output or title
        final = os.path.join(args.dir, out_base + ".m4a")
        log(f"下载音频 ({best_audio}) → {final}")
        dl_proxy = args.proxy or cached_proxy()
        urls = get_direct_urls(args.url, best_audio, dl_proxy)
        if not urls:
            log("获取直链失败")
            return 1
        tmp = os.path.join(args.dir, out_base + ".audio.part")
        exp = remote_size(urls[0], dl_proxy)
        ok, err = aria2_download(urls[0], tmp, dl_proxy, args.connections, exp)
        if not ok:
            log(f"下载失败: {err}")
            return 1
        shutil.move(tmp, final)
        log(f"完成: {final}")
        return 0

    # 4) 视频格式
    fmt = args.format
    if not fmt:
        fmt = QUALITY_MAP.get(args.quality, "137+140")

    log(f"使用格式: {fmt}")

    # 直链的域名（googlevideo 等）常被 DNS 污染 → 下载阶段必须有代理
    # 关键：直链 URL 里绑定了出口 IP（ip=...），
    #      所以「取直链」和「下载」必须走同一个出口，否则 IP 不匹配会被拒。
    dl_proxy = args.proxy or cached_proxy()
    if not dl_proxy:
        log("⚠️  未找到可用代理。直连下载在 DNS 污染环境下可能失败，"
            "请确认 V2Ray/代理已开启（默认 http://127.0.0.1:10808）")

    # 取直链与下载走同一个出口
    urls = get_direct_urls(args.url, fmt, dl_proxy)

    if len(urls) < 1:
        log("获取直链失败")
        return 1

    out_base = args.output or title
    video_part = os.path.join(args.dir, out_base + ".video.part")
    audio_part = os.path.join(args.dir, out_base + ".audio.part")

    # 5) 下载（带完整性校验）
    if len(urls) == 2:
        jobs = [(urls[0], video_part), (urls[1], audio_part)]
    else:
        jobs = [(urls[0], video_part)]

    for u, dest in jobs:
        size = os.path.getsize(dest) if os.path.exists(dest) else 0
        log(f"下载 → {os.path.basename(dest)} (已有 {size/1048576:.0f} MB)")

        exp = remote_size(u, dl_proxy)
        if exp:
            log(f"  期望大小 {exp/1048576:.1f} MB")
        else:
            log("  无法获取大小（跳过校验）")

        ok, err = aria2_download(u, dest, dl_proxy, args.connections, exp)
        if not ok:
            log(f"下载失败: {err}")
            return 1
        log(f"  完成 {os.path.getsize(dest)/1048576:.1f} MB")

    # 6) 合并
    if len(jobs) == 2:
        final = os.path.join(args.dir, out_base + ".mp4")
        log("封装中（-c copy 流复制，几十秒）…")
        remux(video_part, audio_part, final)
        log(f"完成: {final}")
        if not args.keep_parts:
            for p in (video_part, audio_part):
                if os.path.exists(p):
                    os.remove(p)
    else:
        final = video_part.replace(".video.part", ".mp4")
        os.rename(video_part, final)
        log(f"完成: {final}")

    # 7) 校验
    try:
        dur = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                   "-of", "default=noprint_wrappers=1:nokey=1", final],
                  timeout=120, capture=True).strip()
        log(f"校验: 时长 {float(dur):.1f} 秒 / 原视频 {duration:.1f} 秒")
        if duration and abs(float(dur) - duration) > 5:
            log("⚠️  时长不符！可能下载不完整")
        else:
            log("✓ 时长匹配")
    except NET_ERRORS as e:
        log(f"校验失败（不影响成品）: {e}")

    log(f"大小: {os.path.getsize(final)/1048576:.1f} MB")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("已中断")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 - 顶层兜底，任何意外都应报告而非静默
        log(f"错误: {e}")
        sys.exit(1)
