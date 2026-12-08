#!/usr/bin/env python3
"""Entrypoint for AUTOTASK PRO - Termux Edition."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from autotask.bridge import AndroidShellBridge
from autotask.demo import DemoBridge
from autotask.engine import AutoTaskEngine
from autotask.models import EngineState
from autotask.storage import Storage
from autotask.tui import AutoTaskTUI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autotask",
        description="AUTOTASK PRO (Termux Edition) - Giao diện Termux chạy task pr.social qua Shizuku/ADB",
    )
    parser.add_argument(
        "--backend",
        choices=("auto", "rish", "adb", "su"),
        help="Chọn backend điều khiển Android (mặc định đọc từ config)",
    )
    parser.add_argument(
        "--mode",
        choices=("hybrid", "coords", "ui"),
        help="Chọn chế độ bấm: hybrid (Web tọa độ + IG UI), coords (100%% tọa độ), ui (đọc XML)",
    )
    parser.add_argument(
        "--social",
        choices=("auto", "chrome", "app"),
        help="Nơi làm nhiệm vụ MXH: auto (tự nhận), chrome (full trên Chrome), app (App riêng)",
    )
    parser.add_argument(
        "--chrome",
        action="store_true",
        help="Chạy full trên Chrome (mở Instagram/MXH trên tab Chrome, lưu vào config)",
    )
    parser.add_argument(
        "--hud",
        action="store_true",
        help="Khởi động ở chế độ HUD siêu gọn (hợp cửa sổ nổi / chia đôi màn hình)",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Chạy chế độ DEMO mô phỏng luồng hoạt động (không chạm vào máy thật)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Kiểm tra nhanh kết nối Shizuku / ADB / Root rồi thoát",
    )
    parser.add_argument(
        "--open-web",
        action="store_true",
        help="Mở https://pr.social/?ref=d41cd0a3 trên trình duyệt",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Chạy thẳng engine dạng log dòng lệnh (không dùng curses)",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Cập nhật code mới nhất từ GitHub (git pull --ff-only)",
    )
    parser.add_argument(
        "--min-tasks",
        type=int,
        default=None,
        help="Tạm ngừng khi số nhiệm vụ IG còn lại <= N (mặc định 5, đặt 0 để tắt)",
    )
    parser.add_argument(
        "--max-fails",
        type=int,
        default=None,
        help="Tạm dừng sau N lỗi liên tiếp (mặc định 0 = không tự ngừng để theo dõi lỗi)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Thư mục lưu config & lịch sử",
    )
    return parser


def update_from_git(repo_dir: Path | None = None) -> tuple[bool, str]:
    """Pull fast-forward updates from GitHub without discarding local config."""
    target = Path(repo_dir) if repo_dir else Path(__file__).resolve().parent
    if not (target / ".git").exists():
        return (False, f"Thư mục {target} chưa phải Git repo")
    try:
        proc = subprocess.run(
            ["git", "-C", str(target), "pull", "--ff-only"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=20.0,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return (False, f"Lỗi cập nhật: {exc}")
    out = (proc.stdout or proc.stderr or "").strip()
    return (proc.returncode == 0, out or ("OK" if proc.returncode == 0 else "Thất bại"))


def run_headless(
    config, state: EngineState, storage: Storage, demo: bool
) -> int:
    bridge = DemoBridge() if demo else AndroidShellBridge(config.backend)
    seen = 0

    def on_update() -> None:
        nonlocal seen
        total = len(state.logs)
        if total > seen:
            new_entries = state.logs[: total - seen]
            seen = total
            for entry in reversed(new_entries):
                print(f"[{entry.timestamp}] [{entry.level}] {entry.message}", flush=True)

    engine = AutoTaskEngine(
        bridge=bridge,
        config=config,
        state=state,
        storage=storage,
        on_update=on_update,
    )
    if not engine.start():
        return 1
    try:
        while engine.is_running:
            time.sleep(0.3)
    except KeyboardInterrupt:
        engine.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.update:
        ok, detail = update_from_git()
        print(detail)
        return 0 if ok else 1

    storage = Storage(args.data_dir)
    config = storage.load_config()
    if args.backend:
        config.backend = args.backend
        storage.save_config(config)
    if args.mode:
        config.click_mode = args.mode
        storage.save_config(config)
    if args.chrome:
        config.social_target = "chrome"
        storage.save_config(config)
    elif args.social:
        config.social_target = args.social
        storage.save_config(config)
    if args.min_tasks is not None:
        config.min_remaining_tasks = max(0, args.min_tasks)
        storage.save_config(config)
    if args.max_fails is not None:
        config.max_consecutive_failures = max(0, args.max_fails)
        storage.save_config(config)

    state = EngineState()
    storage.populate_state_stats(state)

    if args.check:
        bridge = DemoBridge() if args.demo else AndroidShellBridge(config.backend)
        res = bridge.check_connection()
        print(f"Connected: {res.connected}")
        print(f"Backend:   {res.backend}")
        print(f"Detail:    {res.detail}")
        return 0 if res.connected else 1

    if args.open_web:
        bridge = AndroidShellBridge(config.backend)
        pkg = None if config.browser_package == "auto" else config.browser_package
        ok = bridge.open_url(config.ref_url, package=pkg)
        print("Opened:" if ok else "Failed to open:", config.ref_url)
        return 0 if ok else 1

    if args.headless:
        return run_headless(config, state, storage, demo=args.demo)

    state.add_log("INFO", "Khởi động AUTOTASK PRO (Termux Edition)")
    tui = AutoTaskTUI(
        config=config,
        state=state,
        storage=storage,
        demo_mode=args.demo,
        compact_hud=args.hud,
    )
    tui.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
