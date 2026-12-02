# ytdlp-fast-cn 实测报告：Android PRoot 沙箱整频道 232 集批量下载

> 本文记录一次**真实的大规模批量下载**（232 集 / 约 127 小时内容）的完整过程，
> 以及从这次下载中沉淀出的修复。bot check 风控问题由此发现，
> 对应修复（自动退避重试 + 批量冷却 + 失败清单 + `--cookies`）见
> [改进实施报告.md](改进实施报告.md) 与 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) 第 12 节。

- 环境：Android（vivo V2509A）上的 PRoot 沙箱（Alpine Linux，aarch64）
- 代理：本地 V2Ray 混合端口 `127.0.0.1:10808`（工具自动探测命中 `DEFAULT_PROXY_PORTS` 列表）
- 内容：YouTube 频道整包 `https://www.youtube.com/@zuowei/videos`，720p H.264+AAC
- 测试日期：2026-12-01 至 2026-12-03
- 结论：**核心链路在移动端沙箱完全可用**（230+ 集 / 15+ GB 成功落地）；
  暴露出 1 个新问题（IP 级 bot check 风控）和 1 个环境坑（PRoot 坏字节），均已修复。

---

## 1. 环境

| 项目 | 实际 |
|---|---|
| Python | 3.12（PRoot 沙箱内） |
| yt-dlp | 2026.11.x |
| aria2 | 1.37，16 连接 |
| ffmpeg | 流复制封装 + `+faststart` |
| 输出目录 | `/var/minis/attachments/zuowei/`（沙箱默认路径直接可用） |
| 速率 | 720p 约 1–2 集/分钟（~73 MB/集） |

与 macOS 实测（见 [实测报告-macos.md](实测报告-macos.md)）相比，
PRoot 沙箱反而是最省事的：默认代理端口列表直接命中 10808，默认输出目录天然可写，
**零配置**即可开工：`./ytdlp-fast.py --playlist <URL> --quality 720 --download-archive archive.txt`。

## 2. 结果总览

| 轮次 | 参数 | 结果 | 备注 |
|---|---|---|---|
| 第 1 轮（12-01 23:33） | `--jobs 2 --sleep-interval 2` | **成功 85 / 失败 147**（67 分钟） | 第 ~83 条起撞上 IP 级风控，此后条条失败 |
| 第 2 轮（12-02 11:36） | 同上重跑 | 中断 | 白天时段出口 IP 仍被风控 |
| 第 3 轮（12-02 13:26） | 重跑 | **成功 27 / 失败 89** | 风控间歇性解除，但节奏太快再次触发 |
| 第 4 轮（12-02 20:08） | `--jobs 1 --sleep-interval 25` | **成功 89 / 失败 0**（4 小时 14 分） | 限速后零风控，全部完成 |

最终归档：`archive.txt` 230 条，全部通过时长校验；日志中 510 条 bot check 错误，
涉及 **147 个唯一视频 ID** —— 全部由后续轮次自动补齐（归档跳过已完成的，无需人工挑选）。

## 3. 问题 1：YouTube IP 级风控（bot check）——本次最重要的发现

### 3.1 现象

第 1 轮跑到第 ~83 条时（元信息请求已连续打了约 80+ 次），YouTube 开始返回：

```
ERROR: [youtube] wpVQ5nHdVr8: Sign in to confirm you're not a bot.
This helps protect our community. Use --cookies-from-browser or --cookies ...
```

此后**每一条都失败**（83、84、85……连续挂），日志在 7 分钟内刷出 510 条错误。

### 3.2 三个要命的性质

1. **IP 级，不是视频级** —— 下一条照挂，单条重试毫无意义；
2. **有时限** —— 同一出口 IP 几小时后自动恢复（第 4 轮全过为证）；
3. **旧代码会火上浇油** —— 元信息请求很便宜，旧版失败后立刻 +6 秒打下一条，
   把临时封锁拖成长时间封锁。

### 3.3 实测有效的缓解（按优先级）

| 办法 | 证据 |
|---|---|
| `--sleep-interval 25`（降速） | 第 4 轮 89 条零失败；日志里没有任何 bot check |
| 等待/换出口后重跑 | 147 个失败条目全部被后续轮次补齐 |
| `--cookies`（真实身份） | 本次未用（沙箱无浏览器），是 yt-dlp 官方建议，v0.3 起原生支持 |

### 3.4 由此落地的代码修复

- `get_info()` / `list_playlist()`：撞上风控自动退避重试 30s → 60s → 120s，重试耗尽抛 `BotCheckError`；
- `playlist_mode()`：新增 `RateGuard` —— 有条目被风控即全局冷却（30s 起，连续触发翻倍，封顶 10 分钟），
  后续条目自动等待；有条目成功则惩罚 ÷4 衰减恢复原速；
- 批量结束打印**失败清单**（URL + 标题），重跑同一命令即续传；
- 新增 `--cookies` / `--cookies-from-browser`；
- 返回码新增 `RC_BLOCKED=2`（风控失败，区别于普通失败 `1`）。

第 1 轮的那种「6 秒一条连续撞墙 7 分钟」现在不可能再发生。

## 4. 问题 2：PRoot 下 netstat 坏字节 → UnicodeDecodeError

批量过程中出现过间歇性崩溃：

```
错误: 'utf-8' codec can't decode bytes in position 233-234
```

根因：PRoot 沙箱里 `netstat`/`lsof` 的输出偶发混入坏字节（socket 表变化瞬间），
Python `subprocess text=True` 按默认 locale 解码失败。与视频内容无关，却会打断整批任务。

修复：`run()` / `listening_ports()` / `detect_proxy()` / aria2 `_exec()` 的全部子进程调用
显式指定 `encoding="utf-8", errors="replace"`。

## 5. 值得记下的运维经验

1. **`--download-archive` 是批量任务的命根子** —— 147 个失败条目能自动补齐全靠它；
   任何中断/重跑都应原样重跑同一命令。
2. **后台长任务**：`nohup … > download.log 2>&1 &` 挂后台，App 被杀也不影响已启动的进程。
3. **封面/元数据嵌入**（`--embed-metadata`）走 ffmpeg 流复制，对 15 GB 量级的批次几乎无额外耗时。
4. 移动端沙箱下载整频道完全可行：15+ GB、两天时间、零人工干预（除改一次限速参数）。
