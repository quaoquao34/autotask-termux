#!/usr/bin/env bash
set -euo pipefail

SRC_PATH="${BASH_SOURCE[0]:-$0}"
REPO_DIR="$(cd "$(dirname "$SRC_PATH")" && pwd)"
cd "$REPO_DIR"

if [ -d .git ] && command -v git >/dev/null 2>&1; then
    echo "[AutoTask] Kiểm tra cập nhật từ GitHub..."
    git pull --ff-only || echo "[AutoTask] Bỏ qua cập nhật (offline hoặc chưa có remote), chạy bản hiện tại."
fi

if [ "$#" -gt 0 ]; then
    exec python3 main.py "$@"
else
    exec python3 main.py --hud
fi
