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
```

默认输出到 `/var/minis/attachments/`，可用 `-d` 改。

---

## 全部参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `-f, --format` | 格式组合，如 `137+140` | 按 `--quality` 决定 |
| `-o, --output` | 输出文件名（不含扩展名） | 视频标题 |
| `-d, --dir` | 输出目录 | `/var/minis/attachments` |
| `--quality` | 画质：`best`/`1080`/`720`/`480`/`360`/`240` | `best` |
| `--proxy` | 指定代理 | 自动探测 |
| `--audio-only` | 只下音频（m4a） | 关 |
| `--list` | 列出可用格式 | 关 |
| `--keep-parts` | 保留中间流文件 | 关 |
| `--connections` | 并发连接数 | 16 |

---

## 画质对照

| 档位 | 格式 | 视频 ID |
|---|---|---|
| 1080p | `137+140` | 最高，兼容性最好 |
| 720p | `136+140` | |
| 480p | `135+140` | |
| 360p | `134+140` | 省流量 |
| 240p | `133+140` | |

`137`=1080p 视频、`140`=m4a 音频。两个是分开的流，需要合并。

---

## 前置条件

```bash
apk add --no-cache aria2 ffmpeg nodejs
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

**代理必须开着**（V2Ray / Clash 等），默认找 `127.0.0.1:10808`。
脚本会自动扫描常见端口并验证 HTTP CONNECT 可用性，约 3 秒。

---

## 这个环境的关键坑（已处理）

**1. DNS 污染 + SNI 阻断**
`www.youtube.com` 被解析到假 IP（Facebook 段），TLS 握手被 reset。
DoH 查询同样返回假结果。唯一出路是走本地代理，让 DNS 在代理侧解析。

**2. aria2 只认 HTTP 代理**
`--all-proxy=socks5://...` 会报 `unrecognized proxy format`。
必须用 `http://127.0.0.1:10808` —— V2Ray 的 10808 是 HTTP+SOCKS 混合端口。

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

查看代理端口：

```bash
cat /proc/net/tcp | awk 'NR>1 && $4=="0A" {split($2,a,":"); print strtonum("0x" a[2])}'
```

（PRoot 沙盒里读不到宿主的 `/proc/net/tcp`，用 `nc -z 127.0.0.1 端口` 逐个试。）

---

## 性能参考

| 场景 | 速度 | 1.1 GB 视频耗时 |
|---|---|---|
| yt-dlp 单连接 | ~150 KB/s | ~2 小时 |
| aria2 16 连接 + 代理 | ~1.6 MB/s | ~12 分钟 |

合并（`-c copy`）：1.1 GB 约 45 秒。
