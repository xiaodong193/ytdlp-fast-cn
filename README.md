# ytdlp-fast

**English** | [中文说明](README.zh-CN.md)

[![CI](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml/badge.svg)](https://github.com/xiaodong193/ytdlp-fast-cn/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)

Fast, resilient video downloader for environments where **YouTube is blocked, DNS is poisoned, or throughput is terrible**.

Built and battle-tested inside an Android PRoot sandbox (Alpine/musl, aarch64) on a Chinese mobile network behind V2Ray — the exact conditions where `yt-dlp` alone fails or crawls.

| Scenario | Throughput | 1.1 GB file |
|---|---|---|
| `yt-dlp` alone | ~150 KB/s, DNS resolution fails | ~2 h |
| `ytdlp-fast` | ~1.6 MB/s, integrity-verified | ~12 min |

Final mux (`-c copy`, no re-encode) of the same file: **45 s**.

## Contents

- [Why this exists](#why-this-exists)
- [Features](#features)
- [Getting started](#getting-started)
  - [Requirements](#requirements)
  - [Install](#install)
- [Usage](#usage)
  - [Examples](#examples)
  - [Options](#options)
  - [Quality tiers](#quality-tiers)
  - [Output container](#output-container)
  - [Playlists and batch downloads](#playlists-and-batch-downloads)
  - [Resuming](#resuming)
  - [Config file](#config-file)
  - [Proxy](#proxy)
  - [When a video returns 403](#when-a-video-returns-403)
  - [Tracking what you have downloaded](#tracking-what-you-have-downloaded)
  - [Concurrent runs](#concurrent-runs)
- [How it works](#how-it-works)
  - [Egress pinning](#egress-pinning)
  - [Stream copy, never re-encode](#stream-copy-never-re-encode)
- [Troubleshooting](#troubleshooting)
- [Development](#development)
- [Verified on](#verified-on)
- [License](#license)

## Why this exists

The default `yt-dlp` invocation breaks down in four ways on a censored network. Each one has a specific fix, and missing any of them means the download silently produces a truncated file.

| # | Problem | Symptom | Fix here |
|---|---|---|---|
| 1 | **DNS poisoning** | `www.youtube.com` resolves to a Facebook IP; TLS handshake resets | Route through a local proxy so DNS resolves server-side |
| 2 | **SNI-level blocking** | `curl` reports `Recv failure: Connection reset by peer` | Same — traffic must exit via the proxy node |
| 3 | **Single-connection throughput** | ~150 KB/s on a 1.1 GB file = ~2 hours | `aria2c` with 16 concurrent segments (~1.6 MB/s) |
| 4 | **Silent truncation** | Output plays, but is only 45% of the original length | Verify `Content-Length` against bytes on disk |

Problem 4 is the nastiest: `ffmpeg` and `aria2` both exit with **code 0** on a partial file. Without an explicit length check you get a corrupt video that looks fine.

## Features

- **Routes everything through a local proxy** (V2Ray / Clash / sing-box), auto-detected — DNS is resolved on the proxy side, so DNS poisoning and SNI blocking stop mattering.
- **Multi-segment downloads via `aria2c`** (16 concurrent segments by default) — ~10x faster than `yt-dlp`'s single connection.
- **Verifies integrity explicitly** — checks `Content-Length` against bytes on disk, and muxed duration against source duration, because `aria2`/`ffmpeg` both exit **code 0** on truncated output.
- **Pins metadata resolution and download to the same egress** — avoids the `403 Forbidden` caused by egress-IP-bound `googlevideo` URLs.
- **Height-capped quality selection** — the itag is resolved for you, so both 30 fps and 60 fps footage download instead of failing with `Requested format is not available`.
- **Container follows the actually selected streams** — Opus audio lands in `.webm`, MP4 video paired with Opus audio falls back to `.mkv`. You never get a `.m4a` file that actually holds WebM.
- **Resumable** — interrupt at any point and rerun the same command; partial files and aria2 control files are reused.
- **Playlists & whole channels** with start/end slicing, a polite sleep interval, and parallel jobs — a YouTube bot check triggers automatic per-item back-off, a batch-wide cooldown, and a resumable failure list.
- **Exclusive lock per output target** — two processes racing on the same `-o` no longer corrupt each other.
- **The knobs yt-dlp users expect** — `--header`, `--ytdlp-arg`, `--player-client`, `--cookies`, `--config`, `--download-archive`, `--embed-metadata`, `--embed-thumbnail`.

## Getting started

### Requirements

```bash
# Alpine / Debian
apk add --no-cache aria2 ffmpeg nodejs git
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

- **Python ≥ 3.11** — current yt-dlp (2026.11.x) requires it; on 3.9/3.10 `pip` silently installs an old yt-dlp.
- **`nodejs`** — yt-dlp's JS runtime; without it YouTube's `n` challenge fails and some formats go missing.
- **`yt-dlp-ejs`** — challenge solver scripts for the same reason.
- **A working local proxy** (V2Ray / Clash / sing-box). Auto-detected; see [Proxy](#proxy).

### Install

```bash
git clone https://github.com/xiaodong193/ytdlp-fast-cn.git
cd ytdlp-fast-cn
chmod +x ytdlp-fast.py
```

> The output directory is resolved in this order: the `YTDLP_FAST_DIR` environment variable, then `/var/minis/attachments` (only if `/var/minis` exists — the PRoot convention), then `~/Downloads`. Pass `-d` to override it.

## Usage

### Examples

```bash
# Best available quality (1080p by default)
./ytdlp-fast.py "https://youtu.be/VIDEO_ID"

# Pick a quality tier
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --quality 720

# Custom filename and output directory
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "my-video" -d /path/to/output

# List available formats, download nothing
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --list

# Audio only (m4a preferred, webm when m4a is unavailable)
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --audio-only

# Write title/uploader into the file, and embed the cover image
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --embed-metadata --embed-thumbnail

# Extra HTTP headers (needed for some age/region/member-restricted videos)
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --header "Referer: https://www.youtube.com/"

# Pass options straight through to yt-dlp (extraction stage)
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --ytdlp-arg=--extractor-args --ytdlp-arg="youtube:player_client=visionos"

# If a video 403s, try another YouTube client
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --player-client visionos

# Track downloaded videos in an archive (yt-dlp compatible format)
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --download-archive ./seen.txt

# Entire channel / playlist — a sleep interval is recommended; bot-check hits
# trigger automatic cooldown back-off
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --quality 720 \
    --sleep-interval 25 --download-archive ./seen.txt

# When YouTube bot-checks your batch, fall back to your real identity
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --cookies ./cookies.txt
```

### Options

| Flag | Description | Default |
|---|---|---|
| `-f, --format` | yt-dlp format selector, e.g. `137+140` or `bv*[height<=1080]+ba` | derived from `--quality` |
| `-o, --output` | Output filename (no extension) | video title |
| `-d, --dir` | Output directory | `YTDLP_FAST_DIR` → `/var/minis/attachments` → `~/Downloads` |
| `--quality` | `best` / `1080` / `720` / `480` / `360` / `240` | `best` |
| `--proxy` | Explicit proxy URL; `socks5://` is rewritten to `http://` | auto-detected |
| `--audio-only` | Audio only (m4a preferred, webm fallback) | off |
| `--list` | List formats and exit | off |
| `--keep-parts` | Keep intermediate stream files | off |
| `--connections` | Concurrent segments per file | `16` |
| `--playlist` | Download a whole channel or playlist | off |
| `--playlist-start` | First item index | `1` |
| `--playlist-end` | Last item index | all |
| `--sleep-interval` | Seconds to wait between items (playlist mode); ≥25 recommended | `0` |
| `--jobs` | Parallel downloads in playlist mode | `1` (serial) |
| `--config` | Config file path | `~/.config/ytdlp-fast/config` |
| `--download-archive` | Archive file; already-downloaded entries are skipped | none |
| `--player-client` | YouTube player client (`web`/`tv`/`visionos`/`android_vr`) | yt-dlp default |
| `--cookies` | cookies.txt in Netscape format; bypass the bot check with your real identity | none |
| `--cookies-from-browser` | Read cookies straight from a browser (`chrome`/`firefox`/`edge`/…) | none |
| `--debug` | Print full tracebacks on errors (for debugging) | off |
| `--ytdlp-arg` | Pass an extra argument to yt-dlp (repeatable) | none |
| `--header` | Extra HTTP header `"Name: value"` (repeatable) | none |
| `--embed-metadata` | Write title/uploader into the file | off |
| `--embed-thumbnail` | Embed the cover image | off |

### Quality tiers

Tiers are expressed as **height caps plus a container/codec preference**, not as fixed format IDs:

| Tier | Selector | Notes |
|---|---|---|
| 1080p | `bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | H.264 MP4 + AAC, widest compatibility |
| 720p | `bv*[height<=720][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 480p | `bv*[height<=480][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | |
| 360p | `bv*[height<=360][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | Lower bandwidth |
| 240p | `bv*[height<=240][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | Lowest bandwidth |

**Why not hardcoded itags.** YouTube format IDs are per-video, not universal: `137` is 1080p**30fps**, but a 60fps video's 1080p is `299`. Pinning `137+140` makes `--quality 1080` fail outright on 60fps footage with `Requested format is not available`. Letting yt-dlp resolve the itag from a height cap works for both.

Measured on live videos (re-checked 2026-11-29, yt-dlp 2026.11.23): 60 fps selects `299+140`, 25 fps selects `137+140`, and the 240p tier selects `133+140`.

If you prefer explicit control, `-f` still takes a raw selector and passes it straight through.

### Output container

The output extension follows the **actually selected streams**, not a hardcoded name:

- audio resolves to Opus/WebM → written as `.webm`
- audio resolves to AAC/M4A → written as `.m4a`
- MP4 video paired with Opus audio (MP4 cannot carry Opus) → falls back to `.mkv`

No more "the file is called `.m4a` but the bytes inside are WebM" mismatches.

### Playlists and batch downloads

Download an entire channel or playlist, with start/end slicing:

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --playlist-start 10 --playlist-end 50 \
    --quality 720 --sleep-interval 2
```

Use `--jobs N` to run N downloads in parallel. Every target still gets its own lock, so parallel jobs never fight over the same file.

[`examples/batch-download.sh`](examples/batch-download.sh) wraps playlist mode with a size estimate, disk-space check, and confirmation prompt. It is restartable — rerun it after an interruption and it skips everything already downloaded in full:

```bash
./examples/batch-download.sh "https://youtube.com/@channel/videos" 720 ./downloads
```

### Resuming

Interrupt at any time and rerun the **same command with the same `-o` name**. Partial files and aria2's control files are reused.

```bash
./ytdlp-fast.py "URL" -o "my-video"     # first run, interrupted
./ytdlp-fast.py "URL" -o "my-video"     # resumes where it stopped
```

### Config file

Defaults can live in `~/.config/ytdlp-fast/config` (override the path with `--config` or `YTDLP_FAST_CONFIG`). One option per line; `#` starts a comment:

```
# ~/.config/ytdlp-fast/config
--quality 720
--proxy http://127.0.0.1:7897
--header "Referer: https://www.youtube.com/"
```

**Command line wins over the config file.** Values containing spaces need quotes.

### Proxy

Scans common local proxy ports (Clash Verge `7897`, Clash `7890`, V2Ray `10808`, …), keeps only the ones actually listening on this machine, and verifies each with a real HTTP CONNECT request.

```
[00:00:03] proxy: http://127.0.0.1:10808
```

**`aria2` only speaks HTTP proxy.** `--all-proxy=socks5://…` fails with `unrecognized proxy format`. This tool rewrites `socks5://`/`socks5h://`/`socks4://` to `http://` for you (V2Ray/Clash mixed ports speak both), and a bare `7897` or `127.0.0.1:7897` is accepted too.

> **Caveat:** that rewrite only works on a **mixed** port (one that serves both
> HTTP and SOCKS). On Clash Verge the mixed port is `7897`; `7898` is
> **SOCKS-only**, so passing `socks5://127.0.0.1:7898` will be rewritten to
> `http://…:7898` and fail. Use the mixed port for HTTP/SOCKS alike.

Override explicitly if auto-detection picks the wrong one:

```bash
./ytdlp-fast.py "URL" --proxy http://127.0.0.1:10808
```

> **Note on port scanning:** do not use `nc -z` to probe closed ports inside PRoot — it can hang the whole shell. This tool uses `curl` with strict timeouts in parallel batches instead. On Linux it reads `/proc/net/tcp`; on macOS it falls back to `netstat -an`.

### When a video returns 403

Some videos reject the default player client with HTTP 403 while other
clients work fine. This is a YouTube-side decision, not a network problem — the
same URL downloads correctly through plain yt-dlp.

Pick a different client:

```bash
./ytdlp-fast.py "URL" --player-client visionos
```

Verified on `Vh4O04Bpovw` (re-checked 2026-11-29): `visionos` downloaded
316.9 MB / 969.04 s, 1920×1080 h264 + AAC, full decode with no errors. The
default path failed on that video *intermittently* — three attempts died in
aria2 with a transfer error while the same media URL answered HTTP 206 when
re-fetched a minute later, and a retry then succeeded. The rejection comes
and goes: retry first, switch client if it persists. Full details in
[docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

### Tracking what you have downloaded

`--download-archive` records the ID of every successfully downloaded video and
skips those on the next run — useful for a channel that grows over time.

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --download-archive ./seen.txt
```

The file format is yt-dlp's (`youtube <video_id>` per line), so the same
archive can be shared with `yt-dlp --download-archive`.

### Concurrent runs

Every output target gets an exclusive lock (`.lock` file next to it). Two
processes racing on the same `-o` no longer corrupt each other — the second
one skips the target instead of deleting the first one's `.part` file
mid-remux. The lock key follows `--output`, so two different URLs targeting
the same name are still mutually exclusive.

## How it works

```
1. Detect proxy      → scan local proxy ports, verify HTTP CONNECT works
2. Resolve formats   → yt-dlp -J -f <selector>, direct first, proxy as fallback
3. Download          → aria2c -x16, with Content-Length verification
4. Mux               → ffmpeg -c copy (stream copy, no re-encode)
5. Verify            → ffprobe duration vs. source duration
```

One yt-dlp call resolves both the metadata and the selected streams, so the format that gets downloaded is exactly the format that was described.

### Egress pinning

Googlevideo URLs embed the resolving egress IP (`ip=…`). Resolving via direct connection and downloading via proxy yields `403 Forbidden`. This tool uses one egress for both steps.

### Stream copy, never re-encode

`-c:v copy -c:a aac` looks harmless but forces a full audio transcode — 1.1 GB took 90 minutes and produced a truncated file when interrupted. `-c copy` does the same job in **45 seconds**.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `no usable proxy found` | Proxy off, or on an unknown port | Start the proxy; or pass `--proxy http://127.0.0.1:PORT` |
| `failed to resolve direct URL` | Proxy not running | Start the proxy, retry |
| `download failed` with empty error | DNS resolution failed | Proxy required |
| `size mismatch` | Stale aria2 state | Handled automatically — state is reset and the file re-fetched |
| `duration mismatch` | Incomplete source | Delete the `.part` and `.aria2` files, rerun |
| `n challenge solving failed` | Missing JS runtime | Install nodejs and `yt-dlp-ejs` |
| `Requested format is not available` | A format ID that this video does not have | Use `--quality` (height-capped) instead of a hardcoded `-f` |
| `Permission denied: '/var/minis'` | Linux-only default output path | Pass `-d`, or set `YTDLP_FAST_DIR` |
| HTTP 403 on the media URL | YouTube rejected the default `web` client | Add `--player-client visionos` |
| `Sign in to confirm you're not a bot` | YouTube IP-level bot check | Single items retry with back-off automatically; batches cool down automatically. For manual mitigation see below |

### When a batch hits the YouTube bot check

Measured on a 232-episode whole-channel download: after ~80 rapid metadata
requests, YouTube starts bot-checking the **entire egress IP** — every
subsequent item fails. Retrying a single item does not help, and hammering
on at the same pace only makes it worse.

What the tool does automatically (v0.3+):

1. **Per-item back-off**: a metadata request that hits the bot check retries
   after 30s → 60s → 120s;
2. **Batch cooldown**: an item that still fails marks a global cooldown
   (30s first, doubling per consecutive hit, capped at 10 minutes). Queued
   items wait it out instead of hammering; successful items decay the
   penalty so the original pace is restored gradually;
3. **Failure list**: at the end the batch prints the URLs of every failed
   item — **rerun the same command to resume** (`--download-archive` skips
   completed items).

Manual mitigation, in order of effectiveness:

| Approach | Command |
|---|---|
| Use your real identity | `--cookies cookies.txt` (Netscape format from a browser extension) or `--cookies-from-browser chrome` |
| Slow down | `--sleep-interval 25` (measured: ≥25s essentially stops the bot check) |
| Change egress IP | Switch proxy node, rerun the same command — completed items are skipped |

For the full story on *why* each workaround exists (DNS poisoning, SNI blocking, egress pinning, silent truncation, PRoot port-probe hangs), see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Development

```bash
python -m unittest discover -s tests -v   # unit tests
ruff check .                              # lint (ruleset pinned in pyproject.toml)
```

CI runs the test suite, a CLI smoke test, and lint on Python 3.11–3.13 (Ubuntu)
and Python 3.12 (macOS).

## Verified on

- Android 17 (vivo V2509A, arm64)
- Alpine Linux 3.21 (musl, aarch64) under PRoot
- macOS 27.0.1 (arm64), Clash Verge (mihomo mixed port 7897)
- Python 3.12, yt-dlp 2026.11.23, aria2 1.37.0, ffmpeg 9.1
- V2Ray (HTTP+SOCKS mixed port 10808)
- Chinese mobile network (China Mobile, Sichuan)

## License

MIT — see [LICENSE](LICENSE).

The script wraps [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [aria2](https://github.com/aria2/aria2). Respect their licenses and YouTube's Terms of Service. Use it for content you have the right to download.
