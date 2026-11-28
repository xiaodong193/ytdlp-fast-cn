# ytdlp-fast

Fast, resilient video downloader for environments where **YouTube is blocked, DNS is poisoned, or throughput is terrible**.

Built and battle-tested inside an Android PRoot sandbox (Alpine/musl, aarch64) on a Chinese mobile network behind V2Ray — the exact conditions where `yt-dlp` alone fails or crawls.

```
yt-dlp alone     →  ~150 KB/s, DNS resolution fails
ytdlp-fast        →  ~1.6 MB/s, 10x faster, integrity-verified
```

---

## Why this exists

The default `yt-dlp` invocation breaks down in four ways on a censored network. Each one has a specific fix, and missing any of them means the download silently produces a truncated file.

| # | Problem | Symptom | Fix here |
|---|---|---|---|
| 1 | **DNS poisoning** | `www.youtube.com` resolves to a Facebook IP; TLS handshake resets | Route through a local proxy so DNS resolves server-side |
| 2 | **SNI-level blocking** | `curl` reports `Recv failure: Connection reset by peer` | Same — traffic must exit via the proxy node |
| 3 | **Single-connection throughput** | ~150 KB/s on a 1.1 GB file = ~2 hours | `aria2c` with 16 concurrent segments (~1.6 MB/s) |
| 4 | **Silent truncation** | Output plays, but is only 45% of the original length | Verify `Content-Length` against bytes on disk |

Problem 4 is the nastiest: `ffmpeg` and `aria2` both exit with **code 0** on a partial file. Without an explicit length check you get a corrupt video that looks fine.

---

## Requirements

```bash
# Alpine / Debian
apk add --no-cache aria2 ffmpeg nodejs git
python3 -m pip install --break-system-packages yt-dlp yt-dlp-ejs requests curl_cffi
```

- **Python ≥ 3.11** — current yt-dlp (2026.11.x) requires it; on 3.9/3.10 `pip` silently installs an old yt-dlp.
- **`nodejs`** — yt-dlp's JS runtime; without it YouTube's `n` challenge fails and some formats go missing.
- **`yt-dlp-ejs`** — challenge solver scripts for the same reason.
- **A working local proxy** (V2Ray / Clash / sing-box). Auto-detected; see below.

---

## Install

```bash
git clone https://github.com/<you>/ytdlp-fast-cn.git
cd ytdlp-fast-cn
chmod +x ytdlp-fast.py
```

---

## Usage

```bash
# Best available quality (1080p by default)
./ytdlp-fast.py "https://youtu.be/VIDEO_ID"

# Pick a quality tier
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --quality 720

# Custom filename
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -o "my-video"

# Output directory
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" -d /path/to/output

# List available formats, download nothing
./ytdlp-fast.py "https://youtu.be/VIDEO_ID" --list

# Audio only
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

# Entire channel / playlist (see below)
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --quality 720
```

### Options

| Flag | Description | Default |
|---|---|---|
| `-f, --format` | yt-dlp format selector, e.g. `137+140` or `bv*[height<=1080]+ba` | derived from `--quality` |
| `-o, --output` | Output filename (no extension) | video title |
| `-d, --dir` | Output directory | `/var/minis/attachments`, else `~/Downloads` |
| `--quality` | `best` / `1080` / `720` / `480` / `360` / `240` | `best` |
| `--playlist` | Download a whole channel or playlist | off |
| `--playlist-start` / `--playlist-end` | Slice the playlist | all |
| `--jobs` | Parallel downloads in playlist mode | `1` (serial) |
| `--proxy` | Explicit proxy URL | auto-detected |
| `--audio-only` | Audio only | off |
| `--list` | List formats and exit | off |
| `--keep-parts` | Keep intermediate stream files | off |
| `--connections` | Concurrent segments per file | `16` |
| `--sleep-interval` | Seconds to wait between items (playlist mode) | `0` |
| `--config` | Config file path | `~/.config/ytdlp-fast/config` |
| `--player-client` | YouTube player client (`web`/`tv`/`visionos`/`android_vr`) | yt-dlp default |
| `--download-archive` | Archive file; already-downloaded entries are skipped | none |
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
| 360p | `bv*[height<=360][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/…` | Lowest bandwidth |

**Why not hardcoded itags.** YouTube format IDs are per-video, not universal: `137` is 1080p**30fps**, but a 60fps video's 1080p is `299`. Pinning `137+140` makes `--quality 1080` fail outright on 60fps footage with `Requested format is not available`. Letting yt-dlp resolve the itag from a height cap works for both.

If you prefer explicit control, `-f` still takes a raw selector and passes it straight through.

### Output container

The output extension follows the **actually selected streams**, not a hardcoded name — an audio-only download that resolves to Opus/WebM is written as `.webm`, and an MP4 video paired with Opus audio falls back to `.mkv` (MP4 cannot carry Opus).

---

## How it works

```
1. Detect proxy      → scan local proxy ports, verify HTTP CONNECT works
2. Resolve formats   → yt-dlp -J -f <selector>, direct first, proxy as fallback
3. Download          → aria2c -x16, with Content-Length verification
4. Mux               → ffmpeg -c copy (stream copy, no re-encode)
5. Verify            → ffprobe duration vs. source duration
```

One yt-dlp call resolves both the metadata and the selected streams, so the format that gets downloaded is exactly the format that was described.

Two details that are easy to get wrong:

**Egress pinning.** Googlevideo URLs embed the resolving egress IP (`ip=…`). Resolving via direct connection and downloading via proxy yields `403 Forbidden`. This tool uses one egress for both steps.

**Stream copy, never re-encode.** `-c:v copy -c:a aac` looks harmless but forces a full audio transcode — 1.1 GB took 90 minutes and produced a truncated file when interrupted. `-c copy` does the same job in **45 seconds**.

---

## Proxy detection

Scans common local proxy ports (Clash Verge `7897`, Clash `7890`, V2Ray `10808`, …), keeps only the ones actually listening on this machine, and verifies each with a real HTTP CONNECT request.

```
[00:00:03] proxy: http://127.0.0.1:10808
```

**`aria2` only speaks HTTP proxy.** `--all-proxy=socks5://…` fails with `unrecognized proxy format`. This tool rewrites `socks5://`/`socks5h://` to `http://` for you (V2Ray/Clash mixed ports speak both), and a bare `7897` or `127.0.0.1:7897` is accepted too.

> **Caveat:** that rewrite only works on a **mixed** port (one that serves both
> HTTP and SOCKS). On Clash Verge the mixed port is `7897`; `7898` is
> **SOCKS-only**, so passing `socks5://127.0.0.1:7898` will be rewritten to
> `http://…:7898` and fail. Use the mixed port for HTTP/SOCKS alike.

Override explicitly if auto-detection picks the wrong one:

```bash
./ytdlp-fast.py "URL" --proxy http://127.0.0.1:10808
```

> **Note on port scanning:** do not use `nc -z` to probe closed ports inside PRoot — it can hang the whole shell. This tool uses `curl` with strict timeouts in parallel batches instead. On Linux it reads `/proc/net/tcp`; on macOS it falls back to `lsof`.

---

## When a video returns 403

Some videos reject the default `web` player client with HTTP 403 while other
clients work fine. This is a YouTube-side decision, not a network problem — the
same URL downloads correctly through plain yt-dlp.

Pick a different client:

```bash
./ytdlp-fast.py "URL" --player-client visionos
```

Verified: one video returned 403 with `web` and downloaded fine (316.9 MB,
969 s, decode clean) with `visionos`.

---

## Tracking what you have downloaded

`--download-archive` records the ID of every successfully downloaded video and
skips those on the next run — useful for a channel that grows over time.

```bash
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" \
    --download-archive ./seen.txt
```

The file format is yt-dlp's (`youtube <video_id>` per line), so the same
archive can be shared with `yt-dlp --download-archive`.

---

## Config file

Defaults can live in `~/.config/ytdlp-fast/config` (override the path with `--config` or `YTDLP_FAST_CONFIG`). One option per line; `#` starts a comment:

```
# ~/.config/ytdlp-fast/config
--quality 720
--proxy http://127.0.0.1:7897
--header "Referer: https://www.youtube.com/"
```

**Command line wins over the config file.** Values containing spaces need quotes.

---

## Resuming

Interrupt at any time and rerun the **same command with the same `-o` name**. Partial files and aria2's control files are reused.

```bash
./ytdlp-fast.py "URL" -o "my-video"     # first run, interrupted
./ytdlp-fast.py "URL" -o "my-video"     # resumes where it stopped
```

---

## Concurrent runs

Every output target gets an exclusive lock (`.lock` file next to it). Two processes racing on the same `-o` no longer corrupt each other — the second one skips the target instead of deleting the first one's `.part` file mid-remux.

In playlist mode, `--jobs N` runs N downloads in parallel; the same lock keeps identical targets safe.

---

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

---

## Verified on

- Android 17 (vivo V2509A, arm64)
- Alpine Linux 3.21 (musl, aarch64) under PRoot
- macOS 27.0.1 (arm64), Clash Verge (mihomo mixed port 7897)
- Python 3.12, yt-dlp 2026.11.23, aria2 1.37.0, ffmpeg 9.1
- V2Ray (HTTP+SOCKS mixed port 10808)
- Chinese mobile network (China Mobile, Sichuan)

---

## License

MIT — see [LICENSE](LICENSE).

The script wraps [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [aria2](https://github.com/aria2/aria2). Respect their licenses and YouTube's Terms of Service. Use it for content you have the right to download.
