"""Lightweight on-demand PNG layout probe for Chrome WebView modal state."""

from __future__ import annotations

from collections import OrderedDict
import shutil
import struct
import subprocess
import threading
import zlib

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_DECODE_CACHE_MAX = 6
_PNG_CACHE_LOCK = threading.RLock()
_PNG_DECODE_CACHE: OrderedDict[bytes, dict[str, object]] = OrderedDict()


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


def _store_png_cache(png_bytes: bytes, entry: dict[str, object]) -> None:
    with _PNG_CACHE_LOCK:
        _PNG_DECODE_CACHE[png_bytes] = entry
        _PNG_DECODE_CACHE.move_to_end(png_bytes)
        while len(_PNG_DECODE_CACHE) > _PNG_DECODE_CACHE_MAX:
            _PNG_DECODE_CACHE.popitem(last=False)


def parse_png_rgb(
    png_bytes: bytes,
    max_rows: int | None = None,
) -> tuple[int, int, bytes] | None:
    """Decode an 8-bit RGB or RGBA PNG into (width, height, rgb_bytes)."""
    with _PNG_CACHE_LOCK:
        cached = _PNG_DECODE_CACHE.get(png_bytes)
        if cached is not None:
            _PNG_DECODE_CACHE.move_to_end(png_bytes)
            cw = int(cached["w"])
            ch = int(cached["h"])
            drows = int(cached["drows"])
            target_rows = ch if max_rows is None else max(1, min(ch, max_rows))
            if drows >= target_rows:
                snap = cached.get("snap")
                if isinstance(snap, bytes):
                    return (cw, ch, snap)
            # Shallow copy mutable partial state for lock-free resume below
            state = dict(cached)
        else:
            state = None

    if state is not None and "raw" in state:
        width = int(state["w"])
        height = int(state["h"])
        rows_needed = height if max_rows is None else max(1, min(height, max_rows))
        start_row = int(state["drows"])
        bpp = int(state["bpp"])
        stride = width * bpp
        raw = state["raw"]
        prev = bytearray(state["prev"])  # type: ignore[arg-type]
        out = bytearray(state["out"])  # type: ignore[arg-type]
        in_pos = int(state["in_pos"])
    else:
        info = _inspect_png(png_bytes)
        if info is None:
            return None
        width, height, color_type, idat_chunks = info
        rows_needed = height if max_rows is None else max(1, min(height, max_rows))

        if width * height > 200_000:
            fast_rgb = _decode_png_ffmpeg(png_bytes, width, height)
            if fast_rgb is not None:
                _store_png_cache(
                    png_bytes,
                    {"w": width, "h": height, "drows": height, "snap": fast_rgb},
                )
                return (width, height, fast_rgb)

        bpp = 3 if color_type == 2 else 4
        stride = width * bpp
        try:
            raw = zlib.decompress(b"".join(idat_chunks))
        except zlib.error:
            return None
        if len(raw) < height * (stride + 1):
            return None

        start_row = 0
        prev = bytearray(stride)
        out = bytearray(width * height * 3)
        in_pos = 0

    raw_mv = memoryview(raw)  # type: ignore[arg-type]
    out_pos = start_row * width * 3
    mask7f = mask80 = None
    for _ in range(start_row, rows_needed):
        ftype = raw[in_pos]  # type: ignore[index]
        in_pos += 1
        if ftype == 2 and stride >= 32:
            if mask7f is None:
                mask7f = int.from_bytes(b"\x7f" * stride, "little")
                mask80 = int.from_bytes(b"\x80" * stride, "little")
            a = int.from_bytes(raw_mv[in_pos : in_pos + stride], "little")
            b = int.from_bytes(prev, "little")
            row = bytearray(
                (((a & mask7f) + (b & mask7f)) ^ ((a ^ b) & mask80)).to_bytes(stride, "little")  # type: ignore[operator]
            )
            in_pos += stride
        else:
            row = bytearray(raw_mv[in_pos : in_pos + stride])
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

    snap = bytes(out) if rows_needed >= height else bytes(out[:out_pos])
    if rows_needed >= height:
        _store_png_cache(
            png_bytes,
            {"w": width, "h": height, "drows": height, "snap": snap},
        )
    else:
        _store_png_cache(
            png_bytes,
            {
                "w": width,
                "h": height,
                "drows": rows_needed,
                "snap": snap,
                "out": out,
                "prev": prev,
                "raw": raw,
                "in_pos": in_pos,
                "bpp": bpp,
            },
        )
    return (width, height, snap)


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


# Canonical 8x12 bitmaps for bold digits 0-9 rendered under pr.social platform chips
_DIGIT_TEMPLATES_8X12: dict[str, tuple[str, ...]] = {
    "0": (
        "..###...", ".######.", ".##..##.", "###..###", "###..###", "##...###",
        "###..###", "###..###", "###..###", "###..##.", ".######.", "..####..",
    ),
    "1": (
        "...##...", ".#####..", ".#####..", ".#.###..", "...###..", "...###..",
        "...###..", "...###..", "...###..", "...###..", "########", "########",
    ),
    "2": (
        "..###...", ".######.", "###..###", "##...###", ".....###", ".....##.",
        "....###.", "..####..", ".####...", ".###....", "########", "########",
    ),
    "3": (
        "..####..", ".######.", "###..##.", "###..###", ".....##.", "...###..",
        "...####.", ".....###", "##...###", "###..###", ".######.", "..####..",
    ),
    "4": (
        "....##..", "...###..", "..####..", "..####..", ".##.##..", ".##.##..",
        "###.##..", "##..##..", "########", "########", "....##..", "....##..",
    ),
    "5": (
        ".######.", "#######.", "###.....", "###.....", "#######.", "#######.",
        ".#...###", "......##", "##...###", "###.####", ".######.", "..###...",
    ),
    "6": (
        "...###..", ".######.", ".###.###", "###..###", "###.##..", "#######.",
        "########", "###..###", "###..###", "###..###", ".######.", "..####..",
    ),
    "7": (
        "########", "########", ".....###", ".....##.", "....###.", "....##..",
        "...###..", "...###..", "..###...", "..###...", "..##....", ".###....",
    ),
    "8": (
        "...##...", ".######.", "###..##.", "###..##.", ".##..##.", "..####..",
        ".######.", "###..###", "##...###", "###..###", ".######.", "...##...",
    ),
    "9": (
        "..####..", ".######.", "###..###", "###..###", "###..###", "########",
        ".#######", ".....###", "##...###", "###..###", ".######.", "..####..",
    ),
}


def _split_digit_spans(mat: list[list[int]]) -> list[tuple[int, int]]:
    col_sums = [sum(mat[r][c] for r in range(len(mat))) for c in range(len(mat[0]))]
    raw: list[tuple[int, int]] = []
    in_s: int | None = None
    for c, s in enumerate(col_sums):
        if s > 0 and in_s is None:
            in_s = c
        elif s == 0 and in_s is not None:
            raw.append((in_s, c - 1))
            in_s = None
    if in_s is not None:
        raw.append((in_s, len(col_sums) - 1))

    gh = len(mat)
    spans: list[tuple[int, int]] = []
    for x0, x1 in raw:
        sw = x1 - x0 + 1
        if sw >= max(16, int(gh * 1.08)):
            n_parts = max(2, round(sw / (gh * 0.72)))
            splits = [x0]
            for k in range(1, n_parts):
                target = x0 + int(sw * k / n_parts)
                lo = max(x0 + 4, target - 5)
                hi = min(x1 - 4, target + 5)
                if hi >= lo:
                    splits.append(min(range(lo, hi + 1), key=lambda cx: col_sums[cx]))
            splits.append(x1)
            for idx in range(len(splits) - 1):
                a = splits[idx] + (1 if idx > 0 else 0)
                b = splits[idx + 1] - (1 if idx + 1 < len(splits) - 1 else 0)
                if b >= a:
                    spans.append((a, b))
        else:
            spans.append((x0, x1))
    return spans


# Regular-weight 8x12 bitmaps for header digits rendered in "<N> nhiệm vụ · @..." (single-IG layout)
_THIN_DIGIT_TEMPLATES_8X12: dict[str, tuple[str, ...]] = {
    "0": (
        "..####..", ".##..##.", "##....##", "##....##", "##....##", "##....##",
        "##....##", "##....##", "##....##", "##....##", ".##..##.", "..####..",
    ),
    "1": (
        "...###..", ".#####..", "....##..", "....##..", "....##..", "....##..",
        "....##..", "....##..", "....##..", "....##..", "....##..", "########",
    ),
    "2": (
        ".######.", "##....##", "......##", ".....##.", "....##..", "...##...",
        "..##....", ".##.....", "##......", "##......", "########", "########",
    ),
    "3": (
        ".######.", "##....##", "......##", "......##", "...####.", "...####.",
        "......##", "......##", "......##", "##....##", ".######.", "..####..",
    ),
    "4": (
        "....###.", "...####.", "..##.##.", "..##.##.", ".##..##.", ".##..##.",
        "##...##.", "########", "########", ".....##.", ".....##.", ".....##.",
    ),
    "5": (
        ".#######", ".##.....", ".##.....", ".##.###.", ".#####..", ".....###",
        "......##", "......##", "......##", "##....##", ".######.", "..####..",
    ),
    "6": (
        "..####..", ".##..##.", "##......", "##......", "##.###..", "##...##.",
        "##....##", "##....##", "##....##", ".##..##.", "..####..", "........",
    ),
    "7": (
        "########", "......##", ".....##.", ".....##.", "....##..", "....##..",
        "...##...", "...##...", "..##....", "..##....", ".##.....", ".##.....",
    ),
    "8": (
        "..####..", ".##..##.", "##....##", ".##..##.", "..####..", ".##..##.",
        "##....##", "##....##", "##....##", "##....##", ".##..##.", "..####..",
    ),
    "9": (
        "..####..", ".##..##.", "##....##", "##....##", "##....##", ".######.",
        ".....##.", ".....##.", "##...##.", ".##..##.", "..####..", "........",
    ),
}


def _classify_digit_spans(
    mat: list[list[int]],
    spans: list[tuple[int, int]],
    *,
    min_h: int,
    max_h_diff: int | None = None,
    template_sets: tuple[dict[str, tuple[str, ...]], ...] = (_DIGIT_TEMPLATES_8X12,),
) -> int | None:
    digits: list[str] = []
    heights: list[int] = []
    for sx0, sx1 in spans:
        sub = [row[sx0 : sx1 + 1] for row in mat]
        while sub and sum(sub[0]) == 0:
            sub.pop(0)
        while sub and sum(sub[-1]) == 0:
            sub.pop()
        if not sub or not sub[0]:
            return None
        sh, sw2 = len(sub), len(sub[0])
        if sh < min_h or sw2 < 2:
            return None
        heights.append(sh)
        # Narrow sans-serif '1' fallback
        if sw2 / sh <= 0.36 and (sum(sum(r) for r in sub) / (sh * sw2)) >= 0.55:
            digits.append("1")
            continue

        left_third = max(2, sw2 // 3)
        mid_lo, mid_hi = int(sh * 0.40), max(int(sh * 0.65), int(sh * 0.40) + 1)
        low_lo, low_hi = int(sh * 0.50), max(int(sh * 0.85), int(sh * 0.50) + 1)
        has_lower_left_gap = any(sum(sub[ry][:left_third]) == 0 for ry in range(low_lo, low_hi))
        mid_span = sw2 - 2 * left_third
        has_mid_bar = (
            mid_span >= 2
            and max(sum(sub[ry][left_third : sw2 - left_third]) for ry in range(mid_lo, mid_hi))
            >= max(2, mid_span - 1)
        )

        best_d: str | None = None
        best_score = -1.0
        for templates in template_sets:
            for d, tpl in templates.items():
                if d == "0" and (has_lower_left_gap or has_mid_bar or (len(spans) > 1 and not digits)):
                    continue
                match = 0
                for ty in range(12):
                    sy = min(sh - 1, int((ty + 0.5) * sh / 12))
                    for tx in range(8):
                        sx = min(sw2 - 1, int((tx + 0.5) * sw2 / 8))
                        if sub[sy][sx] == (1 if tpl[ty][tx] == "#" else 0):
                            match += 1
                score = match / 96.0
                if score > best_score:
                    best_score = score
                    best_d = d
        if best_d is None or best_score < 0.72:
            return None
        digits.append(best_d)

    if max_h_diff is not None and heights and (max(heights) - min(heights)) > max_h_diff:
        return None
    return int("".join(digits)) if digits else None


def _probe_single_ig_chip_count(rgb: bytes, w: int, h: int) -> int | None:
    cx = int(w * 0.312)
    hw = max(12, int(w * 0.065))
    x_edge_l = max(0, cx - hw)
    x_edge_r = min(w - 1, cx + hw)
    x_scan_l = max(0, cx - hw + 6)
    x_scan_r = min(w, cx + hw - 5)
    if x_scan_r <= x_scan_l + 6:
        return None

    rows_info: list[tuple[int, int, int, int]] = []
    for y in range(int(h * 0.18), int(h * 0.46)):
        row = y * w * 3
        el = (rgb[row + x_edge_l * 3] + rgb[row + x_edge_l * 3 + 1] + rgb[row + x_edge_l * 3 + 2]) // 3
        er = (rgb[row + x_edge_r * 3] + rgb[row + x_edge_r * 3 + 1] + rgb[row + x_edge_r * 3 + 2]) // 3
        bg = (el + er) // 2
        md = 0
        ms = 0
        for x in range(x_scan_l, x_scan_r):
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            lum = (r + g + b) // 3
            d = abs(lum - bg)
            s = max(r, g, b) - min(r, g, b)
            if d > md:
                md = d
            if s > ms:
                ms = s
        rows_info.append((y, bg, md, ms))

    active = [item for item in rows_info if item[2] > 25]
    chunks: list[list[tuple[int, int, int, int]]] = []
    for item in active:
        if not chunks or item[0] - chunks[-1][-1][0] > 3:
            chunks.append([item])
        else:
            chunks[-1].append(item)

    patch: tuple[int, int, int, int, int, int] | None = None
    for i, c in enumerate(chunks):
        ch_h = c[-1][0] - c[0][0] + 1
        max_sat = max(r[3] for r in c)
        if ch_h >= max(12, int(h * 0.032)) and max_sat >= 70 and i + 1 < len(chunks):
            nc = chunks[i + 1]
            nh = nc[-1][0] - nc[0][0] + 1
            gap = nc[0][0] - c[-1][0]
            if max(7, int(h * 0.008)) <= nh <= max(16, int(h * 0.028)) and gap <= max(10, int(h * 0.025)):
                ya, yb = nc[0][0], nc[-1][0]
                bg_med = sorted(r[1] for r in nc)[len(nc) // 2]
                max_c = max(r[2] for r in nc)
                thresh = max(28, int(max_c * 0.45))
                xa = max(0, cx - hw + 4)
                xb = min(w - 1, cx + hw - 4)
                patch = (ya, yb, xa, xb, bg_med, thresh)
                break
    if patch is None:
        return None

    ya, yb, xa, xb, bg, thresh = patch
    mat = [
        [
            1
            if abs(
                ((rgb[(y * w + x) * 3] + rgb[(y * w + x) * 3 + 1] + rgb[(y * w + x) * 3 + 2]) // 3)
                - bg
            )
            >= thresh
            else 0
            for x in range(xa, xb + 1)
        ]
        for y in range(ya, yb + 1)
    ]
    spans = _split_digit_spans(mat)
    if not spans or len(spans) > 4:
        return None
    return _classify_digit_spans(mat, spans, min_h=max(6, int(h * 0.008)))


def _probe_single_ig_header_count(rgb: bytes, w: int, h: int) -> int | None:
    """Fallback for single-platform IG layout ('Instagram / <N> nhiệm vụ · @...')."""
    xl, xr = int(w * 0.06), int(w * 0.24)
    min_sat_cols = max(12, int(w * 0.02))
    sat_ys: list[int] = []
    max_sat_x = 0
    for y in range(int(h * 0.18), int(h * 0.42)):
        row = y * w * 3
        cnt = 0
        rx = 0
        for x in range(xl, xr):
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if max(r, g, b) - min(r, g, b) >= 65:
                cnt += 1
                if x > rx:
                    rx = x
        if cnt >= min_sat_cols:
            sat_ys.append(y)
            if rx > max_sat_x:
                max_sat_x = rx
    if not sat_ys:
        return None

    y_top, y_bot = sat_ys[0], sat_ys[-1]
    icon_h = y_bot - y_top + 1
    if not (int(h * 0.045) <= icon_h <= int(h * 0.085)):
        return None

    text_x0 = max(max_sat_x + 4, int(w * 0.20))
    bg_x = min(w - 1, int(w * 0.88))

    # Header card title is a single word ("Instagram") unlike modals ("Theo dõi trên Instagram")
    title_cols = 0
    far_title_cols = 0
    title_split_x = min(w - 1, text_x0 + int(w * 0.24))
    title_end_x = min(w - 1, text_x0 + int(w * 0.45))
    title_y_end = y_top + int(icon_h * 0.48)
    for x in range(text_x0, title_end_x):
        hit = False
        for y in range(y_top, title_y_end):
            row = y * w * 3
            bi = row + bg_x * 3
            bg = (rgb[bi] + rgb[bi + 1] + rgb[bi + 2]) // 3
            idx = row + x * 3
            lum = (rgb[idx] + rgb[idx + 1] + rgb[idx + 2]) // 3
            if bg - lum >= 45:
                hit = True
                break
        if hit:
            if x < title_split_x:
                title_cols += 1
            else:
                far_title_cols += 1
    if title_cols < max(40, int(w * 0.055)) or far_title_cols > max(4, int(w * 0.01)):
        return None

    y_scan_lo = y_top + int(icon_h * 0.45)
    y_scan_hi = min(h - 1, y_bot + int(h * 0.015))
    text_x1 = min(int(w * 0.72), text_x0 + int(w * 0.22))
    rows_info: list[tuple[int, int, int]] = []
    for y in range(y_scan_lo, y_scan_hi + 1):
        row = y * w * 3
        bi = row + bg_x * 3
        bg = (rgb[bi] + rgb[bi + 1] + rgb[bi + 2]) // 3
        md = 0
        for x in range(text_x0, text_x1):
            idx = row + x * 3
            lum = (rgb[idx] + rgb[idx + 1] + rgb[idx + 2]) // 3
            d = bg - lum
            if d > md:
                md = d
        rows_info.append((y, bg, md))

    active = [item for item in rows_info if item[2] > 28]
    chunks: list[list[tuple[int, int, int]]] = []
    for item in active:
        if not chunks or item[0] - chunks[-1][-1][0] > 2:
            chunks.append([item])
        else:
            chunks[-1].append(item)
    if not chunks:
        return None

    target_y = y_top + int(icon_h * 0.72)
    nc = min(chunks, key=lambda c: abs(((c[0][0] + c[-1][0]) // 2) - target_y))
    ya, yb = nc[0][0], nc[-1][0]
    nh = yb - ya + 1
    if not (max(10, int(h * 0.009)) <= nh <= max(20, int(h * 0.024))):
        return None
    bg_med = sorted(r[1] for r in nc)[len(nc) // 2]
    max_c = max(r[2] for r in nc)
    if max_c < 38:
        return None
    thresh = max(28, int(max_c * 0.45))

    xa = text_x0
    xb = min(w - 1, text_x0 + int(w * 0.30))
    mat = [
        [
            1
            if (bg_med - ((rgb[(y * w + x) * 3] + rgb[(y * w + x) * 3 + 1] + rgb[(y * w + x) * 3 + 2]) // 3))
            >= thresh
            else 0
            for x in range(xa, xb + 1)
        ]
        for y in range(ya, yb + 1)
    ]

    col_sums = [sum(mat[r][c] for r in range(len(mat))) for c in range(len(mat[0]))]
    c_start = next((c for c, s in enumerate(col_sums) if s > 0), len(col_sums))
    min_gap = max(5, int(w * 0.007))
    zero_run = 0
    num_end: int | None = None
    for c in range(c_start, len(col_sums)):
        if col_sums[c] == 0:
            zero_run += 1
            if zero_run >= min_gap:
                num_end = c - zero_run + 1
                break
        else:
            zero_run = 0
    if num_end is None or num_end <= c_start:
        return None
    # Verify "nhiệm vụ" word glyphs follow the space gap
    if sum(col_sums[num_end + min_gap :]) < 10:
        return None

    num_mat = [r[c_start:num_end] for r in mat]
    spans = _split_digit_spans(num_mat)
    if not spans or len(spans) > 4:
        return None
    return _classify_digit_spans(
        num_mat,
        spans,
        min_h=max(10, int(h * 0.010)),
        max_h_diff=max(2, int(h * 0.002)),
        template_sets=(_THIN_DIGIT_TEMPLATES_8X12, _DIGIT_TEMPLATES_8X12),
    )


def probe_ig_task_count(png_bytes: bytes) -> int | None:
    """Read the remaining Instagram task count from either multi-platform chip or single-IG header.

    Works on Light/Dark themes and when uncovered above 'Nhiệm vụ tiếp theo →'.
    Returns None when the IG counter is obscured or confidence is low.
    """
    info = _inspect_png(png_bytes)
    if info is None:
        return None
    w0, h0, _, _ = info
    if w0 < 200 or h0 < 400:
        return None
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.48) + 1))
    if decoded is None:
        return None
    w, h, rgb = decoded

    chip_count = _probe_single_ig_chip_count(rgb, w, h)
    if chip_count is not None:
        return chip_count
    return _probe_single_ig_header_count(rgb, w, h)


def probe_ig_chip_unselected(png_bytes: bytes) -> tuple[int, int] | None:
    """Return tap point (cx, cy) on the Instagram chip when 'Tất cả' is active instead (Light theme)."""
    if probe_ig_task_count(png_bytes) is None:
        return None
    info = _inspect_png(png_bytes)
    if info is None:
        return None
    w0, h0, _, _ = info
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.48) + 1))
    if decoded is None:
        return None
    w, h, rgb = decoded

    cx_ig = int(w * 0.312)
    cx_all = int(w * 0.125)
    hw = max(12, int(w * 0.065))
    sl, sr = max(0, cx_ig - hw + 6), min(w, cx_ig + hw - 5)

    sat_ys: list[int] = []
    for y in range(int(h * 0.18), int(h * 0.44)):
        row = y * w * 3
        ms = 0
        for x in range(sl, sr, 2):
            idx = row + x * 3
            s = max(rgb[idx], rgb[idx + 1], rgb[idx + 2]) - min(rgb[idx], rgb[idx + 1], rgb[idx + 2])
            if s > ms:
                ms = s
        if ms >= 70:
            sat_ys.append(y)
    if not sat_ys:
        return None
    chip_cy = (min(sat_ys) + max(sat_ys)) // 2

    def _edge_lum(cx_center: int) -> int:
        row = chip_cy * w * 3
        xl = max(0, cx_center - hw)
        xr = min(w - 1, cx_center + hw)
        el = (rgb[row + xl * 3] + rgb[row + xl * 3 + 1] + rgb[row + xl * 3 + 2]) // 3
        er = (rgb[row + xr * 3] + rgb[row + xr * 3 + 1] + rgb[row + xr * 3 + 2]) // 3
        return (el + er) // 2

    if _edge_lum(cx_all) <= 45 and _edge_lum(cx_ig) >= 215:
        return (cx_ig, chip_cy)
    return None


def probe_active_task_continue_btn(png_bytes: bytes) -> tuple[int, int] | None:
    """Detect the 'Nhiệm vụ đang làm' banner and return tap point on its white 'Tiếp tục' button."""
    info = _inspect_png(png_bytes)
    if info is None or info[0] < 200 or info[1] < 400:
        return None
    w0, h0, _, _ = info
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.35) + 1))
    if decoded is None:
        return None
    w, h, rgb = decoded

    btn_xs = [int(w * f) for f in (0.77, 0.83, 0.89)]
    bg_xs = [int(w * f) for f in (0.06, 0.65, 0.945)]
    hit_ys: list[int] = []
    for y in range(int(h * 0.19), int(h * 0.31), 2):
        row = y * w * 3
        bgs = [(rgb[row + x * 3] + rgb[row + x * 3 + 1] + rgb[row + x * 3 + 2]) // 3 for x in bg_xs]
        btns = [(rgb[row + x * 3] + rgb[row + x * 3 + 1] + rgb[row + x * 3 + 2]) // 3 for x in btn_xs]
        if all(v <= 80 for v in bgs) and all(v >= 235 for v in btns):
            hit_ys.append(y)

    min_h = max(14, int(h * 0.025))
    max_h = max(90, int(h * 0.075))
    for y0, y1 in _find_contiguous_chunks(hit_ys):
        if min_h <= (y1 - y0) <= max_h:
            return (int(w * 0.833), (y0 + y1) // 2)
    return None


def probe_cancel_confirm_btn(png_bytes: bytes) -> tuple[int, int] | None:
    """Detect 'Hủy nhiệm vụ này?  Có, hủy' confirmation state and return 'Có, hủy' tap coords."""
    info = _inspect_png(png_bytes)
    if info is None or info[0] < 200 or info[1] < 400:
        return None
    w0, h0, _, _ = info
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.96) + 1))
    if decoded is None:
        return None
    w, h, rgb = decoded

    x_left = int(w * 0.14)
    x_right = int(w * 0.86)
    x_step = max(2, w // 120)
    cols = max(1, (x_right - x_left) // x_step)
    oys: list[int] = []
    for y in range(int(h * 0.70), int(h * 0.92), 2):
        row = y * w * 3
        hits = 0
        for x in range(x_left, x_right, x_step):
            idx = row + x * 3
            if rgb[idx] > 200 and 50 < rgb[idx + 1] < 150 and rgb[idx + 2] < 50:
                hits += 1
        if hits >= max(8, int(cols * 0.55)):
            oys.append(y)
    if not oys:
        return None

    orange_bottom = max(oys)
    cy_ratio = ((min(oys) + orange_bottom) / 2.0) / h
    if cy_ratio <= 0.825:
        target_y = min(int(h * 0.91), orange_bottom + max(25, int(h * 0.045)))
        return (int(w * 0.697), target_y)
    return None


def probe_modal_is_like_task(png_bytes: bytes) -> bool:
    """Detect a 'Lượt thích trên Instagram' modal (centered 1-line title starting with 'L', no @handle)."""
    lay, _ = probe_modal_layout(png_bytes)
    if lay not in ("MODAL_START", "MODAL_COUNTDOWN", "MODAL_NO_SLOTS", "MODAL_ACTION"):
        return False
    info = _inspect_png(png_bytes)
    if info is None or info[0] < 200 or info[1] < 400:
        return False
    w0, h0, _, _ = info
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.62) + 1))
    if decoded is None:
        return False
    w, h, rgb = decoded

    xl, xr = int(w * 0.04), int(w * 0.22)
    bg_x = min(w - 1, int(w * 0.80))
    min_sat_cols = max(12, int(w * 0.018))
    sat_clusters: list[list[tuple[int, int]]] = []
    cur: list[tuple[int, int]] = []
    for y in range(int(h * 0.22), int(h * 0.58)):
        row = y * w * 3
        bi = row + bg_x * 3
        bg = (rgb[bi] + rgb[bi + 1] + rgb[bi + 2]) // 3
        if not (bg >= 238 or 17 <= bg <= 30):
            if cur:
                sat_clusters.append(cur)
                cur = []
            continue
        cnt = 0
        rx = 0
        for x in range(xl, xr):
            idx = row + x * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if max(r, g, b) - min(r, g, b) >= 65:
                cnt += 1
                if x > rx:
                    rx = x
        if cnt >= min_sat_cols:
            cur.append((y, rx))
        else:
            if cur:
                sat_clusters.append(cur)
                cur = []
    if cur:
        sat_clusters.append(cur)

    min_ih = max(24, int(h * 0.042))
    max_ih = int(h * 0.095)
    valid = [c for c in sat_clusters if min_ih <= (c[-1][0] - c[0][0] + 1) <= max_ih]
    if not valid:
        return False

    c = valid[0]
    y0, y1 = c[0][0], c[-1][0]
    ih = y1 - y0 + 1
    max_sat_x = max(rx for _, rx in c)
    tx0 = max(max_sat_x + 6, int(w * 0.18))
    tx1 = min(w - 4, int(w * 0.76))
    min_row_cols = max(15, int(w * 0.025))

    def _occ(yf0: float, yf1: float) -> int:
        ya = y0 + int(ih * yf0)
        yb = min(h - 1, y0 + int(ih * yf1))
        rows_hit = 0
        for y in range(ya, yb + 1):
            row = y * w * 3
            bi = row + bg_x * 3
            bg = (rgb[bi] + rgb[bi + 1] + rgb[bi + 2]) // 3
            cols = 0
            for x in range(tx0, tx1):
                idx = row + x * 3
                lum = (rgb[idx] + rgb[idx + 1] + rgb[idx + 2]) // 3
                if abs(lum - bg) >= 48:
                    cols += 1
            if cols >= min_row_cols:
                rows_hit += 1
        return rows_hit

    top_occ = _occ(0.0, 0.24)
    mid_occ = _occ(0.28, 0.68)
    bot_occ = _occ(0.75, 1.00)
    if not (top_occ <= max(4, int(ih * 0.05)) and bot_occ == 0 and mid_occ >= max(10, int(ih * 0.16))):
        return False

    # Verify first title glyph starts like capital 'L' (narrow upper stem, wide horizontal bottom foot)
    ya_m, yb_m = y0 + int(ih * 0.25), min(h - 1, y0 + int(ih * 0.72))
    scan_x1 = min(w, tx0 + max(16, int(w * 0.06)))
    glyph_rows: list[int] = []
    for y in range(ya_m, yb_m + 1):
        row = y * w * 3
        bi = row + bg_x * 3
        bg = (rgb[bi] + rgb[bi + 1] + rgb[bi + 2]) // 3
        xs = [
            x
            for x in range(tx0, scan_x1)
            if abs(((rgb[row + x * 3] + rgb[row + x * 3 + 1] + rgb[row + x * 3 + 2]) // 3) - bg) >= 50
        ]
        if len(xs) >= 3:
            w_first = 1
            for k in range(1, len(xs)):
                if xs[k] - xs[k - 1] <= 2:
                    w_first += 1
                else:
                    break
            glyph_rows.append(w_first)
    if len(glyph_rows) < 10:
        return False
    q = max(3, len(glyph_rows) // 4)
    top_w = sum(glyph_rows[:q]) / q
    mid_w = sum(glyph_rows[q : len(glyph_rows) - q]) / max(1, len(glyph_rows) - 2 * q)
    bot_w = sum(glyph_rows[-q:]) / q
    return bool(bot_w >= top_w * 1.6 and bot_w >= mid_w * 1.6 and bot_w >= max(6, int(w * 0.012)))


def probe_photo_picker_screen(png_bytes: bytes) -> bool:
    """Detect Android/Chrome 'Chọn hình ảnh' sheet ([Camera] [Duyệt qua] over blank white body)."""
    info = _inspect_png(png_bytes)
    if info is None or info[0] < 200 or info[1] < 400:
        return False
    w0, h0, _, _ = info
    decoded = parse_png_rgb(png_bytes, max_rows=min(h0, int(h0 * 0.88) + 1))
    if decoded is None:
        return False
    w, h, rgb = decoded

    gray_hits = 0
    for yf in (0.15, 0.23):
        row = int(h * yf) * w * 3
        for xf in (0.06, 0.10, 0.26, 0.30, 0.38, 0.42, 0.58, 0.62):
            idx = row + int(w * xf) * 3
            r, g, b = rgb[idx], rgb[idx + 1], rgb[idx + 2]
            if 150 <= r <= 190 and 150 <= g <= 190 and 150 <= b <= 190 and (max(r, g, b) - min(r, g, b)) <= 10:
                gray_hits += 1
    if gray_hits < 12:
        return False

    gap_x = int(w * 0.335)
    for yf in (0.15, 0.19, 0.23):
        idx = (int(h * yf) * w + gap_x) * 3
        if not (rgb[idx] >= 245 and rgb[idx + 1] >= 245 and rgb[idx + 2] >= 245):
            return False

    bot_white = 0
    bot_total = 0
    for y in range(int(h * 0.45), int(h * 0.85), max(4, h // 40)):
        row = y * w * 3
        for xf in (0.15, 0.35, 0.55, 0.75, 0.90):
            idx = row + int(w * xf) * 3
            bot_total += 1
            if rgb[idx] >= 248 and rgb[idx + 1] >= 248 and rgb[idx + 2] >= 248:
                bot_white += 1
    return bot_total > 0 and bot_white >= int(bot_total * 0.95)
