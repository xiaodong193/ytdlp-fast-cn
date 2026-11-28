#!/usr/bin/env bash
#
# Batch-download a YouTube channel or playlist.
#
# The script is restartable: rerun it after an interruption and it skips
# everything already downloaded in full.
#
# Usage:
#   ./batch-download.sh <channel-or-playlist-url> [quality] [output-dir]

set -euo pipefail

URL="${1:?usage: batch-download.sh <url> [quality] [output-dir]}"
QUALITY="${2:-720}"
OUTDIR="${3:-./downloads}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

mkdir -p "$OUTDIR"

echo "=========================================="
echo " URL      : $URL"
echo " Quality  : $QUALITY"
echo " Output   : $OUTDIR"
echo "=========================================="

# Count what we're up against, and how much disk it will take.
echo "Probing channel size..."
COUNT=$("$HERE/../ytdlp-fast.py" --playlist "$URL" --list 2>/dev/null \
        | grep -cE '^[0-9]+' || echo 0)
echo "Found $COUNT videos."

if [ "$COUNT" -gt 0 ]; then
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
"$HERE/../ytdlp-fast.py" \
    --playlist "$URL" \
    --quality "$QUALITY" \
    -d "$OUTDIR" \
    --sleep-interval 2 \
    "$@"

echo
echo "Done. Files in: $OUTDIR"
ls -lh "$OUTDIR" | tail -20
