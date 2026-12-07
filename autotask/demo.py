"""Simulated Android bridge for previewing the Termux TUI without touching a phone."""

from __future__ import annotations

from .bridge import BridgeStatus, CommandResult
from .ui_parser import UiNode, parse_ui_xml

_PR_LIST_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" class="android.widget.EditText" bounds="[120,80][960,160]" />
    <node text="PR Nhiệm vụ" class="android.widget.TextView" bounds="[60,220][400,290]" />
    <node clickable="true" class="android.view.View" bounds="[40,650][1040,920]">
      <node text="Theo dõi trên Instagram" class="android.widget.TextView" bounds="[80,680][650,740]" />
      <node text="@kilic.ai · còn 25,985" class="android.widget.TextView" bounds="[80,750][720,800]" />
      <node text="$0.0029" class="android.widget.TextView" bounds="[840,700][1000,760]" />
    </node>
  </node>
</hierarchy>
"""

_PR_MODAL_START_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" class="android.widget.EditText" bounds="[120,80][960,160]" />
    <node class="android.view.View" bounds="[0,850][1080,2260]">
      <node text="Theo dõi trên Instagram" class="android.widget.TextView" bounds="[160,960][800,1030]" />
      <node text="@kilic.ai" class="android.widget.TextView" bounds="[160,1040][500,1090]" />
      <node text="$0.0029" class="android.widget.TextView" bounds="[80,1220][260,1280]" />
      <node text="Mở trang cá nhân và theo dõi" class="android.widget.TextView" bounds="[160,1480][820,1540]" />
      <node text="Liên kết sẽ mở sau khi bạn bắt đầu." class="android.widget.TextView" bounds="[80,1550][880,1600]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." class="android.widget.TextView" bounds="[80,1800][980,1880]" />
      <node clickable="true" text="Bắt đầu · $0.0029" class="android.widget.Button" bounds="[80,2060][1000,2200]" />
    </node>
  </node>
</hierarchy>
"""

_PR_STARTED_LINK_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" class="android.widget.EditText" bounds="[120,80][960,160]" />
    <node class="android.view.View" bounds="[0,760][1080,2260]">
      <node text="Theo dõi trên Instagram" class="android.widget.TextView" bounds="[160,820][800,880]" />
      <node text="Đang làm" class="android.widget.TextView" bounds="[160,890][360,940]" />
      <node text="@kilic.ai" class="android.widget.TextView" bounds="[380,890][700,940]" />
      <node text="$0.0029" class="android.widget.TextView" bounds="[80,1050][260,1110]" />
      <node text="Mở trang cá nhân và theo dõi" class="android.widget.TextView" bounds="[160,1280][820,1340]" />
      <node clickable="true" text="www.instagram...." class="android.view.View" bounds="[80,1380][840,1490]" />
      <node clickable="true" content-desc="Sao chép" class="android.widget.Button" bounds="[860,1380][1000,1490]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." class="android.widget.TextView" bounds="[80,1700][980,1780]" />
      <node clickable="true" text="Kiểm tra lượt theo dõi của tôi" class="android.widget.Button" bounds="[80,1960][1000,2100]" />
      <node clickable="true" text="Hủy nhiệm vụ" class="android.widget.Button" bounds="[120,2140][440,2210]" />
    </node>
  </node>
</hierarchy>
"""

_IG_PROFILE_UNFOLLOWED_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.instagram.android" bounds="[0,0][1080,2400]">
    <node text="kilic.ai" class="android.widget.TextView" bounds="[120,120][700,190]" />
    <node text="263" class="android.widget.TextView" bounds="[400,320][520,370]" />
    <node text="bài viết" class="android.widget.TextView" bounds="[400,375][550,420]" />
    <node text="209K" class="android.widget.TextView" bounds="[580,320][720,370]" />
    <node text="người theo dõi" class="android.widget.TextView" bounds="[560,375][780,420]" />
    <node text="637" class="android.widget.TextView" bounds="[820,320][940,370]" />
    <node text="đang theo dõi" class="android.widget.TextView" bounds="[800,375][1020,420]" />
    <node resource-id="com.instagram.android:id/profile_header_follow_button" clickable="true" text="Theo dõi" class="android.widget.Button" bounds="[50,960][400,1050]" />
    <node clickable="true" text="Nhắn tin" class="android.widget.Button" bounds="[420,960][730,1050]" />
  </node>
</hierarchy>
"""

_IG_PROFILE_FOLLOWED_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.instagram.android" bounds="[0,0][1080,2400]">
    <node text="kilic.ai" class="android.widget.TextView" bounds="[120,120][700,190]" />
    <node text="637" class="android.widget.TextView" bounds="[820,320][940,370]" />
    <node text="đang theo dõi" class="android.widget.TextView" bounds="[800,375][1020,420]" />
    <node resource-id="com.instagram.android:id/profile_header_follow_button" clickable="true" text="Đang theo dõi" class="android.widget.Button" bounds="[50,960][400,1050]" />
  </node>
</hierarchy>
"""

_PR_NEXT_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" class="android.widget.EditText" bounds="[120,80][960,160]" />
    <node class="android.view.View" bounds="[0,1260][1080,2260]">
      <node text="Theo dõi trên Instagram" class="android.widget.TextView" bounds="[160,1360][800,1420]" />
      <node text="Đang duyệt" class="android.widget.TextView" bounds="[160,1430][390,1480]" />
      <node text="@kilic.ai" class="android.widget.TextView" bounds="[410,1430][700,1480]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." class="android.widget.TextView" bounds="[80,1540][980,1620]" />
      <node clickable="true" text="Nhiệm vụ tiếp theo →" class="android.widget.Button" bounds="[80,1900][1000,2040]" />
    </node>
  </node>
</hierarchy>
"""

_PR_MODAL_START_NEXT_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node class="android.widget.FrameLayout" package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" class="android.widget.EditText" bounds="[120,80][960,160]" />
    <node class="android.view.View" bounds="[0,850][1080,2260]">
      <node text="Theo dõi trên Instagram" class="android.widget.TextView" bounds="[160,960][800,1030]" />
      <node text="@theminaelias" class="android.widget.TextView" bounds="[160,1040][560,1090]" />
      <node text="$0.0021" class="android.widget.TextView" bounds="[80,1220][260,1280]" />
      <node text="Liên kết sẽ mở sau khi bạn bắt đầu." class="android.widget.TextView" bounds="[80,1550][880,1600]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." class="android.widget.TextView" bounds="[80,1800][980,1880]" />
      <node clickable="true" text="Bắt đầu · $0.0021" class="android.widget.Button" bounds="[80,2060][1000,2200]" />
    </node>
  </node>
</hierarchy>
"""


class DemoBridge:
    """In-memory mock bridge cycling through realistic pr.social + IG XML screens."""

    backend_name = "demo"

    def __init__(self) -> None:
        self._step = 0
        self._fg = "com.android.chrome"

    def check_connection(self) -> BridgeStatus:
        return BridgeStatus(
            connected=True,
            backend="demo",
            detail="DEMO MODE (mô phỏng giao diện & luồng chạy)",
        )

    def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
        return CommandResult(0, "", "")

    def get_foreground_package(self) -> str:
        return self._fg

    def dump_ui(self) -> UiNode | None:
        screens = (
            _PR_LIST_XML,
            _PR_MODAL_START_XML,
            _PR_STARTED_LINK_XML,
            _IG_PROFILE_UNFOLLOWED_XML,
            _IG_PROFILE_FOLLOWED_XML,
            _PR_NEXT_XML,
            _PR_MODAL_START_NEXT_XML,
        )
        xml_str = screens[self._step % len(screens)]
        return parse_ui_xml(xml_str)

    def tap(self, x: int, y: int, jitter: bool = True) -> bool:
        if self._step == 0:
            self._step = 1
        elif self._step in (1, 6):
            self._step = 2
        elif self._step == 2:
            if y < 1850:
                self._step = 3
                self._fg = "com.instagram.android"
            else:
                self._step = 5
        elif self._step == 3:
            self._step = 4
        elif self._step == 5:
            self._step = 6
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        return True

    def press_back(self) -> bool:
        self._fg = "com.android.chrome"
        self._step = 2
        return True

    def open_url(self, url: str, package: str | None = None) -> bool:
        if "instagram.com" in url:
            self._fg = "com.instagram.android"
            self._step = 3
        else:
            self._fg = "com.android.chrome"
            self._step = 0
        return True

    def bring_app_to_front(self, package: str) -> bool:
        self._fg = package
        if "chrome" in package and self._step >= 3:
            self._step = 2
        return True

    def take_screenshot(self, remote_path: str) -> bool:
        return True

    def notify_toast(self, message: str) -> None:
        return None
