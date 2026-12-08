"""Data models and configuration defaults for AUTOTASK PRO (Termux)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"
    YOUTUBE = "youtube"

    @property
    def short_label(self) -> str:
        return {
            Platform.INSTAGRAM: "IG",
            Platform.TIKTOK: "TT",
            Platform.YOUTUBE: "YT",
        }[self]

    @property
    def display_name(self) -> str:
        return {
            Platform.INSTAGRAM: "Instagram",
            Platform.TIKTOK: "TikTok",
            Platform.YOUTUBE: "YouTube",
        }[self]


class TaskAction(str, Enum):
    FOLLOW = "follow"
    LIKE = "like"
    SUBSCRIBE = "subscribe"
    UNKNOWN = "unknown"

    @property
    def vi_label(self) -> str:
        return {
            TaskAction.FOLLOW: "Theo dõi",
            TaskAction.LIKE: "Thích",
            TaskAction.SUBSCRIBE: "Đăng ký",
            TaskAction.UNKNOWN: "Tương tác",
        }[self]


class EngineStatus(str, Enum):
    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    WAITING_LOGIN = "WAITING_LOGIN"
    WAITING_TASKS = "WAITING_TASKS"
    PAUSED = "PAUSED"
    ERROR = "ERROR"


@dataclass
class TaskItem:
    platform: Platform
    action: TaskAction
    handle: str = ""
    reward_usd: float = 0.0
    slots_left: int | None = None
    title: str = ""
    target_url: str = ""
    requires_screenshot: bool = False

    def label(self) -> str:
        who = self.handle or self.title or "task"
        return f"{self.platform.short_label} {self.action.vi_label} {who}"


@dataclass
class HistoryEntry:
    timestamp: str
    platform: str
    action: str
    handle: str
    reward_usd: float
    status: str  # "OK" | "FAIL"
    reason: str = ""
    duration_sec: float = 0.0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> HistoryEntry:
        return cls(
            timestamp=str(raw.get("timestamp", "")),
            platform=str(raw.get("platform", "")),
            action=str(raw.get("action", "")),
            handle=str(raw.get("handle", "")),
            reward_usd=float(raw.get("reward_usd", 0.0) or 0.0),
            status=str(raw.get("status", "FAIL")),
            reason=str(raw.get("reason", "")),
            duration_sec=float(raw.get("duration_sec", 0.0) or 0.0),
        )


@dataclass
class LogEntry:
    timestamp: str
    level: str  # INFO | OK | WARN | ERR
    message: str


# Normalized (x, y) ratios calibrated from real 720x1610 pr.social + Instagram screens
DEFAULT_TAP_POINTS: dict[str, list[float]] = {
    "task_card": [0.500, 0.497],          # Thẻ nhiệm vụ đầu tiên (360, 800 @ 720x1610)
    "start_btn": [0.500, 0.904],          # Nút "Bắt đầu · $..." (360, 1456 @ 720x1610)
    "link_btn": [0.361, 0.612],           # Link "www.instagram...." (260, 985 @ 720x1610)
    "ig_follow": [0.182, 0.413],          # Nút "Theo dõi" IG fallback (131, 665 @ 720x1610)
    "verify_btn": [0.500, 0.850],         # Nút "Kiểm tra lượt theo dõi của tôi" (360, 1368 @ 720x1610)
    "next_btn": [0.500, 0.835],           # Nút "Nhiệm vụ tiếp theo →" (360, 1344 @ 720x1610)
}

# Normalized (x, y) ratios calibrated from real 720x1280 Chrome-only screens (e.g. UMO Cloud)
CHROME_16_9_TAP_POINTS: dict[str, list[float]] = {
    "task_card": [0.500, 0.603],          # Thẻ nhiệm vụ đầu tiên (360, 772 @ 720x1280)
    "start_btn": [0.500, 0.940],          # Nút "Bắt đầu · $..." (360, 1203 @ 720x1280)
    "link_btn": [0.361, 0.584],           # Link "www.instagram...." (260, 748 @ 720x1280)
    "ig_follow": [0.275, 0.800],          # Nút "Theo dõi" IG web dự phòng (198, 1024 @ 720x1280)
    "verify_btn": [0.500, 0.871],         # Nút "Kiểm tra lượt theo dõi của tôi" (360, 1115 @ 720x1280)
    "next_btn": [0.500, 0.852],           # Nút "Nhiệm vụ tiếp theo →" (360, 1091 @ 720x1280)
}


def default_tap_points_for_size(screen_w: int, screen_h: int) -> dict[str, list[float]]:
    if screen_w > 0 and screen_h > 0 and (screen_h / screen_w) < 1.95:
        return CHROME_16_9_TAP_POINTS
    return DEFAULT_TAP_POINTS

TAP_POINT_ORDER: tuple[str, ...] = (
    "task_card",
    "start_btn",
    "link_btn",
    "ig_follow",
    "verify_btn",
    "next_btn",
)

TAP_POINT_LABELS: dict[str, str] = {
    "task_card": "Tọa độ thẻ nhiệm vụ đầu",
    "start_btn": "Tọa độ nút Bắt đầu",
    "link_btn": "Tọa độ link mở IG",
    "ig_follow": "Tọa độ Theo dõi IG (dự phòng)",
    "verify_btn": "Tọa độ nút Kiểm tra",
    "next_btn": "Tọa độ Nhiệm vụ tiếp theo",
}


def _default_tap_points() -> dict[str, list[float]]:
    return {k: list(v) for k, v in DEFAULT_TAP_POINTS.items()}


@dataclass
class EngineConfig:
    backend: str = "auto"  # auto | rish | adb | su
    click_mode: str = "hybrid"  # hybrid | coords | ui
    social_target: str = "auto"  # auto | chrome | app
    ref_url: str = "https://pr.social/?ref=d41cd0a3"
    tasks_url: str = "https://pr.social/tasks"
    browser_package: str = "auto"
    enabled_platforms: dict[str, bool] = field(
        default_factory=lambda: {
            Platform.INSTAGRAM.value: True,
            Platform.TIKTOK.value: False,
            Platform.YOUTUBE.value: False,
        }
    )
    action_delay_min: float = 0.25
    action_delay_max: float = 0.55
    load_timeout_sec: float = 18.0
    verify_timeout_sec: float = 25.0
    next_task_delay_sec: float = 0.6
    auto_tiktok_upload: bool = False
    screenshot_dir: str = "/sdcard/Pictures/AutoTaskPro"
    toast_enabled: bool = True
    human_jitter: bool = True
    max_tasks_per_run: int = 0  # 0 = unlimited
    min_remaining_tasks: int = 4  # reload & wait when IG remaining count <= N (default 4 = < 5)
    max_consecutive_failures: int = 0  # 0 = keep running on errors for inspection
    tap_points: dict[str, list[float]] = field(default_factory=_default_tap_points)

    def resolve_tap_point(self, name: str, screen_w: int, screen_h: int) -> tuple[int, int]:
        default_ratio = DEFAULT_TAP_POINTS.get(name, [0.5, 0.5])
        ratio = self.tap_points.get(name) or default_ratio
        if screen_w > 0 and screen_h > 0 and (screen_h / screen_w) < 1.95:
            # Automatically map untouched 9:20 defaults to calibrated 16:9 ratios
            if list(ratio) == list(default_ratio):
                ratio = CHROME_16_9_TAP_POINTS.get(name, ratio)
        xr = min(0.99, max(0.01, float(ratio[0])))
        yr = min(0.99, max(0.01, float(ratio[1])))
        return (max(1, round(xr * screen_w)), max(1, round(yr * screen_h)))

    def set_tap_point_pixels(self, name: str, x: int, y: int, screen_w: int, screen_h: int) -> None:
        if screen_w <= 0 or screen_h <= 0:
            return
        xr = round(min(0.99, max(0.01, x / screen_w)), 4)
        yr = round(min(0.99, max(0.01, y / screen_h)), 4)
        self.tap_points[name] = [xr, yr]

    def reset_tap_points(self, screen_w: int = 0, screen_h: int = 0) -> None:
        base = default_tap_points_for_size(screen_w, screen_h)
        self.tap_points = {k: list(v) for k, v in base.items()}

    def is_platform_enabled(self, platform: Platform) -> bool:
        return bool(self.enabled_platforms.get(platform.value, False))

    def toggle_platform(self, platform: Platform) -> bool:
        cur = self.is_platform_enabled(platform)
        self.enabled_platforms[platform.value] = not cur
        return not cur

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> EngineConfig:
        cfg = cls()
        for key in (
            "backend",
            "click_mode",
            "social_target",
            "ref_url",
            "tasks_url",
            "browser_package",
            "screenshot_dir",
        ):
            if key in raw and isinstance(raw[key], str):
                setattr(cfg, key, raw[key])
        if cfg.click_mode not in ("hybrid", "coords", "ui"):
            cfg.click_mode = "hybrid"
        if cfg.social_target not in ("auto", "chrome", "app"):
            cfg.social_target = "auto"
        if isinstance(raw.get("enabled_platforms"), dict):
            for plat in Platform:
                if plat.value in raw["enabled_platforms"]:
                    cfg.enabled_platforms[plat.value] = bool(
                        raw["enabled_platforms"][plat.value]
                    )
        if isinstance(raw.get("tap_points"), dict):
            for key, default_val in DEFAULT_TAP_POINTS.items():
                val = raw["tap_points"].get(key)
                if isinstance(val, (list, tuple)) and len(val) >= 2:
                    try:
                        xr = min(0.99, max(0.01, float(val[0])))
                        yr = min(0.99, max(0.01, float(val[1])))
                        cfg.tap_points[key] = [xr, yr]
                    except (TypeError, ValueError):
                        cfg.tap_points[key] = list(default_val)
        for key in (
            "action_delay_min",
            "action_delay_max",
            "load_timeout_sec",
            "verify_timeout_sec",
            "next_task_delay_sec",
        ):
            if key in raw:
                try:
                    setattr(cfg, key, max(0.05, float(raw[key])))
                except (TypeError, ValueError):
                    pass
        for key in ("auto_tiktok_upload", "toast_enabled", "human_jitter"):
            if key in raw:
                setattr(cfg, key, bool(raw[key]))
        if "max_tasks_per_run" in raw:
            try:
                cfg.max_tasks_per_run = max(0, int(raw["max_tasks_per_run"]))
            except (TypeError, ValueError):
                pass
        if "min_remaining_tasks" in raw:
            try:
                cfg.min_remaining_tasks = max(0, int(raw["min_remaining_tasks"]))
            except (TypeError, ValueError):
                pass
        if "max_consecutive_failures" in raw:
            try:
                cfg.max_consecutive_failures = max(0, int(raw["max_consecutive_failures"]))
            except (TypeError, ValueError):
                pass
        return cfg


@dataclass
class EngineState:
    status: EngineStatus = EngineStatus.STOPPED
    status_message: str = "Đã dừng — nhấn [S] để bắt đầu"
    bridge_connected: bool = False
    bridge_backend: str = "none"
    bridge_detail: str = "Chưa kiểm tra kết nối"
    screen_width: int = 720
    screen_height: int = 1610
    session_done: int = 0
    total_tasks: int = 0
    ok_tasks: int = 0
    fail_tasks: int = 0
    total_earned_usd: float = 0.0
    ig_remaining_tasks: int | None = None
    current_task: TaskItem | None = None
    active_browser_pkg: str = ""
    logs: list[LogEntry] = field(default_factory=list)
    history: list[HistoryEntry] = field(default_factory=list)

    @property
    def ok_rate(self) -> int:
        if self.total_tasks <= 0:
            return 0
        return round((self.ok_tasks / self.total_tasks) * 100)

    def add_log(self, level: str, message: str, max_logs: int = 120) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.logs.insert(0, LogEntry(timestamp=now, level=level, message=message))
        if len(self.logs) > max_logs:
            del self.logs[max_logs:]
