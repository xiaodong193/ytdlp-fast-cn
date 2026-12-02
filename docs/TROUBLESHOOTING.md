# Troubleshooting: Censored & Constrained Networks

Detailed notes on *why* each workaround exists. The symptom is usually
misleading — the error message points at the network, but the cause is often
one layer down.

---

## 1. DNS poisoning

**Symptom**

```
$ nslookup www.youtube.com
Address: 157.240.7.20        # ← a Facebook IP
```

Every public resolver you query returns a **plausible but wrong** A record.
The hijacked IP belongs to an unrelated provider, so TCP connects to something
that is not YouTube.

**Why DoH doesn't save you**

```
$ curl -s "https://dns.alidns.com/resolve?name=www.youtube.com&type=A"
{"Answer":[{"data":"199.59.148.97"}]}   # ← still fake (Twitter range)
```

The poisoned answer is injected on the way *out*, regardless of whether the
query is encrypted. Even the upstream DoH provider's response is tampered
with before it reaches you.

**Fix**

Let the proxy resolve the hostname. The DNS query is then sent from the
proxy node, in a country where the answer is legitimate:

```bash
curl --socks5-hostname 127.0.0.1:10808 https://www.youtube.com/
```

Note `--socks5-hostname`, not `--socks5`. The latter resolves locally and
hands the proxy an IP it cannot use.

---

## 2. SNI-level TLS blocking

**Symptom**

```
curl: (35) Recv failure: Connection reset by peer
```

The TLS handshake starts, then the connection dies. This is DPI matching the
**Server Name Indication** extension — the hostname in cleartext inside the
TLS ClientHello.

**TLS fingerprint spoofing does not help**

```python
from curl_cffi import requests
requests.Session(impersonate="chrome").get("https://www.youtube.com/")
# → SSLError: Recv failure: Connection reset by peer
```

Impersonating a browser's JA3/JA4 fingerprint gets you past naive
fingerprinting, but not past SNI matching. The hostname alone is enough to
block.

**Fix**

Same as above — the traffic must leave through the proxy node.

---

## 3. `aria2` only speaks HTTP proxy

**Symptom**

```
Exception: [AbstractOptionHandler.cc:69] errorCode=28
  -> errorCode=1 unrecognized proxy format
```

aria2 accepts `http://`, `https://`, `ftp://`, `socks://` (in some builds) —
but **not** `socks5://` as an `all-proxy` value, and it will not accept the
SOCKS5 *remote-DNS* semantics you need anyway.

**Fix**

V2Ray's `10808` is a **combined HTTP + SOCKS** port. Use the HTTP scheme:

```bash
aria2c --all-proxy=http://127.0.0.1:10808 ...
```

This also solves the DNS problem, because the HTTP CONNECT request carries
the hostname as a domain rather than a pre-resolved IP.

---

## 4. Egress IP is pinned in the URL

**Symptom**

```
HTTP/1.1 403 Forbidden
```

after you resolve a URL on one path and download it on another.

**Why**

Googlevideo URLs embed the resolver's egress IP:

```
https://rr13---sn-xxx.googlevideo.com/videoplayback?...&ip=188.208.110.110&...
```

If you resolve through a proxy (exit IP `188.208.110.110`) but download
directly (exit IP `111.55.145.55`), the signature does not match your
address and YouTube rejects the request.

**Fix**

Resolve **and** download through the same egress. Do not "optimize" by
resolving directly and downloading via proxy.

---

## 5. Silent truncation — the dangerous one

**Symptom**

The output file plays fine. It is just… short. 3 h 49 m of content became
1 h 30 m. `ffprobe` reports a valid duration, and `aria2` exited `0`.

**Two separate causes**

**(a) `aria2` trusting stale state.** If a `.aria2` control file survives from
an interrupted run, aria2 concludes the download is already finished and
skips it:

```bash
$ aria2c ...   # returns rc=0 in 2 seconds
$ ls -l out.part
-rw-r--r-- 1 root root 18294110   # ← 18 MB, expected 88 MB
```

**Fix:** compare bytes on disk against `Content-Length`; delete the `.aria2`
control file and re-fetch when they disagree.

**(b) `ffmpeg` re-encoding instead of copying.** This one is easy to miss
because `-c:v copy` *looks* like it disables everything:

```bash
# WRONG — the -c:a aac flag silently forces a full audio transcode
ffmpeg -i v.mp4 -i a.m4a -c:v copy -c:a aac -b:a 192k out.mp4
# → 1.1 GB took 90 minutes and produced 373 MB of 891 MB before being killed

# RIGHT — pure stream copy
ffmpeg -i v.mp4 -i a.m4a -map 0:v:0 -map 1:a:0 -c copy out.mp4
# → 45 seconds, byte-for-byte complete
```

**Fix:** `-c copy` for both streams. Add `-map` explicitly so you control
which tracks land in the output.

---

## 6. PRoot hangs on port probes

**Symptom**

`nc -z 127.0.0.1 10808` — fine. `nc -z 127.0.0.1 10809` — the entire shell
freezes, no output, no timeout. Every subsequent command hangs too.

**Why**

Probing a closed port inside PRoot can wedge the syscall interception layer.
The shell is not dead; it is blocked behind the stuck probe.

**Also affected:** reading `/proc/net/tcp` inside the sandbox shows nothing,
because PRoot does not expose the host's network namespace.

**Fix**

Probe with `curl` instead — it has its own timeout, and a refused connection
returns immediately:

```bash
for p in 10808 10809 7890; do
  curl -s -o /dev/null --max-time 6 -x "http://127.0.0.1:$p" \
       https://www.youtube.com/ && echo "OK $p"
done
```

Run these in parallel batches rather than serially — serial probing of 14
candidate ports at 6 s each is a 90-second stall before you learn anything.

### Which ports to probe

The candidate list is, in priority order:

| Port | Client |
|---|---|
| `7897` | Clash Verge / mihomo (mixed) |
| `7893` | mihomo (alt mixed) |
| `7899` | Clash Verge (HTTP) |
| `7890`, `7891`, `7892` | Clash classic |
| `10808`, `10809` | V2Ray / Xray (mixed) |
| `1080`, `1081`, `1087` | various |
| `8888`, `8080`, `8118`, `20171`, `20172`, `2080`, `3128` | misc HTTP proxies |

> **macOS note:** the proxy core usually runs as **root** (Clash Verge's
> `verge-mihomo`). A non-root `lsof` cannot see those sockets, so it will
> report your working proxy port as *not listening*. The script therefore
> reads listening ports from `/proc/net/tcp` (Linux) or `netstat -an`
> (macOS), and treats the result as a **preference, never a filter** — if the
> preferred subset yields nothing, it rescans the full list.

---

## 7. JS challenge fails

**Symptom**

```
WARNING: [youtube] n challenge solving failed: Some formats may be missing.
```

**Fix**

yt-dlp needs a JavaScript runtime and the challenge solver scripts:

```bash
apk add --no-cache nodejs
python3 -m pip install --break-system-packages yt-dlp-ejs
python3 -m yt_dlp --js-runtimes node ...
```

Deno also works, but upstream publishes **glibc** builds only — on Alpine/musl
you must use Node.

---

## 8. Throughput comparison

Same file, same proxy node, same network:

| Method | Speed | 1.1 GB file |
|---|---|---|
| `yt-dlp` (single connection) | ~150 KB/s | ~2 h |
| `aria2c -x16` (16 segments) | ~1.6 MB/s | ~12 min |

Segment count matters more than anything else:

```bash
aria2c -x16 -s16 -k1M --all-proxy=http://127.0.0.1:10808 <url>
```

`-x16` = max connections per server, `-s16` = splits per download,
`-k1M` = minimum split size.

---

## 9. Resume semantics

aria2's `--continue=true` resumes **only** if the control file and the data
file are both present and consistent. Deleting either one starts over.

For playlist batches, check the final file's duration against the source
metadata instead — a file whose duration is within a couple of seconds is
complete, and can be skipped on the next run.

---

## 10. `Requested format is not available`

**Symptom**

```
ERROR: [youtube] VIDEO_ID: Requested format is not available. Use --list-formats for a list of available formats.
```

**Why**

YouTube format IDs are **per-video**, not universal. `137` is 1080p**30fps**,
but a 60fps video's 1080p is `299`, and a video that was never transcoded to
1080p may not have `137` at all. Pinning an ID therefore fails on exactly
the videos people care about.

**Fix**

Use the height-capped tiers instead of a hardcoded `-f`:

```bash
./ytdlp-fast.py "URL" --quality 1080
```

The tier is expanded into a selector such as

```
bv*[height<=1080][ext=mp4][vcodec^=avc1]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]
```

which yt-dlp resolves against the actual format list. Note the `[ext=mp4]`
and `[vcodec^=avc1]` constraints — without them yt-dlp may pick AV1/VP9
(`399+258`), which many players and editors handle poorly.

Keep `-f` for when you want a specific format and know the video has it.

---

## 11. The media URL returns 403

**Symptom**

Metadata resolves fine (title, duration, formats all show up), but the download
dies with:

```
errorCode=22 The response status is not successful. status=403
```

**Why**

YouTube rejected the media URL for the **player client** that resolved it.
The default `web` client is the most heavily rate-limited; some videos are
simply not served to it. This is a YouTube-side decision — the same URL
downloads correctly through plain yt-dlp, which may pick a different client.

It is **not** a DNS, proxy, or egress problem: the URL embeds the resolving
egress IP (`ip=...`), and that IP matches the proxy's exit.

**Fix**

Pick a different client:

```bash
./ytdlp-fast.py "URL" --player-client visionos
```

Verified on `Vh4O04Bpovw` (Yes Theory, 16:09) — re-checked 2026-11-29:

- `--player-client visionos` → clean download: **969.04 s, 316.9 MB**,
  1920×1080 h264 + AAC, full decode with no errors.
- The default client path failed **intermittently** on that same video:
  three attempts died in aria2 with a transfer error, while the very same
  media URL answered HTTP 206 when re-fetched a minute later — and a retry
  of the whole command then succeeded (969 s / 316.9 MB).

The rejection is YouTube-side and comes and goes. It is neither a permanent
block nor a DNS/proxy/egress problem. When you hit it: retry the command
first, and switch client if it keeps failing.

Clients worth trying: `visionos`, `tv`, `web_safari`, `mweb`.
(`android_vr` needs a PO token and will refuse outright.)

For anything beyond client selection, `--ytdlp-arg` passes options straight
through to yt-dlp during the metadata stage:

```bash
./ytdlp-fast.py "URL" --ytdlp-arg=--extractor-args \
    --ytdlp-arg="youtube:player_client=visionos"
```

> Note: `--ytdlp-arg` takes the **flag name as one argument and its value as
> another**. Passing only the value makes yt-dlp treat it as a URL
> (`Unsupported url scheme: youtube`).

---

## 12. YouTube bot check on batches ("Sign in to confirm you're not a bot")

Measured during a real 232-episode whole-channel download at ~2 items/min:
after roughly 80 metadata requests, YouTube flags the **egress IP** and every
subsequent item fails with:

```
ERROR: [youtube] <id>: Sign in to confirm you're not a bot.
This helps protect our community. Use --cookies-from-browser or --cookies ...
```

Three properties make this nasty:

- It is **IP-level**, not per-video — the next item fails just as hard.
- It is **time-limited** — the same IP succeeds again minutes later.
- The failure mode encourages abuse of yourself: metadata requests are cheap,
  so a naive loop keeps asking every ~6 s and turns a temporary block into a
  long one.

### What the tool does about it

1. **Per-item back-off** — a metadata request that hits the bot check retries
   with 30s → 60s → 120s waits before giving up.
2. **Batch-wide cooldown** (`RateGuard`) — an item that exhausts its retries
   marks a global cooldown starting at 30 s, doubling per consecutive hit,
   capped at 10 min. Queued items sleep through it; every successful item
   decays the penalty (÷4) so normal pace is restored gradually.
3. **Failure list at the end** — failed item URLs are printed, and rerunning
   the same command resumes cleanly because of `--download-archive`.
4. **One hint, once** — the cookies/sleep-interval/egress advice prints a
   single time instead of once per failed item.

### What you should do about it

In order of effectiveness (measured on the same 232-episode run):

| Order | Approach | Why |
|---|---|---|
| 1 | `--cookies cookies.txt` or `--cookies-from-browser chrome` | Requests carry your real session; the bot check essentially disappears |
| 2 | `--sleep-interval 25` (or higher) | The slow re-run at 25 s/item downloaded ~90 items with **zero** bot-check hits |
| 3 | Switch proxy node, rerun | New egress IP resets the counter; the archive skips completed items |

Single-video mode also benefits: `get_info` retries through the same back-off
schedule, and raises a typed `BotCheckError` so callers can distinguish
"blocked" from "broken".

---

## 13. When everything is blocked

If DNS poisoning, SNI blocking, and egress pinning all hit at once, the
egress IP embedded in the URL will not match any local path you can take.
Options, in order of preference:

1. Change the proxy node — a different exit IP yields a different signature.
2. Resolve *and* download through the proxy, never mixing paths.
3. Use a service that returns pre-signed media URLs bound to your own egress.
