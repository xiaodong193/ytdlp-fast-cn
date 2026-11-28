# ytdlp-fast

[English](README.md) | **中文说明**

[![CI](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml/badge.svg)](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)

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
  - [播放列表与批量下载](#播放列表与批量下载)
  - [断点续传](#断点续传)
  - [代理配置](#代理配置)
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
- **断点续传**——随时中断，重跑同一条命令即可继续；已下载部分和 aria2 控制文件都会复用。
- **播放列表 / 整频道批量下载**——支持起止序号切片和限速间隔。

## 快速开始

### 环境要求

```bash
# Alpine / Debian
apk add --no-cache aria2 ffmpeg nodejs git
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

- **`nodejs`** —— yt-dlp 的 JS 运行时；缺了它 YouTube 的 `n` challenge 解不掉，部分格式会缺失。
- **`yt-dlp-ejs`** —— 同一目的的 challenge 求解脚本。
- **一个可用的本地代理**（V2Ray / Clash / sing-box）。自动探测，见[代理配置](#代理配置)。

### 安装

```bash
git clone https://github.com/xiaodong193/ytdlp-fast-cn.git
cd ytdlp-fast-cn
chmod +x ytdlp-fast.py
```

> 默认输出目录是 PRoot 沙盒路径（`/var/minis/attachments`）。在其他系统上请务必传 `-d /你的目录`，否则会报 `FileNotFoundError`。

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

# 只下音频（.m4a）
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --audio-only

# 整个频道 / 播放列表
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --quality 720
```

### 全部参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `-o, --output` | 输出文件名（不含扩展名） | 视频标题 |
| `-d, --dir` | 输出目录 | `/var/minis/attachments` |
| `--quality` | 画质：`best` / `1080` / `720` / `480` / `360` / `240` | `best` |
| `-f, --format` | 格式组合，如 `137+140` | 由 `--quality` 决定 |
| `--playlist` | 下载整个频道或播放列表 | 关 |
| `--playlist-start` / `--playlist-end` | 切片播放列表的起止序号 | 全部 |
| `--sleep-interval` | 批量模式下每个条目之间的等待秒数 | `0` |
| `--proxy` | 显式指定代理（`http://` 协议） | 自动探测 |
| `--connections` | 并发连接数 | `16` |
| `--audio-only` | 只下音频（`.m4a`） | 关 |
| `--list` | 列出可用格式后退出 | 关 |
| `--keep-parts` | 保留中间流文件 | 关 |

### 画质对照

| 档位 | 格式 ID | 说明 |
|---|---|---|
| 1080p | `137+140` | MP4，兼容性最好 |
| 720p | `136+140` | |
| 480p | `135+140` | |
| 360p | `134+140` | 最省流量 |

`137` 是 1080p **视频**流，`140` 是**音频**流。两者是分开的流，下载后合并。

### 播放列表与批量下载

下载整个频道或播放列表，支持起止序号切片：

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --playlist-start 10 --playlist-end 50 \
    --quality 720 --sleep-interval 2
```

[`examples/batch-download.sh`](examples/batch-download.sh) 在播放列表模式外加了体积估算、磁盘空间检查和确认提示，并且可断点重跑——中断后重新执行，会自动跳过已完整下载的视频：

```bash
./examples/batch-download.sh "https://youtube.com/@channel/videos" 720 ./downloads
```

### 断点续传

随时中断，用**同一条命令、同一个 `-o` 文件名**重跑即可。已下载的半成品和 aria2 控制文件都会被复用。

```bash
./ytdlp-fast.py "URL" -o "my-video"     # 第一次运行，中途被打断
./ytdlp-fast.py "URL" -o "my-video"     # 从断点继续
```

### 代理配置

扫描常见本地代理端口（`10808`、`10809`、`7890`、`1080`、`8888`……），逐个用真实 HTTP CONNECT 请求验证，之后元数据、取直链、下载三个阶段统一复用该代理。

```
[00:00:03] proxy: http://127.0.0.1:10808
```

**aria2 只认 HTTP 代理。** `--all-proxy=socks5://…` 会报 `unrecognized proxy format`。V2Ray 的 `10808` 是 HTTP+SOCKS 混合端口——要用 `http://` 协议头。

自动探测选错时手动指定：

```bash
./ytdlp-fast.py "URL" --proxy http://127.0.0.1:10808
```

> **端口探测注意事项：** 在 PRoot 里不要用 `nc -z` 探测关闭的端口——可能挂死整个 shell。本工具用带严格超时的 `curl` 并行分批探测。

## 工作原理

```
1. 探测代理     → 扫描本地常见端口，用真实 HTTP CONNECT 验证
2. 拉取元数据   → yt-dlp -J（先直连，失败走代理）
3. 解析直链     → yt-dlp -g，与下载阶段绑定同一出口
4. 分段下载     → aria2c -x16，校验 Content-Length
5. 合并封装     → ffmpeg -c copy（全程流复制，不重编码）
6. 完整性校验   → ffprobe 时长对比源时长
```

### 出口 IP 绑定

googlevideo 的直链 URL 里嵌了解析时的出口 IP（`ip=…`）。如果"取直链"走直连、"下载"走代理，签名与地址不匹配，直接 `403 Forbidden`。本工具两步强制走同一出口。

### 只流复制，绝不重编码

`-c:v copy -c:a aac` 看似无害，实则 `aac` 会触发完整音频转码——1.1 GB 的文件跑了 90 分钟，被打断后还产出截断文件。换成 `-c copy` 同样的活只要 **45 秒**。

## 常见问题排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `no usable proxy found`（未找到可用代理） | 代理没开，或端口不在探测列表 | 启动代理；或传 `--proxy http://127.0.0.1:端口` |
| `failed to resolve direct URL`（获取直链失败） | 代理未运行 | 启动代理后重试 |
| `download failed` 且错误信息为空 | DNS 解析失败 | 必须走代理 |
| `size mismatch`（大小不符） | aria2 残留状态 | 已自动处理——重置状态重新下载 |
| `duration mismatch`（时长不符） | 素材不完整 | 删掉对应的 `.part` 和 `.aria2` 文件重跑 |
| `n challenge solving failed` | 缺少 JS 运行时 | `apk add nodejs` 并安装 `yt-dlp-ejs` |

想深入了解每个绕行方案背后的*原理*（DNS 污染、SNI 阻断、出口绑定、静默截断、PRoot 端口探测挂死），见 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

## 开发

```bash
python -m unittest discover -s tests -v   # 单元测试
ruff check .                              # 代码检查（规则集固定在 pyproject.toml）
```

CI 在 Python 3.10–3.13 上运行测试、CLI 冒烟测试和 lint。

## 已验证环境

- Android 17（vivo V2509A，arm64）
- Alpine Linux 3.21（musl，aarch64）PRoot 环境
- Python 3.12、yt-dlp 2026.11.23、aria2 1.37.0、ffmpeg 6.1.2
- V2Ray（HTTP+SOCKS 混合端口 10808）
- 国内移动网络（中国移动，四川）

## 许可证

MIT —— 见 [LICENSE](LICENSE)。

本脚本封装了 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 和 [aria2](https://github.com/aria2/aria2)。请遵守它们的许可证及 YouTube 服务条款，仅下载你有权获取的内容。
