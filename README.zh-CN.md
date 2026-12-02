# ytdlp-fast

[English](README.md) | **中文说明**

[![CI](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml/badge.svg)](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)

一个快速、抗干扰的视频下载工具，专为 **YouTube 被阻断、DNS 被污染、网速极差** 的环境打造。

在 Android PRoot 沙盒（Alpine/musl, aarch64）+ 国内移动网络 + V2Ray 的真实环境中打磨测试——这正是 `yt-dlp` 单打独斗会失败或龟速的场景。

| 场景 | 速度 | 1.1 GB 文件 |
|---|---|---|
| `yt-dlp` 单独使用 | ~150 KB/s，DNS 解析失败 | ~2 小时 |
| `ytdlp-fast` | ~1.6 MB/s，含完整性校验 | ~12 分钟 |

合并封装（`-c copy`，无重编码）同一文件：约 **45 秒**。

## 目录

- [特性](#特性)
- [快速开始](#快速开始)
  - [环境要求](#环境要求)
  - [安装](#安装)
- [使用方法](#使用方法)
  - [常用示例](#常用示例)
  - [全部参数](#全部参数)
  - [画质对照](#画质对照)
  - [输出容器](#输出容器)
  - [播放列表与批量下载](#播放列表与批量下载)
  - [断点续传](#断点续传)
  - [配置文件](#配置文件)
  - [代理配置](#代理配置)
  - [视频报 403 怎么办](#视频报-403-怎么办)
  - [下载归档](#下载归档)
  - [并发与锁](#并发与锁)
- [这个环境的关键坑（已处理）](#这个环境的关键坑已处理)
- [工作原理](#工作原理)
  - [出口 IP 绑定](#出口-ip-绑定)
  - [只流复制，绝不重编码](#只流复制绝不重编码)
- [常见问题排查](#常见问题排查)
- [开发](#开发)
- [已验证环境](#已验证环境)
- [许可证](#许可证)

## 特性

- **全部流量走本地代理**（V2Ray / Clash / sing-box，自动探测）——DNS 在代理侧解析，DNS 污染和 SNI 阻断随之失效。
- **aria2c 多连接分段下载**（默认 16 并发）——比 `yt-dlp` 单连接快约 10 倍。
- **显式完整性校验**——对比磁盘字节数与 `Content-Length`、对比成品时长与源时长。因为 `aria2`/`ffmpeg` 在输出被截断时**退出码同样是 0**，不校验就会拿到一个"看起来正常"的坏文件。
- **取直链与下载绑定同一出口**——规避 googlevideo 直链绑定出口 IP 导致的 `403 Forbidden`。
- **按高度上限选流**——由 yt-dlp 现场解析 itag，30fps 与 60fps 素材都能下，不会再报 `Requested format is not available`。
- **容器跟着实际选中的流走**——Opus 音频落 `.webm`，MP4 视频配 Opus 音频退回 `.mkv`，不会再出现「文件名是 .m4a、内容却是 WebM」。
- **断点续传**——随时中断，重跑同一条命令即可继续；已下载部分和 aria2 控制文件都会复用。
- **播放列表 / 整频道批量下载**——支持起止序号切片、限速间隔与并行任务数；撞上 YouTube 风控（bot check）自动退避重试 + 批量冷却降速 + 失败清单续传。
- **每个目标一把排他锁**——两个进程写同一个 `-o` 不再互相踩坏。
- **常用扩展**——`--header`、`--ytdlp-arg`、`--player-client`、`--cookies`、`--config`、`--download-archive`、`--embed-metadata`、`--embed-thumbnail`。

## 快速开始

### 环境要求

```bash
# Alpine / Debian
apk add --no-cache aria2 ffmpeg nodejs git
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

- **Python 要 ≥ 3.11** —— 当前 yt-dlp（2026.11.x）需要它；3.9/3.10 上 pip 会悄悄装一个旧版 yt-dlp 顶上。
- **`nodejs`** —— yt-dlp 的 JS 运行时；缺了它 YouTube 的 `n` challenge 解不掉，部分格式会缺失。
- **`yt-dlp-ejs`** —— 同一目的的 challenge 求解脚本。
- **一个可用的本地代理**（V2Ray / Clash / sing-box）。自动探测，见[代理配置](#代理配置)。

### 安装

```bash
git clone https://github.com/xiaodong193/ytdlp-fast-cn.git
cd ytdlp-fast-cn
chmod +x ytdlp-fast.py
```

> 默认输出目录按这个顺序解析：环境变量 `YTDLP_FAST_DIR` → `/var/minis/attachments`（仅当 `/var/minis` 存在，即 PRoot 约定路径）→ `~/Downloads`。用 `-d` 可以覆盖。

## 使用方法

### 常用示例

```bash
# 自动选最优画质（默认 1080p）
./ytdlp-fast.py "https://youtu.be/VIDEO_ID"

# 指定画质档位
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --quality 720

# 自定义文件名和输出目录
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "我的课程" -d /path/to/output

# 只看有哪些格式，不下载
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --list

# 只下音频（优先 m4a，没有则 webm）
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --audio-only

# 写入标题/UP主信息 + 嵌入封面
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --embed-metadata --embed-thumbnail

# 附加请求头（会员/年龄/地区限制的视频常常需要）
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --header "Referer: https://www.youtube.com/"

# 透传参数给 yt-dlp（取信息阶段生效）
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --ytdlp-arg=--extractor-args --ytdlp-arg="youtube:player_client=visionos"

# 视频报 403 时换一个 YouTube 播放客户端
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --player-client visionos

# 记录已下载的条目（与 yt-dlp 归档格式兼容）
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --download-archive ./seen.txt

# 整个频道 / 播放列表 —— 建议带限速间隔；撞上风控会自动冷却降速
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --quality 720 \
    --sleep-interval 25 --download-archive ./seen.txt

# 批量下载被 YouTube 风控(bot check)拦下时，用真实身份绕过
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --cookies ./cookies.txt
```

### 全部参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `-f, --format` | yt-dlp 格式选择器，如 `137+140` 或 `bv*[height<=1080]+ba` | 按 `--quality` 决定 |
| `-o, --output` | 输出文件名（不含扩展名） | 视频标题 |
| `-d, --dir` | 输出目录 | `YTDLP_FAST_DIR` → `/var/minis/attachments` → `~/Downloads` |
| `--quality` | 画质：`best`/`1080`/`720`/`480`/`360`/`240` | `best` |
| `--proxy` | 指定代理（`socks5://` 会自动转 `http://`） | 自动探测 |
| `--audio-only` | 只下音频（优先 m4a，没有则 webm） | 关 |
| `--list` | 列出可用格式后退出 | 关 |
| `--keep-parts` | 保留中间流文件 | 关 |
| `--connections` | 单文件并发连接数 | `16` |
| `--playlist` | 批量下载整个频道/播放列表 | 关 |
| `--playlist-start` | 批量模式起始序号 | `1` |
| `--playlist-end` | 批量模式结束序号 | 全部 |
| `--sleep-interval` | 批量模式下每个条目之间的等待秒数（建议 ≥25） | `0` |
| `--jobs` | 批量模式并发数 | `1`（串行） |
| `--config` | 配置文件路径 | `~/.config/ytdlp-fast/config` |
| `--download-archive` | 下载归档文件；已下载的条目自动跳过 | 无 |
| `--player-client` | YouTube 播放客户端（`web`/`tv`/`visionos`/`android_vr`） | yt-dlp 默认 |
| `--cookies` | cookies.txt（Netscape 格式）；被风控时用真实身份绕过 | 无 |
| `--cookies-from-browser` | 直接从浏览器读 cookie（`chrome`/`firefox`/`edge`/…） | 无 |
| `--debug` | 出错时打印完整堆栈（排查用） | 关 |
| `--ytdlp-arg` | 透传给 yt-dlp 的参数（可重复） | 无 |
| `--header` | 附加 HTTP 请求头（可重复） | 无 |
| `--embed-metadata` | 写入标题/UP主信息 | 关 |
| `--embed-thumbnail` | 嵌入封面图 | 关 |

> `--ytdlp-arg` 只在**取信息阶段**生效（如 `--extractor-args`、`--cookies-from-browser`、`--geo-bypass`）；`--write-subs` 这类写文件的后处理参数不生效，因为本工具自己下载，不走 yt-dlp 的下载器。值以 `-` 开头时要用 `=` 号传，例如 `--ytdlp-arg=--extractor-args`。

### 画质对照

档位写的是**高度上限 + 容器/编码偏好**，不再是写死的 itag：

| 档位 | 选择器 | 说明 |
|---|---|---|
| 1080p | `bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | H.264 MP4 + AAC，兼容性最好 |
| 720p | `bv*[height<=720][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 480p | `bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 360p | `bv*[height<=360][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | 省流量 |
| 240p | `bv*[height<=240][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | 最省流量 |

**为什么不用固定 itag**：YouTube 的 format ID 是**跟视频走**的，不是通用的。
`137` 是 1080p**30fps**，但 60fps 视频的 1080p 是 `299`。
写死 `137+140` 会让 60fps 视频直接报 `Requested format is not available`。
改成高度上限后，由 yt-dlp 现场挑 itag，两种帧率都能下。

实测（2026-11-29 复测，yt-dlp 2026.11.23）：60fps 选中 `299+140`，25fps 选中 `137+140`，240p 档选中 `133+140`。

想手动指定仍然可以：`-f` 原样透传给 yt-dlp。

### 输出容器

扩展名跟着**实际选中的流**走，不是写死的：

- 音频解析成 AAC/M4A → 存成 `.m4a`
- 音频解析成 Opus/WebM → 存成 `.webm`
- MP4 视频 + Opus 音频（MP4 装不下）→ 退回 `.mkv`

不会出现「文件名叫 .m4a、内容却是 WebM」这种错配。

### 播放列表与批量下载

下载整个频道或播放列表，支持起止序号切片：

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --playlist-start 10 --playlist-end 50 \
    --quality 720 --sleep-interval 2
```

`--jobs N` 可以并行下载 N 个；每个目标仍有自己的锁，并行不会互相抢同一个文件。

[`examples/batch-download.sh`](examples/batch-download.sh) 在播放列表模式外加了体积估算、磁盘空间检查和确认提示，并且可断点重跑——中断后重新执行，会自动跳过已完整下载的视频：

```bash
./examples/batch-download.sh "https://youtube.com/@channel/videos" 720 ./downloads
```

### 断点续传

中断后直接重跑同一条命令即可：

```bash
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "同一个名字"
```

已下载部分会保留，从断点继续。文件名不一致则无法续传。

### 配置文件

默认读 `~/.config/ytdlp-fast/config`（用 `--config` 或 `YTDLP_FAST_CONFIG` 改路径）。
每行一个参数，`#` 之后是注释：

```
# ~/.config/ytdlp-fast/config
--quality 720
--proxy http://127.0.0.1:7897
--header "Referer: https://www.youtube.com/"
```

**命令行优先于配置文件**。含空格的值要加引号。

### 代理配置

扫描常见本地代理端口（Clash Verge `7897`、Clash `7890`、V2Ray `10808`…），
只保留本机确实在监听的，再用 HTTP CONNECT 验证，约 3 秒。
之后元数据、取直链、下载三个阶段统一复用该代理。

```
[00:00:03] proxy: http://127.0.0.1:10808
```

**aria2 只认 HTTP 代理。** `--all-proxy=socks5://…` 会报 `unrecognized proxy format`。
脚本会把 `socks5://`/`socks5h://`/`socks4://` 自动改写成 `http://`
（V2Ray/Clash 的混合端口两种协议都提供），裸写 `7897` 端口号或 `127.0.0.1:7897` 也行。

> **注意**：这个改写只在**混合端口**上成立（同时提供 HTTP 与 SOCKS）。
> Clash Verge 的混合端口是 `7897`；`7898` 是**纯 SOCKS**，
> 传 `socks5://127.0.0.1:7898` 会被改写成 `http://…:7898` 然后失败。
> 两种协议都用混合端口。

自动探测选错时手动指定：

```bash
./ytdlp-fast.py "URL" --proxy http://127.0.0.1:10808
```

> **端口探测注意事项：** 在 PRoot 里不要用 `nc -z` 探测关闭的端口——可能挂死整个 shell。本工具用带严格超时的 `curl` 并行分批探测。Linux 读 `/proc/net/tcp`，macOS 自动退回 `netstat -an`。

### 视频报 403 怎么办

有些视频会拒绝默认的播放客户端，直接返回 HTTP 403，换个客户端却完全正常。
这是 YouTube 侧的判定，不是网络问题——同一个链接用原生 yt-dlp 下得动。

换一个客户端：

```bash
./ytdlp-fast.py "URL" --player-client visionos
```

实测（视频 `Vh4O04Bpovw`，2026-11-29 复测）：`visionos` 正常下载
316.9 MB / 969.04 秒，1920×1080 h264 + AAC，全量解码无错。
同一个视频走默认客户端是**间歇性**失败——连续三次在 aria2 传输阶段报错，
而同一媒体直链在一分钟后重新取却返回 HTTP 206，重跑整条命令就成功了。
也就是说是 YouTube 侧的临时拒绝，时有时无：先重试，反复失败再换客户端。
详见 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

### 下载归档

`--download-archive` 会记下每个成功下载的视频 ID，下次重跑自动跳过——频道持续更新时很有用。

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --download-archive ./seen.txt
```

文件格式与 yt-dlp 一致（每行 `youtube <video_id>`），同一个归档文件可以和 `yt-dlp --download-archive` 共用。

### 并发与锁

每个输出目标都有一把排他锁（同名 `.lock` 文件）。两个进程写同一个 `-o` 时，
第二个会直接跳过，而不是在第一个正要去 remux 时删掉它的 `.part` 文件。
锁键跟着 `--output` 走，所以不同 URL 但同名输出同样互斥。

## 这个环境的关键坑（已处理）

这八条都是实测踩出来的，每一条都有对应的处理手段。

1. **DNS 污染 + SNI 阻断**
   `www.youtube.com` 被解析到假 IP（Facebook 段），TLS 握手被 reset。
   DoH 查询同样返回假结果——唯一出路是走本地代理，让 DNS 在代理侧解析。

2. **aria2 只认 HTTP 代理**
   `--all-proxy=socks5://...` 会报 `unrecognized proxy format`。
   脚本会把 `socks5://` 自动改写成 `http://`，见[代理配置](#代理配置)。

3. **直链 URL 绑定出口 IP**
   `googlevideo` 的 URL 里含 `ip=xxx`，「取直链」和「下载」必须走同一个出口，
   否则 IP 不匹配被拒，见[出口 IP 绑定](#出口-ip-绑定)。

4. **yt-dlp 单连接太慢**
   直连约 150 KB/s，aria2 16 连接并发约 1.6 MB/s（快 10 倍）。

5. **aria2 退出码不可信**
   残留的 `.aria2` 状态文件会让 aria2 认为文件已完成而直接跳过（rc=0 但文件残缺）。
   脚本用 `Content-Length` 校验实际大小，不符就重置重下。

6. **ffmpeg 合并不能重编码**
   `-c:a aac` 会触发转码：1.1 GB 文件跑 90 分钟只完成一半。
   必须 `-c copy` 全程流复制：45 秒完成，见[只流复制，绝不重编码](#只流复制绝不重编码)。

7. **PRoot 里不能 connect 探测端口**
   `nc -z` 连关闭的端口会挂死整个 shell。改用 curl 并行试探 + 严格超时。

8. **多进程同目标会互相踩**
   两个进程写同一个 `-o` 时，一个删 `.part`、另一个正要去 remux → ffmpeg 报 rc=254。
   现在每个目标都有排他锁（同名 `.lock` 文件），第二个进程直接跳过，见[并发与锁](#并发与锁)。

## 工作原理

```
1. 探测代理      → 扫描本地常见端口，用真实 HTTP CONNECT 验证
2. 解析格式      → yt-dlp -J -f <选择器>，先直连，失败走代理
3. 分段下载      → aria2c -x16，校验 Content-Length
4. 合并封装      → ffmpeg -c copy（全程流复制，不重编码）
5. 完整性校验    → ffprobe 时长对比源时长
```

一次 yt-dlp 调用同时拿到元信息和选中的流，因此下下来的格式就是描述过的那个格式。

两个容易写错的细节：

### 出口 IP 绑定

googlevideo 的直链 URL 里嵌了解析时的出口 IP（`ip=…`）。如果"取直链"走直连、"下载"走代理，签名与地址不匹配，直接 `403 Forbidden`。本工具两步强制走同一出口。

### 只流复制，绝不重编码

`-c:v copy -c:a aac` 看似无害，实则 `aac` 会触发完整音频转码——1.1 GB 的文件跑了 90 分钟，被打断后还产出截断文件。换成 `-c copy` 同样的活只要 **45 秒**。

## 常见问题排查

| 现象 | 原因 / 处理 |
|---|---|
| `未找到可用代理` | 代理没开，或端口不在列表里 → 用 `--proxy http://127.0.0.1:端口` 指定 |
| `获取直链失败` | 同上；或代理节点挂了，换节点重试 |
| `下载失败` 且错误为空 | DNS 解析失败 → 必须有代理 |
| `大小不符` | 已自动重置重下 |
| `时长不符` | 素材不完整 → 删掉对应的 `.part` 和 `.aria2` 文件重跑 |
| `n challenge solving failed` | 缺少 JS 运行时 → 装 nodejs 和 `yt-dlp-ejs` |
| `Requested format is not available` | 写死的 itag 该视频没有 → 改用 `--quality`（高度上限）而不是 `-f` |
| `Permission denied: '/var/minis'` | Linux 专用默认路径 → 用 `-d` 或设 `YTDLP_FAST_DIR` |
| 媒体 URL 返回 403 | YouTube 拒绝了默认 `web` 客户端 → 加 `--player-client visionos` |
| `Sign in to confirm you're not a bot` | YouTube 风控（IP 级）→ 见下方「批量下载撞上风控怎么办」；单条会自动退避重试，批量会自动冷却降速 |

### 批量下载撞上风控（bot check）怎么办

实测整频道批量（232 集）下载到 80+ 条时，YouTube 会对**整个出口 IP** 触发人机验证，
此后每条都失败——这是 IP 级风控，单条重试无济于事，按原节奏继续撞墙只会把整批拖垮。

本工具的处理（v0.3 起自动执行，无需干预）：

1. **单条退避**：元信息请求撞上风控自动等 30s → 60s → 120s 重试；
2. **批量冷却**：重试仍失败的条目记为「风控失败」，全局冷却 30s 起（连续触发翻倍，封顶 10 分钟），
   后续条目自动等待冷却结束再继续；有条目成功则逐步恢复原速；
3. **失败清单**：批量结束时列出所有失败条目的 URL，**重跑同一命令即可续传**
   （`--download-archive` 会跳过已完成的条目）。

手动缓解（按优先级）：

| 办法 | 命令 |
|---|---|
| 用真实身份（最有效） | `--cookies cookies.txt`（浏览器扩展导出 Netscape 格式）或 `--cookies-from-browser chrome` |
| 降低节奏 | `--sleep-interval 25`（实测 ≥25s 基本不再触发） |
| 换出口 IP | 代理换节点后重跑同一命令，已完成的自动跳过 |

想深入了解每个绕行方案背后的*原理*（DNS 污染、SNI 阻断、出口绑定、静默截断、PRoot 端口探测挂死），见 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

## 开发

```bash
python -m unittest discover -s tests -v   # 单元测试
ruff check .                              # 代码检查（规则集固定在 pyproject.toml）
```

CI 在 Python 3.11–3.13（Ubuntu）与 Python 3.12（macOS）上运行测试、CLI 冒烟测试和 lint。

## 已验证环境

- Android 17（vivo V2509A，arm64）
- Alpine Linux 3.21（musl，aarch64）PRoot 环境
- macOS 27.0.1（arm64），Clash Verge（mihomo 混合端口 7897）
- Python 3.12、yt-dlp 2026.11.23、aria2 1.37.0、ffmpeg 9.1
- V2Ray（HTTP+SOCKS 混合端口 10808）
- 国内移动网络（中国移动，四川）

## 许可证

MIT —— 见 [LICENSE](LICENSE)。

本脚本封装了 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 和 [aria2](https://github.com/aria2/aria2)。请遵守它们的许可证及 YouTube 服务条款，仅下载你有权获取的内容。
