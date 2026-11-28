#!/usr/bin/env bash
#
# Batch-download a YouTube channel or playlist.
#
# The script is restartable: rerun it after an interruption and it skips
# everything already downloaded in full.
#
# Usage:
#   ./batch-download.sh <channel-or-playlist-url> [quality] [output-dir] [extra ytdlp-fast.py args...]
#
# Examples:
#   ./batch-download.sh "https://youtube.com/@channel/videos"
#   ./batch-download.sh "https://youtube.com/@channel/videos" 720 ./out
#   ./batch-download.sh "https://youtube.com/@channel/videos" 720 ./out --proxy http://127.0.0.1:7897

set -euo pipefail

URL="${1:?usage: batch-download.sh <url> [quality] [output-dir] [extra args...]}"
QUALITY="${2:-720}"
OUTDIR="${3:-./downloads}"
shift $(( $# < 3 ? $# : 3 ))   # drop the three positionals; keep the extras
EXTRA=("$@")
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOWNLOADER="$HERE/../ytdlp-fast.py"

if [[ ! -f "$DOWNLOADER" ]]; then
  echo "找不到 $DOWNLOADER" >&2
  exit 1
fi

mkdir -p "$OUTDIR"

echo "=========================================="
echo " URL      : $URL"
echo " Quality  : $QUALITY"
echo " Output   : $OUTDIR"
echo " Extra    : ${EXTRA[*]:-<none>}"
echo "=========================================="

# Count what we're up against, and how much disk it will take.
# --list in playlist mode prints one line per entry, prefixed with a
# timestamp — count those, not bare numbers.
echo "Probing channel size..."
COUNT=$("$DOWNLOADER" --playlist "$URL" --list 2>/dev/null \
        | grep -cE '\[.+\][[:space:]]+[0-9]+\.' || echo 0)
if [[ "$COUNT" -eq 0 ]]; then
  echo "⚠️  没数到条目 —— 可能是代理没开，或该播放列表不可访问。" >&2
fi
echo "Found $COUNT videos."

if [[ "$COUNT" -gt 0 ]]; then
  echo "Estimated size (720p): $((COUNT * 60)) MB"
  df -h "$OUTDIR" | tail -1
fi

read -r -p "Start downloading? [y/N] " ans
case "$ans" in
  [yY]|[yY][eE][sS]) ;;
  *) echo "Aborted."; exit 0 ;;
esac

# --sleep-interval keeps you polite to the platform; without it a 200-video
# channel is a tight loop of requests.
"$DOWNLOADER" \
    --playlist "$URL" \
    --quality "$QUALITY" \
    -d "$OUTDIR" \
    --sleep-interval 2 \
    "${EXTRA[@]+"${EXTRA[@]}"}"

echo
echo "Done. Files in: $OUTDIR"
ls -lh "$OUTDIR" | tail -20
