"""Command argument parsing helpers for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

Every parser is pure and side-effect free so it can be unit tested without a
running AstrBot instance.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .ffmpeg_ops import DITHER_MODES, PALETTE_SCOPES, VIDEO_CONTAINERS
from .media_ops import MediaOperationError

_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass(frozen=True)
class AnimationCropRequest:
    """Validated whole-animation crop settings parsed from a command."""

    aspect_ratio: tuple[int, int] | None = None
    target_size: tuple[int, int] | None = None
    margins: tuple[int, int, int, int] | None = None
    anchor: str = "center"


@dataclass(frozen=True)
class AnimationTrimRequest:
    """Validated frame-range operation parsed from a trim command."""

    drop_first: int = 0
    drop_last: int = 0
    keep_range: tuple[int, int] | None = None


CROP_ANCHOR_ALIASES: dict[str, str] = {
    "左上": "top_left",
    "上": "top",
    "顶部": "top",
    "右上": "top_right",
    "左": "left",
    "中": "center",
    "中间": "center",
    "居中": "center",
    "中心": "center",
    "右": "right",
    "左下": "bottom_left",
    "下": "bottom",
    "底部": "bottom",
    "右下": "bottom_right",
}

TEXT_POSITIONS: dict[str, str] = {
    "上": "top",
    "上方": "top",
    "顶部": "top",
    "顶端": "top",
    "顶": "top",
    "中": "center",
    "中间": "center",
    "中央": "center",
    "正中": "center",
    "居中": "center",
    "下": "bottom",
    "下方": "bottom",
    "底部": "bottom",
    "底端": "bottom",
    "底": "bottom",
    "左上": "top_left",
    "左上角": "top_left",
    "右上": "top_right",
    "右上角": "top_right",
    "左下": "bottom_left",
    "左下角": "bottom_left",
    "右下": "bottom_right",
    "右下角": "bottom_right",
    "平铺": "tile",
    "满铺": "tile",
    "铺满": "tile",
}

CAPTION_LAYOUTS: dict[str, str] = {
    "内嵌": "inline",
    "嵌入": "inline",
    "描边": "inline",
    "无底": "inline",
    "裸字": "inline",
    "底板": "plate",
    "色块": "plate",
    "牌子": "plate",
    "标签": "plate",
    "圆角": "plate",
    "渐隐": "shade",
    "柔底": "shade",
    "遮罩": "shade",
    "渐变": "shade",
    "色带": "band",
    "白底": "band",
    "字幕条": "band",
    "外挂": "band",
    "加宽": "band",
}

NAMED_COLORS: dict[str, tuple[int, int, int, int]] = {
    "白": (255, 255, 255, 255),
    "白色": (255, 255, 255, 255),
    "黑": (0, 0, 0, 255),
    "黑色": (0, 0, 0, 255),
    "红": (229, 57, 53, 255),
    "红色": (229, 57, 53, 255),
    "橙": (251, 140, 0, 255),
    "橙色": (251, 140, 0, 255),
    "黄": (253, 216, 53, 255),
    "黄色": (253, 216, 53, 255),
    "绿": (67, 160, 71, 255),
    "绿色": (67, 160, 71, 255),
    "青": (0, 172, 193, 255),
    "青色": (0, 172, 193, 255),
    "蓝": (30, 136, 229, 255),
    "蓝色": (30, 136, 229, 255),
    "紫": (142, 36, 170, 255),
    "紫色": (142, 36, 170, 255),
    "粉": (236, 64, 122, 255),
    "粉色": (236, 64, 122, 255),
    "灰": (117, 117, 117, 255),
    "灰色": (117, 117, 117, 255),
    "透明": (0, 0, 0, 0),
}

FORMAT_ALIASES: dict[str, str] = {
    "gif": "GIF",
    "动图": "GIF",
    "apng": "APNG",
    "png动图": "APNG",
    "webp": "WEBP",
    "png": "PNG",
    "jpg": "JPEG",
    "jpeg": "JPEG",
    "图片": "PNG",
}


def clean(text: str | None) -> str:
    """Normalise a raw argument blob into a trimmed single-space string."""

    if not text:
        return ""
    return re.sub(r"\s+", " ", text.replace("\u3000", " ")).strip()


def first_number(text: str, default: float) -> float:
    """Return the first number in the text, or the default when absent."""

    match = _NUMBER.search(text or "")
    if not match:
        return default
    try:
        return float(match.group())
    except ValueError:  # pragma: no cover - regex guarantees a float
        return default


def parse_factor(text: str, default: float) -> float:
    """Parse a speed multiplier, clamped to the media layer's accepted range."""

    value = first_number(text, default)
    if value <= 0:
        raise MediaOperationError("倍率必须大于 0")
    return max(0.1, min(20.0, value))


def parse_bounded_int(text: str, default: int, minimum: int, maximum: int) -> int:
    """Parse the first integer in the text and clamp it."""

    value = round(first_number(text, float(default)))
    return max(minimum, min(maximum, value))


def parse_bounded_float(text: str, default: float, minimum: float, maximum: float) -> float:
    """Parse the first float in the text and clamp it."""

    value = first_number(text, default)
    return max(minimum, min(maximum, value))


def parse_grid(text: str, default: tuple[int, int]) -> tuple[int, int]:
    """Parse a 行x列 grid spec, tolerating x / X / × / * separators."""

    match = re.search(r"(\d{1,2})\s*[xX×*]\s*(\d{1,2})", text or "")
    if match:
        return int(match.group(1)), int(match.group(2))
    single = re.fullmatch(r"\s*(\d{1,2})\s*", text or "")
    if single:
        size = int(single.group(1))
        return size, size
    return default


def parse_margins(text: str) -> tuple[int, int, int, int]:
    """Parse per-side margins written as 上边距20 左边距10, or a bare 边距8."""

    left = top = right = bottom = 0
    pattern = r"(?:([上下左右全])\s*(?:边距|留白|margin)?|(?:边距|留白|margin))\s*(\d{1,4})"
    for side, value in re.findall(pattern, text or ""):
        amount = int(value)
        if side == "上":
            top = amount
        elif side == "下":
            bottom = amount
        elif side == "左":
            left = amount
        elif side == "右":
            right = amount
        else:
            left = top = right = bottom = amount
    return left, top, right, bottom


def parse_crop_anchor(text: str, default: str = "center") -> str:
    """Pick the nine-grid anchor referenced anywhere in the argument text."""

    lowered = text or ""
    for token in sorted(CROP_ANCHOR_ALIASES, key=len, reverse=True):
        if token in lowered:
            return CROP_ANCHOR_ALIASES[token]
    return default


def parse_animation_crop(text: str) -> AnimationCropRequest:
    """Parse exactly one of aspect ratio, absolute size, or margins."""

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出裁剪方式：比例 16:9、尺寸 640x480 或 上边距20")
    anchor = parse_crop_anchor(body)

    size_match = re.search(r"(\d{2,5})\s*[xX×*]\s*(\d{2,5})", body)
    ratio_match = re.search(r"(\d{1,3})\s*[:：/]\s*(\d{1,3})", body)
    margins = parse_margins(body)

    modes = [bool(size_match), bool(ratio_match), any(margins)]
    if sum(modes) == 0:
        raise MediaOperationError("没有识别到裁剪参数，可写 16:9、640x480 或 上边距20")
    if sum(modes) > 1:
        raise MediaOperationError("比例、尺寸和边距三种裁剪方式只能选一种")

    if size_match:
        return AnimationCropRequest(
            target_size=(int(size_match.group(1)), int(size_match.group(2))), anchor=anchor
        )
    if ratio_match:
        width, height = int(ratio_match.group(1)), int(ratio_match.group(2))
        if width <= 0 or height <= 0:
            raise MediaOperationError("裁剪比例必须为正整数")
        return AnimationCropRequest(aspect_ratio=(width, height), anchor=anchor)
    return AnimationCropRequest(margins=margins, anchor=anchor)


def parse_animation_trim(text: str) -> AnimationTrimRequest:
    """Parse 前N帧 / 后N帧 / A-B帧 frame selections."""

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出截取范围：前10帧、后10帧 或 5-20帧")

    range_match = re.search(r"(\d{1,4})\s*[-~到至]\s*(\d{1,4})", body)
    if range_match:
        start, end = int(range_match.group(1)), int(range_match.group(2))
        if start < 1 or end < start:
            raise MediaOperationError("帧区间不合法，应为 起始-结束 且起始不小于 1")
        return AnimationTrimRequest(keep_range=(start, end))

    head = re.search(r"(?:前|去头|掐头)\s*(\d{1,4})", body)
    tail = re.search(r"(?:后|去尾|掐尾)\s*(\d{1,4})", body)
    if head or tail:
        drop_first = int(head.group(1)) if head else 0
        drop_last = int(tail.group(1)) if tail else 0
        if drop_first == 0 and drop_last == 0:
            raise MediaOperationError("请给出要丢弃的帧数")
        return AnimationTrimRequest(drop_first=drop_first, drop_last=drop_last)

    raise MediaOperationError("没看懂截取范围，可写 前10帧、后10帧 或 5-20帧")


def parse_duration_ms(text: str, default: int) -> int:
    """Parse a per-frame duration from fps, seconds, or a bare millisecond value."""

    body = clean(text)
    if not body:
        return default

    fps_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:fps|帧/?秒|帧率)", body, re.IGNORECASE)
    if fps_match:
        fps = float(fps_match.group(1))
        if fps <= 0:
            raise MediaOperationError("帧率必须大于 0")
        return max(20, min(60_000, round(1000 / fps)))

    seconds_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s\b|sec)", body, re.IGNORECASE)
    if seconds_match:
        return max(20, min(60_000, round(float(seconds_match.group(1)) * 1000)))

    ms_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:ms|毫秒)", body, re.IGNORECASE)
    if ms_match:
        return max(20, min(60_000, round(float(ms_match.group(1)))))

    bare = _NUMBER.search(body)
    if bare:
        value = float(bare.group())
        if value <= 0:
            return default
        # A small bare number reads naturally as seconds, a large one as ms.
        return max(20, min(60_000, round(value * 1000 if value < 10 else value)))
    return default


def parse_video_options(
    text: str, default_fps: int, default_scale: float
) -> tuple[float, float | None, int, float]:
    """Parse 0-3秒 / fps 12 / 缩放0.6 into video extraction options."""

    body = clean(text)
    start = 0.0
    end: float | None = None
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*[-~到至]\s*(\d+(?:\.\d+)?)", body)
    if range_match:
        start = float(range_match.group(1))
        end = float(range_match.group(2))
    else:
        start_match = re.search(r"(?:从|start|开始)\s*(\d+(?:\.\d+)?)", body, re.IGNORECASE)
        if start_match:
            start = float(start_match.group(1))

    fps = default_fps
    fps_match = re.search(r"(?:fps|帧率)\s*(\d+(?:\.\d+)?)", body, re.IGNORECASE)
    if fps_match:
        fps = max(1, min(60, round(float(fps_match.group(1)))))

    scale = default_scale
    scale_match = re.search(r"(?:缩放|scale|比例)\s*(\d+(?:\.\d+)?)", body, re.IGNORECASE)
    if scale_match:
        raw = float(scale_match.group(1))
        if raw > 1:
            raw = raw / 100.0
        scale = max(0.1, min(1.0, raw))

    if start < 0:
        raise MediaOperationError("开始时间不能为负数")
    if end is not None and end <= start:
        raise MediaOperationError("视频时间范围无效，结束时间必须大于开始时间")
    return start, end, fps, scale


#: Tokens that ask the clip command to drop the audio track.
MUTE_TOKENS: tuple[str, ...] = ("静音", "无声", "去音", "去声", "mute", "noaudio")


def parse_palette_options(
    text: str, default_dither: str
) -> tuple[str, int | None, str]:
    """Parse 「细腻 128色 全图」 into (dither, colors, scope) for the palette command.

    Colours may be written as 「128色」 or bare; a bare number is read as the colour
    count because that is the only number the command takes.
    """

    lowered = clean(text).lower()
    dither = DITHER_MODES.get(str(default_dither).strip().lower(), "bayer")
    # Matched keywords are cut out of the text so digits inside a mode name
    # (sierra2_4a) can never be mistaken for the colour count.
    for alias in sorted(DITHER_MODES, key=len, reverse=True):
        if alias in lowered:
            dither = DITHER_MODES[alias]
            lowered = lowered.replace(alias, " ")
            break
    scope = "diff"
    for alias in sorted(PALETTE_SCOPES, key=len, reverse=True):
        if alias in lowered:
            scope = PALETTE_SCOPES[alias]
            lowered = lowered.replace(alias, " ")
            break
    colors: int | None = None
    tagged = re.search(r"(\d{1,3})\s*(?:色|colors?)", lowered)
    bare = tagged or re.search(r"(?<![\d.])(\d{1,3})(?![\d.])", lowered)
    if bare:
        colors = int(bare.group(1))
        if colors < 8 or colors > 256:
            raise MediaOperationError("色数要写在 8 - 256 之间")
    return dither, colors, scope


def parse_video_container(text: str, default: str) -> tuple[str, str]:
    """Pull an mp4/webm token out of the text, returning (container, leftover).

    The token is removed from the leftover so a later fps lookup can never read
    the ``4`` inside ``mp4`` as a frame rate.
    """

    body = clean(text)
    container = str(default).strip().lower()
    if container not in VIDEO_CONTAINERS:
        container = "mp4"
    lowered = body.lower()
    for name in VIDEO_CONTAINERS:
        index = lowered.find(name)
        if index >= 0:
            container = name
            body = body[:index] + " " + body[index + len(name) :]
            break
    return container, body.strip()


def parse_clip_options(
    text: str, default_scale: float
) -> tuple[float, float | None, float, bool]:
    """Parse 「2-8秒 缩放0.8 静音」 into video clip options.

    The time range and scale grammar is shared with 「视频转动图」 so the two commands
    never drift apart; only the mute switch is extra.
    """

    start, end, _fps, scale = parse_video_options(text, 12, default_scale)
    lowered = clean(text).lower()
    if end is None:
        span = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s\b|sec)", lowered)
        if span and float(span.group(1)) > start:
            end = float(span.group(1))
    mute = any(token in lowered for token in MUTE_TOKENS)
    return start, end, scale, mute


def parse_color(text: str, default: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Parse #RRGGBB, #RGB, r,g,b or a Chinese colour name."""

    body = clean(text)
    hex_match = re.search(r"#([0-9a-fA-F]{3,8})", body)
    if hex_match:
        digits = hex_match.group(1)
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) == 6:
            digits += "ff"
        if len(digits) != 8:
            raise MediaOperationError("颜色格式不对，可写 #RRGGBB 或颜色名")
        red, green, blue, alpha = (
            int(digits[index : index + 2], 16) for index in (0, 2, 4, 6)
        )
        return red, green, blue, alpha

    rgb_match = re.search(r"(\d{1,3})\s*[,，]\s*(\d{1,3})\s*[,，]\s*(\d{1,3})", body)
    if rgb_match:
        red, green, blue = (min(255, int(value)) for value in rgb_match.groups())
        return red, green, blue, 255

    for token in sorted(NAMED_COLORS, key=len, reverse=True):
        if token in body:
            return NAMED_COLORS[token]
    return default


def parse_position(text: str, default: str) -> str:
    """Pick a caption/watermark position keyword from the argument text."""

    body = text or ""
    for token in sorted(TEXT_POSITIONS, key=len, reverse=True):
        if token in body:
            return TEXT_POSITIONS[token]
    return default


def split_caption(text: str, default_position: str = "bottom") -> tuple[str, str]:
    """Split caption arguments into the literal text and a position keyword.

    Only a trailing position token is stripped, so captions may legitimately
    contain words such as 上 or 下.
    """

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出要写的文字")
    parts = body.split(" ")
    position = default_position
    if len(parts) > 1 and parts[-1] in TEXT_POSITIONS:
        position = TEXT_POSITIONS[parts[-1]]
        parts = parts[:-1]
    caption = " ".join(parts).strip()
    if not caption:
        raise MediaOperationError("请给出要写的文字")
    if len(caption) > 200:
        raise MediaOperationError("文字太长了，最多 200 个字符")
    return caption, position


def split_caption_style(
    text: str,
    default_position: str = "bottom",
    default_layout: str = "inline",
) -> tuple[str, str, str]:
    """Split caption arguments into text, position keyword and layout keyword.

    Trailing tokens are peeled one at a time so users may write the position and
    the layout in either order (``配字 文字 下方 底板`` == ``配字 文字 底板 下方``).
    Captions may still legitimately contain words such as 上 or 下 because only
    trailing tokens are considered.
    """

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出要写的文字")
    parts = body.split(" ")
    position = default_position
    layout = default_layout
    seen_position = False
    seen_layout = False
    while len(parts) > 1:
        tail = parts[-1]
        if not seen_position and tail in TEXT_POSITIONS:
            position = TEXT_POSITIONS[tail]
            seen_position = True
        elif not seen_layout and tail in CAPTION_LAYOUTS:
            layout = CAPTION_LAYOUTS[tail]
            seen_layout = True
        else:
            break
        parts = parts[:-1]
    caption = " ".join(parts).strip()
    if not caption:
        raise MediaOperationError("请给出要写的文字")
    if len(caption) > 200:
        raise MediaOperationError("文字太长了，最多 200 个字符")
    return caption, position, layout


def parse_watermark(text: str) -> tuple[str, str, int]:
    """Split watermark arguments into text, position and opacity percent."""

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出水印文字")
    opacity: int | None = None
    opacity_match = re.search(
        r"(?:透明度|不透明度|opacity)\s*(\d{1,3})", body, re.IGNORECASE
    )
    if opacity_match:
        opacity = int(opacity_match.group(1))
        body = clean(body.replace(opacity_match.group(0), " "))
    else:
        # Peel a bare trailing number so 「水印 爱丽丝 平铺 40」 works as well as
        # the explicit 「透明度 40」 spelling.
        tail_match = re.search(r"(?:^|\s)(\d{1,3})\s*%?$", body)
        if tail_match and clean(body[: tail_match.start()]):
            opacity = int(tail_match.group(1))
            body = clean(body[: tail_match.start()])
    caption, position = split_caption(body, default_position="bottom_right")
    return caption, position, max(5, min(100, opacity if opacity is not None else 45))


def parse_output_format(text: str) -> str:
    """Resolve a requested output container name."""

    body = clean(text).lower()
    if not body:
        raise MediaOperationError("请给出目标格式：gif / apng / webp / png / jpg")
    for token in sorted(FORMAT_ALIASES, key=len, reverse=True):
        if token in body:
            return FORMAT_ALIASES[token]
    raise MediaOperationError("暂不支持这个格式，可选 gif / apng / webp / png / jpg")


def parse_scale_spec(text: str) -> tuple[float | None, tuple[int | None, int | None]]:
    """Parse a resize request into either a ratio or explicit target dimensions."""

    body = clean(text)
    if not body:
        raise MediaOperationError("请给出缩放倍数或目标尺寸，例如 0.5 或 320x240")

    size_match = re.search(r"(\d{2,5})\s*[xX×*]\s*(\d{2,5})", body)
    if size_match:
        return None, (int(size_match.group(1)), int(size_match.group(2)))

    width_match = re.search(r"(?:宽|width|w)\s*(\d{2,5})", body, re.IGNORECASE)
    height_match = re.search(r"(?:高|height|h)\s*(\d{2,5})", body, re.IGNORECASE)
    if width_match or height_match:
        return None, (
            int(width_match.group(1)) if width_match else None,
            int(height_match.group(1)) if height_match else None,
        )

    percent_match = re.search(r"(\d{1,4})\s*%", body)
    if percent_match:
        return max(0.1, min(4.0, int(percent_match.group(1)) / 100.0)), (None, None)

    ratio = first_number(body, 0.0)
    if ratio <= 0:
        raise MediaOperationError("缩放倍数必须大于 0")
    return max(0.1, min(4.0, ratio)), (None, None)


def parse_adjustments(text: str) -> dict[str, float]:
    """Parse 亮度1.2 对比0.9 饱和1.5 into enhancement factors."""

    body = clean(text)
    keys = (
        ("brightness", r"(?:亮度|brightness|bright)\s*(\d+(?:\.\d+)?)"),
        ("contrast", r"(?:对比度?|contrast)\s*(\d+(?:\.\d+)?)"),
        ("saturation", r"(?:饱和度?|色彩|saturation|color)\s*(\d+(?:\.\d+)?)"),
        ("sharpness", r"(?:清晰度?|锐度|锐化|sharpness|sharpen)\s*(\d+(?:\.\d+)?)"),
    )
    result: dict[str, float] = {}
    for key, pattern in keys:
        match = re.search(pattern, body, re.IGNORECASE)
        if match:
            result[key] = max(0.0, min(3.0, float(match.group(1))))
    if not result:
        raise MediaOperationError("请给出要调整的项，例如 亮度1.2 对比0.9 饱和1.5")
    return result


def parse_frame_selection(text: str, total: int) -> list[int]:
    """Resolve 3 / 3-12 / 1,3,5-7 / 奇数 / 偶数 / empty into zero-based frame indices."""

    body = clean(text)
    if not body or re.fullmatch(r"(?:全部|所有|all|\*)", body, re.IGNORECASE):
        return list(range(total))
    if re.fullmatch(r"(?:奇数帧?|odd)", body, re.IGNORECASE):
        return [index for index in range(total) if index % 2 == 0]
    if re.fullmatch(r"(?:偶数帧?|even)", body, re.IGNORECASE):
        return [index for index in range(total) if index % 2 == 1]

    picked: list[int] = []
    matched = False
    for token in re.split(r"[,，、;；\s]+", body):
        if not token:
            continue
        range_match = re.search(r"(\d{1,4})\s*[-~到至]\s*(\d{1,4})", token)
        if range_match:
            start, end = int(range_match.group(1)), int(range_match.group(2))
        else:
            single = _NUMBER.search(token)
            if not single:
                continue
            start = end = int(float(single.group()))
        if start < 1 or end < start:
            raise MediaOperationError("帧编号不合法，应为 1 起算的正整数或 起始-结束")
        matched = True
        start = min(start, total)
        end = min(end, total)
        picked.extend(range(start - 1, end))

    if not matched:
        return list(range(total))
    return sorted(set(picked))

def parse_collage_layout(text: str, count: int) -> tuple[int, int, int]:
    """Resolve a collage layout into rows, columns and gap."""

    body = clean(text)
    gap = 0
    gap_match = re.search(r"(?:间距|gap|留白)\s*(\d{1,3})", body, re.IGNORECASE)
    if gap_match:
        gap = max(0, min(64, int(gap_match.group(1))))
        body = clean(body.replace(gap_match.group(0), " "))
    elif not re.search(r"\d{1,2}\s*[xX×*]\s*\d{1,2}", body):
        # 「拼图 横 8」 -> a lone number is the gutter width.
        tail_match = re.search(r"(?:^|\s)(\d{1,3})\s*(?:px)?$", body, re.IGNORECASE)
        if tail_match:
            gap = max(0, min(64, int(tail_match.group(1))))
            body = clean(body[: tail_match.start()])

    grid_match = re.search(r"(\d{1,2})\s*[xX×*]\s*(\d{1,2})", body)
    if grid_match:
        rows, columns = int(grid_match.group(1)), int(grid_match.group(2))
        if rows * columns < count:
            raise MediaOperationError(f"{rows}x{columns} 放不下 {count} 张图")
        return rows, columns, gap

    if any(token in body for token in ("竖", "纵", "垂直", "vertical", "列")):
        return count, 1, gap
    return 1, count, gap
