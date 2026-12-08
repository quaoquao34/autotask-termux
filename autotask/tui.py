"""Curses-based Termux TUI replicating AUTOTASK PRO in dark emerald style."""

from __future__ import annotations

import curses
import os
import threading
import time
from typing import Callable

from .bridge import AndroidShellBridge
from .demo import DemoBridge
from .engine import AutoTaskEngine
from .models import (
    TAP_POINT_LABELS,
    TAP_POINT_ORDER,
    EngineConfig,
    EngineState,
    EngineStatus,
    Platform,
    default_tap_points_for_size,
)
from .storage import Storage

TAB_NAMES = ("Trang chủ", "Nhật ký", "Cài đặt", "Hướng dẫn")
_CLICK_MODE_LABELS = {
    "hybrid": "Hybrid (Web tọa độ + IG UI)",
    "coords": "Thuần Auto Click tọa độ",
    "ui": "UI thông minh (đọc XML)",
}
_SOCIAL_TARGET_LABELS = {
    "auto": "Tự động (App / Chrome)",
    "chrome": "Full Chrome (trên web)",
    "app": "App riêng (Instagram...)",
}


def _truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


class AutoTaskTUI:
    """Interactive Terminal UI for AUTOTASK PRO on Termux."""

    def __init__(
        self,
        config: EngineConfig,
        state: EngineState,
        storage: Storage,
        demo_mode: bool = False,
        compact_hud: bool = False,
    ) -> None:
        self.config = config
        self.state = state
        self.storage = storage
        self.demo_mode = demo_mode
        self.compact_hud = compact_hud
        self.active_tab = 0
        self.log_scroll = 0
        self.history_mode = True  # In Nhật ký tab: True=History table, False=Raw logs
        self.setting_index = 0
        self.setting_scroll = 0
        self._needs_redraw = threading.Event()
        self._needs_redraw.set()
        self.engine = self._build_engine()

    def _build_engine(self) -> AutoTaskEngine:
        bridge = (
            DemoBridge()
            if self.demo_mode
            else AndroidShellBridge(preferred_backend=self.config.backend)
        )
        return AutoTaskEngine(
            bridge=bridge,
            config=self.config,
            state=self.state,
            storage=self.storage,
            on_update=self._request_redraw,
        )

    def _request_redraw(self) -> None:
        self._needs_redraw.set()

    def _toggle_demo_mode(self) -> None:
        if self.engine.is_running:
            self.engine.stop()
        self.demo_mode = not self.demo_mode
        self.engine = self._build_engine()
        if self.demo_mode:
            self.engine.check_bridge()
            self.state.add_log("INFO", "Đã bật chế độ DEMO (mô phỏng không cần Shizuku)")
        else:
            self.state.bridge_connected = False
            self.state.bridge_backend = "none"
            self.state.bridge_detail = "Chế độ THẬT — nhấn [K] để kiểm tra Shizuku/ADB"
            self.state.add_log("INFO", "Đã chuyển về chế độ THẬT (Shizuku/ADB)")
        self._request_redraw()

    def run(self) -> None:
        os.environ.setdefault("ESCDELAY", "25")
        if self.demo_mode:
            self.engine.check_bridge()
        curses.wrapper(self._main_loop)

    def _init_colors(self) -> dict[str, int]:
        styles: dict[str, int] = {
            "default": curses.A_NORMAL,
            "green": curses.A_BOLD,
            "green_dim": curses.A_NORMAL,
            "btn_start": curses.A_REVERSE | curses.A_BOLD,
            "btn_stop": curses.A_REVERSE | curses.A_BOLD,
            "tab_active": curses.A_REVERSE | curses.A_BOLD,
            "cyan": curses.A_NORMAL,
            "yellow": curses.A_BOLD,
            "red": curses.A_BOLD,
            "muted": curses.A_DIM,
            "white_bold": curses.A_BOLD,
        }
        if not curses.has_colors():
            return styles
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK

        curses.init_pair(1, curses.COLOR_GREEN, bg)
        curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_GREEN)
        curses.init_pair(3, curses.COLOR_WHITE, curses.COLOR_RED)
        curses.init_pair(4, curses.COLOR_CYAN, bg)
        curses.init_pair(5, curses.COLOR_YELLOW, bg)
        curses.init_pair(6, curses.COLOR_RED, bg)
        curses.init_pair(7, curses.COLOR_WHITE, bg)

        styles["green"] = curses.color_pair(1) | curses.A_BOLD
        styles["green_dim"] = curses.color_pair(1)
        styles["btn_start"] = curses.color_pair(2) | curses.A_BOLD
        styles["btn_stop"] = curses.color_pair(3) | curses.A_BOLD
        styles["tab_active"] = curses.color_pair(2) | curses.A_BOLD
        styles["cyan"] = curses.color_pair(4)
        styles["yellow"] = curses.color_pair(5) | curses.A_BOLD
        styles["red"] = curses.color_pair(6) | curses.A_BOLD
        styles["muted"] = curses.color_pair(7) | curses.A_DIM
        styles["white_bold"] = curses.color_pair(7) | curses.A_BOLD
        return styles

    def _safe_add(self, win: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
        max_y, max_x = win.getmaxyx()
        if y < 0 or y >= max_y or x >= max_x:
            return
        if x < 0:
            text = text[-x:]
            x = 0
        avail = max_x - x
        if avail <= 0:
            return
        # Avoid bottom-right corner cell scroll error in curses
        if y == max_y - 1 and len(text) >= avail:
            avail -= 1
        if avail <= 0:
            return
        try:
            win.addnstr(y, x, text, avail, attr)
        except curses.error:
            pass

    def _draw_box(
        self,
        win: curses.window,
        y: int,
        x: int,
        h: int,
        w: int,
        attr: int,
        title: str = "",
    ) -> None:
        if h < 2 or w < 4:
            return
        top = "╭" + ("─" * (w - 2)) + "╮"
        bot = "╰" + ("─" * (w - 2)) + "╯"
        self._safe_add(win, y, x, top, attr)
        for row in range(y + 1, y + h - 1):
            self._safe_add(win, row, x, "│", attr)
            self._safe_add(win, row, x + w - 1, "│", attr)
        self._safe_add(win, y + h - 1, x, bot, attr)
        if title and w > 6:
            lbl = _truncate(f" {title} ", w - 4)
            self._safe_add(win, y, x + 2, lbl, attr)

    def _main_loop(self, stdscr: curses.window) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.nodelay(True)
        stdscr.keypad(True)
        styles = self._init_colors()

        try:
            while True:
                if self._needs_redraw.is_set():
                    self._needs_redraw.clear()
                    self._render(stdscr, styles)

                key = stdscr.getch()
                if key == -1:
                    time.sleep(0.06)
                    continue

                if key == curses.KEY_RESIZE:
                    self._needs_redraw.set()
                    continue

                if not self._handle_key(stdscr, key, styles):
                    break
                self._needs_redraw.set()
        finally:
            if self.engine.is_running:
                self.engine.stop()

    def _handle_key(self, stdscr: curses.window, key: int, styles: dict[str, int]) -> bool:
        # Global hotkeys
        if key in (ord("q"), ord("Q")):
            return False
        if key in (ord("s"), ord("S")):
            if self.engine.is_running:
                self.engine.stop()
            else:
                self.engine.start()
            return True
        if key in (ord("o"), ord("O")):
            self.engine.open_target_site(tasks_page=False)
            return True
        if key in (ord("k"), ord("K")):
            threading.Thread(target=self.engine.check_bridge, daemon=True).start()
            return True
        if key in (ord("h"), ord("H")):
            self.compact_hud = not self.compact_hud
            return True
        if key in (ord("d"), ord("D")):
            self._toggle_demo_mode()
            return True
        if key == ord("1"):
            self._toggle_plat(Platform.INSTAGRAM)
            return True
        if key == ord("2"):
            self._toggle_plat(Platform.TIKTOK)
            return True
        if key == ord("3"):
            self._toggle_plat(Platform.YOUTUBE)
            return True

        # Tab switching
        if key in (9, curses.KEY_RIGHT) and self.active_tab != 2:
            self.active_tab = (self.active_tab + 1) % len(TAB_NAMES)
            return True
        if key == curses.KEY_LEFT and self.active_tab != 2:
            self.active_tab = (self.active_tab - 1) % len(TAB_NAMES)
            return True
        if key == curses.KEY_F1:
            self.active_tab = 0
            return True
        if key == curses.KEY_F2:
            self.active_tab = 1
            return True
        if key == curses.KEY_F3:
            self.active_tab = 2
            return True
        if key == curses.KEY_F4 or key == ord("?"):
            self.active_tab = 3
            return True
        if key in (ord("["),):
            self.active_tab = (self.active_tab - 1) % len(TAB_NAMES)
            return True
        if key in (ord("]"),):
            self.active_tab = (self.active_tab + 1) % len(TAB_NAMES)
            return True

        # Per-tab controls
        if self.active_tab == 1:
            return self._handle_log_tab_key(key)
        if self.active_tab == 2:
            return self._handle_settings_tab_key(stdscr, key, styles)
        return True

    def _toggle_plat(self, plat: Platform) -> None:
        enabled = self.config.toggle_platform(plat)
        self.storage.save_config(self.config)
        state_lbl = "BẬT" if enabled else "TẮT"
        self.state.add_log("INFO", f"{plat.display_name}: {state_lbl}")

    def _handle_log_tab_key(self, key: int) -> bool:
        if key in (curses.KEY_DOWN, ord("j")):
            self.log_scroll += 1
        elif key in (curses.KEY_UP, ord("k")):
            self.log_scroll = max(0, self.log_scroll - 1)
        elif key in (ord("v"), ord("V"), ord(" ")):
            self.history_mode = not self.history_mode
            self.log_scroll = 0
        elif key in (ord("x"), ord("X")):
            self.state.history.clear()
            self.state.total_tasks = 0
            self.state.ok_tasks = 0
            self.state.fail_tasks = 0
            self.state.total_earned_usd = 0.0
            self.storage.save_history([])
            self.state.add_log("INFO", "Đã xóa lịch sử task")
        return True

    def _handle_settings_tab_key(
        self, stdscr: curses.window, key: int, styles: dict[str, int]
    ) -> bool:
        items_count = 15 + len(TAP_POINT_ORDER)
        if key in (curses.KEY_DOWN, ord("j")):
            self.setting_index = (self.setting_index + 1) % items_count
        elif key in (curses.KEY_UP, ord("k")):
            self.setting_index = (self.setting_index - 1) % items_count
        elif key in (ord("r"), ord("R")):
            sw = self.state.screen_width or 720
            sh = self.state.screen_height or 1610
            self.config.reset_tap_points(sw, sh)
            self.storage.save_config(self.config)
            self.state.add_log("INFO", f"Đã khôi phục tọa độ mặc định theo màn {sw}x{sh}")
        elif key in (10, 13, ord(" ")):
            self._adjust_setting(stdscr, styles, delta=1, from_enter=True)
        elif key in (curses.KEY_RIGHT, ord("+")):
            self._adjust_setting(stdscr, styles, delta=1, from_enter=False)
        elif key in (curses.KEY_LEFT, ord("-")):
            self._adjust_setting(stdscr, styles, delta=-1, from_enter=False)
        return True

    def _prompt_string(
        self, stdscr: curses.window, styles: dict[str, int], title: str, current: str
    ) -> str | None:
        max_y, max_x = stdscr.getmaxyx()
        stdscr.nodelay(False)
        try:
            curses.curs_set(1)
            curses.echo()
        except curses.error:
            pass
        self._safe_add(stdscr, max_y - 2, 1, " " * max(1, max_x - 2), styles["default"])
        self._safe_add(stdscr, max_y - 2, 1, f"{title} ({current}): ", styles["green"])
        stdscr.refresh()
        try:
            raw = stdscr.getstr(max_y - 2, min(max_x - 2, len(title) + len(current) + 5), 180)
            val = raw.decode("utf-8", errors="ignore").strip()
            return val if val else None
        except curses.error:
            return None
        finally:
            stdscr.nodelay(True)
            try:
                curses.noecho()
                curses.curs_set(0)
            except curses.error:
                pass

    def _adjust_setting(
        self,
        stdscr: curses.window,
        styles: dict[str, int],
        delta: int,
        from_enter: bool = False,
    ) -> None:
        idx = self.setting_index
        cfg = self.config
        if idx == 0:
            modes = ["auto", "rish", "adb", "su"]
            pos = modes.index(cfg.backend) if cfg.backend in modes else 0
            cfg.backend = modes[(pos + delta) % len(modes)]
            if not self.demo_mode:
                self.engine = self._build_engine()
        elif idx == 1:
            click_modes = ["hybrid", "coords", "ui"]
            pos = click_modes.index(cfg.click_mode) if cfg.click_mode in click_modes else 0
            cfg.click_mode = click_modes[(pos + delta) % len(click_modes)]
        elif idx == 2:
            targets = ["auto", "chrome", "app"]
            pos = targets.index(cfg.social_target) if cfg.social_target in targets else 0
            cfg.social_target = targets[(pos + delta) % len(targets)]
        elif idx == 3:
            val = self._prompt_string(stdscr, styles, "URL giới thiệu", cfg.ref_url)
            if val:
                cfg.ref_url = val
        elif idx == 4:
            val = self._prompt_string(stdscr, styles, "URL trang task", cfg.tasks_url)
            if val:
                cfg.tasks_url = val
        elif idx == 5:
            browsers = [
                "auto",
                "com.android.chrome",
                "com.kiwibrowser.browser",
                "com.brave.browser",
                "org.mozilla.firefox",
            ]
            pos = browsers.index(cfg.browser_package) if cfg.browser_package in browsers else 0
            cfg.browser_package = browsers[(pos + delta) % len(browsers)]
        elif idx == 6:
            cfg.action_delay_min = round(max(0.1, min(8.0, cfg.action_delay_min + 0.1 * delta)), 2)
            cfg.action_delay_max = round(max(cfg.action_delay_min + 0.15, cfg.action_delay_max + 0.1 * delta), 2)
        elif idx == 7:
            cfg.load_timeout_sec = round(max(5.0, min(45.0, cfg.load_timeout_sec + 2.0 * delta)), 1)
        elif idx == 8:
            cfg.verify_timeout_sec = round(max(8.0, min(60.0, cfg.verify_timeout_sec + 2.0 * delta)), 1)
        elif idx == 9:
            cfg.next_task_delay_sec = round(max(0.5, min(15.0, cfg.next_task_delay_sec + 0.2 * delta)), 1)
        elif idx == 10:
            cfg.auto_tiktok_upload = not cfg.auto_tiktok_upload
        elif idx == 11:
            cfg.toast_enabled = not cfg.toast_enabled
        elif idx == 12:
            cfg.max_tasks_per_run = max(0, cfg.max_tasks_per_run + (5 * delta))
        elif idx == 13:
            cfg.min_remaining_tasks = max(0, cfg.min_remaining_tasks + delta)
        elif idx == 14:
            cfg.max_consecutive_failures = max(0, cfg.max_consecutive_failures + delta)
        elif 15 <= idx < 15 + len(TAP_POINT_ORDER):
            point_key = TAP_POINT_ORDER[idx - 15]
            sw = self.state.screen_width or 720
            sh = self.state.screen_height or 1610
            px, py = cfg.resolve_tap_point(point_key, sw, sh)
            if from_enter:
                val = self._prompt_string(
                    stdscr,
                    styles,
                    f"{TAP_POINT_LABELS[point_key]} (X Y, r=reset)",
                    f"{px} {py}",
                )
                if val:
                    if val.lower() == "r":
                        defaults = default_tap_points_for_size(sw, sh)
                        cfg.tap_points[point_key] = list(defaults[point_key])
                    else:
                        parts = val.replace(",", " ").split()
                        if len(parts) >= 2:
                            try:
                                nx, ny = int(parts[0]), int(parts[1])
                                cfg.set_tap_point_pixels(point_key, nx, ny, sw, sh)
                            except ValueError:
                                pass
            else:
                cfg.set_tap_point_pixels(point_key, px, py + (10 * delta), sw, sh)
        self.storage.save_config(cfg)

    def _render(self, win: curses.window, styles: dict[str, int]) -> None:
        win.erase()
        max_y, max_x = win.getmaxyx()
        if max_x < 32 or max_y < 6:
            self._safe_add(win, 0, 0, "AUTOTASK PRO: Cửa sổ quá nhỏ", styles["yellow"])
            win.refresh()
            return

        if self.compact_hud or max_y < 18:
            self._render_compact_hud(win, styles, max_y, max_x)
            win.refresh()
            return

        # Header
        self._render_header(win, styles, max_x)
        # Tab Bar
        self._render_tabs(win, styles, max_x)

        content_top = 4
        content_bottom = max_y - 2
        if self.active_tab == 0:
            self._render_home_tab(win, styles, content_top, content_bottom, max_x)
        elif self.active_tab == 1:
            self._render_log_tab(win, styles, content_top, content_bottom, max_x)
        elif self.active_tab == 2:
            self._render_settings_tab(win, styles, content_top, content_bottom, max_x)
        else:
            self._render_guide_tab(win, styles, content_top, content_bottom, max_x)

        # Footer shortcuts
        footer = "[S] Start/Stop  [O] Mở Web  [K] Kết nối  [H] HUD  [D] Demo  [[]/[]] Tab  [Q] Thoát"
        self._safe_add(win, max_y - 1, 1, _truncate(footer, max_x - 2), styles["muted"])
        win.refresh()

    def _render_compact_hud(
        self, win: curses.window, styles: dict[str, int], max_y: int, max_x: int
    ) -> None:
        w = max_x - 2
        h = min(max_y, 8)
        self._draw_box(win, 0, 1, h, w, styles["green"], "AUTOTASK PRO HUD")
        status_dot = "●" if self.engine.is_running else "■"
        status_attr = styles["green"] if self.engine.is_running else styles["red"]
        badge = f"{status_dot} {self.state.session_done} task ({self.state.ok_rate}% OK)"
        mode = "DEMO" if self.demo_mode else self.state.bridge_backend.upper()
        self._safe_add(win, 1, 3, badge, status_attr)
        self._safe_add(win, 1, max(3, w - len(mode) - 10), f"[{mode}] ${self.state.total_earned_usd:.4f}", styles["cyan"])

        self._safe_add(win, 2, 3, _truncate(self.state.status_message, w - 4), styles["white_bold"])
        ig = "IG:✓" if self.config.is_platform_enabled(Platform.INSTAGRAM) else "IG:✗"
        tt = "TT:✓" if self.config.is_platform_enabled(Platform.TIKTOK) else "TT:✗"
        yt = "YT:✓" if self.config.is_platform_enabled(Platform.YOUTUBE) else "YT:✗"
        cmode = self.config.click_mode.upper()
        rem = f" | Còn:{self.state.ig_remaining_tasks}" if self.state.ig_remaining_tasks is not None else ""
        self._safe_add(win, 3, 3, _truncate(f"Nền tảng: {ig} {tt} {yt} [{cmode}]{rem}", w - 4), styles["green_dim"])

        if h >= 6 and self.state.logs:
            last = self.state.logs[0]
            self._safe_add(
                win,
                4,
                3,
                _truncate(f"{last.timestamp} {last.message}", w - 4),
                styles["muted"],
            )
        if h >= 7:
            self._safe_add(
                win,
                h - 2,
                3,
                _truncate("[S] Bắt đầu/Dừng  [1/2/3] IG/TT/YT  [H] Full UI  [Q] Thoát", w - 4),
                styles["muted"],
            )

    def _render_header(self, win: curses.window, styles: dict[str, int], max_x: int) -> None:
        self._safe_add(win, 0, 1, "AUTOTASK PRO", styles["green"])
        self._safe_add(win, 0, 14, "TERMUX", styles["cyan"])
        if self.demo_mode:
            badge = "● DEMO MODE"
            b_attr = styles["yellow"]
        elif self.state.bridge_connected:
            badge = f"● {self.state.bridge_backend.upper()} ONLINE"
            b_attr = styles["green"]
        else:
            badge = "○ CHƯA KẾT NỐI"
            b_attr = styles["red"]
        bx = max(22, max_x - len(badge) - 2)
        self._safe_add(win, 0, bx, _truncate(badge, max_x - bx - 1), b_attr)
        self._safe_add(
            win,
            1,
            1,
            _truncate("TỰ ĐỘNG LÀM TASK • PR.SOCIAL (SHIZUKU / ADB)", max_x - 2),
            styles["muted"],
        )

    def _render_tabs(self, win: curses.window, styles: dict[str, int], max_x: int) -> None:
        x = 1
        for i, name in enumerate(TAB_NAMES):
            label = f" {i + 1}:{name} "
            if x + len(label) >= max_x:
                label = f" {name[:4]} "
            attr = styles["tab_active"] if i == self.active_tab else styles["muted"]
            self._safe_add(win, 2, x, label, attr)
            x += len(label) + 1
        self._safe_add(win, 3, 1, "─" * max(1, max_x - 2), styles["green_dim"])

    def _render_home_tab(
        self,
        win: curses.window,
        styles: dict[str, int],
        top: int,
        bottom: int,
        max_x: int,
    ) -> None:
        w = max_x - 2
        # 1. Hero status card (height 7)
        hero_h = 7
        self._draw_box(win, top, 1, hero_h, w, styles["green"])
        pill = (
            f" ● Đang chạy {self.state.session_done} "
            if self.engine.is_running
            else f" ● Đã dừng {self.state.session_done} "
        )
        pill_attr = styles["green"] if self.engine.is_running else styles["red"]
        if self.state.status == EngineStatus.WAITING_LOGIN:
            pill = " ● Chờ đăng nhập "
            pill_attr = styles["yellow"]
        elif self.state.status == EngineStatus.WAITING_TASKS:
            rem_s = self.state.ig_remaining_tasks if self.state.ig_remaining_tasks is not None else "?"
            pill = f" ● Chờ task IG ({rem_s}<={self.config.min_remaining_tasks}) "
            pill_attr = styles["yellow"]
        self._safe_add(win, top + 1, 3, pill, pill_attr)

        rate_txt = f"TỈ LỆ OK: {self.state.ok_rate}%"
        self._safe_add(win, top + 1, max(3, w - len(rate_txt) - 1), rate_txt, styles["green"])

        rem_txt = f" | IG còn: {self.state.ig_remaining_tasks}" if self.state.ig_remaining_tasks is not None else ""
        count_txt = f"{self.state.session_done} task{rem_txt}"
        earned_txt = f"Ước tính: ${self.state.total_earned_usd:.4f}"
        self._safe_add(win, top + 2, 4, count_txt, styles["white_bold"])
        self._safe_add(win, top + 2, max(16, w - len(earned_txt) - 1), earned_txt, styles["cyan"])

        self._safe_add(
            win,
            top + 3,
            3,
            _truncate(f"▸ {self.state.status_message}", w - 4),
            styles["white_bold"] if self.engine.is_running else styles["muted"],
        )

        # Main action buttons inside hero
        if self.engine.is_running:
            main_btn = " [S] ■ DỪNG LẠI "
            main_attr = styles["btn_stop"]
        else:
            main_btn = " [S] ▶ BẮT ĐẦU "
            main_attr = styles["btn_start"]
        self._safe_add(win, top + 5, 3, main_btn, main_attr)
        self._safe_add(win, top + 5, 3 + len(main_btn) + 2, "[O] Mở pr.social", styles["cyan"])
        if 3 + len(main_btn) + 20 < w:
            self._safe_add(win, top + 5, 3 + len(main_btn) + 19, "[K] Test kết nối", styles["green_dim"])

        # 2. Stats 3-column strip (height 4)
        stats_y = top + hero_h
        col_w = max(10, w // 3)
        cards = [
            ("TỔNG TASK", str(self.state.total_tasks), styles["white_bold"]),
            ("THÀNH CÔNG", str(self.state.ok_tasks), styles["green"]),
            ("THẤT BẠI", str(self.state.fail_tasks), styles["red"]),
        ]
        for idx, (label, val, val_attr) in enumerate(cards):
            cx = 1 + idx * col_w
            cw = col_w if idx < 2 else (w - idx * col_w)
            self._draw_box(win, stats_y, cx, 4, cw, styles["green_dim"])
            self._safe_add(win, stats_y + 1, cx + max(1, (cw - len(val)) // 2), _truncate(val, cw - 2), val_attr)
            self._safe_add(win, stats_y + 2, cx + max(1, (cw - len(label)) // 2), _truncate(label, cw - 2), styles["muted"])

        # 3. Platforms row (height 3)
        plat_y = stats_y + 4
        self._draw_box(win, plat_y, 1, 3, w, styles["green_dim"], "NỀN TẢNG TỰ ĐỘNG")
        px = 3
        for idx, plat in enumerate((Platform.INSTAGRAM, Platform.TIKTOK, Platform.YOUTUBE), start=1):
            on = self.config.is_platform_enabled(plat)
            mark = "●" if on else "○"
            tag = f"[{idx}] {plat.short_label} {plat.display_name} {mark}"
            if w < 56:
                tag = f"[{idx}] {plat.short_label} {mark}"
            attr = styles["green"] if on else styles["muted"]
            self._safe_add(win, plat_y + 1, px, tag, attr)
            px += len(tag) + 2

        # 4. Recent activity log box
        log_y = plat_y + 3
        log_h = bottom - log_y
        if log_h >= 4:
            self._draw_box(win, log_y, 1, log_h, w, styles["green_dim"], f"HOẠT ĐỘNG GẦN ĐÂY ({len(self.state.logs)})")
            rows = log_h - 2
            for row_i in range(rows):
                if row_i >= len(self.state.logs):
                    break
                entry = self.state.logs[row_i]
                attr = {
                    "OK": styles["green"],
                    "ERR": styles["red"],
                    "WARN": styles["yellow"],
                }.get(entry.level, styles["muted"])
                line = f"{entry.timestamp}  {entry.message}"
                self._safe_add(win, log_y + 1 + row_i, 3, _truncate(line, w - 4), attr)

    def _render_log_tab(
        self,
        win: curses.window,
        styles: dict[str, int],
        top: int,
        bottom: int,
        max_x: int,
    ) -> None:
        w = max_x - 2
        h = bottom - top
        mode_lbl = "LỊCH SỬ TASK" if self.history_mode else "NHẬT KÝ CHI TIẾT"
        self._draw_box(
            win,
            top,
            1,
            h,
            w,
            styles["green"],
            f"{mode_lbl} ([V] Đổi xem  [↑/↓] Cuộn  [X] Xóa)",
        )
        rows = max(1, h - 3)
        if self.history_mode:
            header = f"{'Giờ':<8} {'MXH':<3} {'Tài khoản':<20} {'Thưởng':<8} {'KQ':<4} {'Ghi chú'}"
            self._safe_add(win, top + 1, 3, _truncate(header, w - 4), styles["cyan"])
            items = self.state.history
            max_scroll = max(0, len(items) - rows)
            self.log_scroll = min(self.log_scroll, max_scroll)
            if not items:
                self._safe_add(win, top + 3, 3, "Chưa có task nào được ghi nhận.", styles["muted"])
                return
            for i in range(rows):
                idx = self.log_scroll + i
                if idx >= len(items):
                    break
                item = items[idx]
                hhmmss = item.timestamp.split(" ")[-1][:8]
                line = (
                    f"{hhmmss:<8} {item.platform:<3} "
                    f"{_truncate(item.handle, 20):<20} "
                    f"${item.reward_usd:<7.4f} {item.status:<4} {item.reason}"
                )
                attr = styles["green"] if item.status == "OK" else styles["red"]
                self._safe_add(win, top + 2 + i, 3, _truncate(line, w - 4), attr)
        else:
            items = self.state.logs
            max_scroll = max(0, len(items) - (rows + 1))
            self.log_scroll = min(self.log_scroll, max_scroll)
            if not items:
                self._safe_add(win, top + 2, 3, "Chưa có log.", styles["muted"])
                return
            for i in range(rows + 1):
                idx = self.log_scroll + i
                if idx >= len(items):
                    break
                entry = items[idx]
                attr = {
                    "OK": styles["green"],
                    "ERR": styles["red"],
                    "WARN": styles["yellow"],
                }.get(entry.level, styles["muted"])
                line = f"[{entry.timestamp}] [{entry.level:<4}] {entry.message}"
                self._safe_add(win, top + 1 + i, 3, _truncate(line, w - 4), attr)

    def _render_settings_tab(
        self,
        win: curses.window,
        styles: dict[str, int],
        top: int,
        bottom: int,
        max_x: int,
    ) -> None:
        w = max_x - 2
        h = bottom - top
        self._draw_box(
            win,
            top,
            1,
            h,
            w,
            styles["green"],
            "CÀI ĐẶT ([↑/↓] Chọn  [Enter] Sửa  [+/-] Chỉnh Y  [R] Reset tọa độ)",
        )
        cfg = self.config
        sw = self.state.screen_width or 720
        sh = self.state.screen_height or 1610
        rows_data: list[tuple[str, str]] = [
            ("Backend điều khiển", cfg.backend.upper()),
            ("Chế độ chạy", _CLICK_MODE_LABELS.get(cfg.click_mode, cfg.click_mode)),
            ("Mở mạng xã hội", _SOCIAL_TARGET_LABELS.get(cfg.social_target, cfg.social_target)),
            ("URL giới thiệu (ref)", cfg.ref_url),
            ("URL trang nhiệm vụ", cfg.tasks_url),
            ("Package trình duyệt", cfg.browser_package),
            ("Trễ trước khi bấm", f"{cfg.action_delay_min:.2g}s - {cfg.action_delay_max:.2g}s"),
            ("Chờ tải trang (timeout)", f"{cfg.load_timeout_sec:.0f}s"),
            ("Chờ xác nhận (timeout)", f"{cfg.verify_timeout_sec:.0f}s"),
            ("Nghỉ giữa các task", f"{cfg.next_task_delay_sec:.1f}s"),
            ("Tự chọn ảnh proof TikTok", "BẬT" if cfg.auto_tiktok_upload else "TẮT (Tạm dừng chọn tay)"),
            ("Thông báo Termux Toast", "BẬT" if cfg.toast_enabled else "TẮT"),
            ("Giới hạn task / phiên", "Không giới hạn" if cfg.max_tasks_per_run == 0 else f"{cfg.max_tasks_per_run} task"),
            ("Ngừng khi IG còn <=", "Tắt (0)" if cfg.min_remaining_tasks == 0 else f"{cfg.min_remaining_tasks} task"),
            ("Dừng sau lỗi liên tiếp", "Tắt (Chạy tiếp)" if cfg.max_consecutive_failures == 0 else f"{cfg.max_consecutive_failures} lỗi"),
        ]
        for key in TAP_POINT_ORDER:
            px, py = cfg.resolve_tap_point(key, sw, sh)
            rows_data.append((TAP_POINT_LABELS[key], f"({px}, {py}) @ {sw}x{sh}"))

        visible_rows = max(1, h - 2)
        if self.setting_index < self.setting_scroll:
            self.setting_scroll = self.setting_index
        elif self.setting_index >= self.setting_scroll + visible_rows:
            self.setting_scroll = self.setting_index - visible_rows + 1

        for row_offset in range(visible_rows):
            idx = self.setting_scroll + row_offset
            if idx >= len(rows_data):
                break
            label, val = rows_data[idx]
            y = top + 1 + row_offset
            selected = idx == self.setting_index
            prefix = "▸ " if selected else "  "
            line = f"{prefix}{label:<28}: {val}"
            attr = styles["btn_start"] if selected else styles["white_bold"]
            self._safe_add(win, y, 3, _truncate(line, w - 4), attr)

    def _render_guide_tab(
        self,
        win: curses.window,
        styles: dict[str, int],
        top: int,
        bottom: int,
        max_x: int,
    ) -> None:
        w = max_x - 2
        h = bottom - top
        self._draw_box(win, top, 1, h, w, styles["green"], "HƯỚNG DẪN SỬ DỤNG TRÊN TERMUX")
        lines = (
            ("1. Bật quyền Shizuku (hoặc ADB không dây):", styles["green"]),
            ("   • Trong môi trường AntiGem: bật Shizuku / Settings > ADB Connect.", styles["white_bold"]),
            ("   • Nếu dùng Termux rời + ADB: chạy 'pkg install android-tools'", styles["white_bold"]),
            ("     rồi bật Gỡ lỗi không dây -> adb pair & adb connect.", styles["muted"]),
            ("   • Nhấn [K] trong app này để kiểm tra kết nối ONLINE.", styles["cyan"]),
            ("", styles["default"]),
            ("2. Đăng nhập pr.social trên trình duyệt thật (Chrome):", styles["green"]),
            ("   • Nhấn [O] để mở https://pr.social/?ref=d41cd0a3 trên Chrome.", styles["white_bold"]),
            ("   • Tự đăng nhập & hoàn thành Cloudflare Turnstile trên Chrome.", styles["white_bold"]),
            ("   • Giữ tab ở trang pr.social/tasks và mở sẵn Instagram/TikTok.", styles["muted"]),
            ("", styles["default"]),
            ("3. Chạy tự động & chế độ cửa sổ nổi (HUD):", styles["green"]),
            ("   • Nhấn [S] để Bắt đầu. Nếu muốn nhìn trạng thái khi Chrome", styles["white_bold"]),
            ("     đang chạy bên dưới, thu nhỏ Termux thành Cửa sổ nổi / Chia đôi", styles["white_bold"]),
            ("     màn hình và nhấn [H] để bật giao diện HUD siêu gọn!", styles["cyan"]),
            ("   • Nhấn [D] bất kỳ lúc nào để chạy thử chế độ DEMO mô phỏng.", styles["yellow"]),
        )
        for idx, (txt, attr) in enumerate(lines):
            y = top + 1 + idx
            if y >= bottom - 1:
                break
            self._safe_add(win, y, 3, _truncate(txt, w - 4), attr)
