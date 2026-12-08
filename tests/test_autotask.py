"""Unit and integration tests for AUTOTASK PRO (Termux Edition)."""

from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import main as app_main
from autotask.bridge import AndroidShellBridge, BridgeStatus, CommandResult
from autotask.demo import DemoBridge
from autotask.engine import AutoTaskEngine
from autotask.modal_probe import _DIGIT_TEMPLATES_8X12, _THIN_DIGIT_TEMPLATES_8X12, parse_png_rgb, probe_active_task_continue_btn, probe_cancel_confirm_btn, probe_ig_chip_unselected, probe_ig_task_count, probe_ig_web_screen, probe_modal_is_like_task, probe_modal_layout, probe_photo_picker_screen
from autotask.models import EngineConfig, EngineState, EngineStatus, Platform, TaskAction
from autotask.platforms import find_picker_latest_image, probe_instagram, probe_tiktok, probe_youtube
from autotask.pr_social import PrSocialScreenType, analyze_pr_social_screen
from autotask.storage import Storage
from autotask.ui_parser import parse_ui_xml


class TestUiParser(unittest.TestCase):
    def test_parse_with_prefix_and_clickable_ancestor(self) -> None:
        raw = """UI hierchary dumped to: /data/local/tmp/ui.xml
<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node clickable="true" bounds="[40,600][1040,860]" class="android.view.View">
    <node clickable="false" text="Theo dõi trên Instagram" bounds="[80,640][600,700]" class="android.widget.TextView" />
  </node>
</hierarchy>"""
        root = parse_ui_xml(raw)
        self.assertIsNotNone(root)
        assert root is not None
        leaf = root.children[0].children[0]
        target = leaf.clickable_target()
        self.assertTrue(target.clickable)
        self.assertEqual(target.bounds.cx, 540)
        self.assertEqual(target.bounds.cy, 730)


class TestPrSocialAnalyzer(unittest.TestCase):
    def test_task_list_filters_enabled_platform(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[100,80][960,150]" />
    <node text="PR Nhiệm vụ" bounds="[60,220][400,280]" />
    <node clickable="true" bounds="[40,600][1040,820]">
      <node text="Theo dõi trên TikTok" bounds="[80,620][620,680]" />
      <node text="@asalesleader · còn 481" bounds="[80,690][620,740]" />
      <node text="$0.0021" bounds="[840,640][1000,700]" />
    </node>
    <node clickable="true" bounds="[40,860][1040,1080]">
      <node text="Theo dõi trên Instagram" bounds="[80,880][620,940]" />
      <node text="@alexbplanet · còn 111" bounds="[80,950][620,1000]" />
      <node text="$0.0019" bounds="[840,900][1000,960]" />
    </node>
  </node>
</hierarchy>"""
        root = parse_ui_xml(xml)
        # Only Instagram enabled -> must skip TikTok card at top and pick Instagram card
        screen = analyze_pr_social_screen(root, {Platform.INSTAGRAM})
        self.assertEqual(screen.screen_type, PrSocialScreenType.TASK_LIST)
        self.assertIsNotNone(screen.top_card_task)
        assert screen.top_card_task is not None
        self.assertEqual(screen.top_card_task.platform, Platform.INSTAGRAM)
        self.assertEqual(screen.top_card_task.handle, "@alexbplanet")
        self.assertAlmostEqual(screen.top_card_task.reward_usd, 0.0019)

    def test_detects_login_or_turnstile_and_halts(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/login" bounds="[100,80][960,150]" />
    <node text="Verify you are human" bounds="[120,900][900,980]" />
  </node>
</hierarchy>"""
        screen = analyze_pr_social_screen(parse_ui_xml(xml))
        self.assertEqual(screen.screen_type, PrSocialScreenType.LOGIN_OR_CAPTCHA)

    def test_detects_tiktok_screenshot_requirement(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[100,80][960,150]" />
    <node text="Theo dõi trên TikTok" bounds="[160,1100][800,1160]" />
    <node text="@asalesleader" bounds="[160,1170][600,1220]" />
    <node text="$0.0021" bounds="[80,1320][250,1380]" />
    <node text="Thêm ảnh chụp màn hình" clickable="true" bounds="[80,1650][1000,1800]" />
    <node text="Kiểm tra lượt theo dõi của tôi" clickable="true" bounds="[80,2040][1000,2180]" />
  </node>
</hierarchy>"""
        screen = analyze_pr_social_screen(parse_ui_xml(xml))
        self.assertEqual(screen.screen_type, PrSocialScreenType.TASK_STARTED_WAIT)
        self.assertIsNotNone(screen.upload_button)
        self.assertIsNotNone(screen.verify_button)
        assert screen.current_task is not None
        self.assertTrue(screen.current_task.requires_screenshot)

    def test_started_modal_with_truncated_link_and_no_screenshot_ig(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[100,80][960,150]" />
    <node bounds="[0,760][1080,2260]">
      <node text="Theo dõi trên Instagram" bounds="[160,820][800,880]" />
      <node text="Đang làm" bounds="[160,890][360,940]" />
      <node text="@studiosadish" bounds="[380,890][700,940]" />
      <node text="$0.0021" bounds="[80,1050][260,1110]" />
      <node text="Mở trang cá nhân và theo dõi" bounds="[160,1280][820,1340]" />
      <node clickable="true" text="www.instagram...." bounds="[80,1380][840,1490]" />
      <node clickable="true" content-desc="Copy" bounds="[860,1380][1000,1490]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." bounds="[80,1700][980,1780]" />
      <node clickable="true" text="Kiểm tra lượt theo dõi của tôi" bounds="[80,1960][1000,2100]" />
      <node clickable="true" text="Hủy nhiệm vụ" bounds="[120,2140][440,2210]" />
    </node>
  </node>
</hierarchy>"""
        screen = analyze_pr_social_screen(parse_ui_xml(xml))
        self.assertEqual(screen.screen_type, PrSocialScreenType.TASK_STARTED_WAIT)
        self.assertIsNotNone(screen.profile_link_node)
        assert screen.profile_link_node is not None
        self.assertLess(screen.profile_link_node.bounds.cx, 850)
        self.assertEqual(screen.extracted_url, "")
        self.assertIsNotNone(screen.verify_button)
        assert screen.current_task is not None
        self.assertEqual(screen.current_task.platform, Platform.INSTAGRAM)
        self.assertEqual(screen.current_task.handle, "@studiosadish")
        self.assertFalse(screen.current_task.requires_screenshot)

    def test_start_modal_ignores_prose_and_background_cards(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[100,80][960,150]" />
    <node text="PR Nhiệm vụ" bounds="[60,220][400,280]" />
    <node bounds="[40,1500][1040,1700]">
      <node text="Theo dõi trên Instagram" bounds="[80,1520][620,1580]" />
      <node text="@burgerspotting · còn 8,514" bounds="[80,1590][620,1640]" />
      <node text="$0.0099" bounds="[840,1540][1000,1600]" />
    </node>
    <node bounds="[0,850][1080,2260]">
      <node text="Theo dõi trên Instagram" bounds="[160,960][800,1030]" />
      <node text="@kilic.ai" bounds="[160,1040][500,1090]" />
      <node text="$0.0029" bounds="[80,1220][260,1280]" />
      <node clickable="true" text="Liên kết sẽ mở sau khi bạn bắt đầu." bounds="[80,1550][880,1620]" />
      <node text="Chúng tôi tự kiểm tra. Không cần ảnh chụp màn hình." bounds="[80,1800][980,1880]" />
      <node clickable="true" text="Bắt đầu · $0.0029" bounds="[80,2060][1000,2200]" />
    </node>
  </node>
</hierarchy>"""
        screen = analyze_pr_social_screen(parse_ui_xml(xml))
        self.assertEqual(screen.screen_type, PrSocialScreenType.TASK_MODAL_START)
        self.assertIsNotNone(screen.start_button)
        assert screen.start_button is not None
        self.assertEqual(screen.start_button.text, "Bắt đầu · $0.0029")
        assert screen.current_task is not None
        self.assertEqual(screen.current_task.handle, "@kilic.ai")
        self.assertAlmostEqual(screen.current_task.reward_usd, 0.0029)
        self.assertFalse(screen.current_task.requires_screenshot)


class TestPlatforms(unittest.TestCase):
    def test_instagram_profile_ignores_following_stats_label(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.instagram.android" bounds="[0,0][1080,2400]">
    <node text="studiosadish" bounds="[120,140][600,200]" />
    <node text="263" bounds="[400,320][520,370]" />
    <node text="bài viết" bounds="[400,375][550,420]" />
    <node text="209K" bounds="[580,320][720,370]" />
    <node text="người theo dõi" bounds="[560,375][780,420]" />
    <node clickable="true" bounds="[800,315][1020,425]">
      <node text="637" bounds="[820,320][940,370]" />
      <node text="đang theo dõi" bounds="[800,375][1020,420]" />
    </node>
    <node clickable="true" text="Theo dõi" bounds="[60,960][400,1050]" />
    <node clickable="true" text="Nhắn tin" bounds="[420,960][730,1050]" />
  </node>
</hierarchy>"""
        probe = probe_instagram(parse_ui_xml(xml), TaskAction.FOLLOW)
        self.assertTrue(probe.ready)
        self.assertFalse(probe.already_done)
        self.assertIsNotNone(probe.action_node)
        assert probe.action_node is not None
        self.assertEqual(probe.action_node.text, "Theo dõi")
        self.assertEqual(probe.action_node.bounds.cy, 1005)
    def test_instagram_ignores_suggested_follow_buttons(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.instagram.android" bounds="[0,0][1080,2400]">
    <node text="Chico Torrecilla" bounds="[120,300][600,360]" />
    <node clickable="true" text="Theo dõi" bounds="[60,720][440,810]" />
    <node clickable="true" text="Nhắn tin" bounds="[460,720][840,810]" />
    <node text="Gợi ý cho bạn" bounds="[60,920][400,970]" />
    <node clickable="true" text="Theo dõi" bounds="[90,1260][320,1340]" />
    <node clickable="true" text="Theo dõi" bounds="[420,1260][650,1340]" />
  </node>
</hierarchy>"""
        probe = probe_instagram(parse_ui_xml(xml), TaskAction.FOLLOW)
        self.assertTrue(probe.ready)
        self.assertFalse(probe.already_done)
        self.assertIsNotNone(probe.action_node)
        assert probe.action_node is not None
        self.assertEqual(probe.action_node.bounds.cy, 765)

    def test_instagram_already_following_truncated(self) -> None:
        xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.instagram.android" bounds="[0,0][1080,2400]">
    <node clickable="true" text="Đang theo..." bounds="[60,720][440,810]" />
    <node text="Gợi ý cho bạn" bounds="[60,920][400,970]" />
    <node clickable="true" text="Theo dõi" bounds="[90,1260][320,1340]" />
  </node>
</hierarchy>"""
        probe = probe_instagram(parse_ui_xml(xml), TaskAction.FOLLOW)
        self.assertTrue(probe.ready)
        self.assertTrue(probe.already_done)
        self.assertIsNone(probe.action_node)

    def test_tiktok_and_youtube_probes(self) -> None:
        tt_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.zhiliaoapp.musically" bounds="[0,0][1080,2400]">
    <node clickable="true" text="Follow" bounds="[300,760][780,860]" />
  </node>
</hierarchy>"""
        tt_probe = probe_tiktok(parse_ui_xml(tt_xml), TaskAction.FOLLOW)
        self.assertTrue(tt_probe.ready)
        self.assertIsNotNone(tt_probe.action_node)

        yt_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.google.android.youtube" bounds="[0,0][1080,2400]">
    <node clickable="true" text="Đăng ký" bounds="[60,640][400,720]" />
  </node>
</hierarchy>"""
        yt_probe = probe_youtube(parse_ui_xml(yt_xml), TaskAction.SUBSCRIBE)
        self.assertTrue(yt_probe.ready)
        self.assertIsNotNone(yt_probe.action_node)

    def test_photo_picker_latest_thumb(self) -> None:
        picker_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.google.android.providers.media.module" bounds="[0,0][1080,2400]">
    <node clickable="true" class="android.widget.ImageView" resource-id="com.google.android.providers.media.module:id/icon_thumbnail" bounds="[12,480][350,820]" />
    <node clickable="true" class="android.widget.ImageView" resource-id="com.google.android.providers.media.module:id/icon_thumbnail" bounds="[360,480][700,820]" />
    <node clickable="true" text="Thêm" bounds="[760,2150][1020,2260]" />
  </node>
</hierarchy>"""
        thumb, confirm = find_picker_latest_image(parse_ui_xml(picker_xml))
        self.assertIsNotNone(thumb)
        self.assertIsNotNone(confirm)
        assert thumb is not None and confirm is not None
        self.assertEqual(thumb.bounds.x1, 12)
        self.assertEqual(confirm.text, "Thêm")


class _CaptchaBridge:
    backend_name = "mock"

    def check_connection(self) -> BridgeStatus:
        return BridgeStatus(True, "mock", "ok")

    def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
        return CommandResult(0, "", "")

    def get_foreground_package(self) -> str:
        return "com.android.chrome"

    def dump_ui(self):
        return parse_ui_xml(
            """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][1080,2400]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/login" bounds="[100,80][960,150]" />
    <node text="Verify you are human" bounds="[120,900][900,980]" />
  </node>
</hierarchy>"""
        )

    def tap(self, x: int, y: int, jitter: bool = True) -> bool:
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        return True

    def press_back(self) -> bool:
        return True

    def open_url(self, url: str, package: str | None = None) -> bool:
        return True

    def bring_app_to_front(self, package: str) -> bool:
        return True

    def take_screenshot(self, remote_path: str) -> bool:
        return True

    def notify_toast(self, message: str) -> None:
        return None


class _RecordingCoordsBridge:
    backend_name = "mock"

    def __init__(self, *, allow_ig_ui: bool = False) -> None:
        self.taps: list[tuple[int, int]] = []
        self.dump_calls: list[tuple[bool, float | None]] = []
        self.allow_ig_ui = allow_ig_ui
        self._fg = "com.android.chrome"

    def check_connection(self) -> BridgeStatus:
        return BridgeStatus(True, "mock", "ok", screen_width=720, screen_height=1610)

    def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
        return CommandResult(0, "", "")

    def get_foreground_package(self) -> str:
        return self._fg

    def dump_ui(self, fast: bool = False, timeout: float | None = None):
        self.dump_calls.append((fast, timeout))
        if self.allow_ig_ui and self._fg == "com.instagram.android":
            return None
        return None

    def tap(self, x: int, y: int, jitter: bool = True) -> bool:
        self.taps.append((x, y))
        # Tapping link_btn (~260, 985) switches foreground to Instagram
        if abs(x - 260) <= 30 and abs(y - 985) <= 30:
            self._fg = "com.instagram.android"
        return True

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
        return True

    def press_back(self) -> bool:
        self._fg = "com.android.chrome"
        return True

    def open_url(self, url: str, package: str | None = None) -> bool:
        return True

    def bring_app_to_front(self, package: str) -> bool:
        self._fg = package
        return True

    def take_screenshot(self, remote_path: str) -> bool:
        return True

    def notify_toast(self, message: str) -> None:
        return None


def _make_probe_png(
    w: int = 240,
    h: int = 480,
    *,
    light_theme: bool = False,
    orange_range: tuple[float, float] | None = None,
    link_box_range: tuple[float, float] | None = None,
    gray_pill_range: tuple[float, float] | None = None,
    gray_split_gap: bool = False,
    blue_btn_range: tuple[float, float] | None = None,
    gray_pair_range: tuple[float, float] | None = None,
    no_slots_banner: bool = False,
    ig_chip_digits: str | None = None,
    all_tab_selected: bool = False,
    ig_header_digits: str | None = None,
    single_ig_long_title: bool = False,
    modal_task_kind: str | None = None,
    chrome_photo_picker: bool = False,
) -> bytes:
    """Build a compact RGB PNG matching Chrome WebView layout geometry for tests."""
    bg = bytes((255, 255, 255) if light_theme else (10, 12, 16))
    rows = [bytearray(bg * w) for _ in range(h)]

    def _fill(y0f: float, y1f: float, x0f: float, x1f: float, rgb: tuple[int, int, int]) -> None:
        y0, y1 = max(0, int(h * y0f)), min(h, int(h * y1f))
        x0, x1 = max(0, int(w * x0f)), min(w, int(w * x1f))
        patch = bytes(rgb) * (x1 - x0)
        for y in range(y0, y1):
            rows[y][x0 * 3 : x1 * 3] = patch

    if light_theme and (orange_range or gray_pill_range):
        _fill(0.12, 0.34, 0.0, 1.0, (129, 131, 130))
        _fill(0.35, 0.99, 0.0, 1.0, (255, 255, 255))

    if ig_header_digits is not None:
        is_dim = light_theme and bool(orange_range or gray_pill_range)
        fg_rgb = (16, 18, 22)
        y0_h = int(h * 0.252)
        icon_h = max(24, int(h * 0.062))
        y1_h = min(h, y0_h + icon_h)
        icon_x0, icon_x1 = int(w * 0.083), int(w * 0.193)
        sat_rgb = (130, 50, 90) if is_dim else (235, 70, 120)
        sat_patch = bytes(sat_rgb) * max(1, icon_x1 - icon_x0)
        for y in range(y0_h, y1_h):
            rows[y][icon_x0 * 3 : icon_x1 * 3] = sat_patch

        tx0 = max(icon_x1 + 6, int(w * 0.22))
        tx1 = min(w - 4, tx0 + int(w * (0.40 if single_ig_long_title else 0.17)))
        ty0 = y0_h + max(2, int(icon_h * 0.08))
        ty1 = y0_h + max(8, int(icon_h * 0.42))
        title_patch = bytes(fg_rgb) * max(1, tx1 - tx0)
        for y in range(ty0, min(y1_h, ty1)):
            rows[y][tx0 * 3 : tx1 * 3] = title_patch

        dh = max(12, int(h * 0.014))
        dw = max(8, round(dh * 8 / 12))
        dg = max(2, round(dw * 0.25))
        dig_y0 = y0_h + int(icon_h * 0.60)
        cur_x = tx0
        dig_b = bytes(fg_rgb)
        for ch in ig_header_digits:
            tpl = _THIN_DIGIT_TEMPLATES_8X12[ch]
            for py in range(dh):
                y = dig_y0 + py
                if not (0 <= y < h):
                    continue
                ty = min(11, int((py + 0.5) * 12 / dh))
                for px in range(dw):
                    x = cur_x + px
                    if not (0 <= x < w):
                        continue
                    tx = min(7, int((px + 0.5) * 8 / dw))
                    if tpl[ty][tx] == "#":
                        rows[y][x * 3 : x * 3 + 3] = dig_b
            cur_x += dw + dg
        gap_w = max(8, int(w * 0.012))
        wx0 = cur_x - dg + gap_w
        wx1 = min(w - 4, wx0 + max(16, int(w * 0.12)))
        wpatch = bytes(fg_rgb) * max(1, wx1 - wx0)
        for y in range(dig_y0, min(h, dig_y0 + dh)):
            rows[y][wx0 * 3 : wx1 * 3] = wpatch

    if ig_chip_digits is not None:
        cx = int(w * 0.312)
        hw = max(12, int(w * 0.065))
        chip_y0 = int(h * 0.232)
        chip_y1 = int(h * 0.335)
        if all_tab_selected:
            cx_all = int(w * 0.125)
            ax0 = max(0, cx_all - hw - 2)
            ax1 = min(w, cx_all + hw + 3)
            apatch = bytes((11, 17, 19)) * (ax1 - ax0)
            for y in range(chip_y0, chip_y1):
                rows[y][ax0 * 3 : ax1 * 3] = apatch
        chip_x0 = max(0, cx - hw - 2)
        chip_x1 = min(w, cx + hw + 3)
        chip_bg = (255, 255, 255) if all_tab_selected else (11, 17, 19)
        patch = bytes(chip_bg) * (chip_x1 - chip_x0)
        for y in range(chip_y0, chip_y1):
            rows[y][chip_x0 * 3 : chip_x1 * 3] = patch

        logo_y0 = chip_y0 + max(4, int(h * 0.012))
        logo_h = max(15, int(h * 0.036))
        logo_x0 = max(chip_x0 + 2, cx - hw + 8)
        logo_x1 = min(chip_x1 - 2, cx + hw - 7)
        logo_patch = bytes((235, 70, 120)) * max(1, logo_x1 - logo_x0)
        for y in range(logo_y0, min(chip_y1, logo_y0 + logo_h)):
            rows[y][logo_x0 * 3 : logo_x1 * 3] = logo_patch

        dh = max(12, int(h * 0.017))
        dw = max(8, round(dh * 8 / 12))
        dg = max(2, round(dw * 0.25))
        dig_y0 = logo_y0 + logo_h + max(5, int(h * 0.008))
        total_w = len(ig_chip_digits) * dw + max(0, len(ig_chip_digits) - 1) * dg
        cur_x = cx - total_w // 2
        dig_rgb = b"\x0b\x11\x13" if all_tab_selected else b"\xff\xff\xff"
        for ch in ig_chip_digits:
            tpl = _DIGIT_TEMPLATES_8X12[ch]
            for py in range(dh):
                y = dig_y0 + py
                if not (0 <= y < h):
                    continue
                ty = min(11, int((py + 0.5) * 12 / dh))
                for px in range(dw):
                    x = cur_x + px
                    if not (0 <= x < w):
                        continue
                    tx = min(7, int((px + 0.5) * 8 / dw))
                    if tpl[ty][tx] == "#":
                        rows[y][x * 3 : x * 3 + 3] = dig_rgb
            cur_x += dw + dg

    if link_box_range is not None:
        if light_theme:
            _fill(max(0.46, link_box_range[0] - 0.06), min(0.67, link_box_range[1] + 0.02), 0.08, 0.92, (246, 248, 249))
            _fill(link_box_range[0], link_box_range[1], 0.10, 0.90, (255, 255, 255))
        else:
            _fill(link_box_range[0], link_box_range[1], 0.10, 0.90, (17, 18, 24))
    if no_slots_banner:
        banner_rgb = (255, 241, 218) if light_theme else (52, 38, 18)
        _fill(0.785, 0.885, 0.10, 0.90, banner_rgb)
    if orange_range is not None:
        _fill(orange_range[0], orange_range[1], 0.10, 0.90, (235, 95, 20))
    if gray_pill_range is not None:
        pill_rgb = (226, 232, 238) if light_theme else (29, 34, 42)
        gap_rgb = (255, 255, 255) if light_theme else (14, 18, 21)
        _fill(gray_pill_range[0], gray_pill_range[1], 0.10, 0.90, pill_rgb)
        if gray_split_gap:
            _fill(gray_pill_range[0], gray_pill_range[1], 0.475, 0.515, gap_rgb)
    if blue_btn_range is not None:
        _fill(blue_btn_range[0], blue_btn_range[1], 0.045, 0.505, (69, 100, 255))
    if gray_pair_range is not None:
        _fill(gray_pair_range[0], gray_pair_range[1], 0.045, 0.48, (237, 242, 244))
        _fill(gray_pair_range[0], gray_pair_range[1], 0.52, 0.955, (237, 242, 244))
    if modal_task_kind in ("like", "follow"):
        sheet_bg = (255, 255, 255) if light_theme else (19, 20, 24)
        fg_t = (20, 22, 26) if light_theme else (238, 240, 244)
        y0_m = int(h * 0.33)
        icon_h_m = max(28, int(h * 0.062))
        y1_m = min(h, y0_m + icon_h_m)
        _fill(y0_m / h, y1_m / h, 0.04, 0.95, sheet_bg)
        mx0, mx1 = int(w * 0.06), int(w * 0.16)
        mpatch = bytes((235, 70, 120)) * max(1, mx1 - mx0)
        for y in range(y0_m, y1_m):
            rows[y][mx0 * 3 : mx1 * 3] = mpatch
        tx0_m = max(mx1 + 8, int(w * 0.19))
        if modal_task_kind == "like":
            ty0_m = y0_m + int(icon_h_m * 0.30)
            ty1_m = min(y1_m, y0_m + int(icon_h_m * 0.64))
            th_m = max(12, ty1_m - ty0_m)
            stem_w = max(5, int(w * 0.008))
            foot_w = max(12, int(w * 0.021))
            bar_x0 = tx0_m + foot_w + max(6, int(w * 0.012))
            bar_x1 = min(int(w * 0.72), bar_x0 + int(w * 0.38))
            fg_b = bytes(fg_t)
            for idx_y in range(th_m):
                y = ty0_m + idx_y
                if y >= h:
                    break
                cur_lw = foot_w if idx_y >= int(th_m * 0.72) else stem_w
                rows[y][tx0_m * 3 : (tx0_m + cur_lw) * 3] = fg_b * cur_lw
                rows[y][bar_x0 * 3 : bar_x1 * 3] = fg_b * max(1, bar_x1 - bar_x0)
        else:
            _fill((y0_m + int(icon_h_m * 0.04)) / h, (y0_m + int(icon_h_m * 0.32)) / h, tx0_m / w, 0.68, fg_t)
            _fill((y0_m + int(icon_h_m * 0.68)) / h, (y0_m + int(icon_h_m * 0.96)) / h, tx0_m / w, 0.56, fg_t)
    if chrome_photo_picker:
        _fill(0.0, 0.99, 0.0, 1.0, (255, 255, 255))
        _fill(0.14, 0.25, 0.02, 0.32, (170, 170, 170))
        _fill(0.14, 0.25, 0.35, 0.65, (170, 170, 170))

    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


class TestEngineAndStorage(unittest.TestCase):
    def test_demo_engine_hybrid_and_ui_modes_and_persistence(self) -> None:
        for mode in ("hybrid", "ui"):
            with tempfile.TemporaryDirectory() as tmp:
                storage = Storage(Path(tmp))
                cfg = EngineConfig(
                    click_mode=mode,
                    action_delay_min=0.01,
                    action_delay_max=0.02,
                    next_task_delay_sec=0.01,
                    toast_enabled=False,
                    human_jitter=False,
                )
                cfg.set_tap_point_pixels("start_btn", 360, 1456, 720, 1610)
                storage.save_config(cfg)
                loaded_cfg = storage.load_config()
                self.assertEqual(loaded_cfg.ref_url, "https://pr.social/?ref=d41cd0a3")
                self.assertEqual(loaded_cfg.click_mode, mode)
                self.assertEqual(loaded_cfg.resolve_tap_point("start_btn", 720, 1610), (360, 1456))

                state = EngineState()
                engine = AutoTaskEngine(
                    bridge=DemoBridge(),
                    config=loaded_cfg,
                    state=state,
                    storage=storage,
                    sleep_fn=lambda _: None,
                )
                self.assertTrue(engine.check_bridge())
                ok = engine.run_single_cycle()
                self.assertTrue(ok)
                self.assertEqual(state.session_done, 1)
                self.assertEqual(state.ok_tasks, 1)
                self.assertEqual(state.ok_rate, 100)

                # Second cycle starts directly on the next task's modal ("Bắt đầu · $0.0021")
                ok2 = engine.run_single_cycle()
                self.assertTrue(ok2)
                self.assertEqual(state.session_done, 2)
                self.assertEqual(state.ok_tasks, 2)
                self.assertEqual(state.ok_rate, 100)

                # Verify persisted history reloads accurately
                state2 = EngineState()
                storage.populate_state_stats(state2)
                self.assertEqual(state2.total_tasks, 2)
                self.assertEqual(state2.ok_tasks, 2)

    def test_pure_coords_mode_taps_exact_720x1610_points(self) -> None:
        bridge = _RecordingCoordsBridge()
        cfg = EngineConfig(
            click_mode="coords",
            action_delay_min=0.01,
            action_delay_max=0.02,
            next_task_delay_sec=0.01,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=state,
            sleep_fn=lambda _: None,
        )
        self.assertTrue(engine.check_bridge())
        # Cycle 1: task_card -> start_btn -> link_btn -> ig_follow -> verify_btn -> next_btn
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(
            bridge.taps,
            [(360, 800), (360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )
        # Cycle 2 (in modal chain): skips task_card -> starts directly at start_btn
        bridge.taps.clear()
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.dump_calls, [])
        self.assertEqual(
            bridge.taps,
            [(360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )

    def test_hybrid_falls_back_to_ig_follow_coord_when_ui_missing(self) -> None:
        bridge = _RecordingCoordsBridge(allow_ig_ui=True)
        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            next_task_delay_sec=0.01,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=state,
            sleep_fn=lambda _: None,
        )
        engine.check_bridge()
        # Simulate already in modal chain from previous "Nhiệm vụ tiếp theo"
        engine._in_modal_chain = True
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(
            bridge.dump_calls[:2],
            [(True, 4.5), (True, 4.5)],
        )
        self.assertEqual(
            bridge.taps,
            [(360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )

    def test_hybrid_opaque_chrome_webview_clicks_next_and_chains_cycle_2(self) -> None:
        class _OpaqueChromeBridge(_RecordingCoordsBridge):
            def __init__(self) -> None:
                super().__init__()
                self.ig_followed = False
                self.chrome_dumps = 0
                self.ig_dumps = 0

            def dump_ui(self):
                if self._fg == "com.instagram.android":
                    self.ig_dumps += 1
                    btn = "Đang theo dõi" if self.ig_followed else "Theo dõi"
                    return parse_ui_xml(
                        f"""<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.instagram.android" bounds="[0,0][720,1610]">
    <node text="637" bounds="[500,220][580,250]" />
    <node text="đang theo dõi" bounds="[480,255][620,285]" />
    <node clickable="true" text="{btn}" bounds="[24,634][239,697]" />
  </node>
</hierarchy>"""
                    )
                # Chrome exposes only url_bar (empty WebView)
                self.chrome_dumps += 1
                return parse_ui_xml(
                    """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1610]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,60][600,120]" />
    <node class="android.webkit.WebView" bounds="[0,130][720,1520]" />
  </node>
</hierarchy>"""
                )

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self._fg == "com.instagram.android":
                    self.ig_followed = True
                return super().tap(x, y, jitter=jitter)

            def bring_app_to_front(self, package: str) -> bool:
                if "chrome" in package:
                    self.ig_followed = False
                return super().bring_app_to_front(package)

        bridge = _OpaqueChromeBridge()
        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            next_task_delay_sec=0.01,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=state,
            sleep_fn=lambda _: None,
        )
        engine.check_bridge()
        # Cycle 1: task_card -> start_btn -> link_btn -> IG Theo dõi -> verify_btn -> next_btn
        self.assertTrue(engine.run_single_cycle())
        self.assertTrue(engine._in_modal_chain)
        self.assertEqual(
            bridge.taps,
            [(360, 800), (360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )
        # Cycle 2: must start directly at start_btn, with 0 Chrome UI dumps & 1 IG UI dump
        bridge.taps.clear()
        bridge.chrome_dumps = 0
        bridge.ig_dumps = 0
        self.assertTrue(engine.run_single_cycle())
        self.assertTrue(engine._in_modal_chain)
        self.assertEqual(bridge.chrome_dumps, 0)
        self.assertEqual(bridge.ig_dumps, 1)
        self.assertEqual(
            bridge.taps,
            [(360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )

    def test_hybrid_retries_start_and_caps_wait_at_5s(self) -> None:
        modal_start_png = _make_probe_png(orange_range=(0.88, 0.94))
        modal_action_png = _make_probe_png(
            orange_range=(0.81, 0.86), link_box_range=(0.58, 0.645)
        )

        class _DelayedStartBridge(_RecordingCoordsBridge):
            def __init__(self) -> None:
                super().__init__()
                self.start_taps = 0
                self.started = False
                self.pre_ig_slept: list[float] = []

            def capture_screen_png(self) -> bytes:
                return modal_action_png if self.started else modal_start_png

            def dump_ui(self):
                if self._fg == "com.instagram.android":
                    return parse_ui_xml(
                        """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.instagram.android" bounds="[0,0][720,1610]">
    <node clickable="true" text="Theo dõi" bounds="[24,634][239,697]" />
  </node>
</hierarchy>"""
                    )
                return None

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if abs(x - 360) <= 20 and abs(y - 1455) <= 20:
                    self.start_taps += 1
                    # First tap misses while modal is still loading; second tap succeeds
                    if self.start_taps >= 2:
                        self.started = True
                elif self.started and abs(x - 260) <= 30 and abs(y - 985) <= 30:
                    self._fg = "com.instagram.android"
                return True

        bridge = _DelayedStartBridge()
        reached_ig = False

        def _track_sleep(sec: float) -> None:
            nonlocal reached_ig
            if bridge._fg == "com.instagram.android":
                reached_ig = True
            if not reached_ig:
                bridge.pre_ig_slept.append(sec)

        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=state,
            sleep_fn=_track_sleep,
        )
        engine.check_bridge()
        engine._chrome_opaque = True
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.start_taps, 2)
        self.assertLessEqual(sum(bridge.pre_ig_slept), 5.0)

    def test_hybrid_modal_chain_waits_for_countdown_then_starts(self) -> None:
        countdown_png = _make_probe_png(gray_pill_range=(0.88, 0.935))
        action_png = _make_probe_png(
            orange_range=(0.81, 0.86), link_box_range=(0.58, 0.645)
        )

        class _CountdownChainBridge(_RecordingCoordsBridge):
            def __init__(self) -> None:
                super().__init__()
                self.start_taps = 0
                self.started = False
                self.pre_start_slept: list[float] = []

            def capture_screen_png(self) -> bytes:
                return action_png if self.started else countdown_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if abs(x - 360) <= 20 and abs(y - 1455) <= 20:
                    self.start_taps += 1
                    self.started = True
                return super().tap(x, y, jitter=jitter)

        bridge = _CountdownChainBridge()

        def _track_pre_start(sec: float) -> None:
            if bridge.start_taps == 0:
                bridge.pre_start_slept.append(sec)

        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=EngineState(),
            sleep_fn=_track_pre_start,
        )
        engine.check_bridge()
        engine._chrome_opaque = True
        engine._in_modal_chain = True
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.start_taps, 1)
        self.assertGreaterEqual(sum(bridge.pre_start_slept), 4.0)

    def test_hybrid_modal_action_never_taps_start_btn(self) -> None:
        action_png = _make_probe_png(
            w=360,
            h=1610,
            orange_range=(0.81, 0.86),
            link_box_range=(0.58, 0.645),
        )

        class _AlreadyStartedBridge(_RecordingCoordsBridge):
            def __init__(self) -> None:
                super().__init__()
                self.link_taps = 0

            def capture_screen_png(self) -> bytes:
                return action_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                # Simulate first link tap missing; retry inside _wait_for_social_app opens IG
                if abs(x - 260) <= 20 and abs(y - 985) <= 20:
                    self.link_taps += 1
                    if self.link_taps >= 2:
                        self._fg = "com.instagram.android"
                return True

        bridge = _AlreadyStartedBridge()
        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=EngineState(),
            sleep_fn=lambda _: None,
        )
        engine.check_bridge()
        self.assertTrue(engine.run_single_cycle())
        start_btn_taps = [
            pt for pt in bridge.taps if abs(pt[0] - 360) <= 20 and abs(pt[1] - 1455) <= 20
        ]
        self.assertEqual(start_btn_taps, [])
        self.assertGreaterEqual(bridge.link_taps, 2)

    def test_hybrid_does_not_reload_chrome_when_initial_dump_returns_none(self) -> None:
        class _NullChromeDumpBridge(_RecordingCoordsBridge):
            def __init__(self) -> None:
                super().__init__(allow_ig_ui=True)
                self.open_url_calls: list[str] = []

            def open_url(self, url: str, package: str | None = None) -> bool:
                self.open_url_calls.append(url)
                return True

        bridge = _NullChromeDumpBridge()
        cfg = EngineConfig(
            click_mode="hybrid",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(
            bridge=bridge,
            config=cfg,
            state=state,
            sleep_fn=lambda _: None,
        )
        engine.check_bridge()
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.open_url_calls, [])
        self.assertTrue(engine._chrome_opaque)
        self.assertEqual(
            bridge.taps,
            [(360, 800), (360, 1455), (260, 985), (131, 665), (360, 1368), (360, 1344)],
        )

    def test_login_captcha_pauses_cleanly(self) -> None:
        state = EngineState()
        cfg = EngineConfig(toast_enabled=False)
        engine = AutoTaskEngine(
            bridge=_CaptchaBridge(),
            config=cfg,
            state=state,
            sleep_fn=lambda _: None,
        )
        ok = engine.run_single_cycle()
        self.assertFalse(ok)
        self.assertEqual(state.status, EngineStatus.WAITING_LOGIN)


class TestModalProbe(unittest.TestCase):
    def test_classifies_modal_layouts_and_rejects_split_dialog(self) -> None:
        task_list_png = _make_probe_png()
        countdown_png = _make_probe_png(gray_pill_range=(0.88, 0.935))
        start_png = _make_probe_png(orange_range=(0.88, 0.94))
        action_png = _make_probe_png(
            w=240,
            h=1000,
            orange_range=(0.81, 0.86),
            link_box_range=(0.58, 0.645),
        )
        split_popup_png = _make_probe_png(
            gray_pill_range=(0.88, 0.935),
            gray_split_gap=True,
        )

        decoded = parse_png_rgb(action_png)
        self.assertIsNotNone(decoded)
        self.assertEqual(probe_modal_layout(task_list_png), ("TASK_LIST", None))
        self.assertEqual(probe_modal_layout(countdown_png), ("MODAL_COUNTDOWN", None))
        self.assertEqual(probe_modal_layout(start_png), ("MODAL_START", None))
        layout, link_cy = probe_modal_layout(action_png)
        self.assertEqual(layout, "MODAL_ACTION")
        self.assertIsNotNone(link_cy)
        assert link_cy is not None
        self.assertGreaterEqual(link_cy, 600)
        self.assertLessEqual(link_cy, 625)
        self.assertEqual(probe_modal_layout(split_popup_png), ("UNKNOWN", None))


class TestBridgeAndUpdater(unittest.TestCase):
    def test_su_candidates_prefer_vendor_bin_before_termux_wrapper(self) -> None:
        bridge = AndroidShellBridge("su")
        termux_su = "/data/data/com.termux/files/usr/bin/su"
        vendor_su = "/vendor/bin/su"
        with (
            mock.patch("autotask.bridge.os.path.isfile", side_effect=lambda p: p == vendor_su),
            mock.patch("autotask.bridge.os.access", side_effect=lambda p, _m: p == vendor_su),
            mock.patch("autotask.bridge.shutil.which", return_value=termux_su),
        ):
            cands = bridge._candidate_binaries("su")
        self.assertEqual(cands, [vendor_su, termux_su])

    def test_su_check_connection_falls_through_to_vendor_bin(self) -> None:
        bridge = AndroidShellBridge("su")
        termux_su = "/data/data/com.termux/files/usr/bin/su"
        sbin_su = "/sbin/su"
        vendor_su = "/vendor/bin/su"

        def _fake_exec(_backend: str, bin_path: str, _cmd: str, timeout: float = 8.0) -> CommandResult:
            if bin_path == vendor_su:
                return CommandResult(
                    0,
                    "uid=0(root) gid=0(root) context=u:r:shell:s0\nPhysical size: 720x1280\n",
                    "",
                )
            return CommandResult(1, "", "No su program found on this device.")

        with (
            mock.patch(
                "autotask.bridge.os.path.isfile",
                side_effect=lambda p: p in (sbin_su, vendor_su),
            ),
            mock.patch(
                "autotask.bridge.os.access",
                side_effect=lambda p, _m: p in (sbin_su, vendor_su),
            ),
            mock.patch("autotask.bridge.shutil.which", return_value=termux_su),
            mock.patch.object(bridge, "_exec_with_backend", side_effect=_fake_exec),
        ):
            status = bridge.check_connection()

        self.assertTrue(status.connected)
        self.assertEqual(status.backend, "su")
        self.assertEqual(status.screen_width, 720)
        self.assertEqual(status.screen_height, 1280)
        self.assertEqual(bridge._resolved_bin, vendor_su)

    def test_update_from_git_handles_non_repo_and_pull(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok, msg = app_main.update_from_git(Path(tmp))
            self.assertFalse(ok)
            self.assertIn("Git", msg)

            (Path(tmp) / ".git").mkdir()
            with mock.patch("main.subprocess.run") as mock_run:
                mock_run.return_value = mock.Mock(
                    returncode=0, stdout="Already up to date.\n", stderr=""
                )
                ok2, msg2 = app_main.update_from_git(Path(tmp))
            self.assertTrue(ok2)
            self.assertIn("Already up to date.", msg2)


class TestChromeOnlyAndUmo16x9(unittest.TestCase):
    def test_16_9_auto_tap_points_and_social_target_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp))
            cfg = EngineConfig(social_target="chrome")
            storage.save_config(cfg)
            loaded = storage.load_config()
            self.assertEqual(loaded.social_target, "chrome")
            # Untouched 9:20 defaults automatically map to 720x1280 16:9 UMO points
            self.assertEqual(loaded.resolve_tap_point("task_card", 720, 1280), (360, 772))
            self.assertEqual(loaded.resolve_tap_point("start_btn", 720, 1280), (360, 1203))
            self.assertEqual(loaded.resolve_tap_point("link_btn", 720, 1280), (260, 748))
            self.assertEqual(loaded.resolve_tap_point("ig_follow", 720, 1280), (198, 1024))
            self.assertEqual(loaded.resolve_tap_point("verify_btn", 720, 1280), (360, 1115))
            self.assertEqual(loaded.resolve_tap_point("next_btn", 720, 1280), (360, 1091))
            # 720x1610 remains untouched
            self.assertEqual(loaded.resolve_tap_point("start_btn", 720, 1610), (360, 1455))
            # Explicit custom override stays honored on 720x1280
            loaded.set_tap_point_pixels("start_btn", 355, 1190, 720, 1280)
            self.assertEqual(loaded.resolve_tap_point("start_btn", 720, 1280), (355, 1190))

    def test_light_theme_16_9_modal_and_ig_web_probes(self) -> None:
        light_start = _make_probe_png(w=240, h=426, light_theme=True, orange_range=(0.902, 0.978))
        light_countdown = _make_probe_png(w=240, h=426, light_theme=True, gray_pill_range=(0.902, 0.978))
        light_action = _make_probe_png(
            w=240, h=426, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        light_next = _make_probe_png(w=240, h=426, light_theme=True, orange_range=(0.814, 0.890))
        ig_follow_png = _make_probe_png(w=240, h=426, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_following_png = _make_probe_png(w=240, h=426, light_theme=True, gray_pair_range=(0.66, 0.71))

        self.assertEqual(probe_modal_layout(light_start), ("MODAL_START", None))
        self.assertEqual(probe_modal_layout(light_countdown), ("MODAL_COUNTDOWN", None))
        layout_act, link_cy = probe_modal_layout(light_action)
        self.assertEqual(layout_act, "MODAL_ACTION")
        self.assertIsNotNone(link_cy)
        assert link_cy is not None
        self.assertGreaterEqual(link_cy, 240)
        self.assertLessEqual(link_cy, 260)
        self.assertEqual(probe_modal_layout(light_next), ("MODAL_ACTION", None))

        status_follow, pt = probe_ig_web_screen(ig_follow_png)
        self.assertEqual(status_follow, "FOLLOW_BTN")
        self.assertIsNotNone(pt)
        assert pt is not None
        self.assertGreaterEqual(pt[1], 280)
        self.assertLessEqual(pt[1], 305)
        self.assertEqual(probe_ig_web_screen(ig_following_png), ("ALREADY_FOLLOWING", None))

    def test_chrome_only_full_cycle_on_720x1280_stays_in_chrome(self) -> None:
        list_png = _make_probe_png(w=225, h=400, light_theme=True)
        start_png = _make_probe_png(w=225, h=400, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            w=225, h=400, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        next_png = _make_probe_png(w=225, h=400, light_theme=True, orange_range=(0.814, 0.890))
        ig_follow_png = _make_probe_png(w=225, h=400, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(w=225, h=400, light_theme=True, gray_pair_range=(0.66, 0.71))

        class _ChromeOnlyUmoBridge:
            backend_name = "su"

            def __init__(self) -> None:
                self.screen = "list"  # list -> start -> action -> ig_follow -> ig_done -> next
                self.taps: list[tuple[int, int]] = []
                self.backs = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK (uid=0(root), 720x1280)", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return parse_ui_xml(
                    """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][500,90]" />
    <node class="android.webkit.WebView" bounds="[0,100][720,1280]" />
  </node>
</hierarchy>"""
                )

            def capture_screen_png(self) -> bytes:
                return {
                    "list": list_png,
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if self.screen == "list" and abs(x - 360) <= 20 and abs(y - 772) <= 20:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 20 and abs(y - 1203) <= 20:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 20 and abs(y - 748) <= 25:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 30:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 20 and abs(y - 1115) <= 20:
                    self.screen = "next"
                elif self.screen == "next" and abs(x - 360) <= 20 and abs(y - 1091) <= 20:
                    self.screen = "start"
                return True

            def press_back(self) -> bool:
                self.backs += 1
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
                return True

            def open_url(self, url: str, package: str | None = None) -> bool:
                return True

            def bring_app_to_front(self, package: str) -> bool:
                return True

            def take_screenshot(self, remote_path: str) -> bool:
                return True

            def notify_toast(self, message: str) -> None:
                return None

        bridge = _ChromeOnlyUmoBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        state = EngineState()
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=state, sleep_fn=lambda _: None)
        self.assertTrue(engine.check_bridge())
        # Cycle 1: list -> start -> link -> ig web blue follow -> Back -> verify -> next
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.backs, 1)
        self.assertTrue(engine._in_modal_chain)
        self.assertEqual(bridge.screen, "start")
        # Verify dynamic IG button tap happened around y=876 (0.685*1280) and verify/next hit 1115/1091
        self.assertEqual(bridge.taps[0], (360, 772))
        self.assertEqual(bridge.taps[1], (360, 1203))
        self.assertEqual(bridge.taps[2][0], 260)
        self.assertAlmostEqual(bridge.taps[2][1], 748, delta=6)
        self.assertAlmostEqual(bridge.taps[3][0], 198, delta=8)
        self.assertAlmostEqual(bridge.taps[3][1], 876, delta=12)
        self.assertEqual(bridge.taps[4], (360, 1115))
        self.assertEqual(bridge.taps[5], (360, 1091))

    def test_no_slots_banner_detected_and_auto_advances_without_tapping_link(self) -> None:
        no_slots_light = _make_probe_png(
            w=225, h=400, light_theme=True, orange_range=(0.902, 0.978), no_slots_banner=True
        )
        no_slots_dark = _make_probe_png(
            w=225, h=480, light_theme=False, orange_range=(0.88, 0.94), no_slots_banner=True
        )
        start_png = _make_probe_png(w=225, h=400, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            w=225, h=400, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        next_png = _make_probe_png(w=225, h=400, light_theme=True, orange_range=(0.814, 0.890))
        ig_follow_png = _make_probe_png(w=225, h=400, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(w=225, h=400, light_theme=True, gray_pair_range=(0.66, 0.71))

        self.assertEqual(probe_modal_layout(no_slots_light)[0], "MODAL_NO_SLOTS")
        self.assertEqual(probe_modal_layout(no_slots_dark)[0], "MODAL_NO_SLOTS")

        class _NoSlotsThenOkBridge:
            backend_name = "su"

            def __init__(self) -> None:
                # Sequence: start -> click start_btn -> flips to no_slots -> click next -> start2 -> action -> ig_follow -> ig_done -> next
                self.screen = "start_1"
                self.taps: list[tuple[int, int]] = []
                self.link_taps_before_action = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK (uid=0(root), 720x1280)", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return parse_ui_xml(
                    """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][500,90]" />
    <node class="android.webkit.WebView" bounds="[0,100][720,1280]" />
  </node>
</hierarchy>"""
                )

            def capture_screen_png(self) -> bytes:
                return {
                    "start_1": start_png,
                    "no_slots": no_slots_light,
                    "start_2": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if abs(x - 260) <= 20 and abs(y - 748) <= 25:
                    if self.screen != "action":
                        self.link_taps_before_action += 1
                    else:
                        self.screen = "ig_follow"
                elif abs(x - 360) <= 20 and abs(y - 1203) <= 20:
                    if self.screen == "start_1":
                        self.screen = "no_slots"
                    elif self.screen == "no_slots":
                        self.screen = "start_2"
                    elif self.screen == "start_2":
                        self.screen = "action"
                elif self.screen == "ig_follow" and abs(y - 876) <= 30:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 20 and abs(y - 1115) <= 20:
                    self.screen = "next"
                elif self.screen == "next" and abs(x - 360) <= 20 and abs(y - 1091) <= 20:
                    self.screen = "start_1"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _NoSlotsThenOkBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        engine._chrome_opaque = True
        engine._in_modal_chain = True
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.link_taps_before_action, 0)
        self.assertEqual(engine._consecutive_failures, 0)

        # Verify skipping > 6 consecutive MODAL_NO_SLOTS (up to 100, stops immediately when layout changes)
        class _ManyNoSlotsBridge(_NoSlotsThenOkBridge):
            def __init__(self) -> None:
                super().__init__()
                self.no_slots_taps = 0
                self.screen = "no_slots"

            def capture_screen_png(self) -> bytes:
                return no_slots_light if self.no_slots_taps < 12 else start_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self.no_slots_taps < 12 and abs(x - 360) <= 20 and abs(y - 1203) <= 20:
                    self.no_slots_taps += 1
                    return True
                return super().tap(x, y, jitter=jitter)

        many_bridge = _ManyNoSlotsBridge()
        many_engine = AutoTaskEngine(bridge=many_bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        many_engine.check_bridge()
        lay, _ = many_engine._skip_consecutive_no_slots()
        self.assertEqual(many_bridge.no_slots_taps, 12)
        self.assertEqual(lay, "MODAL_START")

        class _AlwaysNoSlotsBridge(_NoSlotsThenOkBridge):
            def __init__(self) -> None:
                super().__init__()
                self.no_slots_taps = 0

            def capture_screen_png(self) -> bytes:
                return no_slots_light

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.no_slots_taps += 1
                return True

        cap_bridge = _AlwaysNoSlotsBridge()
        cap_engine = AutoTaskEngine(bridge=cap_bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        cap_engine.check_bridge()
        lay_cap, _ = cap_engine._skip_consecutive_no_slots()
        self.assertEqual(cap_bridge.no_slots_taps, 100)
        self.assertEqual(lay_cap, "MODAL_NO_SLOTS")

    def test_chrome_only_waits_for_slow_ig_render_without_ui_dump_hang(self) -> None:
        action_png = _make_probe_png(
            w=225, h=400, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        blank_loading_png = _make_probe_png(w=225, h=400, light_theme=True)
        ig_follow_png = _make_probe_png(w=225, h=400, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(w=225, h=400, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(w=225, h=400, light_theme=True, orange_range=(0.814, 0.890))

        class _SlowIgTabBridge:
            backend_name = "su"

            def __init__(self) -> None:
                self.screen = "action"
                self.wait_polls = 0
                self.dump_calls_during_wait = 0
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                if self.screen == "loading":
                    self.dump_calls_during_wait += 1
                return None

            def capture_screen_png(self) -> bytes:
                if self.screen == "loading":
                    self.wait_polls += 1
                    if self.wait_polls >= 6:
                        self.screen = "ig_follow"
                return {
                    "action": action_png,
                    "loading": blank_loading_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if self.screen == "action" and abs(x - 260) <= 20 and abs(y - 748) <= 25:
                    self.screen = "loading"
                elif self.screen == "ig_follow" and abs(y - 876) <= 30:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 20 and abs(y - 1115) <= 20:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _SlowIgTabBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        self.assertTrue(engine.run_single_cycle())
        self.assertGreaterEqual(bridge.wait_polls, 6)
        # Only periodic fallback dump (at attempt 4), NOT every poll
        self.assertLessEqual(bridge.dump_calls_during_wait, 1)

    def test_probe_ig_task_count_reads_digits_and_handles_missing(self):
        for val in ("0", "5", "6", "63"):
            png_240 = _make_probe_png(240, 480, light_theme=True, ig_chip_digits=val)
            self.assertEqual(probe_ig_task_count(png_240), int(val), f"failed for 240x480 val={val}")
        for val in ("0", "5", "6", "63", "105"):
            png_720 = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits=val)
            self.assertEqual(probe_ig_task_count(png_720), int(val), f"failed for 720x1280 val={val}")
            # Still visible when 5_next bottom modal is open
            next_png = _make_probe_png(
                720,
                1280,
                light_theme=True,
                orange_range=(0.79, 0.855),
                ig_chip_digits=val,
            )
            self.assertEqual(probe_ig_task_count(next_png), int(val), f"failed on 5_next val={val}")
        plain = _make_probe_png(720, 1280, light_theme=True)
        self.assertIsNone(probe_ig_task_count(plain))

    def test_min_tasks_config_persistence_and_engine_pause_on_list(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = Storage(data_dir=Path(tmpdir))
            cfg = EngineConfig(min_remaining_tasks=7, backend="su", click_mode="hybrid", social_target="chrome")
            storage.save_config(cfg)
            loaded = storage.load_config()
            self.assertEqual(loaded.min_remaining_tasks, 7)

        list_low_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="5")

        class _LowQuotaBridge:
            def __init__(self) -> None:
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return list_low_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                return True

            def press_back(self) -> bool:
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _LowQuotaBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            min_remaining_tasks=5,
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        self.assertFalse(engine.run_single_cycle())
        self.assertEqual(engine.state.status, EngineStatus.WAITING_TASKS)
        self.assertEqual(engine.state.ig_remaining_tasks, 5)
        self.assertEqual(bridge.taps, [])

    def test_verify_hybrid_after_tap_stops_before_next_when_quota_low_and_resumes(self):
        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.833, 0.909),
            link_box_range=(0.552, 0.617),
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_low_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.814, 0.890),
            ig_chip_digits="5",
        )
        next_ok_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.814, 0.890),
            ig_chip_digits="8",
        )
        list_low_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="5")
        list_ok_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="8")

        class _QuotaTransitionBridge:
            def __init__(self) -> None:
                self.screen = "action"
                self.resumed_once = False
                self.taps: list[tuple[int, int]] = []
                self.swipes = 0
                self.wait_checks = 0
                self.next_btn_taps = 0
                self.open_urls = 0
                self.back_calls = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return {
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next_low": next_low_png,
                    "next_ok": next_ok_png,
                    "list_low": list_low_png,
                    "list_ok": list_ok_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if self.screen == "list_ok" and abs(x - 360) <= 30 and abs(y - 772) <= 30:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 40 and abs(y - 748) <= 40:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 40:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30:
                    self.screen = "next_ok" if self.resumed_once else "next_low"
                elif self.screen == "next_low" and abs(x - 360) <= 30 and abs(y - 1091) <= 30:
                    self.next_btn_taps += 1
                elif self.screen == "next_ok" and abs(x - 360) <= 30 and abs(y - 1091) <= 30:
                    self.screen = "start"
                return True

            def press_back(self) -> bool:
                self.back_calls += 1
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                elif self.screen == "next_low":
                    self.screen = "list_low"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                self.swipes += 1
                return True

            def open_url(self, *args, **kwargs) -> bool:
                self.open_urls += 1
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _QuotaTransitionBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            min_remaining_tasks=5,
            next_task_delay_sec=0.01,
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        statuses: list[EngineStatus] = []
        engine_ref: list[AutoTaskEngine] = []

        def _fake_sleep(secs: float) -> None:
            eng = engine_ref[0]
            statuses.append(eng.state.status)
            if eng.state.status == EngineStatus.WAITING_TASKS:
                bridge.wait_checks += 1
                if bridge.wait_checks >= 3:
                    bridge.resumed_once = True
                    bridge.screen = "list_ok"
            elif eng.state.status == EngineStatus.RUNNING and eng.state.session_done >= 2:
                eng.stop()

        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=_fake_sleep)
        engine_ref.append(engine)
        engine.check_bridge()
        engine._stop_event.clear()
        engine.state.status = EngineStatus.RUNNING
        engine._run_loop()

        self.assertIn(EngineStatus.WAITING_TASKS, statuses)
        self.assertEqual(bridge.next_btn_taps, 0)
        self.assertGreaterEqual(bridge.back_calls, 1)
        self.assertGreaterEqual(bridge.swipes, 1)
        self.assertEqual(bridge.open_urls, 0)
        self.assertGreaterEqual(engine.state.session_done, 2)
        self.assertEqual(engine.state.ig_remaining_tasks, 8)

    def test_probe_ig_task_count_handles_9_and_95(self) -> None:
        for val in ("9", "95", "99"):
            png_720 = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits=val)
            self.assertEqual(probe_ig_task_count(png_720), int(val), f"failed for 720x1280 val={val}")
            next_png = _make_probe_png(
                720,
                1280,
                light_theme=True,
                orange_range=(0.814, 0.890),
                ig_chip_digits=val,
            )
            self.assertEqual(probe_ig_task_count(next_png), int(val), f"failed on 5_next val={val}")

    def test_nonstop_failures_keep_running_log_diag_and_skip_stuck_handle(self) -> None:
        action_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.833, 0.909),
            link_box_range=(0.552, 0.617),
        )
        stuck_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][500,90]" />
    <node text="Theo dõi trên Instagram" bounds="[140,420][560,465]" />
    <node text="Đang làm" bounds="[140,475][260,510]" />
    <node text="@meet.qingdao" bounds="[280,475][480,510]" />
    <node text="Mở trang cá nhân và theo dõi" bounds="[140,610][560,655]" />
    <node clickable="true" text="www.instagram...." bounds="[70,680][560,760]" />
    <node clickable="true" text="Kiểm tra lượt theo dõi của tôi" bounds="[50,1060][670,1160]" />
    <node clickable="true" text="Hủy nhiệm vụ" bounds="[90,1205][320,1235]" />
  </node>
</hierarchy>"""

        class _AlwaysFailDiagBridge:
            def __init__(self) -> None:
                self.swipes = 0
                self.cancel_taps = 0
                self.cycles = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return parse_ui_xml(stuck_xml)

            def capture_screen_png(self) -> bytes:
                return action_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if abs(x - 205) <= 45 and abs(y - 1220) <= 30:
                    self.cancel_taps += 1
                return True

            def press_back(self) -> bool:
                return True

            def swipe(self, *args, **kwargs) -> bool:
                self.swipes += 1
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _AlwaysFailDiagBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            max_consecutive_failures=0,
            load_timeout_sec=0.05,
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine_ref: list[AutoTaskEngine] = []

        def _stop_after_7(_: float) -> None:
            eng = engine_ref[0]
            if eng.state.fail_tasks >= 7:
                eng.stop()

        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=_stop_after_7)
        engine_ref.append(engine)
        engine.check_bridge()
        engine._stop_event.clear()
        engine.state.status = EngineStatus.RUNNING
        engine._run_loop()

        self.assertGreaterEqual(engine.state.fail_tasks, 7)
        self.assertGreaterEqual(bridge.cancel_taps, 2)
        self.assertGreaterEqual(bridge.swipes, 1)
        err_msgs = [e.message for e in engine.state.logs if e.level == "ERR"]
        self.assertTrue(any("fg=com.android.chrome" in m and "url=pr.social/tasks" in m for m in err_msgs))

        # Verify explicit max_consecutive_failures > 0 pauses cleanly when requested
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = Storage(data_dir=Path(tmpdir))
            cfg_limited = EngineConfig(max_consecutive_failures=3, load_timeout_sec=0.05, toast_enabled=False)
            storage.save_config(cfg_limited)
            self.assertEqual(storage.load_config().max_consecutive_failures, 3)

        engine2 = AutoTaskEngine(
            bridge=_AlwaysFailDiagBridge(),
            config=EngineConfig(
                backend="su",
                click_mode="hybrid",
                social_target="chrome",
                max_consecutive_failures=3,
                load_timeout_sec=0.05,
                toast_enabled=False,
                human_jitter=False,
            ),
            state=EngineState(),
            sleep_fn=lambda _: None,
        )
        engine2.check_bridge()
        engine2._stop_event.clear()
        engine2.state.status = EngineStatus.RUNNING
        engine2._run_loop()
        self.assertEqual(engine2.state.fail_tasks, 3)
        self.assertEqual(engine2.state.status, EngineStatus.PAUSED)

    def test_chrome_partial_xml_not_pr_social_avoids_open_url_spam_and_selects_ig_tab(self) -> None:
        all_tab_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="105", all_tab_selected=True)
        ig_list_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="116", all_tab_selected=False)
        self.assertIsNotNone(probe_ig_chip_unselected(all_tab_png))
        self.assertIsNone(probe_ig_chip_unselected(ig_list_png))

        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="95"
        )
        # Chrome XML without url_bar (e.g. scrolled toolbar) -> analyze_pr_social_screen gives NOT_PR_SOCIAL!
        partial_chrome_xml = parse_ui_xml(
            "<hierarchy rotation='0'><node package='com.android.chrome' bounds='[0,0][720,1280]'/></hierarchy>"
        )

        class _PartialChromeBridge:
            def __init__(self) -> None:
                self.screen = "all_list"
                self.open_url_calls = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return partial_chrome_xml

            def capture_screen_png(self) -> bytes:
                return {
                    "all_list": all_tab_png,
                    "ig_list": ig_list_png,
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self.screen == "all_list" and abs(x - 224) <= 30 and abs(y - 340) <= 50:
                    self.screen = "ig_list"
                elif self.screen == "ig_list" and abs(x - 360) <= 30 and abs(y - 772) <= 30:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 40 and abs(y - 748) <= 40:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 40:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                self.open_url_calls += 1
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _PartialChromeBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.open_url_calls, 0)
        self.assertEqual(engine.state.ig_remaining_tasks, 95)

    def test_wrong_pr_social_my_tasks_url_recovers_to_tasks_and_selects_ig_chip(self) -> None:
        my_tasks_xml = parse_ui_xml(
            """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/my-tasks" bounds="[80,40][500,90]" />
    <node text="Tất cả nhiệm vụ" bounds="[140,600][560,650]" />
    <node text="0 Đang làm" bounds="[100,450][260,520]" />
  </node>
</hierarchy>"""
        )
        self.assertEqual(
            analyze_pr_social_screen(my_tasks_xml, {Platform.INSTAGRAM}).screen_type,
            PrSocialScreenType.NOT_PR_SOCIAL,
        )

        all_tab_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="62", all_tab_selected=True)
        ig_list_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="61", all_tab_selected=False)
        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="61"
        )
        tasks_url_xml = parse_ui_xml(
            "<hierarchy rotation='0'><node package='com.android.chrome' bounds='[0,0][720,1280]'>"
            "<node resource-id='com.android.chrome:id/url_bar' text='pr.social/tasks' bounds='[80,40][500,90]'/>"
            "<node class='android.webkit.WebView' bounds='[0,100][720,1280]'/>"
            "</node></hierarchy>"
        )

        class _WrongSubpageBridge:
            def __init__(self) -> None:
                self.screen = "my_tasks"
                self.opened_urls: list[str] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return my_tasks_xml if self.screen == "my_tasks" else tasks_url_xml

            def capture_screen_png(self) -> bytes:
                return {
                    "my_tasks": all_tab_png,
                    "all_list": all_tab_png,
                    "ig_list": ig_list_png,
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self.screen == "all_list" and abs(x - 224) <= 30 and abs(y - 340) <= 50:
                    self.screen = "ig_list"
                elif self.screen == "ig_list" and abs(x - 360) <= 30 and abs(y - 772) <= 30:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 40 and abs(y - 748) <= 40:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 40:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, url: str, package: str | None = None) -> bool:
                self.opened_urls.append(url)
                if "pr.social/tasks" in url:
                    self.screen = "all_list"
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _WrongSubpageBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(bridge.opened_urls, [cfg.tasks_url])
        self.assertEqual(engine.state.ig_remaining_tasks, 61)

    def test_in_modal_chain_on_next_screen_avoids_start_btn_and_return_fail_recovers(self) -> None:
        all_tab_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="62", all_tab_selected=True)
        ig_list_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="61", all_tab_selected=False)
        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="61"
        )

        class _ChainAndReturnRecoverBridge:
            def __init__(self) -> None:
                self.screen = "next"
                self.stuck_once = True
                self.opened_urls: list[str] = []
                self.start_tapped_on_next = False

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return {
                    "all_list": all_tab_png,
                    "ig_list": ig_list_png,
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self.screen == "next":
                    if abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                        self.start_tapped_on_next = True
                    elif abs(x - 360) <= 30 and abs(y - 1091) <= 30:
                        self.screen = "start"
                elif self.screen == "all_list" and abs(x - 224) <= 30 and abs(y - 340) <= 50:
                    self.screen = "ig_list"
                elif self.screen == "ig_list" and abs(x - 360) <= 30 and abs(y - 772) <= 30:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 40 and abs(y - 748) <= 40:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 40:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    if self.stuck_once:
                        # Simulate stuck IG tab on first cycle -> triggers _recover_to_pr_social_ig
                        return True
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, url: str, package: str | None = None) -> bool:
                self.opened_urls.append(url)
                if "pr.social/tasks" in url:
                    self.stuck_once = False
                    self.screen = "all_list"
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _ChainAndReturnRecoverBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        engine._chrome_opaque = True
        engine._in_modal_chain = True

        # Cycle 1: lands on 5_next -> safely taps next_btn (NOT start_btn!), gets stuck returning from IG -> auto-recovers to tasks/IG
        self.assertFalse(engine.run_single_cycle())
        self.assertFalse(bridge.start_tapped_on_next)
        self.assertEqual(bridge.opened_urls, [cfg.tasks_url])
        self.assertEqual(bridge.screen, "ig_list")

        # Cycle 2: immediately runs cleanly on the recovered Instagram tab!
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(engine.state.session_done, 1)

    def test_photo_picker_permissioncontroller_taps_xong_then_cancels_via_banner_and_confirm(self) -> None:
        # Build synthetic banner PNG ("Nhiệm vụ đang làm" dark bar + white "Tiếp tục" pill at y=0.22..0.28)
        def _png_with_patch(base_png: bytes, rects: list[tuple[float, float, float, float, tuple[int, int, int]]]) -> bytes:
            w, h, rgb = parse_png_rgb(base_png)
            rows = [bytearray(rgb[y * w * 3 : (y + 1) * w * 3]) for y in range(h)]
            for y0f, y1f, x0f, x1f, col in rects:
                y0, y1 = int(h * y0f), int(h * y1f)
                x0, x1 = int(w * x0f), int(w * x1f)
                patch = bytes(col) * (x1 - x0)
                for y in range(y0, y1):
                    rows[y][x0 * 3 : x1 * 3] = patch
            raw = b"".join(b"\x00" + bytes(r) for r in rows)
            def _chk(t: bytes, d: bytes) -> bytes:
                return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + _chk(b"IHDR", ihdr) + _chk(b"IDAT", zlib.compress(raw)) + _chk(b"IEND", b"")

        all_tab_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="62", all_tab_selected=True)
        banner_png = _png_with_patch(
            all_tab_png,
            [
                (0.22, 0.28, 0.03, 0.97, (34, 29, 25)),
                (0.23, 0.27, 0.75, 0.93, (252, 252, 252)),
            ],
        )
        confirm_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.76, 0.835), link_box_range=(0.48, 0.56)
        )
        self.assertIsNotNone(probe_active_task_continue_btn(banner_png))
        self.assertIsNone(probe_active_task_continue_btn(all_tab_png))
        self.assertIsNotNone(probe_cancel_confirm_btn(confirm_png))

        ig_list_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="61", all_tab_selected=False)
        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="61"
        )
        picker_xml = parse_ui_xml(
            """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.permissioncontroller" bounds="[0,0][720,1280]">
    <node text="Chọn hình ảnh" bounds="[30,70][350,130]" />
    <node clickable="true" text="Xong" bounds="[560,70][700,130]" />
  </node>
</hierarchy>"""
        )

        class _PickerCancelFlowBridge:
            def __init__(self) -> None:
                self.screen = "action"
                self.fg = "com.android.chrome"
                self.steps: list[str] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return self.fg

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return picker_xml if self.fg == "com.android.permissioncontroller" else None

            def capture_screen_png(self) -> bytes:
                return {
                    "picker": all_tab_png,
                    "banner": banner_png,
                    "all_list": all_tab_png,
                    "ig_list": ig_list_png,
                    "start": start_png,
                    "action": action_png,
                    "action_stuck": action_png,
                    "confirm": confirm_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if self.fg == "com.android.permissioncontroller":
                    self.steps.append(f"unexpected_tap({x},{y})")
                elif self.screen == "banner" and abs(x - 600) <= 50 and abs(y - 320) <= 40:
                    self.steps.append("tiep_tuc")
                    self.screen = "action_stuck"
                elif self.screen == "action_stuck" and abs(x - 204) <= 40 and abs(y - 1221) <= 30:
                    self.steps.append("huy")
                    self.screen = "confirm"
                elif self.screen == "confirm" and abs(x - 501) <= 45 and abs(y - 1120) <= 45:
                    self.steps.append("co_huy")
                    self.screen = "all_list"
                elif self.screen == "all_list" and abs(x - 224) <= 35 and abs(y - 340) <= 50:
                    self.steps.append("ig_chip")
                    self.screen = "ig_list"
                elif self.screen == "ig_list" and abs(x - 360) <= 30 and abs(y - 772) <= 30:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 30 and abs(y - 1203) <= 30:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 40 and abs(y - 748) <= 40:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 40:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.fg == "com.android.permissioncontroller":
                    self.steps.append("back")
                    self.fg = "com.android.chrome"
                    self.screen = "banner"
                elif self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        # Simulate hitting Verify -> Android opens com.android.permissioncontroller
        bridge = _PickerCancelFlowBridge()
        orig_tap = bridge.tap
        def _tap_wrapper(x: int, y: int, jitter: bool = True) -> bool:
            if bridge.screen == "action" and abs(x - 360) <= 30 and abs(y - 1115) <= 30 and not bridge.steps:
                bridge.fg = "com.android.permissioncontroller"
                bridge.screen = "picker"
                return True
            return orig_tap(x, y, jitter=jitter)
        bridge.tap = _tap_wrapper  # type: ignore[method-assign]

        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        engine._chrome_opaque = True

        # Cycle 1 fails fast on picker -> presses Back -> Tiếp tục -> Hủy nhiệm vụ -> Có, hủy -> IG tab
        self.assertFalse(engine.run_single_cycle())
        self.assertEqual(bridge.steps, ["back", "tiep_tuc", "huy", "co_huy", "ig_chip"])
        self.assertEqual(bridge.screen, "ig_list")

        # Cycle 2 runs normally and completes!
        self.assertTrue(engine.run_single_cycle())
        self.assertEqual(engine.state.session_done, 1)

    def test_default_enabled_platforms_instagram_only(self) -> None:
        cfg = EngineConfig()
        self.assertTrue(cfg.is_platform_enabled(Platform.INSTAGRAM))
        self.assertFalse(cfg.is_platform_enabled(Platform.TIKTOK))
        self.assertFalse(cfg.is_platform_enabled(Platform.YOUTUBE))
        with tempfile.TemporaryDirectory() as tmpdir:
            storage = Storage(data_dir=Path(tmpdir))
            loaded = storage.load_config()
            self.assertTrue(loaded.is_platform_enabled(Platform.INSTAGRAM))
            self.assertFalse(loaded.is_platform_enabled(Platform.TIKTOK))
            self.assertFalse(loaded.is_platform_enabled(Platform.YOUTUBE))

    def test_probe_single_ig_header_layout_and_modal_rejection(self) -> None:
        for val in ("5", "74", "75", "105"):
            png_240 = _make_probe_png(240, 480, light_theme=True, ig_header_digits=val)
            self.assertEqual(probe_ig_task_count(png_240), int(val), f"failed 240x480 header={val}")
            png_720 = _make_probe_png(720, 1280, light_theme=True, ig_header_digits=val)
            self.assertEqual(probe_ig_task_count(png_720), int(val), f"failed 720x1280 header={val}")
            self.assertIsNone(probe_ig_chip_unselected(png_720))

        # Still readable above dimmed "Nhiệm vụ tiếp theo ->" modal
        next_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.79, 0.855),
            ig_header_digits="75",
        )
        self.assertEqual(probe_ig_task_count(next_png), 75)

        # Reject modal title ("Theo dõi trên Instagram") that extends past single-word header width
        modal_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            ig_header_digits="74",
            single_ig_long_title=True,
        )
        self.assertIsNone(probe_ig_task_count(modal_png))

    def test_single_ig_next_modal_guard_avoids_my_tasks_and_low_quota_pauses(self) -> None:
        next_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.79, 0.855),
            ig_header_digits="75",
        )
        low_list_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            ig_header_digits="5",
        )

        class _SingleIgBridge:
            def __init__(self) -> None:
                self.screen = "next"
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "ok", screen_width=720, screen_height=1280)

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return next_png if self.screen == "next" else low_list_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                # next_task_btn is at y~1091 (0.852*1280); tapping >1150 would hit "Mở Nhiệm vụ của tôi" (~1203)
                if self.screen == "next" and 1040 <= y <= 1140:
                    self.screen = "low_list"
                return True

            def press_back(self) -> bool:
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        bridge = _SingleIgBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            min_remaining_tasks=5,
            toast_enabled=False,
            human_jitter=False,
        )
        engine = AutoTaskEngine(bridge=bridge, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        engine.check_bridge()
        engine._chrome_opaque = True

        # Starts on 5_next -> must tap Nhiệm vụ tiếp theo -> (~1091), NEVER "Mở Nhiệm vụ của tôi" (~1203)
        # Then lands on single-IG list with count=5 (<= 5) -> pauses in WAITING_TASKS without opening a card!
        self.assertFalse(engine.run_single_cycle())
        self.assertEqual(len(bridge.taps), 1)
        self.assertGreater(bridge.taps[0][1], 1030)
        self.assertLess(bridge.taps[0][1], 1150)
        self.assertEqual(engine.state.ig_remaining_tasks, 5)
        self.assertEqual(engine.state.status, EngineStatus.WAITING_TASKS)

    def test_find_top_task_card_never_selects_like_tasks(self) -> None:
        like_first_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][640,95]" />
    <node clickable="true" bounds="[20,600][700,720]">
      <node text="Lượt thích trên Instagram" bounds="[140,620][540,655]" />
      <node text="còn 1,580" bounds="[140,665][360,695]" />
      <node text="$0.0009" bounds="[560,640][680,680]" />
    </node>
    <node clickable="true" bounds="[20,740][700,860]">
      <node text="Theo dõi trên Instagram" bounds="[140,760][540,795]" />
      <node text="@Adrian.pavlo · còn 486" bounds="[140,805][540,835]" />
      <node text="$0.0019" bounds="[560,780][680,820]" />
    </node>
  </node>
</hierarchy>"""
        screen = analyze_pr_social_screen(parse_ui_xml(like_first_xml), {Platform.INSTAGRAM})
        self.assertEqual(screen.screen_type, PrSocialScreenType.TASK_LIST)
        self.assertIsNotNone(screen.top_card_task)
        assert screen.top_card_task is not None
        self.assertEqual(screen.top_card_task.action, TaskAction.FOLLOW)
        self.assertEqual(screen.top_card_task.handle, "@Adrian.pavlo")

        only_like_xml = """<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][640,95]" />
    <node text="PR Nhiệm vụ" bounds="[20,150][300,200]" />
    <node clickable="true" bounds="[20,600][700,720]">
      <node text="Lượt thích trên Instagram" bounds="[140,620][540,655]" />
      <node text="còn 1,580" bounds="[140,665][360,695]" />
      <node text="$0.0009" bounds="[560,640][680,680]" />
    </node>
  </node>
</hierarchy>"""
        screen_only_like = analyze_pr_social_screen(parse_ui_xml(only_like_xml), {Platform.INSTAGRAM})
        self.assertEqual(screen_only_like.screen_type, PrSocialScreenType.TASK_LIST)
        self.assertIsNone(screen_only_like.top_card_node)
        self.assertIsNone(screen_only_like.top_card_task)

    def test_probe_modal_is_like_task_light_and_dark_and_rejects_follow(self) -> None:
        like_lt = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.91, 0.97), modal_task_kind="like")
        like_dk = _make_probe_png(720, 1280, light_theme=False, orange_range=(0.91, 0.97), modal_task_kind="like")
        follow_lt = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.91, 0.97), modal_task_kind="follow")
        follow_dk = _make_probe_png(720, 1280, light_theme=False, orange_range=(0.91, 0.97), modal_task_kind="follow")
        self.assertTrue(probe_modal_is_like_task(like_lt))
        self.assertTrue(probe_modal_is_like_task(like_dk))
        self.assertFalse(probe_modal_is_like_task(follow_lt))
        self.assertFalse(probe_modal_is_like_task(follow_dk))

    def test_never_starts_like_task_in_hybrid_or_ui_mode(self) -> None:
        list_png = _make_probe_png(720, 1280, light_theme=True, ig_header_digits="6")
        like_modal_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.91, 0.97),
            modal_task_kind="like",
        )

        class _LikeModalBridge:
            def __init__(self, start_screen: str) -> None:
                self.screen = start_screen
                self.taps: list[tuple[int, int]] = []
                self.backs = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "ok", screen_width=720, screen_height=1280)

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return like_modal_png if self.screen == "like_modal" else list_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if self.screen == "list" and 730 <= y <= 810:
                    self.screen = "like_modal"
                return True

            def press_back(self) -> bool:
                self.backs += 1
                if self.screen == "like_modal":
                    self.screen = "list"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def take_screenshot(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            min_remaining_tasks=5,
            toast_enabled=False,
            human_jitter=False,
        )

        # 1) Inside _in_modal_chain landing on Lượt thích modal -> closes via Back, NEVER taps Bắt đầu!
        b_chain = _LikeModalBridge("like_modal")
        eng_chain = AutoTaskEngine(bridge=b_chain, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng_chain.check_bridge()
        eng_chain._chrome_opaque = True
        eng_chain._in_modal_chain = True
        self.assertTrue(eng_chain.run_single_cycle())
        self.assertEqual(b_chain.taps, [])
        self.assertEqual(b_chain.backs, 1)
        self.assertFalse(eng_chain._in_modal_chain)
        self.assertEqual(eng_chain.state.session_done, 0)

        # 2) Opening top card on TASK_LIST reveals Lượt thích modal -> presses Back, NEVER taps Bắt đầu, pauses!
        b_list = _LikeModalBridge("list")
        eng_list = AutoTaskEngine(bridge=b_list, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng_list.check_bridge()
        eng_list._chrome_opaque = True
        self.assertFalse(eng_list.run_single_cycle())
        # Only 1 tap (task_card), NEVER tapped start_btn (~1203)
        self.assertEqual(len(b_list.taps), 1)
        self.assertLess(b_list.taps[0][1], 900)
        self.assertEqual(b_list.backs, 1)
        self.assertEqual(eng_list.state.status, EngineStatus.WAITING_TASKS)

        # 3) XML/UI mode seeing TASK_MODAL_START "Lượt thích trên Instagram" -> closes via X, NEVER taps Bắt đầu!
        like_modal_xml = parse_ui_xml("""<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node resource-id="com.android.chrome:id/url_bar" text="pr.social/tasks" bounds="[80,40][640,95]" />
    <node bounds="[0,400][720,1240]">
      <node text="Lượt thích trên Instagram" bounds="[140,445][560,480]" />
      <node clickable="true" content-desc="Đóng" text="✕" bounds="[610,435][690,500]" />
      <node text="$0.0009" bounds="[30,570][160,610]" />
      <node text="Mở bài đăng và nhấn &quot;Thích&quot;" bounds="[130,700][580,745]" />
      <node clickable="true" text="Bắt đầu · $0.0009" bounds="[35,1140][685,1215]" />
    </node>
  </node>
</hierarchy>""")

        class _UiLikeBridge(_LikeModalBridge):
            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return like_modal_xml

            def capture_screen_png(self):
                return None

        ui_bridge = _UiLikeBridge("like_modal")
        ui_cfg = EngineConfig(
            backend="su",
            click_mode="ui",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        eng_ui = AutoTaskEngine(bridge=ui_bridge, config=ui_cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng_ui.check_bridge()
        self.assertFalse(eng_ui.run_single_cycle())
        # Tapped close X (~650, 467), NEVER start_btn (360, 1177)
        self.assertTrue(all(y < 1000 for _, y in ui_bridge.taps))

    def test_probe_photo_picker_screen_and_chrome_picker_dismissed(self) -> None:
        picker_png = _make_probe_png(720, 1280, light_theme=True, chrome_photo_picker=True)
        list_png = _make_probe_png(720, 1280, light_theme=True, ig_header_digits="4")
        self.assertTrue(probe_photo_picker_screen(picker_png))
        self.assertFalse(probe_photo_picker_screen(list_png))

        picker_xml = parse_ui_xml("""<?xml version='1.0' encoding='UTF-8'?>
<hierarchy rotation="0">
  <node package="com.android.chrome" bounds="[0,0][720,1280]">
    <node text="Chọn hình ảnh" bounds="[30,45][350,95]" />
    <node text="Camera" bounds="[60,260][180,295]" />
    <node text="Duyệt qua" bounds="[290,260][430,295]" />
  </node>
</hierarchy>""")

        class _ChromePickerBridge:
            def __init__(self, with_xml: bool) -> None:
                self.with_xml = with_xml
                self.picker_open = True
                self.backs = 0
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "ok", screen_width=720, screen_height=1280)

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                if self.with_xml and self.picker_open:
                    return picker_xml
                return None

            def capture_screen_png(self) -> bytes:
                return picker_png if self.picker_open else list_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                return True

            def press_back(self) -> bool:
                self.backs += 1
                self.picker_open = False
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        for with_xml in (True, False):
            br = _ChromePickerBridge(with_xml=with_xml)
            cfg = EngineConfig(
                backend="su",
                click_mode="hybrid",
                social_target="chrome",
                action_delay_min=0.01,
                action_delay_max=0.02,
                toast_enabled=False,
                human_jitter=False,
            )
            eng = AutoTaskEngine(bridge=br, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
            eng.check_bridge()
            screen = eng._ensure_pr_social_screen()
            self.assertGreaterEqual(br.backs, 1)
            self.assertFalse(br.picker_open)
            self.assertEqual(br.taps, [])
            self.assertIsNotNone(screen)

    def test_under_5_default_quota_reloads_and_resumes_immediately(self) -> None:
        low4_png = _make_probe_png(720, 1280, light_theme=True, ig_header_digits="4")
        reloaded12_png = _make_probe_png(720, 1280, light_theme=True, ig_header_digits="12")
        start_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.902, 0.978))
        action_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.833, 0.909), link_box_range=(0.552, 0.617)
        )
        next_png = _make_probe_png(720, 1280, light_theme=True, orange_range=(0.814, 0.890))
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))

        class _ReloadResumeBridge:
            def __init__(self) -> None:
                self.screen = "low4"
                self.swipes = 0
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "ok", screen_width=720, screen_height=1280)

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return {
                    "low4": low4_png,
                    "reloaded12": reloaded12_png,
                    "start": start_png,
                    "action": action_png,
                    "next": next_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                }[self.screen]

            def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> bool:
                self.swipes += 1
                if self.screen == "low4":
                    self.screen = "reloaded12"
                return True

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if self.screen == "reloaded12" and abs(x - 360) <= 20 and abs(y - 772) <= 20:
                    self.screen = "start"
                elif self.screen == "start" and abs(x - 360) <= 20 and abs(y - 1203) <= 20:
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 20 and abs(y - 748) <= 25:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 30:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 20 and abs(y - 1115) <= 20:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        br = _ReloadResumeBridge()
        # Default min_remaining_tasks == 4 -> triggers reload at 4 (< 5) and resumes immediately on 12!
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        self.assertEqual(cfg.min_remaining_tasks, 4)
        eng = AutoTaskEngine(bridge=br, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng.check_bridge()
        eng._chrome_opaque = True

        self.assertTrue(eng.run_single_cycle())
        self.assertEqual(br.swipes, 1)
        self.assertEqual(eng.state.ig_remaining_tasks, 12)
        self.assertEqual(eng.state.session_done, 1)

    def test_empty_task_list_never_taps_start_or_link_btn(self) -> None:
        empty_list_png = _make_probe_png(720, 1280, light_theme=True, ig_header_digits="6")

        class _EmptyListBridge:
            def __init__(self) -> None:
                self.taps: list[tuple[int, int]] = []
                self.swipes = 0

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "ok", screen_width=720, screen_height=1280)

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                return empty_list_png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                return True

            def press_back(self) -> bool:
                return True

            def swipe(self, *args, **kwargs) -> bool:
                self.swipes += 1
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        br = _EmptyListBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        eng = AutoTaskEngine(bridge=br, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng.check_bridge()
        eng._chrome_opaque = True

        self.assertFalse(eng.run_single_cycle())
        # May tap task_card (~772) trying to open top card, NEVER start_btn (~1203 Của tôi) or link_btn (~260, 748)!
        self.assertGreaterEqual(br.swipes, 1)
        self.assertTrue(all(abs(y - 1203) > 30 and abs(x - 260) > 20 for x, y in br.taps))

    def test_start_modal_countdown_spinner_into_action_never_taps_broken_link(self) -> None:
        start_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.916, 0.960), ig_chip_digits="19"
        )
        spinner_png = _make_probe_png(
            720, 1280, light_theme=True, gray_pill_range=(0.916, 0.960), ig_chip_digits="19"
        )
        action_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.833, 0.909),
            link_box_range=(0.552, 0.617),
            ig_chip_digits="19",
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="18"
        )

        class _SpinnerTransitionBridge:
            def __init__(self) -> None:
                self.screen = "start"
                self.spinner_captured = 0
                self.start_btn_taps = 0
                self.link_taps = 0
                self.taps: list[tuple[int, int]] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return None

            def capture_screen_png(self) -> bytes:
                if self.screen == "spinner":
                    self.spinner_captured += 1
                return {
                    "start": start_png,
                    "spinner": spinner_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                if abs(x - 360) <= 25 and abs(y - 1203) <= 25:
                    self.start_btn_taps += 1
                    if self.screen == "start":
                        self.screen = "spinner"
                elif self.screen == "action" and abs(x - 260) <= 45 and abs(y - 748) <= 45:
                    self.link_taps += 1
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 45:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 25 and abs(y - 1115) <= 25:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        br = _SpinnerTransitionBridge()

        def _sleep_and_finish_spinner(sec: float) -> None:
            # First wait catches spinner in post_png; second wait transitions spinner -> Đang làm (MODAL_ACTION)
            if br.screen == "spinner" and br.spinner_captured >= 1 and sec >= 0.8:
                br.screen = "action"

        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        eng = AutoTaskEngine(
            bridge=br,
            config=cfg,
            state=EngineState(),
            sleep_fn=_sleep_and_finish_spinner,
        )
        eng.check_bridge()
        eng._chrome_opaque = True

        self.assertTrue(eng.run_single_cycle())
        # Must tap Bắt đầu exactly ONCE, never a 2nd time onto "Liên kết không hoạt động"
        self.assertGreaterEqual(br.spinner_captured, 1)
        self.assertEqual(br.start_btn_taps, 1)
        self.assertGreaterEqual(br.link_taps, 1)
        self.assertEqual(br.screen, "next")

    def test_png_decode_cache_avoids_duplicate_decodes_across_probes(self) -> None:
        import autotask.modal_probe as mp

        png_fast = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.916, 0.960), ig_chip_digits="42"
        )
        png_py = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.916, 0.960), ig_chip_digits="37"
        )
        fake_rgb = b"\xff\xff\xff" * (720 * 1280)

        with mp._PNG_CACHE_LOCK:
            mp._PNG_DECODE_CACHE.clear()

        ff_calls = 0

        def _counting_ff(data: bytes, w: int, h: int) -> bytes:
            nonlocal ff_calls
            ff_calls += 1
            return fake_rgb

        with mock.patch.object(mp, "_decode_png_ffmpeg", side_effect=_counting_ff):
            self.assertFalse(probe_photo_picker_screen(png_fast))
            self.assertFalse(probe_modal_is_like_task(png_fast))
            self.assertIsNone(probe_active_task_continue_btn(png_fast))
            self.assertIsNotNone(parse_png_rgb(png_fast))
        self.assertEqual(ff_calls, 1)

        with mock.patch.object(mp, "_decode_png_ffmpeg", return_value=None):
            with mock.patch.object(mp.zlib, "decompress", wraps=mp.zlib.decompress) as spy_decomp:
                self.assertEqual(probe_ig_task_count(png_py), 37)
                self.assertFalse(probe_photo_picker_screen(png_py))
                self.assertEqual(probe_modal_layout(png_py)[0], "MODAL_START")
                self.assertFalse(probe_modal_is_like_task(png_py))
        self.assertEqual(spy_decomp.call_count, 1)

    def test_opaque_chrome_skips_dump_ui_and_reuses_initial_png(self) -> None:
        start_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.916, 0.960), ig_chip_digits="25"
        )
        action_png = _make_probe_png(
            720,
            1280,
            light_theme=True,
            orange_range=(0.833, 0.909),
            link_box_range=(0.552, 0.617),
            ig_chip_digits="25",
        )
        ig_follow_png = _make_probe_png(720, 1280, light_theme=True, blue_btn_range=(0.66, 0.71))
        ig_done_png = _make_probe_png(720, 1280, light_theme=True, gray_pair_range=(0.66, 0.71))
        next_png = _make_probe_png(
            720, 1280, light_theme=True, orange_range=(0.814, 0.890), ig_chip_digits="24"
        )

        class _OpaqueFastBridge:
            def __init__(self) -> None:
                self.screen = "start"
                self.dump_calls = 0
                self.pre_start_captures = 0
                self.started = False

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                self.dump_calls += 1
                return None

            def capture_screen_png(self) -> bytes:
                if not self.started:
                    self.pre_start_captures += 1
                return {
                    "start": start_png,
                    "action": action_png,
                    "ig_follow": ig_follow_png,
                    "ig_done": ig_done_png,
                    "next": next_png,
                }[self.screen]

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                if abs(x - 360) <= 25 and abs(y - 1203) <= 25:
                    self.started = True
                    self.screen = "action"
                elif self.screen == "action" and abs(x - 260) <= 45 and abs(y - 748) <= 45:
                    self.screen = "ig_follow"
                elif self.screen == "ig_follow" and abs(y - 876) <= 45:
                    self.screen = "ig_done"
                elif self.screen == "action" and abs(x - 360) <= 25 and abs(y - 1115) <= 25:
                    self.screen = "next"
                return True

            def press_back(self) -> bool:
                if self.screen in ("ig_follow", "ig_done"):
                    self.screen = "action"
                return True

            def swipe(self, *args, **kwargs) -> bool:
                return True

            def open_url(self, *args, **kwargs) -> bool:
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        br = _OpaqueFastBridge()
        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )
        eng = AutoTaskEngine(bridge=br, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng.check_bridge()
        eng._chrome_opaque = True

        self.assertTrue(eng.run_single_cycle())
        self.assertEqual(br.dump_calls, 0)
        self.assertEqual(br.pre_start_captures, 1)
        self.assertEqual(br.screen, "next")

    def test_xml_task_list_no_modal_avoids_20s_fail_and_checks_low_quota(self) -> None:
        task_list_xml = parse_ui_xml(
            "<hierarchy rotation='0'><node package='com.android.chrome' bounds='[0,0][720,1280]'>"
            "<node resource-id='com.android.chrome:id/url_bar' text='pr.social/tasks' bounds='[80,40][640,95]'/>"
            "<node text='PR Nhiệm vụ' bounds='[20,150][300,200]'/>"
            "</node></hierarchy>"
        )
        list_no_digits_png = _make_probe_png(720, 1280, light_theme=True)
        low_4_png = _make_probe_png(720, 1280, light_theme=True, ig_chip_digits="4")

        class _XmlListBridge:
            def __init__(self, png: bytes) -> None:
                self.png = png
                self.taps: list[tuple[int, int]] = []
                self.swipes = 0
                self.open_urls: list[str] = []

            def check_connection(self) -> BridgeStatus:
                return BridgeStatus(True, "su", "SU OK", 720, 1280)

            def run_shell(self, command: str, timeout: float = 15.0) -> CommandResult:
                return CommandResult(0, "", "")

            def get_foreground_package(self) -> str:
                return "com.android.chrome"

            def dump_ui(self, fast: bool = False, timeout: float | None = None):
                return task_list_xml

            def capture_screen_png(self) -> bytes:
                return self.png

            def tap(self, x: int, y: int, jitter: bool = True) -> bool:
                self.taps.append((x, y))
                return True

            def press_back(self) -> bool:
                return True

            def swipe(self, *args, **kwargs) -> bool:
                self.swipes += 1
                return True

            def open_url(self, url: str, *args, **kwargs) -> bool:
                self.open_urls.append(url)
                return True

            def bring_app_to_front(self, *args, **kwargs) -> bool:
                return True

            def notify_toast(self, *args, **kwargs) -> None:
                return None

        cfg = EngineConfig(
            backend="su",
            click_mode="hybrid",
            social_target="chrome",
            action_delay_min=0.01,
            action_delay_max=0.02,
            toast_enabled=False,
            human_jitter=False,
        )

        # 1) Empty / no-modal TASK_LIST must pull-to-refresh instead of falling through to 20s social fail + open_url spam
        br1 = _XmlListBridge(list_no_digits_png)
        eng1 = AutoTaskEngine(bridge=br1, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng1.check_bridge()
        self.assertFalse(eng1.run_single_cycle())
        self.assertEqual(eng1.state.fail_tasks, 0)
        self.assertEqual(br1.open_urls, [])
        self.assertGreaterEqual(br1.swipes, 1)

        # 2) XML TASK_LIST with <= 4 tasks enters WAITING_TASKS immediately without tapping task_card(360,772)
        br2 = _XmlListBridge(low_4_png)
        eng2 = AutoTaskEngine(bridge=br2, config=cfg, state=EngineState(), sleep_fn=lambda _: None)
        eng2.check_bridge()
        self.assertFalse(eng2.run_single_cycle())
        self.assertEqual(eng2.state.status, EngineStatus.WAITING_TASKS)
        self.assertEqual(eng2.state.ig_remaining_tasks, 4)
        self.assertEqual(br2.taps, [])
        self.assertEqual(br2.open_urls, [])


if __name__ == "__main__":
    unittest.main()
