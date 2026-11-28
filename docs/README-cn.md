# ytdlp-fast — 长视频下载器

针对这个环境（PRoot 沙盒 + 国内网络 + DNS 污染）专门做的下载工具。
解决三件事：**被阻断**、**太慢**、**合并不完整**。

---

## 快速开始

```bash
cd /var/minis/workspace

# 自动选 1080p 下载
./ytdlp-fast.py "https://youtu.be/VIDEO_ID"

# 指定 720p
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --quality 720

# 自定义文件名
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "我的课程"

# 只看有哪些格式
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --list

# 只下音频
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
```

默认输出到 `/var/minis/attachments/`（仅当该目录存在时），否则落到 `~/Downloads/`。
可用 `-d` 指定，或设环境变量 `YTDLP_FAST_DIR`。

---

## 全部参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `-f, --format` | 格式选择器，如 `137+140` 或 `bv*[height<=1080]+ba` | 按 `--quality` 决定 |
| `-o, --output` | 输出文件名（不含扩展名） | 视频标题 |
| `-d, --dir` | 输出目录 | `/var/minis/attachments` 或 `~/Downloads` |
| `--quality` | 画质：`best`/`1080`/`720`/`480`/`360`/`240` | `best` |
| `--proxy` | 指定代理（`socks5://` 会自动转 `http://`） | 自动探测 |
| `--audio-only` | 只下音频 | 关 |
| `--list` | 列出可用格式 | 关 |
| `--keep-parts` | 保留中间流文件 | 关 |
| `--connections` | 单文件并发连接数 | 16 |
| `--jobs` | 批量模式并发数 | 1（串行） |
| `--config` | 配置文件路径 | `~/.config/ytdlp-fast/config` |
| `--player-client` | YouTube 播放客户端（`web`/`tv`/`visionos`/`android_vr`） | yt-dlp 默认 |
| `--download-archive` | 下载归档文件；已下载的条目自动跳过 | 无 |
| `--ytdlp-arg` | 透传给 yt-dlp 的参数（可重复） | 无 |
| `--header` | 附加 HTTP 请求头（可重复） | 无 |
| `--embed-metadata` | 写入标题/UP主信息 | 关 |
| `--embed-thumbnail` | 嵌入封面图 | 关 |

---

## 画质对照

档位写的是**高度上限 + 容器/编码偏好**，不再是写死的 itag：

| 档位 | 选择器 | 说明 |
|---|---|---|
| 1080p | `bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | H.264 MP4 + AAC，兼容性最好 |
| 720p | `bv*[height<=720][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 480p | `bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 360p | `bv*[height<=360][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | 省流量 |

**为什么不用固定 itag**：YouTube 的 format ID 是**跟视频走**的，不是通用的。
`137` 是 1080p**30fps**，但 60fps 视频的 1080p 是 `299`。
写死 `137+140` 会让 60fps 视频直接报 `Requested format is not available`。
改成高度上限后，由 yt-dlp 现场挑 itag，两种帧率都能下。

想手动指定仍然可以：`-f` 原样透传给 yt-dlp。

### 输出容器

扩展名跟着**实际选中的流**走，不是写死的：

- 音频解析成 Opus/WebM → 存成 `.webm`
- MP4 视频 + Opus 音频（MP4 装不下）→ 退回 `.mkv`

不会出现「文件名叫 .m4a、内容却是 WebM」这种错配。

---

## 前置条件

```bash
apk add --no-cache aria2 ffmpeg nodejs
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

**Python 要 ≥ 3.11** —— 当前 yt-dlp（2026.11.x）需要它；
3.9/3.10 上 pip 会悄悄装一个旧版 yt-dlp 顶上。

**代理必须开着**（V2Ray / Clash 等）。
脚本会扫描常见端口（Clash Verge `7897`、Clash `7890`、V2Ray `10808`…），
只保留本机确实在监听的，再用 HTTP CONNECT 验证，约 3 秒。

---

## 配置文件

默认读 `~/.config/ytdlp-fast/config`（用 `--config` 或 `YTDLP_FAST_CONFIG` 改路径）。
每行一个参数，`#` 之后是注释：

```
# ~/.config/ytdlp-fast/config
--quality 720
--proxy http://127.0.0.1:7897
--header "Referer: https://www.youtube.com/"
```

**命令行优先于配置文件**。含空格的值要加引号。

---

## 这个环境的关键坑（已处理）

**1. DNS 污染 + SNI 阻断**
`www.youtube.com` 被解析到假 IP（Facebook 段），TLS 握手被 reset。
DoH 查询同样返回假结果。唯一出路是走本地代理，让 DNS 在代理侧解析。

**2. aria2 只认 HTTP 代理**
`--all-proxy=socks5://...` 会报 `unrecognized proxy format`。
脚本会把 `socks5://`/`socks5h://` 自动改写成 `http://`
（V2Ray/Clash 的混合端口两种协议都提供），裸写 `7897` 端口号也行。

> **注意**：这个改写只在**混合端口**上成立（同时提供 HTTP 与 SOCKS）。
> Clash Verge 的混合端口是 `7897`；`7898` 是**纯 SOCKS**，
> 传 `socks5://127.0.0.1:7898` 会被改写成 `http://…:7898` 然后失败。
> 两种协议都用混合端口。

**3. 直链 URL 绑定出口 IP**
`googlevideo` 的 URL 里含 `ip=xxx`，所以「取直链」和「下载」必须走同一个出口，否则 IP 不匹配被拒。

**4. yt-dlp 单连接太慢**
直连约 150 KB/s，aria2 16 连接并发约 1.6 MB/s（快 10 倍）。

**5. aria2 退出码不可信**
残留的 `.aria2` 状态文件会让 aria2 认为文件已完成而直接跳过（rc=0 但文件残缺）。
脚本用 `Content-Length` 校验实际大小，不符就重置重下。

**6. ffmpeg 合并不能重编码**
`-c:a aac` 会触发转码：1.1 GB 文件跑 90 分钟只完成一半。
必须 `-c copy` 全程流复制：45 秒完成。
> 踩过的坑：合并中途被信号打断，成品只有 1.5 小时（应为 3:49）。

**7. PRoot 里不能 connect 探测端口**
`nc -z` 连关闭的端口会挂死整个 shell。改用 curl 并行试探 + 严格超时。
Linux 读 `/proc/net/tcp`，macOS 自动退回 `lsof`。

**8. 多进程同目标会互相踩**
两个进程写同一个 `-o` 时，一个删 `.part`、另一个正要去 remux → ffmpeg 报 rc=254。
现在每个目标都有排他锁（同名 `.lock` 文件），第二个进程直接跳过。

---

## 断点续传

中断后直接重跑同一条命令即可：

```bash
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "同一个名字"
```

已下载部分会保留，从断点继续。文件名不一致则无法续传。

---

## 排查

| 现象 | 原因 / 处理 |
|---|---|
| `未找到可用代理` | 代理没开，或端口不在列表里 → 用 `--proxy http://127.0.0.1:端口` 指定 |
| `获取直链失败` | 同上；或代理节点挂了，换节点重试 |
| `下载失败` 且错误为空 | DNS 解析失败 → 必须有代理 |
| `大小不符` | 已自动重置重下 |
| `时长不符` | 素材不完整 → 删掉对应的 `.part` 和 `.aria2` 文件重跑 |
| `Requested format is not available` | 写死的 itag 该视频没有 → 改用 `--quality`（高度上限）而不是 `-f` |
| `Permission denied: '/var/minis'` | Linux 专用默认路径 → 用 `-d` 或设 `YTDLP_FAST_DIR` |

查看代理端口：

```bash
cat /proc/net/tcp | awk 'NR>1 && $4=="0A" {split($2,a,":"); print strtonum("0x" a[2])}'
# macOS 用：lsof -nP -iTCP -sTCP:LISTEN
```

（PRoot 沙盒里读不到宿主的 `/proc/net/tcp`，用 `nc -z 127.0.0.1 端口` 逐个试。）

---

## 性能参考

| 场景 | 速度 | 1.1 GB 视频耗时 |
|---|---|---|
| yt-dlp 单连接 | ~150 KB/s | ~2 小时 |
| aria2 16 连接 + 代理 | ~1.6 MB/s | ~12 分钟 |

合并（`-c copy`）：1.1 GB 约 45 秒。
