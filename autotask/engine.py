"""Core automation state machine for AUTOTASK PRO (Termux)."""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime
from typing import Callable

from .bridge import KNOWN_BROWSERS, DeviceBridge
from .modal_probe import (
    probe_active_task_continue_btn,
    probe_cancel_confirm_btn,
    probe_ig_chip_unselected,
    probe_ig_task_count,
    probe_ig_web_screen,
    probe_modal_is_like_task,
    probe_modal_layout,
    probe_photo_picker_screen,
    read_png_dimensions,
)
from .models import (
    EngineConfig,
    EngineState,
    EngineStatus,
    HistoryEntry,
    Platform,
    TaskAction,
    TaskItem,
)
from .platforms import (
    MEDIA_PICKER_PACKAGES,
    find_picker_latest_image,
    packages_for_platform,
    probe_social_screen,
)
from .pr_social import PrSocialScreen, PrSocialScreenType, analyze_pr_social_screen
from .storage import Storage
from .ui_parser import UiNode, find_by_text


class AutoTaskEngine:
    """Runs pr.social tasks via Chrome + Shizuku/ADB/Root UI automation."""

    def __init__(
        self,
        bridge: DeviceBridge,
        config: EngineConfig,
        state: EngineState,
        storage: Storage | None = None,
        on_update: Callable[[], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.bridge = bridge
        self.config = config
        self.state = state
        self.storage = storage
        self.on_update = on_update
        self._sleep = sleep_fn
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._last_screenshot_path = ""
        self._consecutive_failures = 0
        self._screen_w = state.screen_width
        self._screen_h = state.screen_height
        self._in_modal_chain = False
        self._chrome_opaque = False
        self._skipped_no_slots = False
        self._skipped_like = False
        self._pending_task_quota_pause = False
        self._waiting_reason = ""
        self._wait_polls = 0
        self._last_tap_desc = ""
        self._last_probe_detail = ""
        self._last_failed_handle = ""
        self._same_handle_failures = 0
        self._last_open_tasks_at = 0.0
        self._installed_social_cache: dict[str, bool] = {}
        self._cached_ig_web_probe: tuple[str, tuple[int, int] | None] | None = None

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _emit(self) -> None:
        if self.on_update:
            try:
                self.on_update()
            except Exception:
                pass

    def _log(self, level: str, message: str, toast: bool = False) -> None:
        with self._lock:
            self.state.add_log(level, message)
        if self.storage:
            self.storage.append_file_log(level, message)
        if toast and self.config.toast_enabled:
            self.bridge.notify_toast(message)
        self._emit()

    def _set_status(self, status: EngineStatus, message: str) -> None:
        with self._lock:
            self.state.status = status
            self.state.status_message = message
        self._emit()

    def _wait(self, seconds: float) -> bool:
        """Sleep cleanly; return True if stopped early."""
        duration = max(0.0, seconds)
        if self._sleep is not None:
            self._sleep(duration)
            return self._stop_event.is_set()
        return self._stop_event.wait(timeout=duration)

    def _enabled_platforms(self) -> set[Platform]:
        return {p for p in Platform if self.config.is_platform_enabled(p)}

    def check_bridge(self) -> bool:
        status = self.bridge.check_connection()
        with self._lock:
            self.state.bridge_connected = status.connected
            self.state.bridge_backend = status.backend
            self.state.bridge_detail = status.detail
            if status.connected:
                self._screen_w = max(320, status.screen_width)
                self._screen_h = max(480, status.screen_height)
                self.state.screen_width = self._screen_w
                self.state.screen_height = self._screen_h
        if status.connected:
            self._log("OK", f"Kết nối thành công: {status.detail}")
        else:
            self._log("ERR", f"Chưa kết nối thiết bị: {status.detail}")
        return status.connected

    def open_target_site(self, tasks_page: bool = False) -> bool:
        url = self.config.tasks_url if tasks_page else self.config.ref_url
        pkg = self._detect_browser_package("")
        ok = self.bridge.open_url(url, package=pkg)
        if ok:
            self._log("INFO", f"Đã mở trình duyệt tới {url}")
        else:
            self._log("ERR", f"Không thể mở {url}")
        return ok

    def start(self) -> bool:
        if self.is_running:
            return True
        if not self._enabled_platforms():
            self._log("WARN", "Cần bật ít nhất 1 nền tảng (IG / TT / YT) trước khi chạy!")
            return False
        if not self.check_bridge():
            self._set_status(
                EngineStatus.STOPPED,
                "Cần bật Shizuku (rish) hoặc ADB trước đã",
            )
            return False

        self._stop_event.clear()
        self._consecutive_failures = 0
        self._in_modal_chain = False
        self._chrome_opaque = False
        self._initial_opaque_png = None
        self._last_skip_png = None
        self._skipped_no_slots = False
        self._skipped_like = False
        self._pending_task_quota_pause = False
        self._waiting_reason = ""
        self._wait_polls = 0
        self._last_tap_desc = ""
        self._last_probe_detail = ""
        self._last_failed_handle = ""
        self._same_handle_failures = 0
        self._last_open_tasks_at = 0.0
        self._installed_social_cache.clear()
        self._cached_ig_web_probe = None
        self._set_status(EngineStatus.RUNNING, "ENGINE STARTED — sẵn sàng nhận task")
        self._log("OK", f"ENGINE STARTED ({self.config.click_mode.upper()})", toast=True)
        self._thread = threading.Thread(target=self._run_loop, name="autotask-engine", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None
        self._in_modal_chain = False
        self._chrome_opaque = False
        self._cached_ig_web_probe = None
        with self._lock:
            self.state.current_task = None
        if self.state.status != EngineStatus.WAITING_LOGIN:
            self._set_status(EngineStatus.STOPPED, "ENGINE STOPPED")
        self._log("INFO", "ENGINE STOPPED")

    def _dump_ui(self, fast: bool = False, timeout: float | None = None) -> UiNode | None:
        try:
            return self.bridge.dump_ui(fast=fast, timeout=timeout)  # type: ignore[call-arg]
        except TypeError:
            try:
                return self.bridge.dump_ui(fast=fast)  # type: ignore[call-arg]
            except TypeError:
                return self.bridge.dump_ui()

    def _primary_enabled_platform(self) -> Platform:
        for plat in (Platform.INSTAGRAM, Platform.TIKTOK, Platform.YOUTUBE):
            if self.config.is_platform_enabled(plat):
                return plat
        return Platform.INSTAGRAM

    def _tap_point(self, name: str, label: str = "") -> tuple[int, int]:
        x, y = self.config.resolve_tap_point(name, self._screen_w, self._screen_h)
        self._last_tap_desc = f"{name}({x},{y})"
        if label:
            self._set_status(EngineStatus.RUNNING, f"{label} ({x}, {y})")
        self.bridge.tap(x, y, jitter=self.config.human_jitter)
        return (x, y)

    def _ensure_browser_front(self) -> bool:
        fg = self.bridge.get_foreground_package()
        if self._is_photo_picker_pkg(fg):
            if not self._dismiss_photo_picker():
                return False
            fg = self.bridge.get_foreground_package()
        if fg and (fg in KNOWN_BROWSERS or "browser" in fg or "chrome" in fg):
            self._detect_browser_package(fg)
            return True
        pkg = self._detect_browser_package(fg)
        self.bridge.bring_app_to_front(pkg)
        if self._wait(0.45):
            return False
        return True

    def _consume_initial_opaque_png(self) -> bytes | None:
        png = getattr(self, "_initial_opaque_png", None)
        self._initial_opaque_png = None
        return png

    def _capture_chrome_png(self) -> bytes | None:
        self._last_skip_png = None
        cap_fn = getattr(self.bridge, "capture_screen_png", None)
        if not callable(cap_fn):
            return None
        png_bytes = cap_fn()
        return png_bytes if png_bytes else None

    def _scale_png_point(self, png_bytes: bytes, x: int, y: int) -> tuple[int, int]:
        dims = read_png_dimensions(png_bytes)
        if not dims:
            return (x, y)
        pw, ph = dims
        if pw <= 0 or ph <= 0 or (pw == self._screen_w and ph == self._screen_h):
            return (x, y)
        sx = max(1, round(x * self._screen_w / pw))
        sy = max(1, round(y * self._screen_h / ph))
        return (sx, sy)

    def _probe_modal_from_png(self, png_bytes: bytes) -> tuple[str, int | None]:
        layout, link_cy = probe_modal_layout(png_bytes)
        if link_cy is not None:
            _, link_cy = self._scale_png_point(png_bytes, 0, link_cy)
        return (layout, link_cy)

    def _probe_ig_web_from_png(self, png_bytes: bytes) -> tuple[str, tuple[int, int] | None]:
        status, pt = probe_ig_web_screen(png_bytes)
        if pt is not None:
            pt = self._scale_png_point(png_bytes, pt[0], pt[1])
        return (status, pt)

    def _probe_chrome_layout(self) -> tuple[str, int | None]:
        png_bytes = self._capture_chrome_png()
        if not png_bytes:
            return ("UNKNOWN", None)
        return self._probe_modal_from_png(png_bytes)

    def _probe_ig_web_layout(self) -> tuple[str, tuple[int, int] | None]:
        png_bytes = self._capture_chrome_png()
        if not png_bytes:
            return ("UNKNOWN", None)
        return self._probe_ig_web_from_png(png_bytes)

    def _update_ig_remaining_from_png(self, png_bytes: bytes | None) -> int | None:
        if not png_bytes:
            return None
        count = probe_ig_task_count(png_bytes)
        if count is not None:
            with self._lock:
                self.state.ig_remaining_tasks = count
        return count

    def _is_below_task_quota(self, count: int | None) -> bool:
        limit = self.config.min_remaining_tasks
        return bool(limit > 0 and count is not None and count <= limit)

    def _pause_if_below_quota(
        self, layout: str, ig_count: int | None, *, reload_if_low: bool = True
    ) -> tuple[bool, bytes | None]:
        """Reload when remaining IG tasks <= threshold (< 5 by default); pause in WAITING_TASKS if still low."""
        if ig_count is None or layout == "MODAL_ACTION":
            return (False, None)
        limit = self.config.min_remaining_tasks
        if self._is_below_task_quota(ig_count):
            if layout in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS"):
                self.bridge.press_back()
                self._wait(0.7)
            reloaded_png: bytes | None = None
            if reload_if_low:
                self._log(
                    "WARN",
                    f"IG còn {ig_count} nhiệm vụ (<= {limit}) — đang reload trang tìm nhiệm vụ mới...",
                )
                self._refresh_pr_social_list()
                reloaded_png = self._capture_chrome_png() if callable(getattr(self.bridge, "capture_screen_png", None)) else None
                if reloaded_png:
                    new_count = self._update_ig_remaining_from_png(reloaded_png)
                    if new_count is not None and new_count > limit:
                        self._log(
                            "OK",
                            f"Sau reload thấy {new_count} nhiệm vụ IG (> {limit}) -> làm tiếp như thường!",
                            toast=True,
                        )
                        self._waiting_reason = ""
                        self._wait_polls = 0
                        return (False, reloaded_png)
                    if new_count is not None:
                        ig_count = new_count
            self._in_modal_chain = False
            self._enter_waiting_tasks(ig_count)
            return (True, reloaded_png)
        self._log_resume_if_waiting(ig_count)
        return (False, None)

    def _is_like_modal_png(self, png_bytes: bytes | None) -> bool:
        return bool(png_bytes and probe_modal_is_like_task(png_bytes))

    def _dismiss_like_modal(
        self,
        reason: str = "Phát hiện nhiệm vụ Lượt thích — bỏ qua, tuyệt đối không làm!",
    ) -> None:
        self._log("WARN", reason)
        self.bridge.press_back()
        self._wait(0.7)
        self._in_modal_chain = False
        self._consecutive_failures = 0

    def _enter_like_waiting_pause(self) -> None:
        msg = "Thẻ đầu là nhiệm vụ Lượt thích (không làm) — tạm ngừng chờ nhiệm vụ Theo dõi mới..."
        if self.state.status != EngineStatus.WAITING_TASKS or self._waiting_reason != "like":
            self._log("WARN", msg, toast=True)
        self._waiting_reason = "like"
        self._in_modal_chain = False
        self._consecutive_failures = 0
        self._set_status(EngineStatus.WAITING_TASKS, msg)

    def _enter_waiting_tasks(self, count: int) -> None:
        limit = self.config.min_remaining_tasks
        msg = f"IG còn {count} nhiệm vụ (<= {limit}) — tạm ngừng chờ > {limit}..."
        if self.state.status != EngineStatus.WAITING_TASKS or self._waiting_reason != "quota":
            self._log("WARN", msg, toast=True)
        self._waiting_reason = "quota"
        self._set_status(EngineStatus.WAITING_TASKS, msg)

    def _log_resume_if_waiting(self, count: int) -> None:
        if self.state.status == EngineStatus.WAITING_TASKS and self._waiting_reason == "quota":
            limit = self.config.min_remaining_tasks
            self._log(
                "OK",
                f"IG đã lên {count} nhiệm vụ (> {limit}) -> tiếp tục làm tiếp!",
                toast=True,
            )
            self._waiting_reason = ""
            self._wait_polls = 0
            self._set_status(
                EngineStatus.RUNNING,
                f"IG còn {count} nhiệm vụ — tiếp tục làm...",
            )

    def _refresh_pr_social_list(self, use_open_url: bool = False) -> None:
        if not self._ensure_browser_front():
            return
        png = self._capture_chrome_png() if callable(getattr(self.bridge, "capture_screen_png", None)) else None
        if png:
            if probe_photo_picker_screen(png):
                self._dismiss_photo_picker(cancel_stuck=True)
                return
            layout, _ = self._probe_modal_from_png(png)
            if layout in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS"):
                self.bridge.press_back()
                if self._wait(0.7):
                    return
        self.bridge.swipe(
            self._screen_w // 2,
            int(self._screen_h * 0.24),
            self._screen_w // 2,
            int(self._screen_h * 0.88),
            450,
        )
        if self._wait(2.4):
            return
        if use_open_url:
            pkg = self._detect_browser_package(self.bridge.get_foreground_package())
            self._last_open_tasks_at = time.monotonic()
            self.bridge.open_url(self.config.tasks_url, package=pkg)
            if self._wait(2.4):
                return
            self._select_ig_chip_if_all_tab()

    def _should_use_chrome_social(self, platform: Platform) -> bool:
        mode = (self.config.social_target or "auto").lower()
        if mode == "chrome":
            return True
        if mode == "app":
            return False
        cached = self._installed_social_cache.get(platform.value)
        if cached is not None:
            return not cached
        backend = getattr(self.bridge, "backend_name", "")
        if backend not in ("rish", "adb", "su"):
            return False
        pkgs = packages_for_platform(platform)
        if not pkgs:
            return False
        res = self.bridge.run_shell(f"pm path {pkgs[0]} 2>/dev/null", timeout=3.0)
        installed = bool(res.ok and "package:" in (res.stdout or ""))
        self._installed_social_cache[platform.value] = installed
        return not installed

    def _tap_detected_link(self, link_cy: int | None) -> None:
        self._waiting_reason = ""
        if (
            link_cy is not None
            and int(0.55 * self._screen_h) <= link_cy <= int(0.66 * self._screen_h)
        ):
            lx, _ = self.config.resolve_tap_point(
                "link_btn", self._screen_w, self._screen_h
            )
            self._last_tap_desc = f"link({lx},{link_cy})"
            self._set_status(EngineStatus.RUNNING, f"Bấm link mở app ({lx}, {link_cy})")
            self.bridge.tap(lx, link_cy, jitter=self.config.human_jitter)
        else:
            self._tap_point("link_btn", "Bấm link mở app")

    def _format_chrome_diag(
        self,
        fg: str = "",
        layout: str = "",
        ig_status: str = "",
        url: str = "",
        ui_type: str = "",
        note: str = "",
    ) -> str:
        parts = [f"{self._screen_w}x{self._screen_h}"]
        if fg:
            parts.append(f"fg={fg}")
        if ui_type:
            parts.append(f"ui={ui_type}")
        if layout:
            parts.append(f"layout={layout}")
        if ig_status and ig_status != "UNKNOWN":
            parts.append(f"ig={ig_status}")
        if url:
            parts.append(f"url={url[:40]}")
        if self._last_tap_desc:
            parts.append(f"tap={self._last_tap_desc}")
        if note:
            parts.append(note[:45])
        return "[" + " | ".join(parts) + "]"

    def _note_failed_handle(self, task: TaskItem) -> None:
        handle_key = (task.handle or "").strip().lower()
        if handle_key and handle_key not in ("@task", "@next", "@coord"):
            if handle_key == self._last_failed_handle:
                self._same_handle_failures += 1
            else:
                self._last_failed_handle = handle_key
                self._same_handle_failures = 1

    def _reset_failed_handle(self) -> None:
        self._last_failed_handle = ""
        self._same_handle_failures = 0

    def _is_wrong_pr_social_url(self, url_text: str) -> bool:
        low = (url_text or "").lower()
        return "pr.social" in low and any(
            bad in low
            for bad in ("/my-tasks", "/dashboard", "/wallet", "/more", "/referrals", "/settings")
        )

    def _select_ig_chip_if_all_tab(self, png: bytes | None = None) -> bool:
        if self._primary_enabled_platform() != Platform.INSTAGRAM:
            return False
        cur_png = png or self._capture_chrome_png()
        if not cur_png:
            return False
        chip_pt = probe_ig_chip_unselected(cur_png)
        if chip_pt is None:
            return False
        sx, sy = self._scale_png_point(cur_png, chip_pt[0], chip_pt[1])
        self._last_tap_desc = f"ig_chip({sx},{sy})"
        self._log("INFO", f"Đang ở tab Tất cả -> bấm chọn tab Instagram ({sx}, {sy})")
        self.bridge.tap(sx, sy, jitter=self.config.human_jitter)
        return not self._wait(0.85)

    def _is_photo_picker_pkg(self, fg: str) -> bool:
        low = (fg or "").lower()
        return bool(
            fg in MEDIA_PICKER_PACKAGES
            or "permissioncontroller" in low
            or "photopicker" in low
            or "media.module" in low
        )

    def _is_photo_picker_ui(self, root: UiNode | None) -> bool:
        if root is None:
            return False
        joined = " ".join(n.combined_label.lower() for n in root.walk() if n.combined_label)
        return bool(
            ("chọn hình ảnh" in joined or "choose an image" in joined)
            and ("camera" in joined or "duyệt qua" in joined or "browse" in joined)
        )

    def _is_photo_picker_active(
        self, fg: str = "", root: UiNode | None = None, png: bytes | None = None
    ) -> bool:
        if self._is_photo_picker_pkg(fg):
            return True
        if root is not None and self._is_photo_picker_ui(root):
            return True
        return bool(png and probe_photo_picker_screen(png))

    def _tap_cancel_and_confirm(self) -> bool:
        """Click 'Hủy nhiệm vụ' on an active modal, then confirm 'Có, hủy'."""
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        root = self._dump_ui(fast=True, timeout=2.5)
        screen = analyze_pr_social_screen(root, self._enabled_platforms()) if root is not None else None

        # Already showing "Hủy nhiệm vụ này?  Có, hủy" confirmation
        if root is not None:
            confirm_nodes = find_by_text(root, ("có, hủy", "yes, cancel", "xác nhận hủy"), exact=False)
            if confirm_nodes:
                btn = confirm_nodes[0].clickable_target()
                self._log("INFO", f"Bấm xác nhận 'Có, hủy' ({btn.bounds.cx}, {btn.bounds.cy})")
                self.bridge.tap(btn.bounds.cx, btn.bounds.cy, jitter=self.config.human_jitter)
                return not self._wait(0.9)
        if has_cap:
            png0 = self._capture_chrome_png()
            if png0:
                c_pt0 = probe_cancel_confirm_btn(png0)
                if c_pt0 is not None:
                    sx, sy = self._scale_png_point(png0, c_pt0[0], c_pt0[1])
                    self._log("INFO", f"Bấm xác nhận 'Có, hủy' ({sx}, {sy})")
                    self.bridge.tap(sx, sy, jitter=self.config.human_jitter)
                    return not self._wait(0.9)

        tapped_cancel = False
        if screen is not None and screen.cancel_button is not None:
            self._log("INFO", "Bấm 'Hủy nhiệm vụ'")
            self.bridge.tap(
                screen.cancel_button.bounds.cx,
                screen.cancel_button.bounds.cy,
                jitter=self.config.human_jitter,
            )
            tapped_cancel = True
        elif has_cap:
            png = self._capture_chrome_png()
            layout, _ = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
            if layout == "MODAL_ACTION":
                cx = int(self._screen_w * 0.283)
                cy = int(
                    self._screen_h
                    * (0.954 if (self._screen_h / max(1, self._screen_w)) < 1.95 else 0.915)
                )
                self._log("INFO", f"Bấm 'Hủy nhiệm vụ' ({cx}, {cy})")
                self.bridge.tap(cx, cy, jitter=self.config.human_jitter)
                tapped_cancel = True

        if not tapped_cancel:
            return False
        if self._wait(0.85):
            return False

        # Second step: tap 'Có, hủy' on confirmation dialog ("Hủy nhiệm vụ này?  Có, hủy")
        root2 = self._dump_ui(fast=True, timeout=2.5)
        if root2 is not None:
            confirm_nodes = find_by_text(root2, ("có, hủy", "yes, cancel", "xác nhận hủy"), exact=False)
            if confirm_nodes:
                btn = confirm_nodes[0].clickable_target()
                self._log("INFO", f"Xác nhận 'Có, hủy' ({btn.bounds.cx}, {btn.bounds.cy})")
                self.bridge.tap(btn.bounds.cx, btn.bounds.cy, jitter=self.config.human_jitter)
                return not self._wait(0.9)
        if has_cap:
            png2 = self._capture_chrome_png()
            if png2:
                c_pt = probe_cancel_confirm_btn(png2)
                if c_pt is not None:
                    sx, sy = self._scale_png_point(png2, c_pt[0], c_pt[1])
                    self._log("INFO", f"Xác nhận 'Có, hủy' ({sx}, {sy})")
                    self.bridge.tap(sx, sy, jitter=self.config.human_jitter)
                    return not self._wait(0.9)
        return True

    def _cancel_stuck_active_task(self) -> bool:
        """Clear an open 'Đang làm' modal or 'Nhiệm vụ đang làm -> Tiếp tục' banner."""
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        root = self._dump_ui(fast=True, timeout=2.5)
        if root is not None:
            active_banner = find_by_text(root, ("nhiệm vụ đang làm",), exact=False)
            if active_banner:
                cont_btns = [
                    n.clickable_target()
                    for n in find_by_text(root, ("tiếp tục", "continue"), exact=True)
                    if n.bounds.cy < int(self._screen_h * 0.45)
                ]
                if cont_btns:
                    b = cont_btns[0]
                    self._log("INFO", f"Thấy banner Nhiệm vụ đang làm -> bấm Tiếp tục ({b.bounds.cx}, {b.bounds.cy})")
                    self.bridge.tap(b.bounds.cx, b.bounds.cy, jitter=self.config.human_jitter)
                    if self._wait(0.9):
                        return False
        elif has_cap:
            pass

        if has_cap:
            png = self._capture_chrome_png()
            if png:
                c_pt = probe_active_task_continue_btn(png)
                if c_pt is not None:
                    sx, sy = self._scale_png_point(png, c_pt[0], c_pt[1])
                    self._log("INFO", f"Thấy banner Nhiệm vụ đang làm -> bấm Tiếp tục ({sx}, {sy})")
                    self.bridge.tap(sx, sy, jitter=self.config.human_jitter)
                    if self._wait(0.9):
                        return False

        cancelled = self._tap_cancel_and_confirm()
        self._select_ig_chip_if_all_tab()
        return cancelled

    def _dismiss_photo_picker(self, cancel_stuck: bool = True) -> bool:
        """Close accidental Android 'Chọn hình ảnh' picker via system Back button and cancel stuck task."""
        self._log("INFO", "Phát hiện màn hình Chọn hình ảnh -> bấm nút Quay về (Back) để thoát")
        self._last_tap_desc = "back_key"
        self.bridge.press_back()
        if self._wait(0.85):
            return False

        fg2 = self.bridge.get_foreground_package()
        png2 = self._capture_chrome_png() if callable(getattr(self.bridge, "capture_screen_png", None)) else None
        if self._is_photo_picker_active(fg2, png=png2):
            self.bridge.press_back()
            if self._wait(0.7):
                return False
            fg3 = self.bridge.get_foreground_package()
            if self._is_photo_picker_pkg(fg3):
                pkg = self._detect_browser_package("")
                self.bridge.bring_app_to_front(pkg)
                if self._wait(0.6):
                    return False

        self._chrome_opaque = False
        self._in_modal_chain = False
        self._reset_failed_handle()
        if cancel_stuck:
            self._cancel_stuck_active_task()
        return True

    def _recover_to_pr_social_ig(
        self, reason: str = "", reset_handle: bool = True, scroll_next: bool = False
    ) -> bool:
        """Re-open pr.social/tasks on Chrome and switch back to the Instagram chip."""
        fg = self.bridge.get_foreground_package()
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        png_chk = self._capture_chrome_png() if has_cap else None
        if self._is_photo_picker_active(fg, png=png_chk):
            if not self._dismiss_photo_picker(cancel_stuck=True):
                return False
            fg = self.bridge.get_foreground_package()
        pkg = self._detect_browser_package(fg)
        if not fg or (fg != pkg and fg not in KNOWN_BROWSERS and "chrome" not in fg and "browser" not in fg):
            self.bridge.bring_app_to_front(pkg)
            if self._wait(0.5):
                return False
        note = f" ({reason})" if reason else ""
        self._log("INFO", f"Mở lại {self.config.tasks_url} và chuyển qua tab IG{note}")
        self._last_open_tasks_at = time.monotonic()
        self.bridge.open_url(self.config.tasks_url, package=pkg)
        if self._wait(2.4):
            return False
        self._select_ig_chip_if_all_tab()
        if scroll_next:
            self.bridge.swipe(
                self._screen_w // 2,
                int(self._screen_h * 0.72),
                self._screen_w // 2,
                int(self._screen_h * 0.42),
                320,
            )
            if self._wait(0.8):
                return False
        self._in_modal_chain = False
        if reset_handle:
            self._reset_failed_handle()
        return True

    def _start_xml_modal_and_open_link(self, start_node: UiNode | None = None) -> str:
        """Start an open pr.social modal using XML button bounds when known, then tap link."""
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        if has_cap:
            pre_png = self._capture_chrome_png()
            if self._is_like_modal_png(pre_png):
                self._dismiss_like_modal()
                return "SKIPPED_LIKE"
            layout, param = self._probe_modal_from_png(pre_png) if pre_png else ("UNKNOWN", None)
            if layout == "MODAL_NO_SLOTS":
                lay2, p2 = self._skip_consecutive_no_slots(param)
                if lay2 == "STOPPED":
                    return "STOPPED"
                if lay2 == "MODAL_LIKE":
                    return "SKIPPED_LIKE"
                if lay2 == "MODAL_ACTION":
                    self._tap_detected_link(p2)
                    return "LINK_TAPPED"
                if lay2 == "MODAL_NO_SLOTS":
                    return "SKIPPED_NO_SLOTS"
                if lay2 == "TASK_LIST":
                    return "NO_MODAL"
                if lay2 in ("MODAL_START", "MODAL_COUNTDOWN"):
                    return self._start_modal_and_open_link(
                        initial_png=getattr(self, "_last_skip_png", None) if lay2 == "MODAL_START" else None
                    )
            elif layout == "MODAL_ACTION":
                self._tap_detected_link(param)
                return "LINK_TAPPED"
            elif layout == "MODAL_COUNTDOWN":
                return self._start_modal_and_open_link()

        if start_node is not None and start_node.bounds.is_valid:
            sx, sy = start_node.bounds.cx, start_node.bounds.cy
            self._last_tap_desc = f"xml_start({sx},{sy})"
            self._set_status(EngineStatus.RUNNING, f"Bấm Bắt đầu ({sx}, {sy})")
            self.bridge.tap(sx, sy, jitter=self.config.human_jitter)
            if self._wait(0.85):
                return "STOPPED"
            if has_cap:
                post_png = self._capture_chrome_png()
                if self._is_like_modal_png(post_png):
                    self._dismiss_like_modal()
                    return "SKIPPED_LIKE"
                layout, param = self._probe_modal_from_png(post_png) if post_png else ("UNKNOWN", None)
                if layout == "MODAL_ACTION":
                    self._tap_detected_link(param)
                    return "LINK_TAPPED"
                if layout == "MODAL_NO_SLOTS":
                    lay2, p2 = self._skip_consecutive_no_slots(param)
                    if lay2 == "STOPPED":
                        return "STOPPED"
                    if lay2 == "MODAL_LIKE":
                        return "SKIPPED_LIKE"
                    if lay2 == "MODAL_ACTION":
                        self._tap_detected_link(p2)
                        return "LINK_TAPPED"
                    if lay2 == "MODAL_NO_SLOTS":
                        return "SKIPPED_NO_SLOTS"
                    return self._start_modal_and_open_link()
                if layout in ("MODAL_START", "MODAL_COUNTDOWN"):
                    return self._start_modal_and_open_link()
            root2 = self._dump_ui(fast=True, timeout=2.5)
            if root2 is not None:
                cur2 = analyze_pr_social_screen(root2, self._enabled_platforms())
                if cur2.current_task is not None and cur2.current_task.action == TaskAction.LIKE:
                    self._dismiss_like_modal()
                    return "SKIPPED_LIKE"
                if cur2.profile_link_node is not None:
                    self._tap_profile_link(cur2.profile_link_node)
                    return "LINK_TAPPED"
            self._tap_point("link_btn", "Bấm link mở app")
            return "LINK_TAPPED"

        return self._start_modal_and_open_link()

    def _retry_pr_social_modal_start(self, layout: str) -> str:
        """Retry opening/starting a pr.social modal safely. Returns STOPPED|LINK_TAPPED|STARTED|SKIP|SKIPPED_LIKE."""
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        if layout == "MODAL_COUNTDOWN":
            self._log("INFO", "Nút Bắt đầu đang đếm ngược -> chờ rồi bấm lại")
            if self._wait(1.0):
                return "STOPPED"
            png2 = self._capture_chrome_png() if has_cap else None
            if self._is_like_modal_png(png2):
                self._dismiss_like_modal()
                return "SKIPPED_LIKE"
            layout2, link_cy2 = self._probe_modal_from_png(png2) if png2 else ("UNKNOWN", None)
            if layout2 == "MODAL_ACTION":
                self._tap_detected_link(link_cy2)
                return "LINK_TAPPED"
            if layout2 not in ("MODAL_START", "MODAL_COUNTDOWN"):
                return "SKIP"
            self._tap_point("start_btn", "Bấm lại Bắt đầu")
            return "STOPPED" if self._wait(0.85) else "STARTED"
        if layout == "MODAL_START":
            if has_cap and self._is_like_modal_png(self._capture_chrome_png()):
                self._dismiss_like_modal()
                return "SKIPPED_LIKE"
            self._tap_point("start_btn", "Thử bấm lại Bắt đầu")
            return "STOPPED" if self._wait(0.85) else "STARTED"
        if layout == "TASK_LIST":
            self._tap_point("task_card", "Bấm lại thẻ nhiệm vụ đầu")
            if self._wait(0.6):
                return "STOPPED"
            png_card = self._capture_chrome_png() if has_cap else None
            if png_card and probe_photo_picker_screen(png_card):
                self._dismiss_photo_picker(cancel_stuck=True)
                return "SKIP"
            if self._is_like_modal_png(png_card):
                self._dismiss_like_modal()
                self._enter_like_waiting_pause()
                return "SKIPPED_LIKE"
            if png_card:
                card_lay, card_cy = self._probe_modal_from_png(png_card)
                if card_lay == "TASK_LIST":
                    return "SKIP"
                if card_lay == "MODAL_ACTION":
                    self._tap_detected_link(card_cy)
                    return "LINK_TAPPED"
                if card_lay not in ("MODAL_START", "MODAL_COUNTDOWN"):
                    return "SKIP"
            self._tap_point("start_btn", "Bấm Bắt đầu")
            return "STOPPED" if self._wait(0.85) else "STARTED"
        return "SKIP"

    def _wait_for_social_app(
        self,
        platform: Platform,
        screen: PrSocialScreen | None = None,
        allow_start_retry: bool = False,
    ) -> bool:
        deadline = time.monotonic() + min(5.0, self.config.load_timeout_sec)
        max_polls = 14
        retried_modal = False
        self._skipped_no_slots = False
        self._skipped_like = False
        for attempt in range(1, max_polls + 1):
            if time.monotonic() >= deadline or self._stop_event.is_set():
                break
            if self._wait(0.45):
                return False
            fg = self.bridge.get_foreground_package()
            if self._is_target_social_pkg(fg, platform):
                return True
            if attempt == 2:
                self._tap_point("link_btn", f"Bấm lại link mở {platform.display_name}")
            elif attempt == 3 and not retried_modal:
                retried_modal = True
                png = self._capture_chrome_png() if callable(getattr(self.bridge, "capture_screen_png", None)) else None
                if self._is_like_modal_png(png):
                    self._dismiss_like_modal()
                    self._skipped_like = True
                    return False
                layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                if layout == "MODAL_NO_SLOTS":
                    self._tap_no_slots_next(link_cy)
                    self._skipped_no_slots = True
                    return False
                if layout in ("MODAL_COUNTDOWN", "MODAL_START", "TASK_LIST") and allow_start_retry:
                    res = self._retry_pr_social_modal_start(layout)
                    if res == "STOPPED":
                        return False
                    if res == "SKIPPED_LIKE":
                        self._skipped_like = True
                        return False
                    if res == "LINK_TAPPED":
                        deadline = max(deadline, time.monotonic() + 3.5)
                    elif res == "STARTED":
                        deadline = max(deadline, time.monotonic() + 4.5)
                        if self._is_target_social_pkg(
                            self.bridge.get_foreground_package(), platform
                        ):
                            return True
                        self._tap_point("link_btn", f"Bấm link mở {platform.display_name}")
                elif layout == "MODAL_ACTION":
                    # Never tap start_btn (360, 1455) when Đang làm is open -> hits "Liên kết không hoạt động"
                    self._tap_detected_link(link_cy)
            elif attempt == 6:
                dummy_task = TaskItem(platform=platform, action=TaskAction.FOLLOW)
                self._handle_link_open_fallback(screen, dummy_task, attempt)
                if self._chrome_opaque and not self._is_target_social_pkg(
                    self.bridge.get_foreground_package(), platform
                ):
                    layout_fb, link_cy_fb = self._probe_chrome_layout()
                    if layout_fb == "MODAL_ACTION":
                        self._tap_detected_link(link_cy_fb)
                    elif layout_fb == "UNKNOWN":
                        self._tap_point(
                            "link_btn", f"Bấm lại link mở {platform.display_name}"
                        )
        return False

    def _tap_no_slots_next(self, btn_cy: int | None = None) -> bool:
        """Click 'Nhiệm vụ tiếp theo →' on a 'Đã hết chỗ' alert modal."""
        self._log("INFO", "Task đã hết chỗ -> tự động bấm Nhiệm vụ tiếp theo")
        bx, default_by = self.config.resolve_tap_point(
            "start_btn", self._screen_w, self._screen_h
        )
        by = (
            btn_cy
            if btn_cy is not None and int(0.82 * self._screen_h) <= btn_cy <= int(0.98 * self._screen_h)
            else default_by
        )
        self._set_status(EngineStatus.RUNNING, f"Đã hết chỗ -> Nhiệm vụ tiếp theo ({bx}, {by})")
        self.bridge.tap(bx, by, jitter=self.config.human_jitter)
        self._in_modal_chain = True
        return not self._wait(0.75)

    def _skip_consecutive_no_slots(self, initial_btn_cy: int | None = None) -> tuple[str, int | None]:
        """Advance through consecutive 'Đã hết chỗ' alerts up to 100 times."""
        param = initial_btn_cy
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        for _ in range(100):
            if not self._tap_no_slots_next(param):
                return ("STOPPED", None)
            if has_cap:
                png = self._capture_chrome_png()
                layout, param = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                if layout != "MODAL_NO_SLOTS" and self._is_like_modal_png(png):
                    self._dismiss_like_modal()
                    return ("MODAL_LIKE", None)
                self._last_skip_png = png
            else:
                layout, param = self._probe_chrome_layout()
            if layout != "MODAL_NO_SLOTS":
                return (layout, param)
        return ("MODAL_NO_SLOTS", param)

    def _resolve_no_slots_transition(self, initial_btn_cy: int | None) -> tuple[str, bytes | None]:
        """Skip consecutive 'Đã hết chỗ' alerts and resolve the landed screen."""
        layout2, param2 = self._skip_consecutive_no_slots(initial_btn_cy)
        landed_png = getattr(self, "_last_skip_png", None)
        self._last_skip_png = None
        if layout2 == "STOPPED":
            return ("STOPPED", None)
        if layout2 == "MODAL_LIKE":
            return ("SKIPPED_LIKE", None)
        if layout2 == "MODAL_ACTION":
            self._tap_detected_link(param2)
            return ("LINK_TAPPED", None)
        if layout2 == "MODAL_COUNTDOWN":
            if self._wait(0.95):
                return ("STOPPED", None)
            return ("CONTINUE", None)
        if layout2 == "TASK_LIST":
            self._tap_point("task_card", "Bấm thẻ nhiệm vụ đầu")
            if self._wait(0.6):
                return ("STOPPED", None)
            return ("CONTINUE", None)
        if layout2 == "MODAL_NO_SLOTS":
            return ("SKIPPED_NO_SLOTS", None)
        return ("CONTINUE", landed_png if layout2 == "MODAL_START" else None)

    def _start_modal_and_open_link(self, initial_png: bytes | None = None) -> str:
        """Click Bắt đầu, safely handle countdown, 'Đã hết chỗ', Like, or missing modal, then open social link.

        Returns 'LINK_TAPPED' | 'SKIPPED_NO_SLOTS' | 'SKIPPED_LIKE' | 'SKIPPED_LOW_QUOTA' | 'NO_MODAL' | 'STOPPED'.
        """
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        pending_png = initial_png
        for attempt in range(10):
            if has_cap:
                pre_png = pending_png if pending_png is not None else self._capture_chrome_png()
                pending_png = None
                if pre_png:
                    if probe_photo_picker_screen(pre_png):
                        self._dismiss_photo_picker(cancel_stuck=True)
                        return "NO_MODAL"
                    if self._is_like_modal_png(pre_png):
                        self._dismiss_like_modal()
                        return "SKIPPED_LIKE"
                    pre_lay, pre_cy = self._probe_modal_from_png(pre_png)
                    if pre_lay == "MODAL_ACTION":
                        if pre_cy is None and probe_ig_task_count(pre_png) is not None:
                            self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (màn duyệt)")
                            if self._wait(0.9):
                                return "STOPPED"
                            continue
                        # Already in "Đang làm": tap social link directly, never tap start_btn onto "Liên kết không hoạt động"
                        self._tap_detected_link(pre_cy)
                        return "LINK_TAPPED"
                    if pre_lay == "MODAL_NO_SLOTS":
                        status, pending_png = self._resolve_no_slots_transition(pre_cy)
                        if status == "CONTINUE":
                            continue
                        return status
                    if pre_lay == "TASK_LIST":
                        ig_cnt = self._update_ig_remaining_from_png(pre_png)
                        if self._is_below_task_quota(ig_cnt):
                            return "SKIPPED_LOW_QUOTA"
                        if attempt == 0:
                            self._tap_point("task_card", "Thử bấm lại thẻ nhiệm vụ đầu")
                            if self._wait(0.6):
                                return "STOPPED"
                            continue
                        return "NO_MODAL"
            self._tap_point("start_btn", "Bấm Bắt đầu")
            if self._wait(0.85):
                return "STOPPED"
            if not has_cap:
                self._tap_point("link_btn", "Bấm link mở app")
                return "LINK_TAPPED"

            post_png = self._capture_chrome_png()
            if post_png and probe_photo_picker_screen(post_png):
                self._dismiss_photo_picker(cancel_stuck=True)
                return "NO_MODAL"
            if self._is_like_modal_png(post_png):
                self._dismiss_like_modal()
                return "SKIPPED_LIKE"
            layout, param = self._probe_modal_from_png(post_png) if post_png else ("UNKNOWN", None)
            if layout == "MODAL_ACTION":
                self._tap_detected_link(param)
                return "LINK_TAPPED"
            if layout == "MODAL_NO_SLOTS":
                status, pending_png = self._resolve_no_slots_transition(param)
                if status == "CONTINUE":
                    continue
                return status
            if layout == "MODAL_COUNTDOWN":
                if self._wait(0.85):
                    return "STOPPED"
                continue
            if layout == "MODAL_START":
                if self._wait(0.45):
                    return "STOPPED"
                continue
            if layout in ("TASK_LIST", "UNKNOWN"):
                if attempt == 0:
                    continue
                return "NO_MODAL"
            self._tap_point("link_btn", "Bấm link mở app")
            return "LINK_TAPPED"

        return "SKIPPED_NO_SLOTS"

    def _wait_for_chrome_social_tab(
        self,
        platform: Platform,
        screen: PrSocialScreen | None = None,
        allow_start_retry: bool = False,
    ) -> bool:
        """Wait for social profile page (e.g. instagram.com) to load inside a Chrome tab."""
        self._cached_ig_web_probe = None
        self._skipped_no_slots = False
        self._skipped_like = False
        self._last_probe_detail = ""
        deadline = time.monotonic() + min(12.0, self.config.load_timeout_sec)
        retried_modal = False
        link_retried = False
        last_fg = ""
        last_layout = ""
        last_ig = ""
        last_url = ""
        last_ui = ""
        for attempt in range(1, 24):
            if time.monotonic() >= deadline or self._stop_event.is_set():
                break
            if self._wait(0.5):
                return False

            fg = self.bridge.get_foreground_package()
            if fg:
                last_fg = fg
            if self._is_photo_picker_pkg(fg):
                self._dismiss_photo_picker(cancel_stuck=False)
                self._last_probe_detail = self._format_chrome_diag(
                    fg=fg,
                    layout=last_layout,
                    ig_status=last_ig,
                    url=last_url,
                    ui_type=last_ui,
                    note="Đã bấm Quay về đóng Chọn hình ảnh",
                )
                return False
            if "android" in fg and fg != "com.android.chrome" and "browser" not in fg:
                dummy_task = TaskItem(platform=platform, action=TaskAction.FOLLOW)
                self._handle_link_open_fallback(screen, dummy_task, attempt)
                continue

            png = self._capture_chrome_png()
            if png:
                if probe_photo_picker_screen(png):
                    self._dismiss_photo_picker(cancel_stuck=False)
                    self._last_probe_detail = self._format_chrome_diag(
                        fg=fg or last_fg,
                        layout=last_layout,
                        ig_status=last_ig,
                        url=last_url,
                        ui_type=last_ui,
                        note="Đã bấm Quay về đóng Chọn hình ảnh",
                    )
                    return False
                ig_status, ig_pt = self._probe_ig_web_from_png(png)
                last_ig = ig_status
                if ig_status in ("FOLLOW_BTN", "ALREADY_FOLLOWING"):
                    self._cached_ig_web_probe = (ig_status, ig_pt)
                    return True

                if self._is_like_modal_png(png):
                    self._dismiss_like_modal()
                    self._skipped_like = True
                    return False

                layout, link_cy = self._probe_modal_from_png(png)
                last_layout = layout
                if layout == "MODAL_NO_SLOTS":
                    self._tap_no_slots_next(link_cy)
                    self._skipped_no_slots = True
                    return False
                if layout == "MODAL_ACTION" and attempt >= 2 and not link_retried:
                    link_retried = True
                    self._tap_detected_link(link_cy)
                    deadline = max(deadline, time.monotonic() + 7.0)
                    continue
                if layout in ("MODAL_START", "MODAL_COUNTDOWN") and allow_start_retry and not retried_modal:
                    retried_modal = True
                    res = self._retry_pr_social_modal_start(layout)
                    if res == "STOPPED":
                        return False
                    if res == "SKIPPED_LIKE":
                        self._skipped_like = True
                        return False
                    if res in ("LINK_TAPPED", "STARTED"):
                        deadline = max(deadline, time.monotonic() + 7.0)
                    if res == "STARTED":
                        png2 = self._capture_chrome_png()
                        if png2:
                            ig2, pt2 = self._probe_ig_web_from_png(png2)
                            last_ig = ig2
                            if ig2 in ("FOLLOW_BTN", "ALREADY_FOLLOWING"):
                                self._cached_ig_web_probe = (ig2, pt2)
                                return True
                            if self._is_like_modal_png(png2):
                                self._dismiss_like_modal()
                                self._skipped_like = True
                                return False
                            lay2, cy2 = self._probe_modal_from_png(png2)
                            last_layout = lay2
                            if lay2 == "MODAL_NO_SLOTS":
                                self._tap_no_slots_next(cy2)
                                self._skipped_no_slots = True
                                return False
                        self._tap_point("link_btn", f"Bấm link mở {platform.display_name}")
                    continue
                # Skip slow uiautomator dumps while page is rendering in Chrome when PNG capture works
                if attempt not in (4, 9, 14, 19):
                    continue

            root = self._dump_ui(fast=True, timeout=2.5)
            if root is not None:
                cur = analyze_pr_social_screen(root, self._enabled_platforms())
                last_ui = cur.screen_type.name
                url_low = cur.url_bar_text.lower()
                if cur.url_bar_text:
                    last_url = cur.url_bar_text
                if any(
                    dom in url_low
                    for dom in ("instagram.com", "tiktok.com", "youtube.com", "youtu.be")
                ):
                    if platform == Platform.INSTAGRAM:
                        probe = probe_social_screen(platform, root, TaskAction.FOLLOW)
                        if probe.unavailable_reason:
                            self._last_probe_detail = self._format_chrome_diag(
                                fg=last_fg,
                                layout=last_layout,
                                ig_status=last_ig,
                                url=last_url,
                                ui_type=last_ui,
                                note=f"IG lỗi: {probe.unavailable_reason}",
                            )
                            return False
                        joined_txt = " ".join(
                            n.text.lower() for n in root.walk() if n.text
                        )
                        if (
                            ("accounts/login" in url_low or "đăng nhập vào instagram" in joined_txt or "log in to instagram" in joined_txt)
                            and "theo dõi" not in joined_txt
                            and "follow" not in joined_txt
                        ):
                            self._last_probe_detail = self._format_chrome_diag(
                                fg=last_fg,
                                layout=last_layout,
                                ig_status=last_ig,
                                url=last_url,
                                ui_type=last_ui,
                                note="IG yêu cầu đăng nhập trên Chrome",
                            )
                            return False
                    if png is None or attempt >= 9:
                        return True
                elif (
                    cur.screen_type == PrSocialScreenType.TASK_STARTED_WAIT
                    and attempt >= 2
                    and not link_retried
                ):
                    link_retried = True
                    if cur.profile_link_node is not None:
                        self._tap_profile_link(cur.profile_link_node)
                    else:
                        self._tap_point("link_btn", f"Bấm lại link mở {platform.display_name}")
            elif attempt == 2 and png is None and not link_retried:
                link_retried = True
                self._tap_point("link_btn", f"Bấm lại link mở {platform.display_name}")
        if not self._last_probe_detail:
            fg_now = self.bridge.get_foreground_package() or last_fg
            if not last_url:
                snap = self._dump_ui(fast=True, timeout=2.0)
                if snap is not None:
                    cur_snap = analyze_pr_social_screen(snap, self._enabled_platforms())
                    last_ui = cur_snap.screen_type.name
                    if cur_snap.url_bar_text:
                        last_url = cur_snap.url_bar_text
            self._last_probe_detail = self._format_chrome_diag(
                fg=fg_now,
                layout=last_layout,
                ig_status=last_ig,
                url=last_url,
                ui_type=last_ui,
            )
        return False

    def _perform_chrome_social_action(self, task: TaskItem) -> tuple[bool, str]:
        """Follow / act on the social profile loaded inside Chrome."""
        if task.action == TaskAction.LIKE:
            return (False, "Bỏ qua nhiệm vụ Lượt thích (không làm)")
        plat_name = task.platform.display_name
        self._set_status(EngineStatus.RUNNING, f"{plat_name} (Chrome): kiểm tra nút theo dõi...")

        ig_status = "UNKNOWN"
        ig_pt: tuple[int, int] | None = None
        if self._cached_ig_web_probe is not None:
            ig_status, ig_pt = self._cached_ig_web_probe
            self._cached_ig_web_probe = None

        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        if ig_status == "UNKNOWN" and has_cap:
            for _ in range(4):
                ig_status, ig_pt = self._probe_ig_web_layout()
                if ig_status != "UNKNOWN":
                    break
                if self._wait(0.6):
                    return (False, "Đã dừng")

        if ig_status == "UNKNOWN":
            root = self._dump_ui(fast=True, timeout=2.5)
            if root is not None:
                probe = probe_social_screen(task.platform, root, task.action)
                if probe.ready:
                    if probe.unavailable_reason:
                        return (False, f"{plat_name}: {probe.unavailable_reason}")
                    if probe.already_done:
                        self._log("INFO", f"{plat_name} (Chrome): đã {task.action.vi_label} từ trước")
                        return (True, "OK")
                    if probe.action_node is not None:
                        delay = random.uniform(
                            self.config.action_delay_min, self.config.action_delay_max
                        )
                        if self._wait(delay):
                            return (False, "Đã dừng")
                        self.bridge.tap(
                            probe.action_node.bounds.cx,
                            probe.action_node.bounds.cy,
                            jitter=self.config.human_jitter,
                        )
                        self._log("INFO", f"{plat_name} (Chrome): đã bấm {task.action.vi_label} {task.handle}")
                        if self._wait(0.7):
                            return (False, "Đã dừng")
                        return (True, "OK")

        if ig_status == "ALREADY_FOLLOWING":
            self._log("INFO", f"{plat_name} (Chrome): đã theo dõi từ trước")
            return (True, "OK")

        delay = random.uniform(self.config.action_delay_min, self.config.action_delay_max)
        self._set_status(
            EngineStatus.RUNNING,
            f"{plat_name} (Chrome): chờ {delay:.1f}s rồi bấm {task.action.vi_label}...",
        )
        if self._wait(delay):
            return (False, "Đã dừng")

        if ig_status == "FOLLOW_BTN" and ig_pt is not None:
            self.bridge.tap(ig_pt[0], ig_pt[1], jitter=self.config.human_jitter)
            self._log(
                "INFO",
                f"{plat_name} (Chrome): đã bấm {task.action.vi_label} {task.handle} ({ig_pt[0]}, {ig_pt[1]})",
            )
            if self._wait(0.65):
                return (False, "Đã dừng")
            status2, pt2 = self._probe_ig_web_layout()
            if status2 == "FOLLOW_BTN":
                retry_pt = pt2 or ig_pt
                self.bridge.tap(retry_pt[0], retry_pt[1], jitter=self.config.human_jitter)
                if self._wait(0.65):
                    return (False, "Đã dừng")
        else:
            self._tap_point("ig_follow", f"{plat_name} (Chrome): bấm {task.action.vi_label} (tọa độ)")
            if self._wait(0.55):
                return (False, "Đã dừng")

        return (True, "OK")

    def _return_to_pr_social_tab(self) -> bool:
        """Close/back from in-Chrome social tab and return to pr.social/tasks."""
        self._set_status(EngineStatus.RUNNING, "Đang quay lại tab pr.social/tasks...")
        pkg = self._detect_browser_package("")
        fg = self.bridge.get_foreground_package()
        if not fg or (fg != pkg and fg not in KNOWN_BROWSERS and "chrome" not in fg and "browser" not in fg):
            self.bridge.bring_app_to_front(pkg)
            if self._wait(0.45):
                return False

        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        for step in range(3):
            self.bridge.press_back()
            if self._wait(0.55):
                return False

            fg = self.bridge.get_foreground_package()
            if fg and fg != pkg and fg not in KNOWN_BROWSERS and "chrome" not in fg and "browser" not in fg:
                self.bridge.bring_app_to_front(pkg)
                if self._wait(0.5):
                    return False

            png = self._capture_chrome_png() if has_cap else None
            if png:
                if probe_ig_web_screen(png)[0] in ("FOLLOW_BTN", "ALREADY_FOLLOWING"):
                    continue
                layout, _ = probe_modal_layout(png)
                if layout in ("MODAL_ACTION", "MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS"):
                    return True
                continue

            root = self._dump_ui(fast=True, timeout=2.5)
            if root is not None:
                cur = analyze_pr_social_screen(root, self._enabled_platforms())
                if "pr.social" in cur.url_bar_text.lower() or (
                    cur.screen_type not in (PrSocialScreenType.NOT_PR_SOCIAL, PrSocialScreenType.OPAQUE_WEBVIEW)
                ):
                    return True
                if any(
                    dom in cur.url_bar_text.lower()
                    for dom in ("instagram.com", "tiktok.com", "youtube.com")
                ):
                    continue

            if png is None and root is None and step == 0:
                return True

        return not has_cap

    def _verify_hybrid_after_tap(self, task: TaskItem) -> tuple[bool, str]:
        if self._chrome_opaque:
            self._tap_point("verify_btn", "Bấm Kiểm tra")
            self._log("INFO", "Bấm kiểm tra -> chờ chuyển Nhiệm vụ tiếp theo")
            if self._wait(1.0):
                return (False, "Đã dừng")
            fg_o = self.bridge.get_foreground_package()
            if self._is_photo_picker_pkg(fg_o):
                return (False, f"Mở nhầm Chọn hình ảnh [fg={fg_o}]")
            last_png: bytes | None = None
            if callable(getattr(self.bridge, "capture_screen_png", None)):
                for _ in range(4):
                    fg_o2 = self.bridge.get_foreground_package()
                    if self._is_photo_picker_pkg(fg_o2):
                        return (False, f"Mở nhầm Chọn hình ảnh [fg={fg_o2}]")
                    last_png = self._capture_chrome_png()
                    if not last_png:
                        break
                    layout, link_cy = self._probe_modal_from_png(last_png)
                    if layout != "MODAL_ACTION" or link_cy is None:
                        break
                    if self._wait(0.7):
                        return (False, "Đã dừng")
            if last_png:
                ig_count = self._update_ig_remaining_from_png(last_png)
                if self._is_below_task_quota(ig_count):
                    assert ig_count is not None
                    self._pending_task_quota_pause = True
                    self.bridge.press_back()
                    self._wait(0.7)
                    self._in_modal_chain = False
                    return (True, f"Xác nhận xong (IG còn {ig_count})")
            self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
            self._log("INFO", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
            self._in_modal_chain = True
            return (True, "Xác nhận -> Nhiệm vụ tiếp theo")

        last_ui_type = ""
        last_err_text = ""
        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        for retry in (1, 2):
            self._tap_point("verify_btn", f"Bấm Kiểm tra (lần {retry})")
            self._log("INFO", f"Bấm kiểm tra tọa độ (lần {retry})")
            for poll in range(3):
                if self._wait(1.2):
                    return (False, "Đã dừng")
                fg_v = self.bridge.get_foreground_package()
                if self._is_photo_picker_pkg(fg_v):
                    return (False, f"Mở nhầm Chọn hình ảnh [fg={fg_v}]")
                root = self._dump_ui(fast=True)
                if root is None:
                    self._chrome_opaque = True
                    last_png = self._capture_chrome_png() if has_cap else None
                    if last_png:
                        ig_cnt = self._update_ig_remaining_from_png(last_png)
                        if self._is_below_task_quota(ig_cnt):
                            assert ig_cnt is not None
                            self._pending_task_quota_pause = True
                            self.bridge.press_back()
                            self._wait(0.7)
                            self._in_modal_chain = False
                            return (True, f"Xác nhận xong (IG còn {ig_cnt})")
                    self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                    self._log("INFO", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                    self._in_modal_chain = True
                    return (True, "Xác nhận -> Nhiệm vụ tiếp theo")
                screen = analyze_pr_social_screen(root, self._enabled_platforms())
                last_ui_type = screen.screen_type.name
                if screen.error_text:
                    last_err_text = screen.error_text
                if screen.screen_type == PrSocialScreenType.OPAQUE_WEBVIEW:
                    self._chrome_opaque = True
                    self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                    self._log("INFO", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                    self._in_modal_chain = True
                    return (True, "Xác nhận -> Nhiệm vụ tiếp theo")
                if screen.screen_type == PrSocialScreenType.NOT_PR_SOCIAL and has_cap:
                    png_v = self._capture_chrome_png()
                    if png_v:
                        lay_v, lcy_v = self._probe_modal_from_png(png_v)
                        if lay_v == "MODAL_ACTION" and lcy_v is None:
                            self._chrome_opaque = True
                            ig_cnt = self._update_ig_remaining_from_png(png_v)
                            if self._is_below_task_quota(ig_cnt):
                                assert ig_cnt is not None
                                self._pending_task_quota_pause = True
                                self.bridge.press_back()
                                self._wait(0.7)
                                self._in_modal_chain = False
                                return (True, f"Xác nhận xong (IG còn {ig_cnt})")
                            self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                            self._log("INFO", "Bấm Nhiệm vụ tiếp theo (tọa độ)")
                            self._in_modal_chain = True
                            return (True, "Xác nhận -> Nhiệm vụ tiếp theo")
                if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                    self._in_modal_chain = False
                    self._handle_login_gate()
                    return (False, "Cần đăng nhập lại")
                if screen.screen_type == PrSocialScreenType.TASK_SUCCESS_NEXT:
                    png_s = self._capture_chrome_png() if has_cap else None
                    ig_cnt = self._update_ig_remaining_from_png(png_s)
                    if self._is_below_task_quota(ig_cnt):
                        assert ig_cnt is not None
                        self._pending_task_quota_pause = True
                        self._dismiss_modal(screen)
                        self._in_modal_chain = False
                        return (True, f"Xác nhận xong (IG còn {ig_cnt})")
                    if screen.next_button is not None:
                        self._tap_next_task(screen)
                    else:
                        self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo")
                    self._in_modal_chain = True
                    return (True, "Xác nhận thành công")
                if screen.screen_type == PrSocialScreenType.TASK_LIST:
                    self._in_modal_chain = False
                    return (True, "Đã hoàn tất")
                if screen.screen_type == PrSocialScreenType.TASK_STARTED_WAIT:
                    if screen.error_text:
                        self._log("WARN", f"Web báo lỗi kiểm tra: {screen.error_text}")
                        break
                    if poll >= 1 and screen.verify_button is not None:
                        break
        diag = self._format_chrome_diag(
            fg=self.bridge.get_foreground_package(),
            ui_type=last_ui_type,
            note=last_err_text,
        )
        return (False, f"Kiểm tra không thành công {diag}")

    def _run_hybrid_cycle(self, started_at: float) -> bool:
        """Fast coordinate taps on pr.social + smart UI follow on Instagram (with coord fallback)."""
        task: TaskItem | None = None
        screen: PrSocialScreen | None = None

        if not self._in_modal_chain:
            screen = self._ensure_pr_social_screen()
            if screen is None:
                return False
            if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                self._handle_login_gate()
                return False
            if screen.screen_type == PrSocialScreenType.OPAQUE_WEBVIEW:
                self._chrome_opaque = True
            else:
                self._chrome_opaque = False

            if screen.screen_type == PrSocialScreenType.TASK_SUCCESS_NEXT:
                if screen.next_button is not None:
                    self._tap_next_task(screen)
                else:
                    self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo")
                self._in_modal_chain = True
                return True

            if screen.screen_type == PrSocialScreenType.OPAQUE_WEBVIEW:
                task = TaskItem(
                    self._primary_enabled_platform(), TaskAction.FOLLOW, handle="@task"
                )
                with self._lock:
                    self.state.current_task = task
                png = self._consume_initial_opaque_png() or self._capture_chrome_png()
                if png and probe_photo_picker_screen(png):
                    self._dismiss_photo_picker(cancel_stuck=True)
                    return False
                layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                if png and layout == "TASK_LIST" and probe_active_task_continue_btn(png) is not None:
                    if self._cancel_stuck_active_task():
                        png = self._capture_chrome_png()
                        layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                if (
                    png
                    and layout == "TASK_LIST"
                    and self._select_ig_chip_if_all_tab(png)
                ):
                    png = self._capture_chrome_png()
                    layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                ig_count = self._update_ig_remaining_from_png(png)
                paused, reloaded_png = self._pause_if_below_quota(layout, ig_count)
                if paused:
                    return False
                if reloaded_png is not None:
                    png = reloaded_png
                    layout, link_cy = self._probe_modal_from_png(png)
                    if layout == "TASK_LIST" and probe_active_task_continue_btn(png) is not None:
                        if self._cancel_stuck_active_task():
                            png = self._capture_chrome_png()
                            layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                    if layout == "TASK_LIST" and self._select_ig_chip_if_all_tab(png):
                        png = self._capture_chrome_png()
                        layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                    ig_count = self._update_ig_remaining_from_png(png)
                if self._is_like_modal_png(png):
                    self._dismiss_like_modal()
                    return True
                if layout == "MODAL_NO_SLOTS":
                    layout, link_cy = self._skip_consecutive_no_slots(link_cy)
                    if layout == "STOPPED":
                        return False
                    if layout == "MODAL_LIKE":
                        return True
                if layout == "MODAL_ACTION" and link_cy is None and ig_count is not None:
                    # On "Đang duyệt / Nhiệm vụ tiếp theo →" (5_next), avoid tapping 0.940 ("Mở Nhiệm vụ của tôi")
                    self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (màn duyệt)")
                    if self._wait(0.9):
                        return False
                    png = self._capture_chrome_png()
                    if png and probe_photo_picker_screen(png):
                        self._dismiss_photo_picker(cancel_stuck=True)
                        return False
                    layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                    ig_count = self._update_ig_remaining_from_png(png)
                    paused2, reloaded_png2 = self._pause_if_below_quota(layout, ig_count)
                    if paused2:
                        return False
                    if reloaded_png2 is not None:
                        png = reloaded_png2
                        layout, link_cy = self._probe_modal_from_png(png)
                        ig_count = self._update_ig_remaining_from_png(png)
                    if self._is_like_modal_png(png):
                        self._dismiss_like_modal()
                        return True
                    if layout == "MODAL_NO_SLOTS":
                        layout, link_cy = self._skip_consecutive_no_slots(link_cy)
                        if layout == "STOPPED":
                            return False
                        if layout == "MODAL_LIKE":
                            return True
                if layout == "MODAL_ACTION":
                    # Already in "Đang làm" state: never tap start_btn onto "Liên kết không hoạt động"
                    self._tap_detected_link(link_cy)
                elif layout == "MODAL_NO_SLOTS":
                    self._consecutive_failures = 0
                    self._in_modal_chain = True
                    return True
                elif layout == "MODAL_COUNTDOWN":
                    if self._wait(1.0):
                        return False
                    res = self._start_modal_and_open_link()
                    if res == "STOPPED":
                        return False
                    if res in ("SKIPPED_NO_SLOTS", "SKIPPED_LIKE"):
                        self._consecutive_failures = 0
                        return True
                    if res == "SKIPPED_LOW_QUOTA":
                        paused_k, _ = self._pause_if_below_quota("TASK_LIST", ig_count)
                        return not paused_k
                    if res == "NO_MODAL":
                        self._refresh_pr_social_list()
                        return False
                elif layout == "MODAL_START":
                    res = self._start_modal_and_open_link(initial_png=png)
                    if res == "STOPPED":
                        return False
                    if res in ("SKIPPED_NO_SLOTS", "SKIPPED_LIKE"):
                        self._consecutive_failures = 0
                        return True
                    if res == "SKIPPED_LOW_QUOTA":
                        paused_k, _ = self._pause_if_below_quota("TASK_LIST", ig_count)
                        return not paused_k
                    if res == "NO_MODAL":
                        self._refresh_pr_social_list()
                        return False
                else:
                    self._tap_point("task_card", "Bấm thẻ nhiệm vụ đầu")
                    if self._wait(0.6):
                        return False
                    res = self._start_modal_and_open_link()
                    if res == "STOPPED":
                        return False
                    if res == "SKIPPED_LIKE":
                        self._enter_like_waiting_pause()
                        return False
                    if res == "SKIPPED_LOW_QUOTA":
                        paused_k, _ = self._pause_if_below_quota("TASK_LIST", self.state.ig_remaining_tasks)
                        return not paused_k
                    if res == "NO_MODAL":
                        self._log("INFO", "Không thấy nhiệm vụ mở ra — đang reload trang pr.social/tasks...")
                        self._refresh_pr_social_list()
                        return False
                    if res == "SKIPPED_NO_SLOTS":
                        self._consecutive_failures = 0
                        return True
            elif screen.screen_type == PrSocialScreenType.TASK_LIST:
                has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
                if has_cap:
                    png_list = self._capture_chrome_png()
                    if png_list and probe_active_task_continue_btn(png_list) is not None:
                        if self._cancel_stuck_active_task():
                            png_list = self._capture_chrome_png()
                    if self._select_ig_chip_if_all_tab(png_list):
                        refreshed = self._dump_ui(fast=True, timeout=2.5)
                        if refreshed is not None:
                            ref_screen = analyze_pr_social_screen(refreshed, self._enabled_platforms())
                            if ref_screen.screen_type == PrSocialScreenType.TASK_LIST:
                                screen = ref_screen
                        png_list = self._capture_chrome_png()
                    ig_cnt = self._update_ig_remaining_from_png(png_list)
                    paused_q, reloaded_q = self._pause_if_below_quota("TASK_LIST", ig_cnt)
                    if paused_q:
                        return False
                    if reloaded_q is not None:
                        refreshed_q = self._dump_ui(fast=True, timeout=2.5)
                        if refreshed_q is not None:
                            ref_screen_q = analyze_pr_social_screen(refreshed_q, self._enabled_platforms())
                            if ref_screen_q.screen_type == PrSocialScreenType.TASK_LIST:
                                screen = ref_screen_q
                task = screen.top_card_task or TaskItem(
                    self._primary_enabled_platform(), TaskAction.FOLLOW, handle="@task"
                )
                with self._lock:
                    self.state.current_task = task
                if screen.top_card_node is not None:
                    self._last_tap_desc = (
                        f"card({screen.top_card_node.bounds.cx},{screen.top_card_node.bounds.cy})"
                    )
                    self._set_status(
                        EngineStatus.RUNNING,
                        f"Bấm thẻ nhiệm vụ: {task.label()}",
                    )
                    self.bridge.tap(
                        screen.top_card_node.bounds.cx,
                        screen.top_card_node.bounds.cy,
                        jitter=self.config.human_jitter,
                    )
                else:
                    self._tap_point("task_card", "Bấm thẻ nhiệm vụ đầu")
                if self._wait(0.6):
                    return False
                if has_cap:
                    res = self._start_xml_modal_and_open_link()
                    if res == "STOPPED":
                        return False
                    if res == "SKIPPED_LIKE":
                        self._enter_like_waiting_pause()
                        return False
                    if res == "SKIPPED_LOW_QUOTA":
                        paused_k, _ = self._pause_if_below_quota("TASK_LIST", self.state.ig_remaining_tasks)
                        return not paused_k
                    if res == "NO_MODAL":
                        self._log("INFO", "Không thấy nhiệm vụ mở ra — đang reload trang pr.social/tasks...")
                        self._refresh_pr_social_list()
                        return False
                    if res == "SKIPPED_NO_SLOTS":
                        self._consecutive_failures = 0
                        self._reset_failed_handle()
                        return True
                else:
                    self._tap_point("start_btn", "Bấm Bắt đầu")
                    if self._wait(0.85):
                        return False
                    self._tap_point("link_btn", "Bấm link mở app")
            elif screen.screen_type == PrSocialScreenType.TASK_MODAL_START:
                task = screen.current_task or TaskItem(
                    self._primary_enabled_platform(), TaskAction.FOLLOW, handle="@task"
                )
                if task.action == TaskAction.LIKE:
                    self._log("WARN", "Phát hiện nhiệm vụ Lượt thích — bỏ qua, tuyệt đối không làm!")
                    self._dismiss_modal(screen)
                    self._consecutive_failures = 0
                    return True
                if task.platform not in self._enabled_platforms():
                    self._log("INFO", f"Bỏ qua task {task.platform.display_name} (đang tắt)")
                    self._dismiss_modal(screen)
                    return False
                with self._lock:
                    self.state.current_task = task
                res = self._start_xml_modal_and_open_link(screen.start_button)
                if res == "STOPPED":
                    return False
                if res == "SKIPPED_LOW_QUOTA":
                    paused_k, _ = self._pause_if_below_quota("TASK_LIST", self.state.ig_remaining_tasks)
                    return not paused_k
                if res == "NO_MODAL":
                    self._log("INFO", "Không thấy nhiệm vụ mở ra — đang reload trang pr.social/tasks...")
                    self._refresh_pr_social_list()
                    return False
                if res in ("SKIPPED_NO_SLOTS", "SKIPPED_LIKE"):
                    self._consecutive_failures = 0
                    self._reset_failed_handle()
                    return True
            elif screen.screen_type == PrSocialScreenType.TASK_STARTED_WAIT:
                task = screen.current_task or TaskItem(
                    self._primary_enabled_platform(), TaskAction.FOLLOW, handle="@task"
                )
                if task.action == TaskAction.LIKE:
                    self._log("WARN", "Phát hiện nhiệm vụ Lượt thích — hủy bỏ, không làm!")
                    self._cancel_stuck_active_task()
                    self._consecutive_failures = 0
                    return False
                with self._lock:
                    self.state.current_task = task
                if screen.profile_link_node is not None:
                    self._tap_profile_link(screen.profile_link_node)
                else:
                    self._tap_point("link_btn", "Bấm link mở app")
            elif screen.screen_type == PrSocialScreenType.NOT_PR_SOCIAL:
                diag = self._format_chrome_diag(
                    fg=self.bridge.get_foreground_package(),
                    ui_type=screen.screen_type.name,
                    url=screen.url_bar_text,
                )
                self._log("ERR", f"Chưa mở đúng trang pr.social trên Chrome {diag}")
                return False
        else:
            if not self._ensure_browser_front():
                return False
            # Brief settle after "Nhiệm vụ tiếp theo →"; only poll longer if countdown actually renders
            if self._wait(0.5):
                return False
            task = TaskItem(
                self._primary_enabled_platform(), TaskAction.FOLLOW, handle="@next"
            )
            with self._lock:
                self.state.current_task = task
            png = self._capture_chrome_png()
            if png and probe_photo_picker_screen(png):
                self._dismiss_photo_picker(cancel_stuck=True)
                return False
            layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
            if layout == "MODAL_COUNTDOWN":
                for _ in range(3):
                    if self._wait(1.2):
                        return False
                    png = self._capture_chrome_png()
                    if not png:
                        break
                    if probe_photo_picker_screen(png):
                        self._dismiss_photo_picker(cancel_stuck=True)
                        return False
                    layout, link_cy = self._probe_modal_from_png(png)
                    if layout != "MODAL_COUNTDOWN":
                        break
            ig_count = self._update_ig_remaining_from_png(png)
            paused, reloaded_png = self._pause_if_below_quota(layout, ig_count)
            if paused:
                return False
            if reloaded_png is not None:
                png = reloaded_png
                layout, link_cy = self._probe_modal_from_png(png)
                ig_count = self._update_ig_remaining_from_png(png)
            if self._is_like_modal_png(png):
                self._dismiss_like_modal()
                return True
            if layout == "MODAL_NO_SLOTS":
                layout, link_cy = self._skip_consecutive_no_slots(link_cy)
                if layout == "STOPPED":
                    return False
                if layout == "MODAL_LIKE":
                    return True
            if layout == "MODAL_ACTION" and link_cy is None and ig_count is not None:
                self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo (màn duyệt)")
                if self._wait(0.9):
                    return False
                png = self._capture_chrome_png()
                if png and probe_photo_picker_screen(png):
                    self._dismiss_photo_picker(cancel_stuck=True)
                    return False
                layout, link_cy = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                ig_count = self._update_ig_remaining_from_png(png)
                paused2, reloaded_png2 = self._pause_if_below_quota(layout, ig_count)
                if paused2:
                    return False
                if reloaded_png2 is not None:
                    png = reloaded_png2
                    layout, link_cy = self._probe_modal_from_png(png)
                    ig_count = self._update_ig_remaining_from_png(png)
                if self._is_like_modal_png(png):
                    self._dismiss_like_modal()
                    return True
                if layout == "MODAL_NO_SLOTS":
                    layout, link_cy = self._skip_consecutive_no_slots(link_cy)
                    if layout == "STOPPED":
                        return False
                    if layout == "MODAL_LIKE":
                        return True
            if layout == "MODAL_ACTION":
                self._tap_detected_link(link_cy)
            elif layout == "MODAL_NO_SLOTS":
                self._consecutive_failures = 0
                self._in_modal_chain = True
                return True
            elif layout == "TASK_LIST":
                self._tap_point("task_card", "Bấm thẻ nhiệm vụ đầu")
                if self._wait(0.6):
                    return False
                res = self._start_modal_and_open_link()
                if res == "STOPPED":
                    return False
                if res == "SKIPPED_LIKE":
                    self._enter_like_waiting_pause()
                    return False
                if res == "SKIPPED_LOW_QUOTA":
                    paused_k, _ = self._pause_if_below_quota("TASK_LIST", self.state.ig_remaining_tasks)
                    return not paused_k
                if res == "NO_MODAL":
                    self._in_modal_chain = False
                    self._refresh_pr_social_list()
                    return False
                if res == "SKIPPED_NO_SLOTS":
                    self._consecutive_failures = 0
                    return True
            else:
                res = self._start_modal_and_open_link(
                    initial_png=png if layout in ("MODAL_START", "MODAL_COUNTDOWN") else None
                )
                if res == "STOPPED":
                    return False
                if res in ("SKIPPED_NO_SLOTS", "SKIPPED_LIKE"):
                    self._consecutive_failures = 0
                    return True
                if res == "SKIPPED_LOW_QUOTA":
                    paused_k, _ = self._pause_if_below_quota("TASK_LIST", self.state.ig_remaining_tasks)
                    return not paused_k
                if res == "NO_MODAL":
                    self._in_modal_chain = False
                    self._refresh_pr_social_list()
                    return False

        if task is None:
            return False

        chrome_social = self._should_use_chrome_social(task.platform)
        opened = (
            self._wait_for_chrome_social_tab(
                task.platform, screen=screen, allow_start_retry=True
            )
            if chrome_social
            else self._wait_for_social_app(
                task.platform, screen=screen, allow_start_retry=True
            )
        )
        if self._skipped_no_slots:
            self._skipped_no_slots = False
            self._consecutive_failures = 0
            self._reset_failed_handle()
            self._in_modal_chain = True
            return True
        if self._skipped_like:
            self._skipped_like = False
            self._consecutive_failures = 0
            self._in_modal_chain = False
            return True
        if not opened:
            fg_fail = self.bridge.get_foreground_package()
            if self._is_photo_picker_pkg(fg_fail) or "Chọn hình ảnh" in self._last_probe_detail:
                self._in_modal_chain = False
                self._note_failed_handle(task)
                self._record_result(
                    task, "FAIL", f"Mở nhầm Chọn hình ảnh {self._last_probe_detail}".strip(), started_at
                )
                if self._is_photo_picker_pkg(fg_fail):
                    self._dismiss_photo_picker(cancel_stuck=True)
                else:
                    self._cancel_stuck_active_task()
                return False
            if chrome_social and callable(getattr(self.bridge, "capture_screen_png", None)):
                png_err = self._capture_chrome_png()
                if png_err and probe_ig_web_screen(png_err)[0] != "UNKNOWN":
                    self._return_to_pr_social_tab()
            self._in_modal_chain = False
            self._note_failed_handle(task)
            if chrome_social:
                fail_msg = (
                    f"Không mở được trang MXH trên Chrome {self._last_probe_detail}".strip()
                )
            else:
                fail_msg = "Không mở được app mạng xã hội"
            self._record_result(task, "FAIL", fail_msg, started_at)
            repeat_fail = self._same_handle_failures >= 2
            self._cancel_modal_if_present(force_skip=repeat_fail, failed_handle=task.handle)
            if chrome_social:
                wrong_url = self._is_wrong_pr_social_url(self._last_probe_detail)
                self._recover_to_pr_social_ig(
                    "lạc trang -> về tasks/IG" if wrong_url else "lỗi mở MXH -> về tasks/IG",
                    reset_handle=wrong_url or repeat_fail,
                    scroll_next=repeat_fail and not wrong_url,
                )
            return False

        if chrome_social:
            ok, reason = self._perform_chrome_social_action(task)
            returned = self._return_to_pr_social_tab()
            if not returned:
                self._in_modal_chain = False
                self._record_result(task, "FAIL", "Chưa quay lại được tab pr.social", started_at)
                self._recover_to_pr_social_ig("chưa quay lại được tab pr.social")
                return False
        else:
            ok, reason = self._perform_social_action(
                task, allow_coord_fallback=True, fast_mode=True
            )
            if not self._return_to_browser(fast=True):
                self._log("WARN", "Chưa tự quay lại trình duyệt được — kiểm tra cửa sổ")

        if not ok:
            self._in_modal_chain = False
            self._note_failed_handle(task)
            self._record_result(task, "FAIL", reason, started_at)
            repeat_fail = self._same_handle_failures >= 2
            self._cancel_modal_if_present(force_skip=repeat_fail, failed_handle=task.handle)
            if chrome_social:
                self._recover_to_pr_social_ig(
                    "lỗi thao tác -> về tasks/IG",
                    reset_handle=repeat_fail,
                    scroll_next=repeat_fail,
                )
            return False

        if self._wait(0.3):
            return False

        verified, verify_reason = self._verify_hybrid_after_tap(task)
        if verified:
            self._record_result(task, "OK", verify_reason, started_at)
            self._consecutive_failures = 0
            self._reset_failed_handle()
            if self._pending_task_quota_pause:
                self._pending_task_quota_pause = False
                if self.state.ig_remaining_tasks is not None:
                    self._enter_waiting_tasks(self.state.ig_remaining_tasks)
            return True

        self._in_modal_chain = False
        self._note_failed_handle(task)
        self._record_result(task, "FAIL", verify_reason, started_at)
        fg_fail_v = self.bridge.get_foreground_package()
        if self._is_photo_picker_pkg(fg_fail_v) or "Chọn hình ảnh" in verify_reason:
            if self._is_photo_picker_pkg(fg_fail_v):
                self._dismiss_photo_picker(cancel_stuck=True)
            else:
                self._cancel_stuck_active_task()
            return False
        repeat_fail = self._same_handle_failures >= 2
        self._cancel_modal_if_present(force_skip=repeat_fail, failed_handle=task.handle)
        if chrome_social:
            self._recover_to_pr_social_ig(
                "lỗi kiểm tra -> về tasks/IG",
                reset_handle=repeat_fail,
                scroll_next=repeat_fail,
            )
        return False

    def _run_coords_cycle(self, started_at: float) -> bool:
        """Pure coordinate auto-click cycle (no uiautomator XML dumps)."""
        if not self._ensure_browser_front():
            return False
        plat = self._primary_enabled_platform()
        task = TaskItem(plat, TaskAction.FOLLOW, handle="@coord")
        with self._lock:
            self.state.current_task = task

        if not self._in_modal_chain:
            self._tap_point("task_card", "Bấm thẻ nhiệm vụ đầu")
            if self._wait(0.5):
                return False

        self._tap_point("start_btn", "Bấm Bắt đầu")
        if self._wait(0.85):
            return False

        self._tap_point("link_btn", "Bấm link mở app")
        chrome_social = self._should_use_chrome_social(plat)
        opened = (
            self._wait_for_chrome_social_tab(plat, allow_start_retry=True)
            if chrome_social
            else self._wait_for_social_app(plat, allow_start_retry=True)
        )
        if not opened:
            self._in_modal_chain = False
            self._record_result(task, "FAIL", "Chưa chuyển sang trang mạng xã hội", started_at)
            return False

        if chrome_social:
            ok_act, reason_act = self._perform_chrome_social_action(task)
            if not self._return_to_pr_social_tab() or not ok_act:
                self._in_modal_chain = False
                self._record_result(task, "FAIL", reason_act if not ok_act else "Chưa quay lại pr.social", started_at)
                return False
        else:
            delay = random.uniform(self.config.action_delay_min, self.config.action_delay_max)
            self._set_status(EngineStatus.RUNNING, f"Chờ {delay:.1f}s rồi bấm Theo dõi...")
            if self._wait(delay):
                return False
            self._tap_point("ig_follow", "Bấm Theo dõi (tọa độ)")
            if self._wait(0.35):
                return False

            if not self._return_to_browser(fast=True):
                self._log("WARN", "Chưa tự quay lại trình duyệt được")
            if self._wait(0.15):
                return False

        self._tap_point("verify_btn", "Bấm Kiểm tra")
        if self._wait(1.8):
            return False

        self._tap_point("next_btn", "Bấm Nhiệm vụ tiếp theo")
        self._in_modal_chain = True
        self._record_result(task, "OK", "Auto click tọa độ", started_at)
        self._consecutive_failures = 0
        return True

    def run_single_cycle(self) -> bool:
        """Execute one full task cycle synchronously (useful for tests or single-step)."""
        started_at = time.monotonic()
        if self.config.click_mode == "coords":
            return self._run_coords_cycle(started_at)
        if self.config.click_mode == "hybrid":
            return self._run_hybrid_cycle(started_at)

        screen = self._ensure_pr_social_screen()
        if screen is None:
            return False

        if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
            self._handle_login_gate()
            return False

        if screen.screen_type == PrSocialScreenType.TASK_SUCCESS_NEXT:
            self._tap_next_task(screen)
            return True

        opened_from_list = screen.screen_type == PrSocialScreenType.TASK_LIST
        if opened_from_list:
            screen = self._open_top_task_card(screen)
            if screen is None:
                return False
            if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                self._handle_login_gate()
                return False

        prev_task = screen.current_task
        if prev_task is not None and prev_task.action == TaskAction.LIKE:
            self._log("WARN", "Phát hiện nhiệm vụ Lượt thích — bỏ qua, tuyệt đối không làm!")
            self._dismiss_modal(screen)
            if opened_from_list:
                self._enter_like_waiting_pause()
            else:
                self._consecutive_failures = 0
            return False
        if screen.screen_type == PrSocialScreenType.TASK_MODAL_START:
            if (
                prev_task is not None
                and prev_task.platform not in self._enabled_platforms()
            ):
                self._log(
                    "INFO",
                    f"Bỏ qua task {prev_task.platform.display_name} (đang tắt)",
                )
                self._dismiss_modal(screen)
                return False
            screen = self._click_start_task(screen)
            if screen is None:
                return False
            if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                self._handle_login_gate()
                return False

        task = screen.current_task or prev_task or self.state.current_task
        if task is not None and task.action == TaskAction.LIKE:
            self._log("WARN", "Phát hiện nhiệm vụ Lượt thích — bỏ qua, tuyệt đối không làm!")
            self._dismiss_modal(screen)
            return False
        if task is not None and prev_task is not None and not task.handle and prev_task.handle:
            task.handle = prev_task.handle
        if task is not None and prev_task is not None and task.reward_usd <= 0 and prev_task.reward_usd > 0:
            task.reward_usd = prev_task.reward_usd
        if task is None:
            self._log("WARN", "Không đọc được thông tin nhiệm vụ đang mở")
            return False

        with self._lock:
            self.state.current_task = task

        # If we are still on pr.social modal, tap link to open the social target
        chrome_social = self._should_use_chrome_social(task.platform)
        fg = self.bridge.get_foreground_package()
        if chrome_social or not self._is_target_social_pkg(fg, task.platform):
            if not self._launch_social_target(screen, task):
                self._record_result(task, "FAIL", "Không mở được link mạng xã hội", started_at)
                self._cancel_modal_if_present()
                return False

        # Execute action inside Chrome tab or Instagram / TikTok / YouTube app
        if chrome_social:
            ok, reason = self._perform_chrome_social_action(task)
            if not self._return_to_pr_social_tab():
                self._log("WARN", "Chưa tự quay lại tab pr.social được")
        else:
            ok, reason = self._perform_social_action(task)
            if not self._return_to_browser():
                self._log("WARN", "Chưa tự quay lại trình duyệt được — kiểm tra cửa sổ")

        if not ok:
            self._record_result(task, "FAIL", reason, started_at)
            self._cancel_modal_if_present()
            return False

        # Verify on pr.social/tasks and advance to next task
        verified, verify_reason = self._verify_on_pr_social(task)
        if verified:
            self._record_result(task, "OK", verify_reason, started_at)
            self._consecutive_failures = 0
            return True

        self._record_result(task, "FAIL", verify_reason, started_at)
        self._cancel_modal_if_present()
        return False

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                if (
                    self.config.max_tasks_per_run > 0
                    and self.state.session_done >= self.config.max_tasks_per_run
                ):
                    self._log(
                        "OK",
                        f"Đã đạt giới hạn {self.config.max_tasks_per_run} task/phiên",
                        toast=True,
                    )
                    break

                ok = self.run_single_cycle()
                if self._stop_event.is_set() or self.state.status in (
                    EngineStatus.WAITING_LOGIN,
                    EngineStatus.PAUSED,
                ):
                    break

                if self.state.status == EngineStatus.WAITING_TASKS:
                    self._consecutive_failures = 0
                    if self._wait(5.0):
                        break
                    self._wait_polls += 1
                    self._refresh_pr_social_list(
                        use_open_url=(self._wait_polls >= 4 and self._wait_polls % 4 == 0)
                    )
                    continue

                if not ok:
                    self._consecutive_failures += 1
                    fail_limit = self.config.max_consecutive_failures
                    if fail_limit > 0 and self._consecutive_failures >= fail_limit:
                        self._log("ERR", f"Lỗi liên tiếp {self._consecutive_failures} lần — tạm dừng theo cấu hình")
                        self._set_status(
                            EngineStatus.PAUSED,
                            f"Tạm dừng do lỗi liên tiếp {self._consecutive_failures} lần",
                        )
                        break
                    if self._consecutive_failures % 5 == 0:
                        self._log(
                            "WARN",
                            f"Đã lỗi liên tiếp {self._consecutive_failures} lần — nghỉ 3s rồi thử tiếp để theo dõi lỗi",
                        )
                        if self._wait(3.0):
                            break
                    elif self._wait(0.6):
                        break
                else:
                    delay = min(self.config.next_task_delay_sec, 0.2) if self._in_modal_chain else self.config.next_task_delay_sec
                    if self.config.human_jitter and delay >= 1.0:
                        delay = random.uniform(max(1.0, delay), min(1.8, delay + 0.3))
                    self._set_status(
                        EngineStatus.RUNNING,
                        f"Chờ {delay:.1f}s rồi làm nhiệm vụ tiếp theo...",
                    )
                    if self._wait(delay):
                        break
        finally:
            self._thread = None
            if self.state.status in (EngineStatus.RUNNING, EngineStatus.WAITING_TASKS):
                self._set_status(EngineStatus.STOPPED, "ENGINE STOPPED")

    def _handle_login_gate(self) -> None:
        msg = "Cần đăng nhập / xác minh Cloudflare Turnstile trực tiếp trên Chrome!"
        self._log("WARN", msg, toast=True)
        self._set_status(EngineStatus.WAITING_LOGIN, msg)
        self._stop_event.set()

    def _detect_browser_package(self, fg: str) -> str:
        if self.config.browser_package != "auto":
            return self.config.browser_package
        if fg in KNOWN_BROWSERS or "browser" in fg or "chrome" in fg:
            with self._lock:
                self.state.active_browser_pkg = fg
            return fg
        if self.state.active_browser_pkg:
            return self.state.active_browser_pkg
        return "com.android.chrome"

    def _ensure_pr_social_screen(self) -> PrSocialScreen | None:
        self._initial_opaque_png = None
        self._set_status(EngineStatus.RUNNING, "Đang kiểm tra trang pr.social/tasks...")
        fg = self.bridge.get_foreground_package()
        if self._is_photo_picker_pkg(fg):
            if not self._dismiss_photo_picker(cancel_stuck=True):
                return None
            fg = self.bridge.get_foreground_package()
        if fg and (fg in KNOWN_BROWSERS or "browser" in fg or "chrome" in fg):
            self._detect_browser_package(fg)
        else:
            pkg = self._detect_browser_package(fg)
            self.bridge.bring_app_to_front(pkg)
            if self._wait(0.7):
                return None

        has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
        if self._chrome_opaque and self.config.click_mode == "hybrid" and has_cap:
            png0 = self._capture_chrome_png()
            if png0:
                if probe_photo_picker_screen(png0):
                    if not self._dismiss_photo_picker(cancel_stuck=True):
                        return None
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                cnt0 = probe_ig_task_count(png0)
                lay0, _ = self._probe_modal_from_png(png0)
                if cnt0 is not None or lay0 in (
                    "MODAL_START",
                    "MODAL_COUNTDOWN",
                    "MODAL_NO_SLOTS",
                    "MODAL_ACTION",
                ):
                    self._initial_opaque_png = png0
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                if probe_ig_web_screen(png0)[0] != "UNKNOWN":
                    self._log("INFO", "Chrome đang ở tab Instagram -> bấm Quay lại pr.social")
                    self.bridge.press_back()
                    if self._wait(0.7):
                        return None
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)

        root = self._dump_ui(fast=True, timeout=4.5)
        if self._is_photo_picker_ui(root) or (
            has_cap and probe_photo_picker_screen(self._capture_chrome_png() or b"")
        ):
            if not self._dismiss_photo_picker(cancel_stuck=True):
                return None
            root = self._dump_ui(fast=True, timeout=4.5)
        if root is None and self.config.click_mode == "hybrid":
            return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
        screen = analyze_pr_social_screen(root, self._enabled_platforms())
        if screen.screen_type == PrSocialScreenType.NOT_PR_SOCIAL:
            if self._is_wrong_pr_social_url(screen.url_bar_text):
                self._recover_to_pr_social_ig(f"lạc sang {screen.url_bar_text}")
                root = self._dump_ui(fast=True, timeout=4.5)
                if root is None and self.config.click_mode == "hybrid":
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                screen = analyze_pr_social_screen(root, self._enabled_platforms())
                if screen.screen_type == PrSocialScreenType.NOT_PR_SOCIAL and self.config.click_mode == "hybrid":
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                return screen
            fg_now = self.bridge.get_foreground_package() or fg
            is_browser_fg = bool(
                fg_now and (fg_now in KNOWN_BROWSERS or "browser" in fg_now or "chrome" in fg_now)
            )
            has_cap = callable(getattr(self.bridge, "capture_screen_png", None))
            if self.config.click_mode == "hybrid" and is_browser_fg and has_cap:
                png = self._capture_chrome_png()
                if png:
                    if probe_photo_picker_screen(png):
                        if not self._dismiss_photo_picker(cancel_stuck=True):
                            return None
                        return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                    cnt = probe_ig_task_count(png)
                    layout, _ = self._probe_modal_from_png(png)
                    if cnt is not None or layout in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS", "MODAL_ACTION"):
                        return PrSocialScreen(
                            PrSocialScreenType.OPAQUE_WEBVIEW,
                            url_bar_text=screen.url_bar_text,
                        )
                    if probe_ig_web_screen(png)[0] != "UNKNOWN":
                        self._log("INFO", "Chrome đang ở tab Instagram -> bấm Quay lại pr.social")
                        self.bridge.press_back()
                        if self._wait(0.8):
                            return None
                        return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)

            now = time.monotonic()
            if (now - self._last_open_tasks_at) >= 20.0:
                self._last_open_tasks_at = now
                self._log("INFO", "Chưa thấy pr.social — đang mở tab pr.social/tasks")
                pkg = self._detect_browser_package(fg_now)
                self.bridge.open_url(self.config.tasks_url, package=pkg)
                if self._wait(2.5):
                    return None
                self._select_ig_chip_if_all_tab()
                root = self._dump_ui(fast=True, timeout=4.5)
                if root is None and self.config.click_mode == "hybrid":
                    return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                screen = analyze_pr_social_screen(root, self._enabled_platforms())

            if (
                screen.screen_type == PrSocialScreenType.NOT_PR_SOCIAL
                and self.config.click_mode == "hybrid"
                and is_browser_fg
                and has_cap
            ):
                png2 = self._capture_chrome_png()
                if png2:
                    if probe_photo_picker_screen(png2):
                        if not self._dismiss_photo_picker(cancel_stuck=True):
                            return None
                        return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                    cnt2 = probe_ig_task_count(png2)
                    lay2, _ = self._probe_modal_from_png(png2)
                    if cnt2 is not None or lay2 in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS", "MODAL_ACTION"):
                        return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
                    if not screen.url_bar_text and probe_ig_web_screen(png2)[0] == "UNKNOWN":
                        self._log(
                            "WARN",
                            f"Chrome XML không có URL bar (layout={lay2}) — chạy tiếp bằng nhận diện ảnh",
                        )
                        return PrSocialScreen(PrSocialScreenType.OPAQUE_WEBVIEW)
        return screen

    def _open_top_task_card(self, screen: PrSocialScreen) -> PrSocialScreen | None:
        if screen.top_card_node is None or screen.top_card_task is None:
            self._set_status(EngineStatus.RUNNING, "Không thấy task khớp — cuộn tìm lại...")
            self.bridge.swipe(
                self._screen_w // 2,
                int(self._screen_h * 0.65),
                self._screen_w // 2,
                int(self._screen_h * 0.35),
                350,
            )
            if self._wait(1.5):
                return None
            root = self.bridge.dump_ui()
            screen = analyze_pr_social_screen(root, self._enabled_platforms())
            if screen.top_card_node is None:
                self._log("WARN", "Không có nhiệm vụ phù hợp trên màn hình")
                return None

        task = screen.top_card_task
        with self._lock:
            self.state.current_task = task
        self._set_status(
            EngineStatus.RUNNING,
            f"Mở task trên cùng: {task.label()} (${task.reward_usd:.4g})",
        )
        self._log("INFO", f"Chọn task: {task.label()} (${task.reward_usd:.4g})")
        self.bridge.tap(
            screen.top_card_node.bounds.cx,
            screen.top_card_node.bounds.cy,
            jitter=self.config.human_jitter,
        )
        if self._wait(0.9):
            return None
        for _ in range(5):
            root = self.bridge.dump_ui()
            next_screen = analyze_pr_social_screen(root, self._enabled_platforms())
            if next_screen.screen_type != PrSocialScreenType.TASK_LIST:
                return next_screen
            if self._wait(0.7):
                return None
        return next_screen

    def _click_start_task(self, screen: PrSocialScreen) -> PrSocialScreen | None:
        if screen.start_button is None:
            return screen
        task = screen.current_task or self.state.current_task
        label = task.label() if task else "task"
        self._set_status(EngineStatus.RUNNING, f"Bấm Bắt đầu: {label}")
        self._log("INFO", f"Bấm Bắt đầu: {label}")
        self.bridge.tap(
            screen.start_button.bounds.cx,
            screen.start_button.bounds.cy,
            jitter=self.config.human_jitter,
        )
        if self._wait(1.2):
            return None
        next_screen: PrSocialScreen | None = None
        for _ in range(6):
            fg = self.bridge.get_foreground_package()
            if task and self._is_target_social_pkg(fg, task.platform):
                return screen
            root = self.bridge.dump_ui()
            next_screen = analyze_pr_social_screen(root, self._enabled_platforms())
            if next_screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                return next_screen
            if next_screen.screen_type == PrSocialScreenType.TASK_STARTED_WAIT and (
                next_screen.profile_link_node is not None or next_screen.extracted_url
            ):
                return next_screen
            if self._wait(0.8):
                return None
        return next_screen or screen

    def _is_target_social_pkg(self, pkg: str, platform: Platform) -> bool:
        return pkg in packages_for_platform(platform)

    def _tap_profile_link(self, link_node: UiNode) -> None:
        b = link_node.bounds
        # Tap left-center on the link box ("www.instagram.... ↗"), avoiding far-right copy icon
        tap_x = b.x1 + int(b.width * 0.35) if b.width > int(self._screen_w * 0.55) else b.cx
        self._last_tap_desc = f"xml_link({tap_x},{b.cy})"
        self.bridge.tap(tap_x, b.cy, jitter=self.config.human_jitter)

    def _handle_link_open_fallback(
        self, screen: PrSocialScreen | None, task: TaskItem, attempt: int
    ) -> None:
        fg = self.bridge.get_foreground_package()
        root = self._dump_ui(fast=True)
        if root is None:
            return

        # 1. Android "Open with" / app chooser dialog
        if "android" in fg and fg != "com.android.chrome":
            preferred = (
                ("chrome", "trình duyệt")
                if self._should_use_chrome_social(task.platform)
                else (task.platform.display_name,)
            )
            app_hits = find_by_text(root, preferred, exact=False)
            if app_hits:
                t = app_hits[0].clickable_target()
                self.bridge.tap(t.bounds.cx, t.bounds.cy, jitter=False)
                self._wait(0.4)
                root2 = self._dump_ui(fast=True, timeout=2.5)
                if root2 is not None:
                    root = root2
            once_hits = find_by_text(
                root, ("chỉ một lần", "just once", "luôn chọn", "always", "mở", "open"), exact=True
            )
            if once_hits:
                t = once_hits[0].clickable_target()
                self.bridge.tap(t.bounds.cx, t.bounds.cy, jitter=False)
                return
            if app_hits:
                return

        # 2. Browser prompt or browser navigated to social web URL instead of native app
        cur = analyze_pr_social_screen(root, self._enabled_platforms())
        url_low = cur.url_bar_text.lower()
        target_pkgs = packages_for_platform(task.platform)
        if any(dom in url_low for dom in ("instagram.com", "tiktok.com", "youtube.com", "youtu.be")):
            open_app_btns = find_by_text(
                root, ("mở ứng dụng", "open app", "mở bằng ứng dụng"), exact=False
            )
            if open_app_btns:
                t = open_app_btns[0].clickable_target()
                self.bridge.tap(t.bounds.cx, t.bounds.cy, jitter=False)
                return
            full_url = cur.url_bar_text
            if not full_url.lower().startswith("http"):
                full_url = "https://" + full_url
            if target_pkgs:
                self.bridge.open_url(full_url, package=target_pkgs[0])
                return

        # 3. Chrome external-app confirmation dialog (only if NOT still showing pr.social modal)
        if cur.screen_type == PrSocialScreenType.NOT_PR_SOCIAL:
            prompt_btns = find_by_text(
                root, ("tiếp tục", "continue", "mở", "open"), exact=True
            )
            if prompt_btns:
                t = prompt_btns[0].clickable_target()
                self.bridge.tap(t.bounds.cx, t.bounds.cy, jitter=False)
                return

        # 4. Still on pr.social modal -> retry tapping the link or open extracted URL
        if cur.screen_type == PrSocialScreenType.TASK_STARTED_WAIT and attempt == 3:
            if cur.profile_link_node is not None:
                self._tap_profile_link(cur.profile_link_node)
            elif screen is not None and screen.extracted_url:
                self.bridge.open_url(screen.extracted_url)

    def _launch_social_target(self, screen: PrSocialScreen, task: TaskItem) -> bool:
        self._set_status(
            EngineStatus.RUNNING,
            f"Bấm link mở {task.platform.display_name} {task.handle}...",
        )
        if screen.profile_link_node is not None:
            self._log("INFO", f"Bấm link mở qua app {task.platform.display_name}")
            self._tap_profile_link(screen.profile_link_node)
        elif screen.extracted_url:
            self._log("INFO", f"Mở link {task.platform.display_name}: {screen.extracted_url}")
            self.bridge.open_url(screen.extracted_url)
        else:
            return False

        if self._should_use_chrome_social(task.platform):
            return self._wait_for_chrome_social_tab(
                task.platform, screen=screen, allow_start_retry=False
            )

        deadline = time.monotonic() + min(10.0, self.config.load_timeout_sec)
        attempt = 0
        while time.monotonic() < deadline and not self._stop_event.is_set():
            if self._wait(0.6):
                return False
            attempt += 1
            fg = self.bridge.get_foreground_package()
            if self._is_target_social_pkg(fg, task.platform):
                return True
            if attempt in (3, 5):
                self._handle_link_open_fallback(screen, task, attempt)
        return False

    def _perform_social_action(
        self,
        task: TaskItem,
        allow_coord_fallback: bool = False,
        fast_mode: bool = False,
    ) -> tuple[bool, str]:
        if task.action == TaskAction.LIKE:
            return (False, "Bỏ qua nhiệm vụ Lượt thích (không làm)")
        plat_name = task.platform.display_name
        self._set_status(
            EngineStatus.RUNNING,
            f"{plat_name}: chờ trang cá nhân load xong...",
        )
        wait_limit = (
            min(6.0, self.config.load_timeout_sec)
            if (allow_coord_fallback or fast_mode)
            else self.config.load_timeout_sec
        )
        deadline = time.monotonic() + wait_limit
        max_polls = 5 if (allow_coord_fallback or fast_mode) else 15
        poll_sleep = 0.6 if fast_mode else 1.1
        probe = None

        for _ in range(max_polls):
            if time.monotonic() >= deadline or self._stop_event.is_set():
                break
            root = self._dump_ui(
                fast=allow_coord_fallback or fast_mode,
                timeout=4.5 if fast_mode else None,
            )
            probe = probe_social_screen(task.platform, root, task.action)
            if probe.ready:
                break
            if self._wait(poll_sleep):
                return (False, "Đã dừng")

        if probe is None or not probe.ready:
            if not allow_coord_fallback:
                return (False, f"{plat_name}: hết thời gian chờ tải trang")
            self._log(
                "WARN",
                f"{plat_name}: không đọc được UI — bấm {task.action.vi_label} theo tọa độ dự phòng",
            )
            delay = random.uniform(self.config.action_delay_min, self.config.action_delay_max)
            if self._wait(delay):
                return (False, "Đã dừng")
            self._tap_point("ig_follow", f"{plat_name}: bấm {task.action.vi_label} (tọa độ)")
            if self._wait(0.6 if fast_mode else 1.4):
                return (False, "Đã dừng")
        elif probe.unavailable_reason:
            return (False, f"{plat_name}: {probe.unavailable_reason}")
        elif not probe.already_done and probe.action_node is not None:
            delay = random.uniform(self.config.action_delay_min, self.config.action_delay_max)
            self._set_status(
                EngineStatus.RUNNING,
                f"{plat_name}: đã thấy nút — chờ {delay:.1f}s rồi bấm {task.action.vi_label}...",
            )
            if self._wait(delay):
                return (False, "Đã dừng")

            self.bridge.tap(
                probe.action_node.bounds.cx,
                probe.action_node.bounds.cy,
                jitter=self.config.human_jitter,
            )
            self._log("INFO", f"{plat_name}: đã bấm {task.action.vi_label} {task.handle}")
            if fast_mode:
                if self._wait(0.5):
                    return (False, "Đã dừng")
            else:
                if self._wait(1.4):
                    return (False, "Đã dừng")
                # Verify UI updated to Following/Subscribed/Liked; retry once if button didn't change
                verify_root = self._dump_ui(fast=True)
                verify_probe = probe_social_screen(task.platform, verify_root, task.action)
                if not verify_probe.already_done and verify_probe.action_node is not None:
                    self._log("INFO", f"{plat_name}: bấm lại {task.action.vi_label} {task.handle}")
                    self.bridge.tap(
                        verify_probe.action_node.bounds.cx,
                        verify_probe.action_node.bounds.cy,
                        jitter=self.config.human_jitter,
                    )
                    if self._wait(1.4):
                        return (False, "Đã dừng")
                    verify_root = self._dump_ui(fast=True)
                    verify_probe = probe_social_screen(task.platform, verify_root, task.action)
                if not verify_probe.already_done:
                    self._log("WARN", f"{plat_name}: chưa xác nhận đổi trạng thái nút sau khi bấm")
        elif probe.already_done:
            self._log("INFO", f"{plat_name}: đã {task.action.vi_label} từ trước")

        # Capture proof screenshot for TikTok or screenshot-required tasks
        self._last_screenshot_path = ""
        if task.platform == Platform.TIKTOK or task.requires_screenshot:
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            safe_handle = (task.handle or "target").strip("@").replace("/", "_")
            shot_path = f"{self.config.screenshot_dir.rstrip('/')}/autotask_{safe_handle}_{ts}.png"
            self._set_status(EngineStatus.RUNNING, f"{plat_name}: đang chụp ảnh màn hình...")
            if self.bridge.take_screenshot(shot_path):
                self._last_screenshot_path = shot_path
                self._log("OK", f"Đã chụp proof: {shot_path}")
            else:
                self._log("WARN", "Chụp màn hình proof thất bại")

        return (True, "OK")

    def _return_to_browser(self, fast: bool = False) -> bool:
        self._set_status(EngineStatus.RUNNING, "Đang mở lại trình duyệt...")
        pkg = self._detect_browser_package("")
        self.bridge.bring_app_to_front(pkg)
        if self._wait(0.6 if fast else 1.2):
            return False
        fg = self.bridge.get_foreground_package()
        if fg == pkg or fg in KNOWN_BROWSERS:
            return True
        # Fallback: press Back once or twice to return from deep-linked app
        for _ in range(2):
            self.bridge.press_back()
            if self._wait(0.6 if fast else 0.9):
                return False
            fg = self.bridge.get_foreground_package()
            if fg == pkg or fg in KNOWN_BROWSERS:
                return True
        return False

    def _handle_tiktok_upload(self, screen: PrSocialScreen) -> bool:
        if screen.upload_button is None or not self._last_screenshot_path:
            return True
        if not self.config.auto_tiktok_upload:
            msg = (
                f"TikTok cần ảnh proof ({self._last_screenshot_path}). "
                "Hãy chọn ảnh trên Chrome rồi bấm Kiểm tra hoặc bật Tự chọn ảnh trong Cài đặt."
            )
            self._log("WARN", msg, toast=True)
            self._set_status(EngineStatus.PAUSED, "Đang chờ bạn chọn ảnh proof TikTok trên Chrome")
            self._stop_event.set()
            return False

        self._set_status(EngineStatus.RUNNING, "Đang mở bộ chọn ảnh để tải proof TikTok...")
        self.bridge.tap(
            screen.upload_button.bounds.cx,
            screen.upload_button.bounds.cy,
            jitter=self.config.human_jitter,
        )
        if self._wait(2.0):
            return False

        fg = self.bridge.get_foreground_package()
        if fg not in MEDIA_PICKER_PACKAGES and "media" not in fg and "documents" not in fg:
            self._log("WARN", f"Không nhận diện được bộ chọn ảnh ({fg})")
            return False

        picker_root = self.bridge.dump_ui()
        thumb, confirm = find_picker_latest_image(picker_root)
        if thumb is None:
            self._log("WARN", "Không tìm thấy ảnh proof trong bộ chọn ảnh")
            return False

        self.bridge.tap(thumb.bounds.cx, thumb.bounds.cy, jitter=False)
        if self._wait(1.0):
            return False
        if confirm is None:
            picker_root2 = self.bridge.dump_ui()
            _, confirm = find_picker_latest_image(picker_root2)
        if confirm is not None:
            self.bridge.tap(confirm.bounds.cx, confirm.bounds.cy, jitter=False)
            if self._wait(1.5):
                return False
        return True

    def _verify_on_pr_social(self, task: TaskItem) -> tuple[bool, str]:
        self._set_status(EngineStatus.RUNNING, "Chờ trang task cập nhật...")
        root = self.bridge.dump_ui()
        screen = analyze_pr_social_screen(root, self._enabled_platforms())

        if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
            self._handle_login_gate()
            return (False, "Cần đăng nhập lại")

        if screen.screen_type == PrSocialScreenType.TASK_SUCCESS_NEXT:
            self._tap_next_task(screen)
            return (True, "Đã duyệt")

        if screen.upload_button is not None and (
            task.platform == Platform.TIKTOK or task.requires_screenshot
        ):
            if not self._handle_tiktok_upload(screen):
                return (False, "Chờ upload proof TikTok")
            root = self.bridge.dump_ui()
            screen = analyze_pr_social_screen(root, self._enabled_platforms())

        for attempt in (1, 2):
            if screen.verify_button is None:
                break
            self._set_status(
                EngineStatus.RUNNING,
                f"Bấm \"Kiểm tra\" (lần {attempt})...",
            )
            self._log("INFO", f"Bấm kiểm tra nhiệm vụ (lần {attempt})")
            self.bridge.tap(
                screen.verify_button.bounds.cx,
                screen.verify_button.bounds.cy,
                jitter=self.config.human_jitter,
            )

            deadline = time.monotonic() + self.config.verify_timeout_sec
            poll_count = 0
            while time.monotonic() < deadline and not self._stop_event.is_set():
                if self._wait(1.8):
                    return (False, "Đã dừng")
                poll_count += 1
                root = self.bridge.dump_ui()
                screen = analyze_pr_social_screen(root, self._enabled_platforms())
                if screen.screen_type == PrSocialScreenType.LOGIN_OR_CAPTCHA:
                    self._handle_login_gate()
                    return (False, "Cần đăng nhập lại")
                if screen.screen_type == PrSocialScreenType.TASK_SUCCESS_NEXT:
                    self._tap_next_task(screen)
                    return (True, "Xác nhận thành công")
                if screen.screen_type == PrSocialScreenType.TASK_LIST:
                    return (True, "Đã hoàn tất")
                if screen.screen_type == PrSocialScreenType.TASK_STARTED_WAIT:
                    if screen.error_text:
                        self._log("WARN", f"Web báo lỗi kiểm tra: {screen.error_text}")
                        break
                    # Give pr.social at least 2 poll intervals before assuming verify click didn't take
                    if poll_count >= 2 and screen.verify_button is not None:
                        break

        return (False, screen.error_text or "Kiểm tra không thành công")

    def _tap_next_task(self, screen: PrSocialScreen) -> None:
        if screen.next_button is not None:
            self._set_status(EngineStatus.RUNNING, "Mở nhiệm vụ tiếp theo...")
            self._log("INFO", "Bấm Nhiệm vụ tiếp theo")
            self.bridge.tap(
                screen.next_button.bounds.cx,
                screen.next_button.bounds.cy,
                jitter=self.config.human_jitter,
            )

    def _dismiss_modal(self, screen: PrSocialScreen) -> None:
        if screen.close_button is not None:
            self.bridge.tap(
                screen.close_button.bounds.cx,
                screen.close_button.bounds.cy,
                jitter=self.config.human_jitter,
            )
            self._wait(0.8)
        elif screen.cancel_button is not None:
            self.bridge.tap(
                screen.cancel_button.bounds.cx,
                screen.cancel_button.bounds.cy,
                jitter=self.config.human_jitter,
            )
            self._wait(0.8)
        else:
            self.bridge.press_back()
            self._wait(0.8)

    def _cancel_modal_if_present(
        self, force_skip: bool = False, failed_handle: str = ""
    ) -> None:
        if not force_skip and self._chrome_opaque:
            return
        dismissed = self._tap_cancel_and_confirm()
        if not dismissed and force_skip:
            root = self._dump_ui(fast=True, timeout=2.5)
            screen = analyze_pr_social_screen(root, self._enabled_platforms()) if root is not None else None
            if screen is not None and screen.close_button is not None:
                self.bridge.tap(
                    screen.close_button.bounds.cx,
                    screen.close_button.bounds.cy,
                    jitter=self.config.human_jitter,
                )
                self._wait(0.7)
                dismissed = True
            elif callable(getattr(self.bridge, "capture_screen_png", None)):
                png = self._capture_chrome_png()
                layout, _ = self._probe_modal_from_png(png) if png else ("UNKNOWN", None)
                if layout in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS"):
                    self.bridge.press_back()
                    self._wait(0.7)
                    dismissed = True

        if force_skip:
            label = failed_handle or self._last_failed_handle or "task"
            self._log(
                "WARN",
                f"Task {label} lỗi {self._same_handle_failures} lần liên tiếp -> bỏ qua sang task khác",
            )
            if not dismissed:
                self.bridge.press_back()
                self._wait(0.6)
            self.bridge.swipe(
                self._screen_w // 2,
                int(self._screen_h * 0.72),
                self._screen_w // 2,
                int(self._screen_h * 0.42),
                320,
            )
            self._wait(0.8)
            self._reset_failed_handle()

    def _record_result(
        self, task: TaskItem, status: str, reason: str, started_at: float
    ) -> None:
        self._waiting_reason = ""
        duration = round(max(0.0, time.monotonic() - started_at), 1)
        entry = HistoryEntry(
            timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            platform=task.platform.short_label,
            action=task.action.vi_label,
            handle=task.handle or task.title,
            reward_usd=task.reward_usd,
            status=status,
            reason=reason,
            duration_sec=duration,
        )
        with self._lock:
            self.state.history.insert(0, entry)
            self.state.total_tasks += 1
            if status == "OK":
                self.state.session_done += 1
                self.state.ok_tasks += 1
                self.state.total_earned_usd += task.reward_usd
            else:
                self.state.fail_tasks += 1
            self.state.current_task = None

        if self.storage:
            self.storage.save_history(self.state.history)

        level = "OK" if status == "OK" else "ERR"
        self._log(
            level,
            f"{task.label()} -> {status} ({reason}, {duration}s)",
            toast=(status == "OK"),
        )
