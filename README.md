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

# Entire channel / playlist (see below)
./ytdlp-fast.py --playlist "https://youtube.com/@channel/videos" --quality 720
```

### Options

| Flag | Description | Default |
|---|---|---|
| `-f, --format` | Format combination, e.g. `137+140` | derived from `--quality` |
| `-o, --output` | Output filename (no extension) | video title |
| `-d, --dir` | Output directory | `/var/minis/attachments` |
| `--quality` | `best` / `1080` / `720` / `480` / `360` / `240` | `best` |
| `--playlist` | Download a whole channel or playlist | off |
| `--playlist-start` / `--playlist-end` | Slice the playlist | all |
| `--proxy` | Explicit proxy URL | auto-detected |
| `--audio-only` | Audio only (`.m4a`) | off |
| `--list` | List formats and exit | off |
| `--keep-parts` | Keep intermediate stream files | off |
| `--connections` | Concurrent segments | `16` |
| `--sleep-interval` | Seconds to wait between items (playlist mode) | `0` |

### Quality tiers

| Tier | Format IDs | Notes |
|---|---|---|
| 1080p | `137+140` | Progressive MP4, widest compatibility |
| 720p | `136+140` | |
| 480p | `135+140` | |
| 360p | `134+140` | Lowest bandwidth |

`137` is the 1080p **video** stream, `140` is the **audio** stream. They ship separately and are muxed afterwards.

---

## How it works

```
1. Detect proxy      → scan local ports, verify HTTP CONNECT works
2. Fetch metadata    → yt-dlp -J (direct first, proxy as fallback)
3. Resolve URLs      → yt-dlp -g, pinned to the SAME egress as the download
4. Download          → aria2c -x16, with Content-Length verification
5. Mux               → ffmpeg -c copy (stream copy, no re-encode)
6. Verify            → ffprobe duration vs. source duration
```

Two details that are easy to get wrong:

**Egress pinning.** Googlevideo URLs embed the resolving egress IP (`ip=…`). Resolving via direct connection and downloading via proxy yields `403 Forbidden`. This tool uses one egress for both steps.

**Stream copy, never re-encode.** `-c:v copy -c:a aac` looks harmless but forces a full audio transcode — 1.1 GB took 90 minutes and produced a truncated file when interrupted. `-c copy` does the same job in **45 seconds**.

---

## Proxy detection

Scans common local proxy ports (`10808`, `10809`, `7890`, `1080`, `8888`, …) and verifies each with a real HTTP CONNECT request.

```
[00:00:03] proxy: http://127.0.0.1:10808
```

**`aria2` only speaks HTTP proxy.** `--all-proxy=socks5://…` fails with `unrecognized proxy format`. V2Ray's `10808` is a combined HTTP+SOCKS port — use the `http://` scheme with it.

Override explicitly if auto-detection picks the wrong one:

```bash
./ytdlp-fast.py "URL" --proxy http://127.0.0.1:10808
```

> **Note on port scanning:** do not use `nc -z` to probe closed ports inside PRoot — it can hang the whole shell. This tool uses `curl` with strict timeouts in parallel batches instead.

---

## Resuming

Interrupt at any time and rerun the **same command with the same `-o` name**. Partial files and aria2's control files are reused.

```bash
./ytdlp-fast.py "URL" -o "my-video"     # first run, interrupted
./ytdlp-fast.py "URL" -o "my-video"     # resumes where it stopped
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `no usable proxy found` | Proxy off, or on an unknown port | Start the proxy; or pass `--proxy http://127.0.0.1:PORT` |
| `failed to resolve direct URL` | Proxy not running | Start the proxy, retry |
| `download failed` with empty error | DNS resolution failed | Proxy required |
| `size mismatch` | Stale aria2 state | Handled automatically — state is reset and the file re-fetched |
| `duration mismatch` | Incomplete source | Delete the `.part` and `.aria2` files, rerun |
| `n challenge solving failed` | Missing JS runtime | `apk add nodejs` and install `yt-dlp-ejs` |

---

## Verified on

- Android 17 (vivo V2509A, arm64)
- Alpine Linux 3.21 (musl, aarch64) under PRoot
- Python 3.12, yt-dlp 2026.11.23, aria2 1.37.0, ffmpeg 6.1.2
- V2Ray (HTTP+SOCKS mixed port 10808)
- Chinese mobile network (China Mobile, Sichuan)

---

## License

MIT — see [LICENSE](LICENSE).

The script wraps [yt-dlp](https://github.com/yt-dlp/yt-dlp) and [aria2](https://github.com/aria2/aria2). Respect their licenses and YouTube's Terms of Service. Use it for content you have the right to download.
