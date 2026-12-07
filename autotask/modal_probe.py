"""Lightweight on-demand PNG layout probe for Chrome WebView modal state."""

from __future__ import annotations

import shutil
import struct
import subprocess
import zlib

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _inspect_png(png_bytes: bytes) -> tuple[int, int, int, list[bytes]] | None:
    if not png_bytes or not png_bytes.startswith(_PNG_MAGIC):
        return None
    pos = 8
    width = 0
    height = 0
    color_type = -1
    bit_depth = 0
    idat_chunks: list[bytes] = []
    n = len(png_bytes)
    while pos + 8 <= n:
        length, ctype = struct.unpack(">I4s", png_bytes[pos : pos + 8])
        pos += 8
        if pos + length + 4 > n:
            return None
        data = png_bytes[pos : pos + length]
        pos += length + 4
        if ctype == b"IHDR":
            if len(data) < 13:
                return None
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", data[:13]
            )
            if bit_depth != 8 or comp != 0 or filt != 0 or interlace != 0:
                return None
            if color_type not in (2, 6):
                return None
        elif ctype == b"IDAT":
            idat_chunks.append(data)
        elif ctype == b"IEND":
            break
    if width <= 0 or height <= 0 or not idat_chunks:
        return None
    return (width, height, color_type, idat_chunks)


def _decode_png_ffmpeg(png_bytes: bytes, width: int, height: int) -> bytes | None:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None
    expected = width * height * 3
    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-v",
                "quiet",
                "-i",
                "pipe:0",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            input=png_bytes,
            capture_output=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or len(proc.stdout) != expected:
        return None
    return proc.stdout


def read_png_dimensions(png_bytes: bytes) -> tuple[int, int] | None:
    info = _inspect_png(png_bytes)
    if info is None:
        return None
    return (info[0], info[1])


def parse_png_rgb(
    png_bytes: bytes,
    max_rows: int | None = None,
) -> tuple[int, int, bytes] | None:
    """Decode an 8-bit RGB or RGBA PNG into (width, height, rgb_bytes)."""
    info = _inspect_png(png_bytes)
    if info is None:
        return None
    width, height, color_type, idat_chunks = info
    rows_needed = height if max_rows is None else max(1, min(height, max_rows))

    if width * height > 200_000:
        fast_rgb = _decode_png_ffmpeg(png_bytes, width, height)
        if fast_rgb is not None:
            return (width, height, fast_rgb)

    bpp = 3 if color_type == 2 else 4
    stride = width * bpp
    try:
        raw = zlib.decompress(b"".join(idat_chunks))
    except zlib.error:
        return None
    if len(raw) < height * (stride + 1):
        return None

    prev = bytearray(stride)
    out = bytearray(width * rows_needed * 3)
    in_pos = 0
    out_pos = 0
    for _ in range(rows_needed):
        ftype = raw[in_pos]
        in_pos += 1
        row = bytearray(raw[in_pos : in_pos + stride])
        in_pos += stride
        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + _paeth(left, up, up_left)) & 0xFF
        elif ftype != 0:
            return None

        row_end = out_pos + width * 3
        if bpp == 3:
            out[out_pos:row_end] = row
        else:
            out[out_pos:row_end:3] = row[0::4]
            out[out_pos + 1 : row_end : 3] = row[1::4]
            out[out_pos + 2 : row_end : 3] = row[2::4]
        out_pos = row_end
        prev = row
    return (width, height, bytes(out))


def _find_contiguous_chunks(rows: list[int], max_gap: int = 6) -> list[list[int]]:
    chunks: list[list[int]] = []
    for y in rows:
        if not chunks or y - chunks[-1][1] > max_gap:
            chunks.append([y, y])
        else:
            chunks[-1][1] = y
    return chunks


def _has_dimmed_modal_backdrop(rgb: bytes, w: int, h: int) -> tuple[bool, bool]:
    """Return (is_dimmed_modal, is_light_theme) sampled from header backdrop corners."""
    light_hits = 0
    dark_hits = 0
    for yf in (0.14, 0.17, 0.20):
        y = int(h * yf)
        row = y * w * 3
        for xf in (0.06, 0.94):
            idx = row + int(w * xf) * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if 110 <= r <= 158 and 110 <= g <= 158 and 110 <= b <= 158 and (max(r, g, b) - min(r, g, b)) <= 14:
                light_hits += 1
            elif 4 <= r <= 16 and 6 <= g <= 20 and 8 <= b <= 22:
                dark_hits += 1
    if light_hits >= 3:
        return (True, True)
    if dark_hits >= 3:
        return (True, False)
    return (False, False)


def _find_link_box_cy(rgb: bytes, w: int, h: int) -> int | None:
    """Locate center Y of the 'www.instagram....' link box (dark or light theme)."""
    y_start = int(h * 0.46)
    y_end = int(h * 0.67)
    x_samples = [int(w * f) for f in (0.48, 0.74, 0.78)]
    dark_hits: list[int] = []
    outer_light_ys: list[int] = []
    inner_light_ys: list[int] = []

    for y in range(y_start, y_end, 2):
        row = y * w * 3
        d_cnt = 0
        og_cnt = 0
        iw_cnt = 0
        for x in x_samples:
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if 11 <= r <= 20 and 14 <= g <= 23 and 17 <= b <= 27:
                d_cnt += 1
            if 240 <= r <= 250 and 242 <= g <= 251 and 243 <= b <= 253 and max(r, g, b) <= 251:
                og_cnt += 1
            elif r >= 252 and g >= 252 and b >= 252:
                iw_cnt += 1
        if d_cnt >= 2 and y >= int(h * 0.56):
            dark_hits.append(y)
        if og_cnt >= 2:
            outer_light_ys.append(y)
        elif iw_cnt >= 2:
            inner_light_ys.append(y)

    min_h = max(14, int(h * 0.030))
    max_h = max(90, int(h * 0.095))
    if dark_hits:
        target_y = h * 0.612
        best_cy: int | None = None
        best_dist = float("inf")
        for y0, y1 in _find_contiguous_chunks(dark_hits):
            if min_h <= (y1 - y0) <= max_h:
                cy = (y0 + y1) // 2
                dist = abs(cy - target_y)
                if dist < best_dist:
                    best_dist = dist
                    best_cy = cy
        if best_cy is not None:
            return best_cy

    # Light theme: white link pill sandwiched inside light-gray outer card rows
    if len(outer_light_ys) >= 4 and inner_light_ys:
        above_pad = max(30, int(h * 0.095))
        below_pad = max(14, int(h * 0.045))
        for y0, y1 in _find_contiguous_chunks(inner_light_ys):
            if min_h <= (y1 - y0) <= max_h:
                has_above = sum(1 for gy in outer_light_ys if (y0 - above_pad) <= gy < y0) >= 3
                has_below = sum(1 for gy in outer_light_ys if y1 < gy <= (y1 + below_pad)) >= 2
                if has_above and has_below:
                    return (y0 + y1) // 2
    return None


def _has_no_slots_banner(rgb: bytes, w: int, h: int) -> bool:
    """Detect the 'Đã hết chỗ' amber/cream alert box directly above the bottom CTA button."""
    y_start = int(h * 0.76)
    y_end = int(h * 0.895)
    x_left = int(w * 0.14)
    x_right = int(w * 0.86)
    x_step = max(2, w // 120)
    y_step = max(2, h // 400)
    sample_cols = max(1, (x_right - x_left) // x_step)
    min_hits = max(8, int(sample_cols * 0.55))

    banner_rows = 0
    for y in range(y_start, y_end, y_step):
        row = y * w * 3
        hits = 0
        for x in range(x_left, x_right, x_step):
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            is_light_amber = r >= 242 and 228 <= g <= 249 and 195 <= b <= 228 and (r - b) >= 20
            is_dark_amber = 28 <= r <= 75 and 20 <= g <= 58 and b <= 32 and (r - b) >= 10
            if is_light_amber or is_dark_amber:
                hits += 1
        if hits >= min_hits:
            banner_rows += 1
            if banner_rows >= 4:
                return True
    return False


def probe_modal_layout(png_bytes: bytes) -> tuple[str, int | None]:
    """Classify Chrome pr.social screen into (layout, link_box_or_btn_cy_px).

    layout is one of:
    'UNKNOWN', 'TASK_LIST', 'MODAL_COUNTDOWN', 'MODAL_START', 'MODAL_NO_SLOTS', 'MODAL_ACTION'.
    """
    info = _inspect_png(png_bytes)
    if info is None:
        return ("UNKNOWN", None)
    w0, h0, _, _ = info
    if w0 < 200 or h0 < 400:
        return ("UNKNOWN", None)
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.99) + 1))
    if decoded is None:
        return ("UNKNOWN", None)
    w, h, rgb = decoded

    start_threshold = 0.905 if (h / w) < 1.95 else 0.875
    is_dimmed, is_light_theme = _has_dimmed_modal_backdrop(rgb, w, h)

    # Check bottom CTA area (72%..98.5% height) for orange CTA button or disabled pill
    y_start = int(h * 0.72)
    y_end = min(h, int(h * 0.985))
    x_left = int(w * 0.14)
    x_right = int(w * 0.86)
    x_step = max(2, w // 120)
    y_step = max(2, h // 400)
    sample_cols = max(1, (x_right - x_left) // x_step)

    seam_xs = [int(w * f) for f in (0.48, 0.49, 0.50, 0.51, 0.52)]
    orange_ys: list[int] = []
    gray_btn_ys: list[int] = []
    split_gap_ys: list[int] = []
    countdown_y_min = int(h * (start_threshold - 0.015))

    for y in range(y_start, y_end, y_step):
        row = y * w * 3
        orange_hits = 0
        gray_hits = 0
        light_gray_hits = 0
        for x in range(x_left, x_right, x_step):
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if r > 200 and 50 < g < 150 and b < 50:
                orange_hits += 1
            elif 22 <= r <= 34 and 25 <= g <= 38 and 31 <= b <= 46:
                gray_hits += 1
            elif is_dimmed and is_light_theme and 214 <= r <= 240 and 218 <= g <= 243 and 222 <= b <= 246:
                light_gray_hits += 1

        if orange_hits >= max(8, int(sample_cols * 0.55)):
            orange_ys.append(y)
        elif y >= countdown_y_min and gray_hits >= max(8, int(sample_cols * 0.55)):
            seam_pixels = [
                (rgb[row + sx * 3], rgb[row + sx * 3 + 1], rgb[row + sx * 3 + 2])
                for sx in seam_xs
            ]
            if all(
                22 <= sr <= 35 and 25 <= sg <= 39 and 31 <= sb <= 47
                for sr, sg, sb in seam_pixels
            ):
                gray_btn_ys.append(y)
            elif any(sr <= 19 and sb <= 30 for sr, _, sb in seam_pixels):
                split_gap_ys.append(y)
        elif (
            is_dimmed
            and is_light_theme
            and y >= countdown_y_min
            and light_gray_hits >= max(8, int(sample_cols * 0.55))
        ):
            seam_pixels = [
                (rgb[row + sx * 3], rgb[row + sx * 3 + 1], rgb[row + sx * 3 + 2])
                for sx in seam_xs
            ]
            if all(
                214 <= sr <= 241 and 218 <= sg <= 244 and 222 <= sb <= 247
                for sr, sg, sb in seam_pixels
            ):
                gray_btn_ys.append(y)
            elif any(sr >= 250 and sg >= 250 and sb >= 250 for sr, sg, sb in seam_pixels):
                split_gap_ys.append(y)

    if orange_ys:
        cy_ratio = ((min(orange_ys) + max(orange_ys)) / 2.0) / h
        if cy_ratio >= start_threshold:
            if _has_no_slots_banner(rgb, w, h):
                btn_cy = (min(orange_ys) + max(orange_ys)) // 2
                return ("MODAL_NO_SLOTS", btn_cy)
            return ("MODAL_START", None)
        return ("MODAL_ACTION", _find_link_box_cy(rgb, w, h))

    # Reject 2-button confirmation popups (e.g. "Giữ nhiệm vụ | Báo lỗi liên kết")
    if len(split_gap_ys) >= 4:
        return ("UNKNOWN", None)

    # Check if bottom has the disabled countdown pill ("Bắt đầu sau X giây")
    if len(gray_btn_ys) >= 4:
        return ("MODAL_COUNTDOWN", None)

    return ("TASK_LIST", None)


def probe_ig_web_screen(png_bytes: bytes) -> tuple[str, tuple[int, int] | None]:
    """Detect Instagram mobile web Follow/Following buttons in a Chrome screenshot.

    Returns ('FOLLOW_BTN', (cx, cy)), ('ALREADY_FOLLOWING', None), or ('UNKNOWN', None).
    """
    info = _inspect_png(png_bytes)
    if info is None:
        return ("UNKNOWN", None)
    w0, h0, _, _ = info
    if w0 < 200 or h0 < 400:
        return ("UNKNOWN", None)
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.94) + 1))
    if decoded is None:
        return ("UNKNOWN", None)
    w, h, rgb = decoded

    y_start = int(h * 0.22)
    y_end = min(h, int(h * 0.90))
    x_step = max(2, w // 120)
    y_step = max(2, h // 400)
    left_xs = list(range(int(w * 0.05), int(w * 0.48), x_step))
    right_xs = list(range(int(w * 0.54), int(w * 0.93), x_step))
    if not left_xs or not right_xs:
        return ("UNKNOWN", None)

    blue_ys: list[int] = []
    gray_pair_ys: list[int] = []
    min_h = max(14, int(h * 0.025))
    max_h = max(110, int(h * 0.11))

    for y in range(y_start, y_end, y_step):
        row = y * w * 3
        blue_hits = 0
        left_gray = 0
        right_gray = 0
        for x in left_xs:
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if b >= 195 and r < 115 and 60 <= g <= 185 and (b - r) >= 85:
                blue_hits += 1
            elif (222 <= r <= 243 and 225 <= g <= 245 and 227 <= b <= 247) or (
                34 <= r <= 68 and 34 <= g <= 68 and 38 <= b <= 74
            ):
                left_gray += 1
        if blue_hits >= max(6, int(len(left_xs) * 0.38)):
            blue_ys.append(y)
            continue
        if left_gray >= max(6, int(len(left_xs) * 0.45)):
            for x in right_xs:
                idx = row + x * 3
                r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
                if (222 <= r <= 243 and 225 <= g <= 245 and 227 <= b <= 247) or (
                    34 <= r <= 68 and 34 <= g <= 68 and 38 <= b <= 74
                ):
                    right_gray += 1
            if right_gray >= max(6, int(len(right_xs) * 0.45)):
                gray_pair_ys.append(y)

    for y0, y1 in _find_contiguous_chunks(blue_ys):
        if min_h <= (y1 - y0) <= max_h:
            cy = (y0 + y1) // 2
            row = cy * w * 3
            xs = [
                x
                for x in range(int(w * 0.03), int(w * 0.96), 2)
                if rgb[row + x * 3 + 2] >= 195
                and rgb[row + x * 3] < 115
                and (rgb[row + x * 3 + 2] - rgb[row + x * 3]) >= 85
            ]
            cx = (min(xs) + max(xs)) // 2 if xs else int(w * 0.275)
            return ("FOLLOW_BTN", (cx, cy))

    for y0, y1 in _find_contiguous_chunks(gray_pair_ys):
        if min_h <= (y1 - y0) <= max_h:
            return ("ALREADY_FOLLOWING", None)

    return ("UNKNOWN", None)
