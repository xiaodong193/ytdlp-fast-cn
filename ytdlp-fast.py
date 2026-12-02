#!/usr/bin/env python3
"""
ytdlp-fast — 长视频下载器（YouTube / 1000+ 站点）

解决三个核心问题：
  1. DNS 污染 / SNI 阻断  → 走本地代理，DNS 由代理解析
  2. 单连接速度慢         → aria2 多连接分段并发（10x+ 提速）
  3. ffmpeg 合并被截断    → -c copy 全程流复制，不重编码

用法:
  ./ytdlp-fast.py <URL>                      # 自动选最优画质
  ./ytdlp-fast.py <URL> -f 137+140           # 指定格式（透传 yt-dlp 选择器）
  ./ytdlp-fast.py <URL> -o "我的视频"        # 指定输出名
  ./ytdlp-fast.py <URL> --proxy http://127.0.0.1:7897
  ./ytdlp-fast.py <URL> --audio-only         # 只要音频
  ./ytdlp-fast.py <URL> --list               # 只看有哪些格式
  ./ytdlp-fast.py <URL> --playlist --sleep-interval 25 --download-archive a.txt
                                             # 整频道批量（自动风控冷却 + 断点续传）
  ./ytdlp-fast.py <URL> --cookies cookies.txt # 被 YouTube 风控时用真实身份绕过
"""

import argparse
import concurrent.futures
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time

# ---------- 常量 ----------

# 本地代理常见端口。
# 顺序即优先级：先试最常见的（Clash Verge / Clash / V2Ray）。
DEFAULT_PROXY_PORTS = [
    # Clash Verge / mihomo 默认 mixed-port
    "7897", "7893", "7899",
    # Clash 经典默认端口
    "7890", "7891", "7892",
    # V2Ray / Xray 常见混合端口
    "10808", "10809", "1087", "1080", "1081",
    # 其他常见 HTTP 代理端口
    "8888", "8080", "8118", "20171", "20172", "2080", "3128",
]
DEFAULT_PROXY_HOST = "127.0.0.1"

# 各画质档位对应的 **yt-dlp 格式选择器**，而不是写死的 itag。
#
# 为什么不用 itag：itag 是 YouTube 的内部编号，跟视频本身绑定。
# 137 = 1080p30，但 60fps 视频的 1080p 是 299 —— 写死 137 会直接报
# "Requested format is not available"。
#
# 选择器按「画质上限 + 容器 + 编码」表达意图，由 yt-dlp 现场挑 itag：
#   bv*[height<=N][ext=mp4][vcodec^=avc1]  首选 H.264 mp4（兼容性最好）
#   +ba[ext=m4a]                        再配 AAC 音频
#   /bv*[height<=N]+ba                   回退：任意视频 + 任意音频
#   /b[height<=N]                       再回退：单文件（已含音频）
QUALITY_MAP = {
    "best": "bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
            "/bv*[height<=1080]+ba/b[height<=1080]",
    "1080": "bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
            "/bv*[height<=1080]+ba/b[height<=1080]",
    "720": "bv*[height<=720][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
           "/bv*[height<=720]+ba/b[height<=720]",
    "480": "bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
           "/bv*[height<=480]+ba/b[height<=480]",
    "360": "bv*[height<=360][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
           "/bv*[height<=360]+ba/b[height<=360]",
    "240": "bv*[height<=240][ext=mp4][vcodec^=avc1]+ba[ext=m4a]"
           "/bv*[height<=240]+ba/b[height<=240]",
}

# 音频：优先 AAC(m4a) —— 与 .m4a 扩展名一致；回退 Opus。
AUDIO_SELECTOR = "ba[ext=m4a]/ba[ext=webm]/ba"

# 默认输出目录。优先用环境变量，其次 Linux/PRoot 的约定路径，
# 否则落在用户主目录的 Downloads 下 —— 不要写死 /var/minis，
# 那个路径在 macOS 上没有权限。
DEFAULT_DIR_ENV = "YTDLP_FAST_DIR"


def default_output_dir():
    env = os.environ.get(DEFAULT_DIR_ENV)
    if env:
        return env
    if os.path.isdir("/var/minis"):
        return "/var/minis/attachments"
    return os.path.join(os.path.expanduser("~"), "Downloads")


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
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if check and r.returncode != 0:
            err = (r.stderr or "")[-500:] if capture else ""
            raise RuntimeError(f"命令失败 ({r.returncode}): {err}")
        return r.stdout if capture else r.returncode
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"命令超时: {' '.join(cmd[:3])}") from e


# ---------- YouTube 风控（bot check） ----------

# 下载条目级返回码（download_media / download_one / playlist_mode 共用）。
RC_OK = 0        # 成功
RC_FAIL = 1      # 失败（网络/格式/校验等）
RC_BLOCKED = 2   # 被 YouTube 风控拦下（bot check）——可重试，需降速
RC_SKIP = 99     # 已存在 / 被锁占用，跳过

# 实测（232 集频道整包下载）：元信息连续请求 80+ 条后，YouTube 对整个
# 出口 IP 触发人机验证，错误信息固定含
# "Sign in to confirm you're not a bot"（撇号可能是弯引号 ’）。
BOT_CHECK_RE = re.compile(r"Sign in to confirm|confirm you.{0,2}re not a bot",
                          re.IGNORECASE)

# 撞上风控后的退避节奏：30s → 60s → 120s（共 4 次尝试）。
# 风控是 IP 级的，通常几十秒到几分钟内解除；立即重试只会火上浇油。
BOT_CHECK_BACKOFF = (30, 60, 120)

BOT_CHECK_HINT = (
    "YouTube 风控（bot check）：当前出口 IP 被要求人机验证。缓解办法（按优先级）：\n"
    "  1) --cookies cookies.txt —— 浏览器导出 Netscape 格式 cookie，用真实身份绕过\n"
    "  2) 批量模式增大 --sleep-interval（实测 ≥25s 可稳定通过）\n"
    "  3) 换代理节点 = 换出口 IP；配 --download-archive 重跑可自动续传"
)

_BOT_HINT_LOCK = threading.Lock()
_BOT_HINT_SHOWN = False


class BotCheckError(RuntimeError):
    """YouTube 要求人机验证（bot check）。

    是 RuntimeError 的子类，因此现有的 `except NET_ERRORS` 全部照常生效；
    单独建类是为了让 playlist_mode 能把它和普通失败区分开（降速冷却）。
    """


def is_bot_check(text):
    """判断一段错误输出是否为 YouTube 风控（bot check）。"""
    return bool(text) and bool(BOT_CHECK_RE.search(text))


def _show_bot_check_hint():
    """风控提示只打印一次，避免几百条失败把日志刷成灾难。"""
    global _BOT_HINT_SHOWN
    with _BOT_HINT_LOCK:
        if not _BOT_HINT_SHOWN:
            _BOT_HINT_SHOWN = True
            log(BOT_CHECK_HINT)


def _short(msg, limit=200):
    """截断长错误信息 —— yt-dlp 的 bot check 错误带两段 wiki 链接，很长。"""
    return msg if len(msg) <= limit else msg[:limit] + "…"


def run_with_botcheck_retry(cmd, timeout, retries=None):
    """run() + 风控指数退避重试。重试耗尽抛 BotCheckError；非风控错误原样抛出。"""
    if retries is None:
        retries = len(BOT_CHECK_BACKOFF)
    for attempt in range(retries + 1):
        try:
            return run(cmd, timeout=timeout, capture=True)
        except RuntimeError as e:
            if not is_bot_check(str(e)):
                raise
            if attempt >= retries:
                _show_bot_check_hint()
                raise BotCheckError(_short(str(e))) from e
            wait = BOT_CHECK_BACKOFF[min(attempt, len(BOT_CHECK_BACKOFF) - 1)]
            log(f"  ⏳ YouTube 风控(bot check)，等 {wait}s 重试 "
                f"({attempt + 1}/{retries})")
            time.sleep(wait)


class RateGuard:
    """
    批量模式的风控节奏器（跨条目）。

    背景（232 集频道实测）：原节奏下每条间隔约 6 秒，连续请求 80+ 条后
    YouTube 触发 IP 级风控，此后**每个条目都失败**——单条重试无济于事，
    按原节奏继续撞墙只会把整批拖垮（日志里连续 7 条全挂）。

    策略：
      - 任一条目被风控 → 全局冷却（30s 起，连续触发翻倍，封顶 10 分钟）
      - 冷却期内后续条目自动等待，不再硬撞
      - 有条目成功 → 惩罚值逐步衰减，自动恢复原速
    """

    def __init__(self):
        self.penalty = 0
        self.cooldown_until = 0.0
        self._lock = threading.Lock()

    def hit(self):
        with self._lock:
            self.penalty = min(self.penalty * 2, 600) if self.penalty else 30
            self.cooldown_until = time.time() + self.penalty
            log(f"🛑 触发风控，批量冷却 {self.penalty}s 后继续（自动降速）")

    def relax(self):
        """有条目成功 → 惩罚衰减，逐步恢复原速。"""
        with self._lock:
            if self.penalty:
                self.penalty = max(self.penalty // 4, 0)

    def wait(self):
        with self._lock:
            remain = self.cooldown_until - time.time()
        if remain > 0:
            log(f"  ⏳ 风控冷却中，等待 {remain:.0f}s")
            time.sleep(remain)


def normalize_proxy(proxy):
    """
    把代理 URL 归一化成 aria2 能用的形式。

    aria2 只认 HTTP 代理：--all-proxy=socks5://... 会直接报
    "unrecognized proxy format"（实测）。但用户手里常常只有 SOCKS 端口，
    所以这里把 socks5/socks5h 换算成同端口的 http://（Clash/V2Ray 的
    混合端口同时提供 HTTP 与 SOCKS 协议，换 scheme 通常可用）。
    """
    if not proxy:
        return proxy
    for scheme in ("socks5://", "socks5h://", "socks4://"):
        if proxy.startswith(scheme):
            return "http://" + proxy[len(scheme):]
    if "://" not in proxy:
        # 用户只写了端口或 host:port
        if ":" in proxy:
            return "http://" + proxy
        if proxy.isdigit():
            return f"http://{DEFAULT_PROXY_HOST}:{proxy}"
    return proxy


def listening_ports():
    """
    读取本机正在监听的端口，用于缩小代理探测范围。

    Linux 读 /proc/net/tcp；macOS 没有 /proc，用 netstat / lsof 兜底。

    两个坑：
    1. 不要只用 lsof —— 代理核心通常以 root 运行（如 Clash Verge 的
       verge-mihomo），普通用户的 lsof 看不到那些 socket，
       会把真正在用的代理端口误判为「未监听」。
    2. netstat 在某些沙箱环境下从 Python 启动时可能输出被截断的段落，
       解析不到 LISTEN。

    所以这里把两个来源的结果**并集**起来，任一可用即可。
    拿不到时返回空集，调用方会退化为全端口扫描。
    """
    found = set()

    # Linux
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
    if found:
        return found

    # BSD / macOS：netstat -an
    # 本地地址列形如  *.7897  /  127.0.0.1.9097
    try:
        out = subprocess.run(
            ["netstat", "-an"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        if "LISTEN" not in line:
            continue
        m = re.search(r"[.:](\d+)\s+\S+\s+LISTEN", line)
        if m:
            try:
                found.add(int(m.group(1)))
            except ValueError:
                continue

    # lsof 兜底（能看到 root 进程的 socket 之外，还能覆盖 netstat 截断的情况）
    try:
        out = subprocess.run(
            ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=10, check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    for line in out.splitlines():
        m = re.search(r":(\d+)\s+\(LISTEN\)", line)
        if m:
            try:
                found.add(int(m.group(1)))
            except ValueError:
                continue

    return found


def detect_proxy(host=DEFAULT_PROXY_HOST, ports=None, timeout=6):
    """
    自动探测本地代理端口，确认它支持 HTTP CONNECT。
    aria2 只认 HTTP 代理，所以必须是 http:// scheme。

    注意：不能用 socket connect 逐个探测 —— 在 PRoot 里连关闭端口
    会挂死整个 shell。这里改用 curl 并行试探，严格超时。
    """
    ports = ports or DEFAULT_PROXY_PORTS

    def probe(p):
        url = f"http://{host}:{p}"
        try:
            r = subprocess.run(
                ["curl", "-s", "-o", "/dev/null", "--max-time", str(timeout),
                 "-x", url, "https://www.youtube.com/"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout + 3,
                check=False,
            )
            return (p, r.returncode == 0)
        except NET_ERRORS:
            return (p, False)

    def scan(cands):
        # 分批并行，避免同时开太多连接
        for i in range(0, len(cands), 7):
            batch = cands[i:i + 7]
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(batch)) as ex:
                for p, ok in ex.map(probe, batch):
                    if ok:
                        return f"http://{host}:{p}"
        return None

    # 优先探测本机确实在监听的端口 —— 省掉大量注定失败的 curl。
    # 但这**只是优化**：端口列表探测不到就全量再扫一遍，
    # 否则「没在监听」的误判会变成「没有可用代理」。
    listening = listening_ports()
    if listening:
        preferred = [p for p in ports if int(p) in listening]
        if preferred:
            found = scan(preferred)
            if found:
                return found
    return scan(ports)


def ytdlp_base(proxy=None, extra=None):
    cmd = [sys.executable, "-m", "yt_dlp", "--js-runtimes", "node", "--no-warnings"]
    if proxy:
        cmd += ["--proxy", normalize_proxy(proxy)]
    if extra:
        cmd += list(extra)
    return cmd


def get_info(url, proxy=None, fmt=None, extra=None):
    """
    取视频元信息 + 可用格式列表。

    fmt 非空时同时用该选择器解析，并把 yt-dlp 实际选中的格式
    （requested_formats / requested_downloads）原样带回 —— 这样
    输出扩展名、容器、编码都跟着真实选中的流走，不会出现
    「文件名叫 .m4a 内容却是 WebM」这种错配。

    撞上 YouTube 风控（bot check）时自动指数退避重试
    （30s → 60s → 120s），重试耗尽抛 BotCheckError。
    """
    cmd = ytdlp_base(proxy, extra)
    if fmt:
        cmd += ["-f", fmt]
    cmd += ["-J", "--no-playlist", url]
    out = run_with_botcheck_retry(cmd, timeout=300)
    return json.loads(out)


def selected_formats(info):
    """
    从 -J 输出里取出 yt-dlp 实际选中的格式列表。
    返回 [{"url","ext","vcodec","acodec","format_id","height","fps"}]
    """
    out = []
    rfs = info.get("requested_formats")
    if rfs:
        for f in rfs:
            out.append({
                "url": f.get("url"),
                "ext": f.get("ext") or "mp4",
                "vcodec": f.get("vcodec"),
                "acodec": f.get("acodec"),
                "format_id": f.get("format_id"),
                "height": f.get("height"),
                "fps": f.get("fps"),
            })
        return out

    # 单文件格式：requested_downloads 里有完整信息，顶层也有 url
    rd = info.get("requested_downloads")
    if rd:
        for f in rd:
            url = f.get("url")
            if not url:
                # requested_downloads 不含 url 时，从 formats 里回查
                for cand in info.get("formats", []):
                    if cand.get("format_id") == f.get("format_id"):
                        url = cand.get("url")
                        break
            out.append({
                "url": url,
                "ext": f.get("ext") or "mp4",
                "vcodec": f.get("vcodec"),
                "acodec": f.get("acodec"),
                "format_id": f.get("format_id"),
                "height": f.get("height"),
                "fps": f.get("fps"),
            })
        return out

    if info.get("url"):
        out.append({
            "url": info["url"],
            "ext": info.get("ext") or "mp4",
            "vcodec": info.get("vcodec"),
            "acodec": info.get("acodec"),
            "format_id": info.get("format_id"),
            "height": info.get("height"),
            "fps": info.get("fps"),
        })
    return out


def get_direct_urls(url, fmt, proxy=None, extra=None):
    """拿指定格式的真实直链。返回 [(url, format_id, ext, filesize)]"""
    cmd = ytdlp_base(proxy, extra) + ["-f", fmt, "-g", "--no-playlist", url]
    out = run(cmd, timeout=300, capture=True)
    urls = [line.strip() for line in out.strip().splitlines()
            if line.strip().startswith("http")]
    return urls


def remote_size(url, proxy=None):
    """取远程文件的 Content-Length（字节）。失败返回 None。"""
    try:
        cmd = ["curl", "-sIL", "--max-time", "15"]
        if proxy:
            cmd += ["-x", normalize_proxy(proxy)]
        cmd.append(url)
        out = run(cmd, timeout=25, capture=True)
        sizes = re.findall(r"[Cc]ontent-[Ll]ength:\s*(\d+)", out)
        return int(sizes[-1]) if sizes else None
    except NET_ERRORS:
        return None


def aria2_download(url, out_path, proxy=None, connections=16, expect_size=None,
                   headers=None):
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
        args.append(f"--all-proxy={normalize_proxy(proxy)}")
    # 自定义请求头（Referer / User-Agent / Cookie）——
    # 会员、年龄限制、地区限制的视频常常缺了就 403。
    for name, value in (headers or {}).items():
        args.append(f"--header={name}: {value}")
    args.append(url)

    def _exec(a):
        return subprocess.run(a, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=7200, check=False)

    try:
        r = _exec(args)
        # aria2 把错误写在 stdout，stderr 常常是空的 —— 两个都收。
        err = ((r.stdout or "") + (r.stderr or ""))[-400:].strip()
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
            try:
                _exec(args)
                actual = os.path.getsize(out_path) if os.path.exists(out_path) else 0
                if actual != expect_size:
                    return False, f"大小仍不符: {actual} != {expect_size}"
            except subprocess.TimeoutExpired:
                return False, "aria2 重试超时"

    return True, None


def download_file(url, dest, proxy=None, timeout=30):
    """
    下载二进制文件（如封面图）。

    不能用 run() —— 它是 text=True，遇到非 UTF-8 字节会抛
    UnicodeDecodeError。所以这里单独走二进制通道。
    """
    cmd = ["curl", "-sL", "--max-time", str(timeout), "-o", dest]
    if proxy:
        cmd += ["-x", normalize_proxy(proxy)]
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout + 10,
                           check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    if r.returncode != 0 or not os.path.exists(dest):
        return False
    return os.path.getsize(dest) > 0


def pick_container(video_fmt, audio_fmt):
    """
    按实际选中的流决定输出容器。

    mp4 容器装不下 Opus 音频；这种组合必须落到 mkv，
    否则 ffmpeg 封装时会直接报错。
    """
    vext = (video_fmt or {}).get("ext")
    aext = (audio_fmt or {}).get("ext")
    acodec = (audio_fmt or {}).get("acodec") or ""

    if video_fmt is None:
        # 纯音频
        if aext == "m4a" or acodec.startswith("mp4a"):
            return "m4a"
        return aext or "m4a"

    if vext == "mp4":
        if aext in (None, "m4a", "mp4") or acodec.startswith("mp4a"):
            return "mp4"
        return "mkv"           # mp4 视频 + opus/webm 音频 → mkv
    if vext == "webm":
        if aext in (None, "webm"):
            return "webm"
        return "mkv"
    return vext or "mp4"


def remux(video, audio, out, metadata=None, thumbnail=None):
    """
    纯流复制封装 —— 关键：不重编码！
    -c:a aac 之类会触发转码，1.1GB 文件要跑 90 分钟；
    -c copy 只需几十秒。绝不要加 -movflags +faststart 的双遍重写之外的编码参数。

    metadata / thumbnail 为可选附加内容：
      metadata  → 写入 title / artist 等标签
      thumbnail → 作为封面图嵌入（attached_pic）
    """
    cmd = ["ffmpeg", "-y", "-nostdin"]
    cmd += ["-i", video, "-i", audio]
    # 所有 -i 必须排在所有输出选项之前，否则 ffmpeg 报
    # "Option map ... cannot be applied to input url"。
    if thumbnail:
        cmd += ["-i", thumbnail]
    cmd += ["-map", "0:v:0", "-map", "1:a:0"]
    cmd += ["-c", "copy"]

    if thumbnail:
        cmd += ["-map", "2:v", "-c:v:1", "mjpeg",
                "-disposition:v:1", "attached_pic"]
    for key, value in (metadata or {}).items():
        cmd += ["-metadata", f"{key}={value}"]

    cmd += ["-movflags", "+faststart", out]
    run(cmd, timeout=3600)
    return out


def remux_single(src, out, metadata=None, thumbnail=None):
    """单文件（已含音视频）直接流复制到目标容器。"""
    cmd = ["ffmpeg", "-y", "-nostdin", "-i", src]
    if thumbnail:
        cmd += ["-i", thumbnail]
    cmd += ["-c", "copy"]
    if thumbnail:
        cmd += ["-map", "0:v", "-map", "1:v", "-c:v:1", "mjpeg",
                "-disposition:v:1", "attached_pic"]
    for key, value in (metadata or {}).items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd += ["-movflags", "+faststart", out]
    run(cmd, timeout=3600)
    return out


def safe_name(s):
    s = re.sub(r'[/\\:*?"<>|]', "_", s).strip()
    return s[:80] or "video"


def probe_duration(path):
    """读文件时长（秒）。失败返回 None。"""
    try:
        out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                   "-of", "default=noprint_wrappers=1:nokey=1", path],
                  timeout=60, capture=True).strip()
        return float(out)
    except (NET_ERRORS, ValueError):
        return None


class TargetLock:
    """
    针对输出目标的排他锁。

    没有锁的话，两个进程写同一个 -o 时会互相踩：
    一个删掉 .part 文件，另一个正要去 remux → ffmpeg 报 rc=254。
    用 fcntl.flock 对同目录的 .lock 文件加排他锁即可解决。
    """

    def __init__(self, path):
        self.path = path + ".lock"
        self.fd = None

    def acquire(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            os.close(self.fd)
            self.fd = None
            return False
        return True

    def release(self):
        if self.fd is not None:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = None
        # 故意**不删**锁文件。
        # 删掉的话，仍持有旧 fd 的进程锁的是已被 unlink 的 inode，
        # 新进程会锁一个新 inode —— 两者互不可见，互斥就失效了。
        # 留着锁文件无害：flock 在进程退出时自动释放。

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


# ---------- 批量模式 ----------

def list_playlist(url, proxy=None, extra=None):
    """列出播放列表/频道的所有视频，返回 [(id, title, duration)]。"""
    cmd = ytdlp_base(proxy, extra) + [
        "--flat-playlist", "--print", "%(id)s\t%(duration)s\t%(title)s",
        "--no-warnings", url,
    ]
    out = run_with_botcheck_retry(cmd, timeout=600)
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


def load_archive(path):
    """
    读取 yt-dlp 格式的下载归档，返回已下载条目的 ID 集合。

    格式与 yt-dlp 的 --download-archive 一致，每行两个字段：
        youtube Vh4O04Bpovw
    这样同一个归档文件可以和 yt-dlp 共用。
    """
    ids = set()
    if not path or not os.path.isfile(path):
        return ids
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split()
                if len(parts) >= 2:
                    ids.add(parts[1])
                elif parts:
                    ids.add(parts[0])
    except OSError:
        pass
    return ids


def append_archive(path, extractor, video_id):
    """把一条下载成功的记录追加进归档（原子追加，避免并发写坏行）。"""
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{extractor} {video_id}\n")
    except OSError:
        pass


def playlist_mode(args):
    """
    批量下载。逐条处理，中断后重跑会跳过已完成的文件。

    并发是可选的（--jobs N）。并发下同一条目由 TargetLock 保证互斥，
    不同条目各写各的文件。
    """
    log("批量模式启动")
    proxy = args.proxy or cached_proxy()
    if not proxy:
        log("尝试直连列播放列表…")
        try:
            items = list_playlist(args.url, None, args.ytdlp_arg)
        except NET_ERRORS:
            log("直连失败，且未找到可用代理")
            return 2
    else:
        items = list_playlist(args.url, proxy, args.ytdlp_arg)

    total = len(items)
    if total == 0:
        log("播放列表为空")
        return 1

    # --list 只列出条目，不下载 —— 批量模式下同样有效，
    # 否则「看看频道里有什么」会变成「把整个频道下下来」。
    if args.list:
        for i, (vid, title, dur) in enumerate(items, start=1):
            mins = dur // 60
            secs = dur % 60
            log(f"  {i:>4}. {title} ({mins}分{secs}秒)  [{vid}]")
        log(f"共 {total} 个视频")
        return 0

    # 应用序号范围
    start = max(1, args.playlist_start)
    end = args.playlist_end or total
    items = items[start - 1:end]

    # 下载归档：已在归档里的条目直接跳过，不重复下载。
    archived = load_archive(args.download_archive)
    if archived:
        before = len(items)
        items = [it for it in items if it[0] not in archived]
        skipped = before - len(items)
        if skipped:
            log(f"归档中已有 {skipped} 条，跳过")

    tot_dur = sum(d for _, _, d in items)
    log(f"共 {total} 个视频，本次处理第 {start}-{min(end, total)} 个 "
        f"({len(items)} 个，总时长 {tot_dur//3600} 小时 {tot_dur%60} 分)")

    results = {}
    failed = []        # (vid, title)：结束后统一给出重跑清单
    guard = RateGuard()

    def work(item):
        i, (vid, title, dur) = item
        guard.wait()   # 上一条撞了风控 → 这里自动等冷却结束
        log(f"──── [{i}/{len(items)}] {title} ({dur//60}分{dur%60}秒) ────")
        try:
            rc = download_one(
                f"https://www.youtube.com/watch?v={vid}",
                args, proxy, title_override=title,
            )
            if rc == RC_OK and args.download_archive:
                append_archive(args.download_archive, "youtube", vid)
            if rc not in (RC_OK, RC_SKIP):
                failed.append((vid, title))
            return (i, rc)
        except NET_ERRORS as e:
            log(f"  失败: {e}")
            failed.append((vid, title))
            return (i, RC_FAIL)

    def settle(i, rc):
        """根据单条结果调整全局节奏：风控加冷却，成功则衰减恢复。"""
        results[i] = rc
        if rc == RC_BLOCKED:
            guard.hit()
        elif rc == RC_OK:
            guard.relax()

    jobs = max(1, args.jobs)
    if jobs == 1:
        for i, item in enumerate(items, start=start):
            _, rc = work((i, item))
            settle(i, rc)
            if args.sleep_interval and i < len(items):
                time.sleep(args.sleep_interval)
    else:
        log(f"并发下载：{jobs} 个任务同时进行")
        with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as ex:
            futures = [ex.submit(work, (i, item))
                       for i, item in enumerate(items, start=start)]
            for fut in concurrent.futures.as_completed(futures):
                i, rc = fut.result()
                settle(i, rc)

    ok_count = sum(1 for rc in results.values() if rc == RC_OK)
    skip_count = sum(1 for rc in results.values() if rc == RC_SKIP)
    fail_count = sum(1 for rc in results.values() if rc not in (RC_OK, RC_SKIP))
    log(f"批量完成: 成功 {ok_count} / 跳过 {skip_count} / 失败 {fail_count}")
    if failed:
        log("失败清单（风控/网络原因，重跑同一命令即可续传，"
            "--download-archive 会跳过已完成的条目）:")
        for vid, title in failed[:20]:
            log(f"  https://www.youtube.com/watch?v={vid}  {title[:40]}")
        if len(failed) > 20:
            log(f"  … 共 {len(failed)} 条")
    return 0 if fail_count == 0 else 1


# ---------- 下载流水线（视频 / 音频共用） ----------

def download_media(url, args, proxy, title_override=None):
    """
    统一的下载流水线：视频与音频走同一条路径。

    步骤：解析格式 → 下载各流 → 流复制封装 → 写元数据 → 校验时长。
    扩展名由**实际选中的流**决定，避免「.m4a 里装的是 WebM」。
    """
    if args.audio_only:
        selector = args.format or AUDIO_SELECTOR
    else:
        selector = args.format or QUALITY_MAP.get(args.quality, QUALITY_MAP["best"])

    # 出口绑定：取直链的出口必须与下载的出口一致。
    #
    # googlevideo 的直链里嵌了「解析这条直链时用的出口 IP」（ip=...）。
    # 如果直链是直连解析的、下载却走代理（或反过来），IP 对不上就是 403。
    # 所以这里先定下下载用的代理，再用**同一个代理**去解析直链。
    #
    # 另外下载阶段一定要用代理 —— googlevideo 的域名同样被 DNS 污染，
    # 元信息直连能拿到不代表媒体直链直连能拿到（aria2 会一直挂到超时）。
    dl_proxy = proxy or cached_proxy()
    if not dl_proxy:
        log("  ⚠️ 未找到可用代理，直连可能因 DNS 污染失败")

    # 一次调用同时拿到元信息、选中的格式和直链。
    try:
        info = get_info(url, dl_proxy, fmt=selector, extra=args.ytdlp_arg)
    except BotCheckError as e:
        # 风控是 IP 级的：这里返回 RC_BLOCKED 让批量层降速冷却，
        # 而不是当成普通失败继续按原节奏撞墙。
        log(f"  ⛔ YouTube 风控(bot check): {e}")
        if getattr(args, "debug", False):
            import traceback
            traceback.print_exc()
        return RC_BLOCKED
    except NET_ERRORS as e:
        log(f"  获取信息失败: {e}")
        if getattr(args, "debug", False):
            import traceback
            traceback.print_exc()
        return RC_FAIL

    title = safe_name(title_override or info.get("title", "video"))
    duration = info.get("duration", 0)

    formats = [f for f in selected_formats(info) if f.get("url")]
    if not formats:
        log("  未解析到可用格式")
        return 1

    video_fmts = [f for f in formats if f.get("vcodec") not in (None, "none")]
    audio_fmts = [f for f in formats if f.get("acodec") not in (None, "none")]

    if video_fmts and audio_fmts:
        ext = pick_container(video_fmts[0], audio_fmts[0])
    elif video_fmts:
        ext = pick_container(video_fmts[0], None)
    else:
        ext = pick_container(None, audio_fmts[0] if audio_fmts else None)

    out_base = args.output or title
    final = os.path.join(args.dir, out_base + "." + ext)

    # 已完成则跳过
    if os.path.exists(final) and os.path.getsize(final) > 0:
        d = probe_duration(final)
        if d is not None and (not duration or abs(d - duration) < 5):
            log(f"  已存在且完整 ({d:.0f}s)，跳过")
            return 99
        if d is not None:
            log(f"  已存在但时长不符 ({d:.0f}s vs {duration}s)，重下")
            os.remove(final)

    metadata = {}
    if args.embed_metadata:
        metadata = {
            "title": info.get("title") or title,
            "artist": info.get("uploader") or info.get("channel") or "",
            "album": info.get("extractor_key") or "YouTube",
        }
        if info.get("description"):
            metadata["comment"] = info["description"][:2000]

    # 封面只对视频有意义（音频容器塞图片没有意义）
    thumb_path = None
    if args.embed_thumbnail and video_fmts:
        thumb_url = info.get("thumbnail")
        if thumb_url:
            fd, cand = tempfile.mkstemp(suffix=".jpg")
            os.close(fd)
            if download_file(thumb_url, cand, proxy):
                thumb_path = cand
            else:
                try:
                    os.remove(cand)
                except OSError:
                    pass
        if not thumb_path:
            log("  ⚠️ 封面下载失败，跳过封面嵌入")

    base = os.path.join(args.dir, out_base)
    jobs = []
    for f in formats:
        suffix = ".video.part" if f.get("vcodec") not in (None, "none") else ".audio.part"
        jobs.append((f["url"], base + suffix))

    # 只有一条流时它自带音视频，不需要再拆。
    single = len(jobs) == 1

    try:
        for u, dest in jobs:
            exp = remote_size(u, dl_proxy)
            if exp:
                log(f"  期望大小 {exp/1048576:.1f} MB")
            else:
                log("  无法获取大小（跳过校验）")
            ok, err = aria2_download(u, dest, dl_proxy, args.connections, exp,
                                     args.headers)
            if not ok:
                log(f"  下载失败: {err}")
                return 1

        if single:
            remux_single(jobs[0][1], final, metadata, thumb_path)
        else:
            remux(jobs[0][1], jobs[1][1], final, metadata, thumb_path)

        if not args.keep_parts:
            for _, p in jobs:
                for f in (p, p + ".aria2"):
                    if os.path.exists(f):
                        os.remove(f)
    finally:
        if thumb_path and os.path.exists(thumb_path):
            os.remove(thumb_path)

    d = probe_duration(final)
    if d is not None:
        if duration and abs(d - duration) > 5:
            log(f"  ⚠️ 时长不符 ({d:.0f}s vs {duration}s)")
            return 1
        log(f"  ✓ 完成 {d:.0f}秒 / {os.path.getsize(final)/1048576:.1f} MB")
    else:
        log(f"  ✓ 完成 / {os.path.getsize(final)/1048576:.1f} MB")
    log(f"  文件: {final}")
    return 0


def download_one(url, args, proxy, title_override=None):
    """下载单个视频（统一入口）。

    返回 RC_OK(0)=成功, RC_SKIP(99)=已存在跳过, RC_BLOCKED(2)=被风控,
    RC_FAIL(1)=其他失败。
    """
    # 锁的 key 是**最终输出文件名**，不是标题 ——
    # 两个不同 URL 但指定同一个 --output 时，产物是同一个文件，
    # 必须互斥。按标题锁会漏掉这种情况。
    lock = TargetLock(os.path.join(
        args.dir, safe_name(args.output or title_override or "video")))
    if not lock.acquire():
        log("  ⚠️ 另一个进程正在处理同一目标，跳过")
        return 99
    try:
        return download_media(url, args, proxy, title_override)
    finally:
        lock.release()


# ---------- 配置 ----------

def load_config_args(path):
    """
    读取配置文件，返回参数列表（可直接喂给 argparse）。

    格式：每行一个参数，# 之后为注释。
      --quality 720
      --proxy http://127.0.0.1:7897
    """
    argv = []
    if not path or not os.path.isfile(path):
        return argv
    try:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if not line or not line.startswith("-"):
                    continue
                # shlex 而非 split：带空��的值（如 "Referer: https://..."）
                # 必须整体作为一个参数，否则会被拆成两个 token。
                try:
                    argv += shlex.split(line)
                except ValueError:
                    argv += line.split()
    except OSError:
        pass
    return argv


def scan_config_path(argv):
    """从命令行里找 --config 的值（要在正式解析之前拿）。"""
    for i, tok in enumerate(argv):
        if tok == "--config" and i + 1 < len(argv):
            return argv[i + 1]
        if tok.startswith("--config="):
            return tok.split("=", 1)[1]
    return None


def default_config_path():
    env = os.environ.get("YTDLP_FAST_CONFIG")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".config", "ytdlp-fast", "config")


# ---------- 主流程 ----------

def build_parser():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("url")
    ap.add_argument("-f", "--format", default=None,
                    help="格式选择器，如 137+140 或 bv*[height<=1080]+ba")
    ap.add_argument("-o", "--output", default=None, help="输出文件名（不含扩展名）")
    ap.add_argument("-d", "--dir", default=None, help="输出目录")
    ap.add_argument("--proxy", default=None,
                    help="代理，如 http://127.0.0.1:7897（socks5:// 会自动转 http://）")
    ap.add_argument("--quality", default="best",
                    choices=list(QUALITY_MAP.keys()), help="画质档位")
    ap.add_argument("--audio-only", action="store_true",
                    help="只下音频（优先 m4a，没有则 webm）")
    ap.add_argument("--list", action="store_true", help="列出所有可用格式")
    ap.add_argument("--keep-parts", action="store_true", help="保留中间流文件")
    ap.add_argument("--connections", type=int, default=16, help="并发连接数")
    ap.add_argument("--playlist", action="store_true",
                    help="批量下载整个频道/播放列表")
    ap.add_argument("--playlist-start", type=int, default=1, help="批量模式起始序号")
    ap.add_argument("--playlist-end", type=int, default=None, help="批量模式结束序号")
    ap.add_argument("--sleep-interval", type=int, default=0,
                    help="批量模式每条之间的等待秒数（礼貌抓取）。"
                         "实测 ≥25s 可显著降低 YouTube 风控概率；"
                         "即使撞上风控，本工具也会自动冷却降速")
    ap.add_argument("--jobs", type=int, default=1,
                    help="批量模式并发数（>1 时同目标自动加锁互斥）")
    ap.add_argument("--config", default=None, help="配置文件路径")
    ap.add_argument("--download-archive", default=None, metavar="FILE",
                    help="下载归档文件：已下载的条目记在里面，"
                         "重跑时自动跳过（格式与 yt-dlp 兼容）")
    ap.add_argument("--player-client", default=None, metavar="CLIENT",
                    help="YouTube 播放客户端，如 web / tv / visionos / android_vr。"
                         "默认的 web 客户端对某些视频会 403，"
                         "换 visionos 常能解决")
    ap.add_argument("--ytdlp-arg", action="append", default=[],
                    metavar="ARG",
                    help="透传给 yt-dlp 的额外参数（可重复）。"
                         "要带 flag 名，如 "
                         "--ytdlp-arg=--extractor-args "
                         "--ytdlp-arg=youtube:player_client=visionos。"
                         "值以 - 开头时必须用 = 号。"
                         "注意：只对**取信息阶段**生效（如 --extractor-args、"
                         "--cookies-from-browser、--geo-bypass）；"
                         "--write-subs 这类写文件的后处理参数不生效，"
                         "因为本工具自己下载，不走 yt-dlp 的下载器")
    ap.add_argument("--header", action="append", default=[],
                    metavar="'Name: Value'",
                    help="附加 HTTP 请求头，如 'Referer: https://...'（可重复）")
    ap.add_argument("--cookies", default=None, metavar="FILE",
                    help="cookies.txt（Netscape 格式，浏览器扩展导出）。"
                         "被 YouTube 风控(bot check)拦下时用真实身份绕过。"
                         "只对取信息阶段生效 —— 直链本身已签名，下载无需 cookie")
    ap.add_argument("--cookies-from-browser", default=None, metavar="BROWSER",
                    help="直接从浏览器读 cookie（chrome/firefox/edge/brave/…），"
                         "等价 yt-dlp 的 --cookies-from-browser")
    ap.add_argument("--debug", action="store_true",
                    help="出错时打印完整堆栈（排查用；默认只输出单行错误）")
    ap.add_argument("--embed-metadata", action="store_true",
                    help="把标题/UP主等写入视频元数据")
    ap.add_argument("--embed-thumbnail", action="store_true",
                    help="嵌入封面图")
    return ap


def parse_headers(header_list):
    """把 ['Referer: x', 'Cookie: y'] 解析成 dict。"""
    headers = {}
    for item in header_list or []:
        if ":" not in item:
            continue
        name, value = item.split(":", 1)
        name = name.strip()
        value = value.strip()
        if name:
            headers[name] = value
    return headers


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = build_parser()

    # 配置文件提供默认值，命令行覆盖配置文件。
    # 实现方式：把配置参数放在命令行参数**之前**解析 ——
    # argparse 对同一个 store 选项，后出现的值覆盖先出现的，
    # 所以命令行天然优先（与 BBDown 的处理方式一致）。
    cfg_path = scan_config_path(argv) or default_config_path()
    cfg_argv = load_config_args(cfg_path)
    if cfg_argv:
        log(f"已加载配置文件: {cfg_path}")

    args = ap.parse_args(cfg_argv + argv)
    args.headers = parse_headers(args.header)

    # --player-client 是 --extractor-args 的便捷写法。
    # 默认的 web 客户端对某些视频会 403（实测：某视频 web 403、visionos 正常），
    # 所以这里把它翻译成 yt-dlp 认识的参数。
    if args.player_client:
        args.ytdlp_arg = (["--extractor-args",
                           f"youtube:player_client={args.player_client}"]
                          + list(args.ytdlp_arg))

    # --cookies / --cookies-from-browser 同样是取信息阶段的透传。
    # googlevideo 直链自带签名（含 ip 参数），aria2 下载阶段不需要 cookie。
    if args.cookies:
        args.ytdlp_arg = ["--cookies", args.cookies] + list(args.ytdlp_arg)
    if args.cookies_from_browser:
        args.ytdlp_arg = (["--cookies-from-browser", args.cookies_from_browser]
                          + list(args.ytdlp_arg))

    if args.dir is None:
        args.dir = default_output_dir()
    os.makedirs(args.dir, exist_ok=True)

    # 0) 批量模式：整个频道 / 播放列表
    if args.playlist:
        return playlist_mode(args)

    # 1) 连接方式：直连优先，失败再找代理
    proxy = args.proxy
    info = None
    if not proxy:
        log("尝试直连…")
        try:
            info = get_info(args.url, None, extra=args.ytdlp_arg)
            log("直连可用")
        except NET_ERRORS:
            log("直连失败，探测本地代理…")
            proxy = cached_proxy()
            if not proxy:
                log("未发现可用代理，且直连不通 —— 确认 V2Ray/代理已开启")
                return 2
            log(f"找到可用代理: {proxy}")
    else:
        proxy = normalize_proxy(proxy)
        log(f"使用代理: {proxy}")

    # 2) 元信息（用于展示标题/时长）
    try:
        if info is None:
            info = get_info(args.url, proxy, extra=args.ytdlp_arg)
    except NET_ERRORS as e:
        log(f"获取信息失败: {e}")
        return 1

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

    # 3) 下载（视频 / 音频共用同一条流水线）
    # 锁的 key 用 --output（优先）或标题 —— 与 download_one() 保持一致，
    # 保证「不同 URL + 同一个 --output」也会互斥。
    lock = TargetLock(os.path.join(
        args.dir, safe_name(args.output or title)))
    if not lock.acquire():
        log("⚠️ 另一个进程正在处理同一目标，退出")
        return 99
    try:
        return download_media(args.url, args, proxy)
    finally:
        lock.release()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("已中断")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001 - 顶层兜底，任何意外都应报告而非静默
        if "--debug" in sys.argv[1:] or os.environ.get("YTDLP_FAST_DEBUG"):
            import traceback
            traceback.print_exc()
        log(f"错误: {e}（加 --debug 查看完整堆栈）")
        sys.exit(1)
