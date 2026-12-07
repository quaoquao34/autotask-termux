#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${AUTOTASK_DIR:-$HOME/autotask-termux}"
SRC_PATH="${BASH_SOURCE[0]:-}"
SCRIPT_DIR="$(cd "$(dirname "$SRC_PATH")" 2>/dev/null && pwd || true)"
REPO_URL="${AUTOTASK_REPO_URL:-https://github.com/quaoquao34/autotask-termux.git}"

if [ -z "$REPO_URL" ] && [ -n "$SCRIPT_DIR" ] && [ -d "$SCRIPT_DIR/.git" ]; then
    REPO_URL="$(git -C "$SCRIPT_DIR" config --get remote.origin.url 2>/dev/null || true)"
fi

if command -v pkg >/dev/null 2>&1; then
    missing=()
    command -v python3 >/dev/null 2>&1 || missing+=(python)
    command -v git >/dev/null 2>&1 || missing+=(git)
    if [ "${#missing[@]}" -gt 0 ]; then
        echo "[AutoTask] Cài gói còn thiếu: ${missing[*]}"
        pkg update -y >/dev/null 2>&1 || true
        pkg install -y "${missing[@]}"
    fi
fi

if [ -d "$INSTALL_DIR/.git" ]; then
    echo "[AutoTask] Cập nhật repo tại $INSTALL_DIR..."
    git -C "$INSTALL_DIR" pull --ff-only || true
elif [ -n "$REPO_URL" ]; then
    echo "[AutoTask] Tải repo từ $REPO_URL..."
    git clone "$REPO_URL" "$INSTALL_DIR"
elif [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/main.py" ]; then
    INSTALL_DIR="$SCRIPT_DIR"
else
    echo "[AutoTask] Thiếu AUTOTASK_REPO_URL để clone repo!" >&2
    exit 1
fi

chmod +x "$INSTALL_DIR/main.py" "$INSTALL_DIR/run.sh" "$INSTALL_DIR/install.sh" 2>/dev/null || true

# Tạo shortcut cho Termux:Widget (~/.shortcuts) và script chạy nhanh ở $HOME
mkdir -p "$HOME/.shortcuts"
cat > "$HOME/.shortcuts/AutoTask" <<EOF
#!/usr/bin/env bash
exec bash "$INSTALL_DIR/run.sh" --hud
EOF
chmod +x "$HOME/.shortcuts/AutoTask"

cat > "$HOME/autotask.sh" <<EOF
#!/usr/bin/env bash
exec bash "$INSTALL_DIR/run.sh" "\$@"
EOF
chmod +x "$HOME/autotask.sh"

echo "[AutoTask] Cấu hình mặc định Full Chrome & kiểm tra kết nối Android..."
python3 "$INSTALL_DIR/main.py" --chrome --check || true
echo
echo "[AutoTask] Xong! Chạy lại bất cứ lúc nào bằng:"
echo "  bash ~/autotask.sh"
echo "  (hoặc chạy nền log: bash ~/autotask.sh --headless)"
