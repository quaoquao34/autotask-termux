"""Social app UI detection and action helpers for Instagram, TikTok, and YouTube."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Platform, TaskAction
from .ui_parser import UiNode, find_by_resource_id, find_by_text, find_nodes, screen_dimensions

INSTAGRAM_PACKAGES = ("com.instagram.android",)
TIKTOK_PACKAGES = (
    "com.zhiliaoapp.musically",
    "com.ss.android.ugc.trill",
    "com.zhiliaoapp.musically.go",
)
YOUTUBE_PACKAGES = ("com.google.android.youtube",)
MEDIA_PICKER_PACKAGES = (
    "com.google.android.providers.media.module",
    "com.android.providers.media.module",
    "com.android.documentsui",
    "com.google.android.documentsui",
)

_FOLLOW_TARGETS = ("theo dõi", "theo dõi lại", "follow", "follow back", "follow lại")
_FOLLOWED_STATES = (
    "đang theo dõi",
    "đang theo...",
    "đang theo…",
    "đang follow",
    "following",
    "đã gửi yêu cầu",
    "requested",
    "bạn bè",
    "friends",
)
_FOLLOW_BUTTON_IDS = (
    "profile_header_follow_button",
    "button_follow",
    "follow_button",
    "follow_btn",
    "profile_follow",
    "btn_follow",
)
_STAT_RESOURCE_ID_HINTS = (
    "following_count",
    "following_title",
    "following_container",
    "followers",
    "textview_following",
    "stat",
)
_STAT_SIBLING_LABELS = (
    "người theo dõi",
    "followers",
    "bài viết",
    "posts",
    "lượt thích",
    "likes",
    "follower",
)
_COUNT_RE = re.compile(r"^[\d.,]+\s*[KkMmBbTtNn]?$")
_SUGGESTION_HEADERS = (
    "gợi ý cho bạn",
    "suggested for you",
    "suggested accounts",
    "tài khoản được đề xuất",
    "khám phá mọi người",
    "discover people",
)
_UNAVAILABLE_MARKERS = (
    "user not found",
    "không tìm thấy người dùng",
    "page isn't available",
    "trang này không khả dụng",
    "account is private",
    "couldn't find this account",
    "không thể tìm thấy tài khoản này",
    "try again later",
    "hãy thử lại sau",
)


@dataclass
class SocialActionProbe:
    ready: bool
    already_done: bool = False
    unavailable_reason: str = ""
    action_node: UiNode | None = None


def packages_for_platform(platform: Platform) -> tuple[str, ...]:
    if platform == Platform.INSTAGRAM:
        return INSTAGRAM_PACKAGES
    if platform == Platform.TIKTOK:
        return TIKTOK_PACKAGES
    if platform == Platform.YOUTUBE:
        return YOUTUBE_PACKAGES
    return ()


def _suggestion_cutoff_y(root: UiNode, screen_h: int) -> int:
    headers = find_by_text(root, _SUGGESTION_HEADERS, exact=False)
    if headers:
        cutoff = int(screen_h * 0.85)
        for node in headers:
            if int(screen_h * 0.15) < node.bounds.y1 < cutoff:
                cutoff = node.bounds.y1
        return cutoff
    return int(screen_h * 0.80)


def _check_unavailable(root: UiNode) -> str:
    hits = find_by_text(root, _UNAVAILABLE_MARKERS, exact=False)
    if hits:
        return hits[0].label
    return ""


def _collect_stat_row_ys(root: UiNode) -> list[int]:
    _, h = screen_dimensions(root)
    stat_nodes = find_by_text(root, _STAT_SIBLING_LABELS, exact=False)
    return [n.bounds.cy for n in stat_nodes if 100 < n.bounds.cy < int(h * 0.55)]


def _collect_count_boxes(root: UiNode) -> list[UiNode]:
    _, h = screen_dimensions(root)
    return [
        n
        for n in root.walk()
        if n.bounds.is_valid
        and 80 < n.bounds.cy < int(h * 0.55)
        and n.label
        and _COUNT_RE.fullmatch(n.label.strip())
    ]


def _is_stat_label_node(
    node: UiNode, stat_row_ys: list[int], count_boxes: list[UiNode] | None = None
) -> bool:
    rid = node.resource_id.lower()
    if any(fid in rid for fid in _FOLLOW_BUTTON_IDS):
        return False
    if any(hint in rid for hint in _STAT_RESOURCE_ID_HINTS):
        return True
    for raw in (node.text, node.content_desc):
        if raw and any(ch.isdigit() for ch in raw):
            return True
    target = node.clickable_target()
    for sub_txt in target.subtree_texts():
        if _COUNT_RE.fullmatch(sub_txt.strip()):
            return True
    if any(abs(node.bounds.cy - sy) <= 85 for sy in stat_row_ys):
        return True
    if count_boxes:
        for cnt in count_boxes:
            if (
                abs(cnt.bounds.cx - node.bounds.cx) <= 140
                and node.bounds.y1 - 90 <= cnt.bounds.y2 <= node.bounds.y2 + 20
            ):
                return True
    return False


def _is_already_followed(root: UiNode, cutoff_y: int) -> bool:
    # 1. Explicit follow button resource IDs
    for n in find_by_resource_id(root, _FOLLOW_BUTTON_IDS):
        lbl = n.combined_label.lower()
        if 120 < n.bounds.cy < cutoff_y and any(done in lbl for done in _FOLLOWED_STATES):
            return True

    # 2. Exact followed-state button text, excluding profile stats ("637 đang theo dõi", etc.)
    stat_row_ys = _collect_stat_row_ys(root)
    count_boxes = _collect_count_boxes(root)
    nodes = find_by_text(root, _FOLLOWED_STATES, exact=True)
    for n in find_by_text(root, ("đang theo", "following"), exact=False):
        lbl = n.label.lower()
        if (lbl.endswith("...") or lbl.endswith("…")) and n not in nodes:
            nodes.append(n)

    stat_floor = max(stat_row_ys) + 40 if stat_row_ys else 0
    for n in nodes:
        if not (120 < n.bounds.cy < cutoff_y):
            continue
        if not n.clickable_target().clickable:
            continue
        if _is_stat_label_node(n, stat_row_ys, count_boxes):
            continue
        if stat_floor and n.bounds.cy <= stat_floor:
            continue
        return True
    return False


def _find_profile_follow_button(
    root: UiNode,
    preferred_ids: tuple[str, ...],
) -> UiNode | None:
    _, h = screen_dimensions(root)
    cutoff_y = _suggestion_cutoff_y(root, h)
    stat_row_ys = _collect_stat_row_ys(root)

    # First check explicit resource IDs if present in the header area
    id_nodes = find_by_resource_id(root, preferred_ids)
    for n in id_nodes:
        lbl = n.combined_label.lower()
        if n.bounds.cy < cutoff_y and any(pat == lbl or pat in lbl for pat in _FOLLOW_TARGETS):
            if not any(done in lbl for done in _FOLLOWED_STATES):
                return n.clickable_target()

    # Fallback: exact text/content-desc matches in the profile header zone
    candidates: list[UiNode] = []
    for n in find_by_text(root, _FOLLOW_TARGETS, exact=True):
        if 120 <= n.bounds.cy < cutoff_y and not _is_stat_label_node(n, stat_row_ys):
            candidates.append(n.clickable_target())

    if not candidates:
        return None
    # Topmost button in profile header (never suggestion cards below)
    candidates.sort(key=lambda n: (n.bounds.cy, n.bounds.cx))
    return candidates[0]


def probe_instagram(root: UiNode | None, action: TaskAction) -> SocialActionProbe:
    if root is None:
        return SocialActionProbe(ready=False)
    unavail = _check_unavailable(root)
    if unavail:
        return SocialActionProbe(ready=True, unavailable_reason=unavail)

    _, h = screen_dimensions(root)
    cutoff_y = _suggestion_cutoff_y(root, h)

    if action == TaskAction.LIKE:
        like_nodes = find_by_resource_id(root, ("row_feed_button_like",))
        for n in like_nodes:
            if n.selected or "đã thích" in n.combined_label.lower() or "liked" in n.combined_label.lower():
                return SocialActionProbe(ready=True, already_done=True)
            return SocialActionProbe(ready=True, action_node=n.clickable_target())
        exact_likes = find_by_text(root, ("thích", "like"), exact=True)
        if exact_likes:
            target = exact_likes[0].clickable_target()
            if target.selected:
                return SocialActionProbe(ready=True, already_done=True)
            return SocialActionProbe(ready=True, action_node=target)
        return SocialActionProbe(ready=False)

    # Follow task
    if _is_already_followed(root, cutoff_y):
        return SocialActionProbe(ready=True, already_done=True)

    follow_btn = _find_profile_follow_button(
        root,
        ("profile_header_follow_button", "button_follow", "follow_button"),
    )
    if follow_btn is not None:
        return SocialActionProbe(ready=True, action_node=follow_btn)

    return SocialActionProbe(ready=False)


def probe_tiktok(root: UiNode | None, action: TaskAction) -> SocialActionProbe:
    if root is None:
        return SocialActionProbe(ready=False)
    unavail = _check_unavailable(root)
    if unavail:
        return SocialActionProbe(ready=True, unavailable_reason=unavail)

    _, h = screen_dimensions(root)
    cutoff_y = _suggestion_cutoff_y(root, h)

    if action == TaskAction.LIKE:
        like_nodes = find_by_text(root, ("thích", "like"), exact=False)
        for n in like_nodes:
            if n.selected:
                return SocialActionProbe(ready=True, already_done=True)
            if "like" in n.combined_label.lower() or "thích" in n.combined_label.lower():
                return SocialActionProbe(ready=True, action_node=n.clickable_target())
        return SocialActionProbe(ready=False)

    if _is_already_followed(root, cutoff_y):
        return SocialActionProbe(ready=True, already_done=True)

    follow_btn = _find_profile_follow_button(
        root,
        ("follow_btn", "profile_follow", "btn_follow"),
    )
    if follow_btn is not None:
        return SocialActionProbe(ready=True, action_node=follow_btn)
    return SocialActionProbe(ready=False)


def probe_youtube(root: UiNode | None, action: TaskAction) -> SocialActionProbe:
    if root is None:
        return SocialActionProbe(ready=False)
    unavail = _check_unavailable(root)
    if unavail:
        return SocialActionProbe(ready=True, unavailable_reason=unavail)

    if action == TaskAction.LIKE:
        like_nodes = find_by_resource_id(root, ("like_button",))
        for n in like_nodes:
            if n.selected or "đã thích" in n.combined_label.lower() or "liked" in n.combined_label.lower():
                return SocialActionProbe(ready=True, already_done=True)
            return SocialActionProbe(ready=True, action_node=n.clickable_target())
        return SocialActionProbe(ready=False)

    done_nodes = find_by_text(root, ("đã đăng ký", "subscribed"), exact=False)
    if done_nodes:
        return SocialActionProbe(ready=True, already_done=True)

    sub_nodes = find_by_text(root, ("đăng ký", "subscribe"), exact=True)
    if sub_nodes:
        return SocialActionProbe(ready=True, action_node=sub_nodes[0].clickable_target())

    sub_id_nodes = find_by_resource_id(root, ("subscribe_button",))
    for n in sub_id_nodes:
        lbl = n.combined_label.lower()
        if "đã đăng ký" in lbl or "subscribed" in lbl:
            return SocialActionProbe(ready=True, already_done=True)
        return SocialActionProbe(ready=True, action_node=n.clickable_target())

    return SocialActionProbe(ready=False)


def probe_social_screen(
    platform: Platform, root: UiNode | None, action: TaskAction
) -> SocialActionProbe:
    if platform == Platform.INSTAGRAM:
        return probe_instagram(root, action)
    if platform == Platform.TIKTOK:
        return probe_tiktok(root, action)
    if platform == Platform.YOUTUBE:
        return probe_youtube(root, action)
    return SocialActionProbe(ready=False)


def find_picker_latest_image(root: UiNode | None) -> tuple[UiNode | None, UiNode | None]:
    """Find (thumbnail_node, confirm_button_node) inside Android Photo Picker / DocumentsUI."""
    if root is None:
        return (None, None)
    w, h = screen_dimensions(root)
    # 1. Explicit filename match if DocumentsUI shows AutoTaskPro screenshot
    file_hits = find_by_text(root, ("autotask_",), exact=False)
    if file_hits:
        return (file_hits[0].clickable_target(), None)

    # 2. Grid thumbnail inside MediaProvider Photo Picker (middle area, large square/rect)
    thumbs = find_nodes(
        root,
        lambda n: (
            n.bounds.is_valid
            and n.clickable
            and n.bounds.y1 >= int(h * 0.16)
            and n.bounds.y2 <= int(h * 0.88)
            and n.bounds.width >= int(w * 0.18)
            and n.bounds.height >= int(h * 0.08)
            and (
                "thumbnail" in n.resource_id.lower()
                or "icon_thumb" in n.resource_id.lower()
                or "photo" in n.content_desc.lower()
                or "ảnh" in n.content_desc.lower()
                or n.class_name.endswith("ImageView")
                or n.class_name.endswith("FrameLayout")
            )
        ),
    )
    thumbs.sort(key=lambda n: (n.bounds.y1, n.bounds.x1))
    thumb_node = thumbs[0] if thumbs else None

    confirm_btns = find_by_text(root, ("thêm", "xong", "chọn", "add", "done", "select"), exact=True)
    confirm_btns = [b.clickable_target() for b in confirm_btns if b.bounds.cy > int(h * 0.7)]
    confirm_node = confirm_btns[0] if confirm_btns else None
    return (thumb_node, confirm_node)
