"""UI recognition and state extraction for pr.social/tasks inside Android browsers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from .models import Platform, TaskAction, TaskItem
from .ui_parser import UiNode, find_by_resource_id, find_by_text, screen_dimensions

_REWARD_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)")
_HANDLE_RE = re.compile(r"@[A-Za-z0-9_.]+")
_SLOTS_RE = re.compile(r"(?:còn|left|remaining)[:\s]*([\d,]+)", re.IGNORECASE)
_FULL_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.)?(?:instagram\.com|tiktok\.com|youtube\.com|youtu\.be)/[^\s\]\"'<>]+",
    re.IGNORECASE,
)
_LINK_HINT_RE = re.compile(
    r"(?:https?://\S*(?:instagram|tiktok|youtube|youtu\.be)"
    r"|(?:www\.|m\.)(?:instagram|tiktok|youtube)"
    r"|(?:instagram\.com|tiktok\.com|youtube\.com|youtu\.be)"
    r"|(?:instagram|tiktok|youtube)(?:\.{2,}|…))",
    re.IGNORECASE,
)
_TASK_HEADER_PATTERNS = (
    "theo dõi trên",
    "thích trên",
    "đăng ký trên",
    "follow on",
    "like on",
    "subscribe on",
)


class PrSocialScreenType(str, Enum):
    NOT_PR_SOCIAL = "NOT_PR_SOCIAL"
    OPAQUE_WEBVIEW = "OPAQUE_WEBVIEW"
    LOGIN_OR_CAPTCHA = "LOGIN_OR_CAPTCHA"
    TASK_LIST = "TASK_LIST"
    TASK_MODAL_START = "TASK_MODAL_START"
    TASK_STARTED_WAIT = "TASK_STARTED_WAIT"
    TASK_CHECKING = "TASK_CHECKING"
    TASK_SUCCESS_NEXT = "TASK_SUCCESS_NEXT"


@dataclass
class PrSocialScreen:
    screen_type: PrSocialScreenType
    url_bar_text: str = ""
    current_task: TaskItem | None = None
    top_card_node: UiNode | None = None
    top_card_task: TaskItem | None = None
    start_button: UiNode | None = None
    verify_button: UiNode | None = None
    next_button: UiNode | None = None
    upload_button: UiNode | None = None
    cancel_button: UiNode | None = None
    close_button: UiNode | None = None
    profile_link_node: UiNode | None = None
    extracted_url: str = ""
    error_text: str = ""


def _parse_platform(text: str) -> Platform | None:
    low = text.lower()
    if "instagram" in low:
        return Platform.INSTAGRAM
    if "tiktok" in low:
        return Platform.TIKTOK
    if "youtube" in low:
        return Platform.YOUTUBE
    return None


def _parse_action(text: str) -> TaskAction:
    low = text.lower()
    if "theo dõi" in low or "follow" in low:
        return TaskAction.FOLLOW
    if "đăng ký" in low or "subscribe" in low:
        return TaskAction.SUBSCRIBE
    if "thích" in low or "like" in low or "tim" in low:
        return TaskAction.LIKE
    return TaskAction.UNKNOWN


def _parse_reward(text: str) -> float:
    m = _REWARD_RE.search(text)
    if not m:
        return 0.0
    try:
        return float(m.group(1))
    except ValueError:
        return 0.0


def _parse_handle(text: str) -> str:
    m = _HANDLE_RE.search(text)
    return m.group(0) if m else ""


def _extract_url(texts: list[str]) -> str:
    for txt in texts:
        m = _FULL_URL_RE.search(txt)
        if m:
            raw = m.group(0)
            if raw.endswith("...") or raw.endswith("…"):
                continue
            url = raw.rstrip(".,)")
            if not url.lower().startswith("http"):
                url = "https://" + url
            return url
    return ""


def _get_url_bar_text(root: UiNode) -> str:
    url_nodes = find_by_resource_id(
        root, ("url_bar", "address_bar", "location_bar", "omnibox")
    )
    for n in url_nodes:
        if n.text:
            return n.text
    return ""


def _all_page_texts(root: UiNode) -> list[str]:
    out: list[str] = []
    for n in root.walk():
        if n.text:
            out.append(n.text)
        if n.content_desc and n.content_desc != n.text:
            out.append(n.content_desc)
    return out


def _is_captcha_or_login(url_text: str, joined_low: str) -> bool:
    if "/login" in url_text.lower() or "signin" in url_text.lower():
        return True
    markers = (
        "verify you are human",
        "challenges.cloudflare.com",
        "xác minh bạn là con người",
        "sign in to pr.social",
        "đăng nhập vào pr.social",
        "continue with google",
        "tiếp tục với google",
        "enter verification code",
    )
    return any(m in joined_low for m in markers)


def _is_pr_social_context(url_text: str, joined_low: str) -> bool:
    url_low = url_text.lower()
    if "pr.social" in url_low:
        if any(
            bad in url_low
            for bad in ("/my-tasks", "/dashboard", "/wallet", "/more", "/referrals", "/settings")
        ):
            return False
        return True
    markers = (
        "pr.social",
        "nhiệm vụ",
        "tất cả mạng xã hội",
        "kiểm tra lượt theo dõi của tôi",
        "nhiệm vụ tiếp theo",
        "mở trang cá nhân và theo dõi",
    )
    return any(m in joined_low for m in markers)


def _has_visible_web_content(joined_low: str, url_text: str) -> bool:
    stripped = joined_low.replace(url_text.lower(), "") if url_text else joined_low
    markers = (
        "nhiệm vụ",
        "theo dõi",
        "thích trên",
        "đăng ký",
        "follow",
        "like on",
        "subscribe",
        "bắt đầu",
        "kiểm tra",
        "tiếp theo",
        "phần thưởng",
        "tất cả mạng xã hội",
        "mở trang cá nhân",
        "đang làm",
        "đang duyệt",
    )
    return any(m in stripped for m in markers)


def _find_best_button(root: UiNode, patterns: tuple[str, ...]) -> UiNode | None:
    matches = find_by_text(root, patterns, exact=False)
    if not matches:
        return None
    # Prefer nodes near the bottom half (modal buttons) and clickable
    matches.sort(key=lambda n: (not n.clickable_target().clickable, -n.bounds.cy))
    return matches[0].clickable_target()


def _find_start_button(root: UiNode) -> UiNode | None:
    # Prefer "Bắt đầu · $0.0029" over prose like "Liên kết sẽ mở sau khi bạn bắt đầu."
    btn = _find_best_button(root, ("bắt đầu ·", "start ·"))
    if btn is not None:
        return btn
    _, h = screen_dimensions(root)
    exact_starts = [
        n
        for n in find_by_text(root, ("bắt đầu", "start"), exact=True)
        if n.bounds.cy > int(h * 0.55)
    ]
    if exact_starts:
        exact_starts.sort(key=lambda n: (not n.clickable_target().clickable, -n.bounds.cy))
        return exact_starts[0].clickable_target()
    return None


def _find_modal_container(root: UiNode, anchor: UiNode | None) -> UiNode | None:
    if anchor is None:
        return None
    _, h = screen_dimensions(root)
    cur = anchor.parent
    while cur is not None and cur is not root:
        if cur.bounds.is_valid and cur.bounds.height <= int(h * 0.85):
            txt = " ".join(cur.subtree_texts()).lower()
            if "pr nhiệm vụ" in txt or "còn 20 mạng xã hội" in txt:
                break
            if any(pat in txt for pat in _TASK_HEADER_PATTERNS):
                return cur
        cur = cur.parent
    return None


def _find_close_button(root: UiNode, anchor: UiNode | None) -> UiNode | None:
    w, h = screen_dimensions(root)
    modal_box = _find_modal_container(root, anchor)
    scope = modal_box if modal_box is not None else root
    candidates = find_by_text(scope, ("×", "✕", "close", "đóng"), exact=True)
    top_right = [
        n.clickable_target()
        for n in candidates
        if n.bounds.cx >= int(w * 0.72) and int(h * 0.20) <= n.bounds.cy <= int(h * 0.70)
    ]
    if top_right:
        top_right.sort(key=lambda n: n.bounds.cy)
        return top_right[0]
    return None


def _find_profile_link_node(
    root: UiNode, verify_btn: UiNode | None, modal_scope: UiNode | None = None
) -> UiNode | None:
    w, h = screen_dimensions(root)
    scope = modal_scope if modal_scope is not None else root
    max_y = verify_btn.bounds.y1 if verify_btn is not None else int(h * 0.86)

    def _is_far_right_copy_icon(node: UiNode) -> bool:
        return node.bounds.x1 > int(w * 0.78) and node.bounds.width < int(w * 0.22)

    # 1. Explicit link/domain text (supports truncated labels like "www.instagram....")
    hint_nodes: list[UiNode] = []
    for n in scope.walk():
        if not n.bounds.is_valid:
            continue
        lbl = n.combined_label
        if not lbl or "pr.social" in lbl.lower():
            continue
        if _LINK_HINT_RE.search(lbl) and not _is_far_right_copy_icon(n):
            if int(h * 0.25) <= n.bounds.cy < max_y:
                hint_nodes.append(n)

    if hint_nodes:
        hint_nodes.sort(
            key=lambda n: (
                not n.clickable_target().clickable,
                n.bounds.cy < int(h * 0.35),
                n.bounds.cy,
            )
        )
        return hint_nodes[0].clickable_target()

    # 2. Fallback: clickable link box directly beneath "Mở trang cá nhân và theo dõi"
    step_headers = find_by_text(
        scope, ("mở trang cá nhân", "open profile"), exact=False
    )
    if step_headers:
        step_headers.sort(key=lambda n: -n.bounds.cy)
        step_node = step_headers[0]
        confirm_headers = find_by_text(
            scope, ("xác nhận lượt", "confirm follow", "kiểm tra"), exact=False
        )
        upper_bound = max_y - 40
        for ch in confirm_headers:
            if ch.bounds.y1 > step_node.bounds.y2 and ch.bounds.y1 < upper_bound:
                upper_bound = ch.bounds.y1
        excluded = (
            "mở trang cá nhân",
            "xác nhận",
            "kiểm tra",
            "hủy nhiệm vụ",
            "liên kết không hoạt động",
            "không cần ảnh",
        )
        box_candidates: list[UiNode] = []
        for n in scope.walk():
            if not n.bounds.is_valid or not n.clickable:
                continue
            if n.bounds.cy <= step_node.bounds.y2 or n.bounds.cy >= upper_bound:
                continue
            if _is_far_right_copy_icon(n) or n.bounds.height > int(h * 0.16):
                continue
            txt = " ".join(n.subtree_texts()).lower()
            if any(ex in txt for ex in excluded):
                continue
            box_candidates.append(n)
        if box_candidates:
            box_candidates.sort(key=lambda n: (n.bounds.cy, -n.bounds.width))
            return box_candidates[0]

    return None


def _parse_modal_task(
    root: UiNode, all_texts: list[str], anchor: UiNode | None = None
) -> TaskItem | None:
    _, h = screen_dimensions(root)
    modal_container = _find_modal_container(root, anchor)
    scope_root = modal_container if modal_container is not None else root
    scope_texts = scope_root.subtree_texts() if modal_container is not None else all_texts
    joined = "\n".join(scope_texts)

    # Look specifically for modal header lines like "Theo dõi trên Instagram"
    header_nodes = find_by_text(scope_root, _TASK_HEADER_PATTERNS)
    if modal_container is None and anchor is not None:
        above_anchor = [n for n in header_nodes if n.bounds.cy <= anchor.bounds.cy + 40]
        candidates = above_anchor or header_nodes
    else:
        modal_headers = [n for n in header_nodes if n.bounds.cy >= int(h * 0.25)]
        candidates = modal_headers or header_nodes

    platform = None
    action = TaskAction.UNKNOWN
    title = ""
    chosen_header: UiNode | None = None
    if candidates:
        # Pick header closest above anchor (lowest cy in candidates)
        candidates.sort(key=lambda n: n.bounds.cy, reverse=True)
        for cand in candidates:
            txt = cand.combined_label
            p = _parse_platform(txt)
            if p is not None:
                platform = p
                action = _parse_action(txt)
                title = txt
                chosen_header = cand
                break
    if platform is None:
        platform = _parse_platform(joined)
        action = _parse_action(joined)
    if platform is None:
        return None

    if modal_container is not None:
        modal_texts = scope_texts
    elif chosen_header is not None:
        top_y = chosen_header.bounds.y1 - 20
        bot_y = anchor.bounds.y2 + 60 if anchor is not None else h
        modal_texts = [
            n.label
            for n in root.walk()
            if n.label and top_y <= n.bounds.cy <= bot_y
        ]
    else:
        modal_texts = [
            n.label
            for n in root.walk()
            if n.label and n.bounds.cy >= int(h * 0.35)
        ]

    modal_joined = "\n".join(modal_texts) if modal_texts else joined
    handle = _parse_handle(modal_joined) or _parse_handle(joined)
    reward = _parse_reward(modal_joined) or _parse_reward(joined)
    low_modal = modal_joined.lower()
    has_ss_phrase = (
        "ảnh chụp màn hình" in low_modal
        or "chụp ảnh màn hình" in low_modal
        or "add screenshot" in low_modal
    )
    no_ss_phrase = (
        "không cần ảnh chụp màn hình" in low_modal
        or "không cần chụp ảnh" in low_modal
        or "không cần ảnh" in low_modal
        or "no screenshot" in low_modal
    )
    requires_ss = has_ss_phrase and not no_ss_phrase
    url = _extract_url(modal_texts or scope_texts)
    return TaskItem(
        platform=platform,
        action=action,
        handle=handle,
        reward_usd=reward,
        title=title or f"{action.vi_label} trên {platform.display_name}",
        target_url=url,
        requires_screenshot=requires_ss,
    )


def find_top_task_card(
    root: UiNode, enabled_platforms: set[Platform]
) -> tuple[UiNode, TaskItem] | None:
    """Find the topmost visible task card in pr.social/tasks matching enabled platforms."""
    if not enabled_platforms:
        return None
    _, h = screen_dimensions(root)
    header_nodes = find_by_text(root, _TASK_HEADER_PATTERNS)
    candidates: list[tuple[int, UiNode, TaskItem]] = []
    seen_bounds: set[tuple[int, int, int, int]] = set()
    for node in header_nodes:
        # Exclude top Chrome bar / filter area
        if node.bounds.cy < int(h * 0.22):
            continue
        plat = _parse_platform(node.combined_label)
        if plat is None or plat not in enabled_platforms:
            continue
        action = _parse_action(node.combined_label)
        if action == TaskAction.LIKE:
            continue
        target = node.clickable_target()
        # Walk up up to 3 levels if needed to grab the enclosing card with handle & reward
        card = target
        for _ in range(3):
            texts = card.subtree_texts()
            joined = " ".join(texts)
            if _REWARD_RE.search(joined) and _HANDLE_RE.search(joined):
                break
            if (
                card.parent is not None
                and card.parent.bounds.height < int(h * 0.45)
                and len(find_by_text(card.parent, _TASK_HEADER_PATTERNS)) <= 1
            ):
                card = card.parent
            else:
                break

        bkey = (target.bounds.x1, target.bounds.y1, target.bounds.x2, target.bounds.y2)
        if bkey in seen_bounds:
            continue
        seen_bounds.add(bkey)

        card_text = " ".join(card.subtree_texts())
        slots_m = _SLOTS_RE.search(card_text)
        slots = int(slots_m.group(1).replace(",", "")) if slots_m else None
        item = TaskItem(
            platform=plat,
            action=action,
            handle=_parse_handle(card_text),
            reward_usd=_parse_reward(card_text),
            slots_left=slots,
            title=node.label,
        )
        candidates.append((target.bounds.cy, target, item))

    if not candidates:
        return None
    candidates.sort(key=lambda entry: entry[0])
    _, best_node, best_item = candidates[0]
    return (best_node, best_item)


def analyze_pr_social_screen(
    root: UiNode | None,
    enabled_platforms: set[Platform] | None = None,
) -> PrSocialScreen:
    """Analyze an Android UI tree from a browser showing pr.social."""
    if root is None:
        return PrSocialScreen(PrSocialScreenType.NOT_PR_SOCIAL)

    url_text = _get_url_bar_text(root)
    all_texts = _all_page_texts(root)
    joined = "\n".join(all_texts)
    joined_low = joined.lower()

    if not _is_pr_social_context(url_text, joined_low):
        return PrSocialScreen(PrSocialScreenType.NOT_PR_SOCIAL, url_bar_text=url_text)

    if _is_captcha_or_login(url_text, joined_low):
        return PrSocialScreen(PrSocialScreenType.LOGIN_OR_CAPTCHA, url_bar_text=url_text)

    # 1. Success / Next task state
    next_btn = _find_best_button(root, ("nhiệm vụ tiếp theo", "next task"))
    if next_btn is not None:
        return PrSocialScreen(
            screen_type=PrSocialScreenType.TASK_SUCCESS_NEXT,
            url_bar_text=url_text,
            current_task=_parse_modal_task(root, all_texts, anchor=next_btn),
            next_button=next_btn,
            close_button=_find_close_button(root, next_btn),
        )

    # 2. Checking in progress
    checking_nodes = find_by_text(root, ("đang kiểm tra", "checking..."))
    if checking_nodes:
        anchor = checking_nodes[0]
        return PrSocialScreen(
            screen_type=PrSocialScreenType.TASK_CHECKING,
            url_bar_text=url_text,
            current_task=_parse_modal_task(root, all_texts, anchor=anchor),
            close_button=_find_close_button(root, anchor),
        )

    # 3. Started task waiting for verification (or screenshot upload)
    verify_btn = _find_best_button(
        root,
        (
            "kiểm tra lượt theo dõi của tôi",
            "kiểm tra lượt thích của tôi",
            "kiểm tra nhiệm vụ",
            "check my follow",
            "verify task",
            "gửi để kiểm tra",
            "submit for review",
        ),
    )
    started_banner = find_by_text(
        root, ("đã bắt đầu nhiệm vụ", "task started", "liên kết không hoạt động")
    ) or find_by_text(root, ("đang làm",), exact=True)
    upload_btn = _find_best_button(
        root, ("thêm ảnh chụp màn hình", "add screenshot", "chọn ảnh", "upload screenshot")
    )
    cancel_btn = _find_best_button(
        root, ("hủy nhiệm vụ", "cancel task")
    )

    if verify_btn is not None or started_banner:
        anchor = verify_btn or (started_banner[0] if started_banner else None)
        modal_scope = _find_modal_container(root, anchor)
        profile_link_node = _find_profile_link_node(root, verify_btn, modal_scope=modal_scope)
        scope_texts = modal_scope.subtree_texts() if modal_scope is not None else all_texts
        extracted_url = _extract_url(scope_texts) or _extract_url(all_texts)

        err = ""
        for err_pat in ("không tìm thấy", "chưa theo dõi", "thất bại", "not found", "failed"):
            if err_pat in joined_low:
                err = err_pat
                break
        return PrSocialScreen(
            screen_type=PrSocialScreenType.TASK_STARTED_WAIT,
            url_bar_text=url_text,
            current_task=_parse_modal_task(root, all_texts, anchor=anchor),
            verify_button=verify_btn,
            upload_button=upload_btn,
            cancel_button=cancel_btn,
            close_button=_find_close_button(root, anchor),
            profile_link_node=profile_link_node,
            extracted_url=extracted_url,
            error_text=err,
        )

    # 4. Modal open at "Bắt đầu" button
    start_btn = _find_start_button(root)
    if start_btn is not None:
        return PrSocialScreen(
            screen_type=PrSocialScreenType.TASK_MODAL_START,
            url_bar_text=url_text,
            current_task=_parse_modal_task(root, all_texts, anchor=start_btn),
            start_button=start_btn,
            close_button=_find_close_button(root, start_btn),
        )

    # 5. Task list view (or opaque Chrome WebView showing only url_bar)
    plats = enabled_platforms if enabled_platforms is not None else set(Platform)
    top_pick = find_top_task_card(root, plats)
    if top_pick is None and not _has_visible_web_content(joined_low, url_text):
        return PrSocialScreen(
            screen_type=PrSocialScreenType.OPAQUE_WEBVIEW,
            url_bar_text=url_text,
        )
    return PrSocialScreen(
        screen_type=PrSocialScreenType.TASK_LIST,
        url_bar_text=url_text,
        top_card_node=top_pick[0] if top_pick else None,
        top_card_task=top_pick[1] if top_pick else None,
    )
