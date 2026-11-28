# ytdlp-fast-cn 在本机（macOS / Apple Silicon）实测报告

> ⚠️ **本文记录的是「改进前」的基线状态**（commit `65f2fda`）。
> 下面「问题 1 / 问题 2 / 问题 3」等问题**已在后续提交中修复**，
> 本文保留作为「原始问题清单」与「修复前复现证据」。
> 修复情况与验证结果见 [改进实施报告.md](改进实施报告.md)。
> 特别地：问题 1（端口表不含 7897）、问题 2（/var/minis 路径硬编码）
> 已由本次提交一并修复。

- 仓库：`git@github.com:xiaodong193/ytdlp-fast-cn.git` @ `65f2fda`（改进前基线）
- 本机：macOS 27.0.1 (darwin arm64)，Python 3.12.12 (venv)，Clash Verge（mihomo）
- 测试日期：2026-11-28
- 结论：**核心下载链路可用**；有 3 处 Linux 假设在 macOS 上不成立，已用 `run-macos.sh` 封装。

---

## 1. 环境结论（全部实测）

| 项目 | 上游要求 | 本机实际 | 处理 |
|---|---|---|---|
| Python | yt-dlp 2026.11.23 | 系统 `/usr/bin/python3` = **3.9.6**（yt-dlp 需 ≥3.11，装不上） | 建 venv：`<你的 python3.12 路径> -m venv .venv`（如 /usr/local/bin/python3.12） |
| aria2 | aria2 | 未装 | `brew install aria2` → **1.37.0**（与上游验证版本一致） |
| yt-dlp-ejs | 必需 | 未装 | venv 内 `pip install yt-dlp yt-dlp-ejs requests curl_cffi` → yt-dlp **2026.11.23** |
| node | 必需 | `~/.npm-global/bin/node` v25.5.0 | 已在 PATH |
| ffmpeg/ffprobe | 必需 | 已装（9.1） | — |
| 代理端口 | 自动探测，列表含 10808 | Clash Verge mixed-port = **7897**，**不在** `DEFAULT_PROXY_PORTS` 里 → `detect_proxy()` 返回 **None** | 必须显式 `--proxy http://127.0.0.1:7897` |
| 输出目录 | `/var/minis/attachments` | macOS 无此路径，报 `Permission denied: '/var/minis'` | 必须 `-d` 指定 |

### 网络前提
YouTube 在本网络被 DNS 污染 + SNI 阻断，直连必然失败（已实测）：

```
dig +short www.youtube.com  -> 104.244.42.197   # 污染 IP（Twitter 段）
curl https://www.youtube.com/ -> Recv failure: Connection reset by peer
curl -x http://127.0.0.1:7897 https://www.youtube.com/ -> http=200
```

出口 IP 经 Clash 多次采样稳定为 `5.34.216.154`（select 组单节点）→ 满足上游「取直链与下载必须同出口」的要求。

---

## 2. 单元测试

```
.venv/bin/python -m unittest discover -s tests -v
Ran 27 tests in 0.008s — OK
```
27/27 通过。

---

## 3. 真实下载（1080p60，Big Buck Bunny / Blender，CC-BY）

```
./ytdlp-fast.py 'https://www.youtube.com/watch?v=aqz-KE-bpKQ' \
  --proxy http://127.0.0.1:7897 -d ./downloads -f '299+140' -o 'bigbuckbunny-1080p60'
```

**退出码 0**，耗时约 127 秒，产出 `268,281,337 bytes (255.9 MB)`。

### 独立复核（不采信脚本自报）

| 检查项 | 结果 |
|---|---|
| ffprobe 流 | video h264 High **1920x1080 60/1 fps** + audio aac LC 44100Hz stereo |
| 文件时长 | **634.624580 s** vs 源元数据 635 s（差 0.38 s，< 5 s 容差） |
| 帧数 | 38074 帧 ÷ 60 fps = 634.57 s，与时长一致 |
| 全量解码 | `ffmpeg -f null -` → **0 错误**（exit 0） |
| 音频 | mean_volume −23.2 dB，max 0.0 dB，55,973,888 采样（非静音） |
| 抽帧 | 首/中/尾抽帧均正常，尾帧是影片真实结尾画面（非截断） |
| faststart | atom 顺序 ftyp → moov → free → mdat，**moov 在前** |
| 媒体负载守恒 | 本地 mdat 267,302,216 = 视频轨 mdat 257,148,223 + 音频轨 mdat 10,154,001 − 8 B（**0.0000% 差**）→ 封装零丢失 |
| 远端 Content-Length | 视频 257,619,653 / 音频 10,271,496；差值恰为原文件 moov+ftyp 开销 |

---

## 4. 断点续传（实测有效）

在下载中途 `kill -9 aria2c`，留下 **227,540,992 bytes (217 MB) 的半成品 + 89 B 控制文件**，随后用**完全相同的命令和 `-o`** 重跑：

```
[21:20:44] 下载 → bbb-resume.video.part (已有 217 MB)   ← 识别到已有进度，未重下
[21:20:45]   期望大小 245.7 MB
[21:21:13]   完成 245.7 MB
...
[21:21:27] 校验: 时长 634.6 秒 / 原视频 635.0 秒
=== script_exit=0  elapsed=59s ===
```

**关键验证**：续传产物与一次跑完的产物 **MD5 完全一致**、`cmp` 零差异
（`a0f1cbc437f184e79d6480fa8f83aa6c`）。续传 59 s vs 冷启动 127 s。

---

## 5. 截断检测 / 完整性自愈

构造「静默截断」：把 `.part` 砍到 50%，控制文件保留，重跑同命令：

```
[21:24:11] 下载 → trunc.video.part (已有 0 MB)
[21:24:12]   期望大小 0.3 MB
[21:24:18]   完成 0.3 MB
=== exit=0 ===  校验: 时长 19.1 秒 / 原视频 19.0 秒
```
→ 成品正确（解码 0 错误、时长匹配）。

**但要说明清楚这次到底是谁修好的**：日志里**没有**出现脚本自身的
「大小不符 (X != Y)，重置后重下」分支 —— 说明是 **aria2 自己**带着 
`--continue=true` 把截断的部分重新拉了回来，脚本的 size-mismatch 兜底分支**本轮未被触发**。

补充实测：**aria2 1.37.0 本身也会自检**，不依赖脚本兜底。
- 控制文件长度字段改成「已完成」但数据文件截半 → aria2 自己报
  `errorCode=1 total length mismatch. expected: 257619653, actual: 128809826`，退出码 1。
- 控制文件被篡改为更短的 uploadLength → aria2 同样以 rc=1 拒绝，不会假装成功。

结论：在 aria2 1.37.0 上「aria2 退出 0 但文件残缺」这一上游核心风险**未能复现**。
上游脚本的 Content-Length 二次校验属于**防御性冗余**，本轮实测中未观察到它被触发
（脚本的 `aria2_download` 在 rc≠0 时直接返回失败，是「失败即中止」，不是「静默产出坏文件」）。
**未验证**：上游声称的「aria2 残留 .aria2 状态文件会 rc=0 但文件残缺」场景，在 aria2 1.37.0 上无法复现，
因此该分支在此版本上究竟走不走得通，**仍属未验证**，不能据此断定上游的兜底逻辑已失效。

---

## 6. 其它模式

- `--list`：正常，列出全部格式。
- `--audio-only`：可下载。⚠️ 在旧 commit `65f2fda` 上存在扩展名/容器不符的问题，
  但**上游已在后续 commit 修复**（HEAD `112a03e` 实测输出真实 m4a/aac）。详见「问题 3」。
- `--playlist`：未测（需长时间批量抓取）。

---

## 7. 发现的 3 个问题

### 问题 1（阻塞级，macOS 专属）：自动代理探测在本机必然失败 —— **本次提交已修复**
`detect_proxy()` 的端口表 `['10808','10809','7890',...,'8080',...]` **不含 Clash Verge 实际使用的 7897**。
实测 `detect_proxy() -> None`，脚本会走到「未发现可用代理，且直连不通」直接退出。
同时端口表里的 **8080 在本机是一个普通 Python HTTP 服务（非代理）**，只是恰好探测失败才没被误选 —— 属于侥幸。

### 问题 2（阻塞级，macOS 专属）：默认输出目录是 Linux 路径 —— **本次提交已修复**
`ATTACHMENTS = "/var/minis/attachments"`，macOS 上 `os.makedirs` 直接 `Permission denied: '/var/minis'`，
**脚本连启动都失败**。必须显式 `-d`。

### 问题 3（功能缺陷）：`--audio-only` 容器与扩展名不符 —— **上游已自行修复（HEAD `112a03e`）**

⚠️ **本条结论绑定旧 commit `65f2fda`，在当前 HEAD 上已不成立。** 原始复现：

```
[21:33:49] 下载音频 (249) → .../audio-test.m4a
=== ffprobe ===
format_name=matroska,webm      ← 实际是 WebM
codec_name=opus               ← 实际是 Opus
```

即文件名叫 `.m4a`，内容却是 WebM/Opus。当时的根因是 `best_audio` 初值 `'140'`，
条件 `(f.get("abr",0) and (f.get("abr") > 128 or best_audio == "140"))` 短路，
导致最低码率的 `249` 被选中。

**上游随后把选流逻辑改为「候选集按 filesize 取最大」。在 HEAD `112a03e` 上实测重跑：**

```
[22:05:25] 下载音频 (140) → .../head-audio.m4a
=== ffprobe ===
format_name=mov,mp4,m4a,3g2,mp4   codec_name=aac   duration=19.06
```

→ 容器与扩展名一致，**该问题已解决**，不需要再改。

遗留：README 说 `--audio-only` 会「转 mp3」，**实际代码不做转码**（只是把 m4a 流存成 .m4a），
这一条仍然成立。

> 教训：任何结论都要绑定具体 commit，复核前先确认 HEAD 是否已前进。

---

## 8. 本机用法

已封装 `run-macos.sh`（把上述 3 处差异补齐，并做了代理预检）：

```bash
cd ~/Documents/ytdlp-fast-cn
./run-macos.sh "https://youtu.be/VIDEO_ID"                      # 默认 1080p
./run-macos.sh "https://youtu.be/VIDEO_ID" --quality 720
./run-macos.sh "https://youtu.be/VIDEO_ID" -f 299+140 -o myvideo
```

覆盖环境变量：`AIRMIRROR_YT_PROXY`（默认 `http://127.0.0.1:7897`）、`AIRMIRROR_YT_OUTDIR`（默认 `./downloads`）。

### ⚠️ 画质档位注意
上游 `QUALITY_MAP` 把 1080p 硬编码为 `137+140`（1080p **30fps**）。
**60fps 视频没有 137 格式**，直接用 `--quality 1080` 会报 `Requested format is not available`。
实测 Big Buck Bunny 60fps 的对应格式是 **299 (1080p60) + 140**，需显式 `-f '299+140'`。

---

## 9. 未覆盖 / 未验证

- `--playlist` 批量模式未测。
- 未测 YouTube 会员/地区限制视频、DRM 保护内容。
- 未测其他代理客户端（仅 Clash Verge）与 SOCKS5 端口（7898，仅验证 HTTP 代理可用）。
- 未测 `--connections` 不同并发值下的吞吐对比（未做基准测试）。
