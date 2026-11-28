#!/bin/bash
# macOS 包装器。
#
# 现在只剩一个差异需要处理：**用哪个 Python**。
# 系统 /usr/bin/python3 是 3.9，装不上当前 yt-dlp（需 >= 3.11），
# 所以必须走仓库里的 .venv (python3.12)。
#
# 代理与输出目录已由 ytdlp-fast.py 自己处理：
#   - 代理端口表含 Clash Verge 的 7897，且会先用 lsof 过滤监听端口
#   - 默认输出目录在 /var/minis 不存在时自动落到 ~/Downloads
# 所以这里不再强行指定 --proxy / -d；仍可通过环境变量覆盖。
#
# 用法：
#   ./run-macos.sh "https://youtu.be/VIDEO_ID" [额外参数...]
#   ./run-macos.sh "https://youtu.be/VIDEO_ID" --quality 720
#
# 环境变量：
#   AIRMIRROR_YT_PROXY  覆盖代理地址（默认交给脚本自动探测）
#   AIRMIRROR_YT_OUTDIR  覆盖输出目录（默认 ./downloads）

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

PY="$HERE/.venv/bin/python"

if [[ ! -x "$PY" ]]; then
  echo "错误：找不到 venv ($PY)" >&2
  echo "创建方式：" >&2
  echo "  <python3.12 路径> -m venv .venv   # 例如 /usr/local/bin/python3.12" >&2
  echo "  .venv/bin/pip install -U yt-dlp yt-dlp-ejs requests curl_cffi" >&2
  exit 1
fi

if [[ $# -lt 1 ]]; then
  echo "用法：$0 <URL> [额外参数...]" >&2
  exit 1
fi

URL="$1"; shift

# venv 的 bin 必须排在最前，且 node 要能找到（n challenge 求解要用）。
export PATH="$HERE/.venv/bin:$HOME/.npm-global/bin:$PATH"

EXTRA=()
if [[ -n "${AIRMIRROR_YT_PROXY:-}" ]]; then
  EXTRA+=(--proxy "$AIRMIRROR_YT_PROXY")
fi
OUTDIR="${AIRMIRROR_YT_OUTDIR:-$HERE/downloads}"
mkdir -p "$OUTDIR"
EXTRA+=(-d "$OUTDIR")

exec "$PY" ytdlp-fast.py "$URL" "${EXTRA[@]}" "$@"
