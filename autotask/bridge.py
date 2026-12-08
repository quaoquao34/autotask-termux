"""Android device control bridge supporting Shizuku (rish), ADB, and Root."""

from __future__ import annotations

import base64
import os
import random
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Protocol

from .ui_parser import UiNode, parse_ui_xml

_PKG_ACTIVITY_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z0-9_]+)+)/")

_SU_CANDIDATE_PATHS = (
    "/sbin/su",
    "/system/xbin/su",
    "/system/bin/su",
    "/vendor/bin/su",
    "/vendor/bin/s9su",
    "/su/bin/su",
    "/debug_ramdisk/su",
)

KNOWN_BROWSERS = (
    "com.android.chrome",
    "com.chrome.beta",
    "com.chrome.dev",
    "com.kiwibrowser.browser",
    "com.brave.browser",
    "org.mozilla.firefox",
    "com.sec.android.app.sbrowser",
    "com.microsoft.emmx",
    "com.opera.browser",
)


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass
class BridgeStatus:
    connected: bool
    backend: str
    detail: str
    screen_width: int = 1080
    screen_height: int = 2400


class DeviceBridge(Protocol):
    backend_name: str

    def check_connection(self) -> BridgeStatus: ...
    def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult: ...
    def get_foreground_package(self) -> str: ...
    def dump_ui(self) -> UiNode | None: ...
    def tap(self, x: int, y: int, jitter: bool = True) -> bool: ...
    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool: ...
    def press_back(self) -> bool: ...
    def open_url(self, url: str, package: str | None = None) -> bool: ...
    def bring_app_to_front(self, package: str) -> bool: ...
    def take_screenshot(self, remote_path: str) -> bool: ...
    def notify_toast(self, message: str) -> None: ...


class AndroidShellBridge:
    """Executes Android shell automation commands via rish (Shizuku), adb, or su."""

    def __init__(self, preferred_backend: str = "auto") -> None:
        self.preferred_backend = preferred_backend
        self.backend_name = "none"
        self._resolved_bin: str | None = None
        self._launcher_cache: dict[str, str] = {}

    def _candidate_binaries(self, backend: str) -> list[str]:
        if backend in ("rish", "adb"):
            found = shutil.which(backend)
            return [found] if found else []
        if backend == "su":
            candidates: list[str] = []
            # Check vendor/system root binaries before Termux's usr/bin/su wrapper
            for path in _SU_CANDIDATE_PATHS:
                if os.path.isfile(path) and os.access(path, os.X_OK) and path not in candidates:
                    candidates.append(path)
            which_su = shutil.which("su")
            if which_su and which_su not in candidates:
                candidates.append(which_su)
            return candidates
        return []

    def _find_binary(self, backend: str) -> str | None:
        candidates = self._candidate_binaries(backend)
        return candidates[0] if candidates else None

    def _candidate_backends(self) -> list[str]:
        if self.preferred_backend in ("rish", "adb", "su"):
            return [self.preferred_backend]
        return ["rish", "adb", "su"]

    def _exec_with_backend(
        self, backend: str, bin_path: str, command: str, timeout: float
    ) -> CommandResult:
        if backend == "rish":
            argv = [bin_path, "-c", command]
        elif backend == "adb":
            argv = [bin_path, "shell", command]
        elif backend == "su":
            argv = [bin_path, "-c", command]
        else:
            return CommandResult(127, "", f"Unknown backend: {backend}")

        try:
            proc = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return CommandResult(proc.returncode, proc.stdout or "", proc.stderr or "")
        except subprocess.TimeoutExpired:
            return CommandResult(124, "", f"Timeout ({timeout:.1f}s) executing via {backend}")
        except OSError as exc:
            return CommandResult(127, "", str(exc))

    def check_connection(self) -> BridgeStatus:
        errors: list[str] = []
        for backend in self._candidate_backends():
            bin_paths = self._candidate_binaries(backend)
            if not bin_paths:
                if backend == "adb":
                    errors.append("adb chưa cài (cài bằng: pkg install android-tools)")
                else:
                    errors.append(f"không tìm thấy {backend}")
                continue

            for bin_path in bin_paths:
                res = self._exec_with_backend(backend, bin_path, "id && wm size", timeout=8.0)
                if res.ok and ("uid=" in res.stdout):
                    self.backend_name = backend
                    self._resolved_bin = bin_path
                    w, h = _parse_wm_size(res.stdout)
                    uid_line = res.stdout.splitlines()[0].strip()
                    return BridgeStatus(
                        connected=True,
                        backend=backend,
                        detail=f"{backend.upper()} OK ({uid_line}, {w}x{h})",
                        screen_width=w,
                        screen_height=h,
                    )
                msg = (res.stderr or res.stdout or f"exit {res.returncode}").strip().splitlines()[0:1]
                errors.append(f"{backend} ({bin_path}): {msg[0] if msg else 'không phản hồi'}")

        self.backend_name = "none"
        self._resolved_bin = None
        return BridgeStatus(
            connected=False,
            backend="none",
            detail="; ".join(errors) if errors else "Không có backend khả dụng",
        )

    def _ensure_backend(self) -> tuple[str, str] | None:
        if self.backend_name != "none" and self._resolved_bin:
            return (self.backend_name, self._resolved_bin)
        status = self.check_connection()
        if status.connected and self._resolved_bin:
            return (self.backend_name, self._resolved_bin)
        return None

    def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
        resolved = self._ensure_backend()
        if not resolved:
            return CommandResult(1, "", "Chưa kết nối Shizuku/ADB/Root")
        backend, bin_path = resolved
        return self._exec_with_backend(backend, bin_path, command, timeout)

    def get_foreground_package(self) -> str:
        cmd = (
            "out=$(dumpsys activity activities 2>/dev/null | "
            "grep -E 'topResumedActivity|mResumedActivity|ResumedActivity' | head -n 3); "
            "if [ -n \"$out\" ]; then printf '%s\\n' \"$out\"; "
            "else dumpsys window windows 2>/dev/null | "
            "grep -E 'mCurrentFocus|mFocusedApp' | head -n 3; fi"
        )
        res = self.run_shell(cmd, timeout=3.5)
        if not res.ok:
            return ""
        for line in res.stdout.splitlines():
            # Skip null / empty focus markers
            if "mCurrentFocus=null" in line:
                continue
            match = _PKG_ACTIVITY_RE.search(line)
            if match:
                return match.group(1)
        return ""

    def dump_ui(self, fast: bool = False, timeout: float | None = None) -> UiNode | None:
        remote_xml = "/data/local/tmp/autotask_ui.xml"
        flags = ("--compressed ",) if fast else ("--compressed ", "")
        dump_timeout = timeout if timeout is not None else (4.5 if fast else 6.0)
        for flag in flags:
            cmd = (
                f"rm -f {remote_xml}; "
                f"uiautomator dump {flag}{remote_xml} >/dev/null 2>&1 && "
                f"cat {remote_xml}"
            )
            res = self.run_shell(cmd, timeout=dump_timeout)
            if res.ok and "<hierarchy" in res.stdout:
                node = parse_ui_xml(res.stdout)
                if node is not None:
                    return node
            if not fast:
                time.sleep(0.15)
        return None

    def tap(self, x: int, y: int, jitter: bool = True) -> bool:
        if jitter:
            x += random.randint(-4, 4)
            y += random.randint(-4, 4)
        x = max(1, x)
        y = max(1, y)
        res = self.run_shell(f"input tap {x} {y}", timeout=6.0)
        return res.ok

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        res = self.run_shell(f"input swipe {x1} {y1} {x2} {y2} {duration_ms}", timeout=6.0)
        return res.ok

    def press_back(self) -> bool:
        res = self.run_shell("input keyevent 4", timeout=6.0)
        return res.ok

    def open_url(self, url: str, package: str | None = None) -> bool:
        quoted_url = shlex.quote(url)
        if package:
            qpkg = shlex.quote(package)
            app_extra = f" --es com.android.browser.application_id {qpkg}" if "pr.social" in url else ""
            cmd = f"am start -a android.intent.action.VIEW{app_extra} -d {quoted_url} {qpkg} >/dev/null 2>&1"
        else:
            cmd = f"am start -a android.intent.action.VIEW -d {quoted_url} >/dev/null 2>&1"
        res = self.run_shell(cmd, timeout=8.0)
        if res.ok:
            return True
        opener = shutil.which("termux-open-url")
        if opener:
            try:
                proc = subprocess.run(
                    [opener, url],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    timeout=6.0,
                )
                return proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
        return False

    def bring_app_to_front(self, package: str) -> bool:
        cached = self._launcher_cache.get(package)
        if cached:
            res = self.run_shell(
                f"am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
                f"-f 0x10200000 -n {shlex.quote(cached)} >/dev/null 2>&1",
                timeout=5.0,
            )
            if res.ok:
                return True
            self._launcher_cache.pop(package, None)

        qpkg = shlex.quote(package)
        cmd = (
            f"act=$(cmd package resolve-activity --brief {qpkg} 2>/dev/null | tail -n 1); "
            f"case \"$act\" in */*) "
            f"am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
            f"-f 0x10200000 -n \"$act\" >/dev/null 2>&1 && printf 'ACT:%s\\n' \"$act\" ;; "
            f"*) monkey -p {qpkg} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 ;; esac"
        )
        res = self.run_shell(cmd, timeout=6.0)
        if res.ok:
            for line in res.stdout.splitlines():
                if line.startswith("ACT:"):
                    self._launcher_cache[package] = line[4:].strip()
            return True
        return False

    def take_screenshot(self, remote_path: str) -> bool:
        parent = remote_path.rsplit("/", 1)[0] if "/" in remote_path else "/sdcard/Pictures"
        qpath = shlex.quote(remote_path)
        qparent = shlex.quote(parent)
        cmd = (
            f"mkdir -p {qparent} && screencap -p {qpath} && "
            f"am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://{qpath} >/dev/null 2>&1"
        )
        res = self.run_shell(cmd, timeout=12.0)
        return res.ok

    def capture_screen_png(self) -> bytes | None:
        """Capture current device screen as raw PNG bytes without saving to Gallery."""
        tmp = "/data/local/tmp/autotask_probe.png"
        cmd = (
            f"screencap -p {tmp} >/dev/null 2>&1 && "
            f"base64 {tmp} 2>/dev/null; rc=$?; "
            f"rm -f {tmp} >/dev/null 2>&1; exit $rc"
        )
        res = self.run_shell(cmd, timeout=6.0)
        if not res.ok or not res.stdout:
            return None
        b64 = "".join(res.stdout.split())
        if not b64:
            return None
        try:
            raw = base64.b64decode(b64, validate=False)
        except Exception:
            return None
        return raw if raw.startswith(b"\x89PNG") else None

    def notify_toast(self, message: str) -> None:
        toast_bin = shutil.which("termux-toast")
        if not toast_bin:
            return
        try:
            subprocess.Popen(
                [toast_bin, "-g", "top", "-b", "#091E14", "-c", "#00E676", message],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass


def _parse_wm_size(output: str) -> tuple[int, int]:
    match = re.search(r"(\d{3,4})x(\d{3,4})", output)
    if match:
        return (int(match.group(1)), int(match.group(2)))
    return (1080, 2400)
