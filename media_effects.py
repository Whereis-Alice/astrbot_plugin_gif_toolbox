"""Reusable frame effects and animation-level operations for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

The module is intentionally free of AstrBot imports so that every operation can be
unit tested and executed inside a worker thread. Two extension points exist:

* 「FRAME_EFFECTS」 maps an effect key to a pure per-frame transform. Adding a new
  per-pixel filter therefore only requires one registry entry.
* The animation-level helpers below operate on whole frame sequences (re-timing,
  frame selection, packing) and return encoded bytes plus a user-facing summary.
"""

from __future__ import annotations

import io
import math
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

from . import ffmpeg_ops
from .fonts import load_font
from .media_ops import (
    MediaOperationError,
    MediaOptions,
    _animation_frames,
    _format_file_size,
    _invert_rgba,
    _mirror_half,
    _resample,
    check_deadline,
    encode_animation,
    fit_within,
)

try:
    import imageio.v2 as imageio
except ImportError:  # pragma: no cover - optional video support
    imageio = None


Params = Mapping[str, Any]
FrameTransform = Callable[[Image.Image, Params], Image.Image]


@dataclass(frozen=True)
class EffectSpec:
    """Metadata describing one per-frame effect."""

    key: str
    label: str
    transform: FrameTransform
    static_format: str = "PNG"
    keeps_alpha: bool = True


# ---------------------------------------------------------------------------
# small shared utilities
# ---------------------------------------------------------------------------


def _as_rgba(image: Image.Image) -> Image.Image:
    return image if image.mode == "RGBA" else image.convert("RGBA")


def _split_alpha(image: Image.Image) -> tuple[Image.Image, Image.Image]:
    rgba = _as_rgba(image)
    return rgba.convert("RGB"), rgba.getchannel("A")


def _merge_alpha(rgb: Image.Image, alpha: Image.Image) -> Image.Image:
    result = rgb.convert("RGBA")
    if alpha.size != result.size:
        alpha = alpha.resize(result.size, _resample())
    result.putalpha(alpha)
    return result


def _on_rgb(handler: Callable[[Image.Image, Params], Image.Image]) -> FrameTransform:
    """Wrap a transform so it runs on RGB data while the alpha channel is restored."""

    def _wrapped(image: Image.Image, params: Params) -> Image.Image:
        rgb, alpha = _split_alpha(image)
        return _merge_alpha(handler(rgb, params), alpha)

    return _wrapped


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(low, min(high, number))


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = round(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _rgba_tuple(value: Any, default: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    if isinstance(value, (tuple, list)) and len(value) >= 3:
        channels = [max(0, min(255, int(component))) for component in value[:4]]
        while len(channels) < 4:
            channels.append(255)
        return (channels[0], channels[1], channels[2], channels[3])
    return default


def encode_static(image: Image.Image, output_format: str = "PNG") -> bytes:
    """Encode a single frame, downgrading transparency only when the format demands it."""

    fmt = (output_format or "PNG").upper()
    buffer = io.BytesIO()
    if fmt in {"JPEG", "JPG"}:
        flattened = Image.new("RGB", image.size, (255, 255, 255))
        rgba = _as_rgba(image)
        flattened.paste(rgba, mask=rgba.getchannel("A"))
        flattened.save(buffer, format="JPEG", quality=92, optimize=True)
    elif fmt == "WEBP":
        _as_rgba(image).save(buffer, format="WEBP", quality=92, method=4)
    else:
        _as_rgba(image).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# colour and tone effects
# ---------------------------------------------------------------------------


def _grayscale(rgb: Image.Image, params: Params) -> Image.Image:
    return ImageOps.grayscale(rgb).convert("RGB")


def _sepia(rgb: Image.Image, params: Params) -> Image.Image:
    strength = _clamp_float(params.get("strength"), 1.0, 0.2, 1.0)
    gray = ImageOps.grayscale(rgb)
    toned = ImageOps.colorize(
        gray,
        black=(34, 20, 10),
        white=(255, 240, 208),
        mid=(158, 112, 62),
    ).convert("RGB")
    if strength >= 0.999:
        return toned
    return Image.blend(rgb, toned, strength)


def _blur(rgb: Image.Image, params: Params) -> Image.Image:
    radius = _clamp_float(params.get("radius"), 4.0, 0.4, 30.0)
    return rgb.filter(ImageFilter.GaussianBlur(radius=radius))


def _pixelate(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    block = _clamp_int(params.get("block"), 12, 2, 96)
    width, height = rgba.size
    small = rgba.resize(
        (max(1, width // block), max(1, height // block)),
        Image.Resampling.BOX,
    )
    return small.resize((width, height), Image.Resampling.NEAREST)


def _sharpen(rgb: Image.Image, params: Params) -> Image.Image:
    strength = _clamp_float(params.get("strength"), 2.0, 0.1, 6.0)
    return ImageEnhance.Sharpness(rgb).enhance(strength)


_ADJUST_ENHANCERS: tuple[tuple[str, Any], ...] = (
    ("brightness", ImageEnhance.Brightness),
    ("contrast", ImageEnhance.Contrast),
    ("saturation", ImageEnhance.Color),
    ("sharpness", ImageEnhance.Sharpness),
)


def _adjust(rgb: Image.Image, params: Params) -> Image.Image:
    result = rgb
    for key, enhancer in _ADJUST_ENHANCERS:
        factor = params.get(key)
        if factor is None:
            continue
        result = enhancer(result).enhance(_clamp_float(factor, 1.0, 0.0, 3.0))
    return result


def _emboss(rgb: Image.Image, params: Params) -> Image.Image:
    return rgb.filter(ImageFilter.EMBOSS)


def _posterize(rgb: Image.Image, params: Params) -> Image.Image:
    bits = _clamp_int(params.get("bits"), 3, 1, 7)
    return ImageOps.posterize(rgb, bits)


def _line_art(rgb: Image.Image, params: Params) -> Image.Image:
    contrast = _clamp_float(params.get("contrast"), 3.0, 1.0, 6.0)
    edges = rgb.convert("L").filter(ImageFilter.FIND_EDGES)
    sketch = ImageEnhance.Contrast(ImageOps.invert(edges)).enhance(contrast)
    return sketch.convert("RGB")


def _vignette(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    strength = _clamp_float(params.get("strength"), 0.75, 0.1, 1.0)
    width, height = rgba.size
    # Build the falloff on a small canvas and upscale: O(1) in image area.
    steps = 96
    mask = Image.new("L", (steps, steps), 0)
    drawer = ImageDraw.Draw(mask)
    rings = 24
    for index in range(rings, 0, -1):
        ratio = index / rings
        inset = (1.0 - ratio) * steps * 0.5
        value = int(255 * (1.0 - (1.0 - ratio) ** 2 * strength))
        drawer.ellipse(
            (inset, inset, steps - 1 - inset, steps - 1 - inset),
            fill=max(0, min(255, value)),
        )
    mask = mask.resize((width, height), _resample()).filter(ImageFilter.GaussianBlur(radius=2))
    darkened = Image.new("RGB", (width, height), (0, 0, 0))
    rgb = rgba.convert("RGB")
    blended = Image.composite(rgb, darkened, mask)
    return _merge_alpha(blended, rgba.getchannel("A"))


# ---------------------------------------------------------------------------
# geometry effects
# ---------------------------------------------------------------------------


def _invert(image: Image.Image, params: Params) -> Image.Image:
    return _invert_rgba(_as_rgba(image))


def _flip_horizontal(image: Image.Image, params: Params) -> Image.Image:
    return ImageOps.mirror(_as_rgba(image))


def _flip_vertical(image: Image.Image, params: Params) -> Image.Image:
    return ImageOps.flip(_as_rgba(image))


def _rotate_clockwise(image: Image.Image, params: Params) -> Image.Image:
    return _as_rgba(image).transpose(Image.Transpose.ROTATE_270)


def _rotate_counterclockwise(image: Image.Image, params: Params) -> Image.Image:
    return _as_rgba(image).transpose(Image.Transpose.ROTATE_90)


def _rotate_free(image: Image.Image, params: Params) -> Image.Image:
    angle = _clamp_float(params.get("angle"), 90.0, -360.0, 360.0)
    fill = _rgba_tuple(params.get("background"), (0, 0, 0, 0))
    expand = bool(params.get("expand", True))
    return _as_rgba(image).rotate(
        -angle,
        resample=Image.Resampling.BICUBIC,
        expand=expand,
        fillcolor=fill,
    )


def _mirror_left(image: Image.Image, params: Params) -> Image.Image:
    return _mirror_half(_as_rgba(image), "left")


def _mirror_right(image: Image.Image, params: Params) -> Image.Image:
    return _mirror_half(_as_rgba(image), "right")


def _mirror_top(image: Image.Image, params: Params) -> Image.Image:
    return _mirror_half(_as_rgba(image), "top")


def _mirror_bottom(image: Image.Image, params: Params) -> Image.Image:
    return _mirror_half(_as_rgba(image), "bottom")


def resolve_scale_target(
    size: tuple[int, int],
    *,
    ratio: float | None,
    width: int | None,
    height: int | None,
    max_side: int,
) -> tuple[int, int]:
    """Turn a user scale request into a bounded pixel size, preserving aspect when needed."""

    source_width, source_height = size
    if ratio is not None:
        target_width = max(1, round(source_width * ratio))
        target_height = max(1, round(source_height * ratio))
    elif width and height:
        target_width, target_height = max(1, width), max(1, height)
    elif width:
        target_width = max(1, width)
        target_height = max(1, round(source_height * target_width / source_width))
    elif height:
        target_height = max(1, height)
        target_width = max(1, round(source_width * target_height / source_height))
    else:
        raise MediaOperationError("请给出缩放比例或目标尺寸，例如「缩放 0.5」或「缩放 640x480」")
    limit = max(16, int(max_side))
    longest = max(target_width, target_height)
    if longest > limit:
        shrink = limit / longest
        target_width = max(1, round(target_width * shrink))
        target_height = max(1, round(target_height * shrink))
    return target_width, target_height


def _scale(image: Image.Image, params: Params) -> Image.Image:
    target = params.get("target")
    if not (isinstance(target, (tuple, list)) and len(target) == 2):
        target = resolve_scale_target(
            image.size,
            ratio=params.get("ratio"),
            width=params.get("width"),
            height=params.get("height"),
            max_side=_clamp_int(params.get("max_side"), 1280, 16, 8192),
        )
    width, height = max(1, int(target[0])), max(1, int(target[1]))
    return _as_rgba(image).resize((width, height), _resample())


def _border(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    width = _clamp_int(params.get("width"), max(4, min(rgba.size) // 24), 1, 120)
    color = _rgba_tuple(params.get("color"), (255, 255, 255, 255))
    return ImageOps.expand(rgba, border=width, fill=color)


def _rounded_mask(size: tuple[int, int], radius: int, supersample: int = 4) -> Image.Image:
    width, height = size
    big = Image.new("L", (width * supersample, height * supersample), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, width * supersample - 1, height * supersample - 1),
        radius=max(1, radius * supersample),
        fill=255,
    )
    return big.resize((width, height), _resample())


def _rounded(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    percent = _clamp_float(params.get("percent"), 12.0, 1.0, 50.0)
    radius = max(1, round(min(rgba.size) * percent / 100))
    mask = _rounded_mask(rgba.size, radius)
    result = rgba.copy()
    result.putalpha(ImageChops.multiply(rgba.getchannel("A"), mask))
    return result


def _circle(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    side = min(rgba.size)
    left = (rgba.width - side) // 2
    top = (rgba.height - side) // 2
    square = rgba.crop((left, top, left + side, top + side))
    supersample = 4
    big = Image.new("L", (side * supersample, side * supersample), 0)
    ImageDraw.Draw(big).ellipse((0, 0, side * supersample - 1, side * supersample - 1), fill=255)
    mask = big.resize((side, side), _resample())
    result = square.copy()
    result.putalpha(ImageChops.multiply(square.getchannel("A"), mask))
    return result


# 抠白判据。纯白背景的特征是「三通道都高」且「几乎没有色偏」，缺一不可。
# 旧实现拿 max(R,G,B) 当白度，于是任何一个通道饱和到 255 的浅色都会被当成背景
# 抹掉：粉紫 (255,201,255)、淡蓝紫 (207,210,255) 全部 alpha=0，动漫立绘整张淡
# 化成线稿（实测一张白底立绘抠完只剩 4.7% 像素是不透明的）。现在改用
# min(R,G,B) 当白度，再按色度 chroma = max-min 反向惩罚，只要带彩色就保留。
_DEWHITE_CHROMA_WEIGHT = 2.0
# 判「能否从画布边缘走到这里」时把白的标准放宽一档，免得抗锯齿灰边把漫水填充堵死。
_DEWHITE_REACH_SLACK = 26.0
# 行分段数量的保险丝：噪点图可能把段数炸开，这时放弃连通性限制退回全图抠白。
_DEWHITE_SEGMENT_BUDGET = 400_000


def _numpy() -> Any:
    """Return numpy when available; it ships with imageio but stays optional here."""

    try:
        import numpy
    except ImportError:  # pragma: no cover - numpy ships with imageio
        return None
    return numpy


def _flag(value: Any, default: bool) -> bool:
    """Read a checkbox-ish parameter that may arrive as a JSON bool or as text."""

    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"0", "false", "no", "off", "否", "关", "不"}:
            return False
        if text in {"1", "true", "yes", "on", "是", "开", "要"}:
            return True
        return default
    return bool(value)


def _dewhite_thresholds(tolerance: int) -> tuple[float, float]:
    """Map the 0~90 tolerance onto (cut, band) of the whiteness ramp.

    Whiteness at or above 「cut」 becomes fully transparent, 「cut - band」 and below
    stays fully opaque, and the span in between is a soft edge. tolerance=0 keeps
    the cut at 255 so that only literal (255, 255, 255) disappears.
    """

    cut = 255.0 - tolerance * 105.0 / 100.0
    band = 10.0 + tolerance * 0.55
    return cut, band


def _row_segments(mask: Any, numpy: Any) -> list[list[tuple[int, int]]] | None:
    """Split each row of a boolean mask into [start, end) runs of True."""

    height, width = mask.shape
    padded = numpy.zeros((height, width + 2), dtype=numpy.int8)
    padded[:, 1:-1] = mask
    edges = numpy.diff(padded, axis=1)
    total = 0
    rows: list[list[tuple[int, int]]] = []
    for y in range(height):
        row = edges[y]
        starts = numpy.flatnonzero(row > 0)
        ends = numpy.flatnonzero(row < 0)
        total += len(starts)
        if total > _DEWHITE_SEGMENT_BUDGET:
            return None
        rows.append([(int(a), int(b)) for a, b in zip(starts, ends, strict=True)])
    return rows


def _border_reachable(mask: Any, numpy: Any) -> Any:
    """4-connected flood fill of 「mask」 seeded from every canvas border pixel.

    Working on row runs instead of pixels is what makes this affordable: a flat
    background has a handful of runs per row, so the Python-level walk touches
    thousands of runs rather than millions of pixels.
    """

    height, width = mask.shape
    segments = _row_segments(mask, numpy)
    if segments is None:
        return numpy.ones((height, width), dtype=bool)

    reach = numpy.zeros((height, width), dtype=bool)
    seen: set[tuple[int, int]] = set()
    stack: list[tuple[int, int]] = []

    def _seed(y: int, index: int) -> None:
        key = (y, index)
        if key not in seen:
            seen.add(key)
            stack.append(key)

    for edge_row in {0, height - 1}:
        for index in range(len(segments[edge_row])):
            _seed(edge_row, index)
    for y in range(height):
        for index, (start, end) in enumerate(segments[y]):
            if start == 0 or end >= width:
                _seed(y, index)

    while stack:
        y, index = stack.pop()
        start, end = segments[y][index]
        reach[y, start:end] = True
        for neighbour in (y - 1, y + 1):
            if not 0 <= neighbour < height:
                continue
            # Runs are sorted, so stop as soon as they start past this one.
            for other, (a, b) in enumerate(segments[neighbour]):
                if a >= end:
                    break
                if start < b:
                    _seed(neighbour, other)
    return reach


def _dewhite_ramp(cut: float, band: float) -> list[int]:
    """Lookup table turning a 0~255 whiteness value into the alpha we keep."""

    scale = 255.0 / max(1.0, band)
    return [max(0, min(255, round((cut - value) * scale))) for value in range(256)]


def _dewhite_without_numpy(rgba: Image.Image, cut: float, band: float) -> Image.Image:
    """Pure-PIL fallback: same whiteness formula, no connectivity and no despill."""

    red, green, blue = rgba.convert("RGB").split()
    low = ImageChops.darker(ImageChops.darker(red, green), blue)
    high = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    chroma = ImageChops.subtract(high, low)
    # whiteness = low - chroma * 2, clamped at 0 by ImageChops (which is fine:
    # anything that lands below zero is decisively not background white).
    whiteness = ImageChops.subtract(ImageChops.subtract(low, chroma), chroma)
    mask = whiteness.point(_dewhite_ramp(cut, band))
    result = rgba.copy()
    result.putalpha(ImageChops.multiply(rgba.getchannel("A"), mask))
    return result


def _dewhite(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    tolerance = _clamp_int(params.get("tolerance"), 24, 0, 90)
    scope = str(params.get("scope") or "edge").strip().lower()
    if scope not in {"edge", "all"}:
        scope = "edge"
    feather = _clamp_int(params.get("feather"), 1, 0, 6)
    despill = _flag(params.get("despill"), True)
    cut, band = _dewhite_thresholds(tolerance)

    numpy = _numpy()
    if numpy is None:
        return _dewhite_without_numpy(rgba, cut, band)

    pixels = numpy.asarray(rgba, dtype=numpy.int16)
    red = pixels[..., 0]
    green = pixels[..., 1]
    blue = pixels[..., 2]
    low = numpy.minimum(numpy.minimum(red, green), blue).astype(numpy.float32)
    high = numpy.maximum(numpy.maximum(red, green), blue).astype(numpy.float32)
    whiteness = low - (high - low) * _DEWHITE_CHROMA_WEIGHT

    keep = numpy.clip((cut - whiteness) * (255.0 / max(1.0, band)), 0.0, 255.0)
    if scope == "edge":
        # Only background that the canvas border can actually reach may go away,
        # so white socks, white hair and eye whites keep their pixels.
        candidate = whiteness >= (cut - band - _DEWHITE_REACH_SLACK)
        keep = numpy.where(_border_reachable(candidate, numpy), keep, 255.0)
    alpha = numpy.minimum(pixels[..., 3].astype(numpy.float32), keep)

    channels = pixels[..., :3].astype(numpy.float32)
    if despill:
        # Half-transparent edge pixels are the subject mixed with white paper.
        # Undo that mix so the cut-out keeps its colour instead of a pale halo.
        soft = (alpha > 8.0) & (alpha < 250.0)
        if bool(soft.any()):
            coverage = (alpha[soft] / 255.0)[:, None]
            recovered = (channels[soft] - 255.0 * (1.0 - coverage)) / coverage
            channels[soft] = numpy.clip(recovered, 0.0, 255.0)

    output = numpy.empty(pixels.shape, dtype=numpy.uint8)
    output[..., :3] = numpy.rint(channels).astype(numpy.uint8)
    output[..., 3] = numpy.rint(alpha).astype(numpy.uint8)
    result = Image.fromarray(output, "RGBA")
    if feather:
        # A hair of blur on alpha only, which eats JPEG speckle along the cut.
        result.putalpha(
            result.getchannel("A").filter(ImageFilter.GaussianBlur(feather * 0.5))
        )
    return result


# ---------------------------------------------------------------------------
# glitch / retro effects (frame aware, deterministic per frame index)
# ---------------------------------------------------------------------------


def _frame_rng(params: Params, salt: int) -> random.Random:
    seed = params.get("seed")
    base = 0x9E3779B9 if seed is None else int(seed) & 0xFFFFFFFF
    index = int(params.get("_index", 0))
    return random.Random((base * 1000003) ^ (index * 2654435761) ^ salt)


def _glitch(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    intensity = _clamp_int(params.get("intensity"), 5, 1, 10)
    width, height = rgba.size
    rng = _frame_rng(params, 0x5171)

    red, green, blue, alpha = rgba.split()
    shift = max(1, round(width * intensity / 320))
    red = ImageChops.offset(red, -shift, 0)
    blue = ImageChops.offset(blue, shift, 0)
    result = Image.merge("RGBA", (red, green, blue, alpha))

    slices = intensity * 3
    max_offset = max(2, round(width * intensity / 90))
    for _ in range(slices):
        band_height = rng.randint(2, max(3, height // 14))
        top = rng.randint(0, max(0, height - band_height))
        offset = rng.randint(-max_offset, max_offset)
        if offset == 0:
            continue
        box = (0, top, width, min(height, top + band_height))
        band = result.crop(box)
        result.paste(ImageChops.offset(band, offset, 0), box)

    if intensity >= 6:
        scanlines = Image.new("L", (1, 2), 0)
        scanlines.putpixel((0, 0), 255)
        scanlines.putpixel((0, 1), 210)
        overlay = scanlines.resize((width, height), Image.Resampling.NEAREST)
        rgb = result.convert("RGB")
        darkened = Image.new("RGB", (width, height), (0, 0, 0))
        result = _merge_alpha(Image.composite(rgb, darkened, overlay), result.getchannel("A"))
    return result


def _scanline(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    strength = _clamp_float(params.get("strength"), 0.35, 0.05, 0.9)
    width, height = rgba.size
    pattern = Image.new("L", (1, 3), 255)
    pattern.putpixel((0, 1), int(255 * (1.0 - strength)))
    mask = pattern.resize((width, height), Image.Resampling.NEAREST)
    rgb = rgba.convert("RGB")
    darkened = Image.new("RGB", (width, height), (0, 0, 0))
    return _merge_alpha(Image.composite(rgb, darkened, mask), rgba.getchannel("A"))


# ---------------------------------------------------------------------------
# text overlays
# ---------------------------------------------------------------------------


def _wrap_text(text: str, font: Any, max_width: int, drawer: ImageDraw.ImageDraw) -> list[str]:
    """Wrap on word boundaries when possible, falling back to per-character breaks (CJK)."""

    def _fits(candidate: str) -> bool:
        return drawer.textlength(candidate, font=font) <= max_width

    lines: list[str] = []
    for raw_line in text.replace("\r", "").split("\n"):
        if not raw_line.strip():
            lines.append("")
            continue
        current = ""
        for chunk in _tokenize_for_wrap(raw_line):
            trial = current + chunk
            if _fits(trial) or not current:
                current = trial
                continue
            lines.append(current.rstrip())
            current = chunk.lstrip()
        if current.strip() or not lines:
            lines.append(current.rstrip())
    return lines or [""]


def _tokenize_for_wrap(line: str) -> list[str]:
    """Split into wrap units: latin words stay together, CJK breaks per glyph."""

    tokens: list[str] = []
    buffer = ""
    for char in line:
        if char.isascii() and (char.isalnum() or char in "-_'\"@#/\\.,:;!?()[]{}"):
            buffer += char
            continue
        if buffer:
            tokens.append(buffer)
            buffer = ""
        tokens.append(char)
    if buffer:
        tokens.append(buffer)
    return tokens


def _caption_font(image: Image.Image, params: Params) -> Any:
    ratio = _clamp_float(params.get("size_ratio"), 0.11, 0.03, 0.4)
    base = max(16, round(min(image.size) * ratio))
    base = min(base, 220)
    return load_font(base, hint=params.get("font_hint"))


_CAPTION_LAYOUTS: tuple[str, ...] = ("inline", "plate", "shade", "band")


def _caption_layout(params: Params) -> str:
    """Resolve the caption backdrop style, tolerating the legacy ``band`` bool.

    Older callers (and saved WebUI presets) only knew ``band: true/false``; that
    spelling keeps working and maps onto the two extremes of the new scale.
    """

    raw = params.get("layout")
    if raw is None or str(raw).strip() == "":
        return "band" if bool(params.get("band", False)) else "inline"
    key = str(raw).strip().lower()
    if key in _CAPTION_LAYOUTS:
        return key
    if key in {"true", "1", "yes", "on"}:
        return "band"
    if key in {"false", "0", "no", "off", "none"}:
        return "inline"
    raise MediaOperationError(
        "排版只能写 内嵌 / 底板 / 渐隐 / 色带（inline / plate / shade / band）"
    )


def _caption_text_box(
    probe: ImageDraw.ImageDraw,
    lines: Sequence[str],
    font: Any,
    canvas_size: tuple[int, int],
    origin_y: int,
    line_height: int,
    gap: int,
    align: str,
    margin: int,
) -> tuple[int, int, int, int]:
    """Bounding box of the drawn text block, padded out into a backdrop plate."""

    width, height = canvas_size
    text_width = max([probe.textlength(line, font=font) for line in lines] or [0.0])
    pad_x = max(6, round(line_height * 0.42))
    pad_y = max(4, round(line_height * 0.24))
    # Font line metrics reserve room for descenders and diacritics that CJK
    # glyphs never use, so measure the real ink instead of the nominal block —
    # otherwise the plate hangs well below the last baseline.
    last_y = origin_y + (len(lines) - 1) * (line_height + gap)
    ink_top = probe.textbbox((0, origin_y), lines[0], font=font)[1]
    ink_bottom = probe.textbbox((0, last_y), lines[-1], font=font)[3]
    if align == "left":
        left = margin - pad_x
    elif align == "right":
        left = width - margin - text_width - pad_x
    else:
        left = (width - text_width) / 2 - pad_x
    # Keep a hairline of the original frame visible so the plate reads as an
    # overlay rather than a crop of the artwork.
    inset = max(0, round(margin * 0.35))
    return (
        max(inset, round(left)),
        max(inset, round(ink_top - pad_y)),
        min(width - inset, round(left + text_width + pad_x * 2)),
        min(height - inset, round(ink_bottom + pad_y)),
    )


def _caption_plate(
    canvas: Image.Image, box: tuple[int, int, int, int], params: Params
) -> Image.Image:
    """Rounded solid plate right behind the text — the cleanest "inside" look."""

    color = _rgba_tuple(params.get("plate_color"), (16, 16, 20, 255))
    opacity = _clamp_int(params.get("plate_opacity"), 70, 0, 100)
    if opacity <= 0 or box[2] <= box[0] or box[3] <= box[1]:
        return canvas
    alpha = round(min(255, color[3]) * opacity / 100)
    radius = max(6, round((box[3] - box[1]) * 0.26))
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        box, radius=radius, fill=(color[0], color[1], color[2], alpha)
    )
    return Image.alpha_composite(canvas, layer)


def _caption_shade(
    canvas: Image.Image,
    position: str,
    origin_y: int,
    block_height: int,
    margin: int,
    params: Params,
) -> Image.Image:
    """Soft one-directional scrim so text stays legible without a hard edge."""

    color = _rgba_tuple(params.get("plate_color"), (0, 0, 0, 255))
    opacity = _clamp_int(params.get("plate_opacity"), 62, 0, 100)
    if opacity <= 0:
        return canvas
    peak = round(min(255, color[3]) * opacity / 100)
    width, height = canvas.size
    if position.startswith("top"):
        start = 0
        end = min(height, origin_y + block_height + margin * 2)
        span = max(2, end - start)
        values = [round(peak * (1 - index / (span - 1))) for index in range(span)]
    elif position.startswith("bottom"):
        start = max(0, origin_y - margin * 2)
        end = height
        span = max(2, end - start)
        values = [round(peak * index / (span - 1)) for index in range(span)]
    else:
        # A tight band around centred text reads as a hard streak, so give the
        # falloff several extra margins of room on both sides.
        feather = max(margin * 3, round(block_height * 0.9))
        start = max(0, origin_y - feather)
        end = min(height, origin_y + block_height + feather)
        span = max(2, end - start)
        centre = (span - 1) / 2
        values = [
            round(peak * (1 - abs(index - centre) / centre) ** 1.6)
            for index in range(span)
        ]
    column = Image.new("L", (1, span))
    column.putdata(values)
    scrim = Image.new("RGBA", (width, span), (color[0], color[1], color[2], 255))
    scrim.putalpha(column.resize((width, span)))
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(scrim, (0, start))
    return Image.alpha_composite(canvas, layer)


def _caption(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    text = str(params.get("text") or "").strip()
    if not text:
        raise MediaOperationError("请给出要写的文字")
    position = str(params.get("position") or "bottom")
    layout = _caption_layout(params)
    fill = _rgba_tuple(params.get("color"), (255, 255, 255, 255))
    stroke = _rgba_tuple(params.get("stroke_color"), (0, 0, 0, 255))

    font = _caption_font(rgba, params)
    probe = ImageDraw.Draw(rgba)
    margin = max(8, round(min(rgba.size) * 0.035))
    lines = _wrap_text(text, font, max(32, rgba.width - margin * 2), probe)
    ascent, descent = _font_metrics(font)
    line_height = ascent + descent
    gap = max(2, round(line_height * 0.16))
    block_height = line_height * len(lines) + gap * (len(lines) - 1)

    # "band" is the only layout that grows the canvas; every other layout draws
    # strictly inside the original frame so animations keep their geometry.
    if layout == "band" and position in {"top", "bottom"}:
        band_color = _rgba_tuple(params.get("band_color"), (255, 255, 255, 255))
        band_height = block_height + margin * 2
        canvas = Image.new("RGBA", (rgba.width, rgba.height + band_height), band_color)
        if position == "top":
            canvas.paste(rgba, (0, band_height), rgba)
            origin_y = margin
        else:
            canvas.paste(rgba, (0, 0), rgba)
            origin_y = rgba.height + margin
        drawer = ImageDraw.Draw(canvas)
        _draw_lines(
            drawer,
            lines,
            font,
            canvas.width,
            origin_y,
            line_height,
            gap,
            _rgba_tuple(params.get("band_text_color"), (24, 24, 28, 255)),
            None,
            0,
        )
        return canvas

    origin_y = _text_block_origin(position, rgba.height, block_height, margin)
    align = _text_align(position)
    canvas = rgba.copy()
    stroke_width = max(2, round(line_height * 0.09))

    if layout == "plate":
        box = _caption_text_box(
            probe,
            lines,
            font,
            rgba.size,
            origin_y,
            line_height,
            gap,
            align,
            margin,
        )
        canvas = _caption_plate(canvas, box, params)
        # The plate already carries the contrast; a heavy outline would muddy it.
        stroke_width = max(1, round(line_height * 0.035))
    elif layout == "shade":
        canvas = _caption_shade(canvas, position, origin_y, block_height, margin, params)
        stroke_width = max(1, round(line_height * 0.05))

    drawer = ImageDraw.Draw(canvas)
    _draw_lines(
        drawer,
        lines,
        font,
        canvas.width,
        origin_y,
        line_height,
        gap,
        fill,
        stroke,
        stroke_width,
        align=align,
        margin=margin,
    )
    return canvas


def _font_metrics(font: Any) -> tuple[int, int]:
    try:
        ascent, descent = font.getmetrics()
        return int(ascent), int(descent)
    except AttributeError:
        size = int(getattr(font, "size", 16) or 16)
        return size, max(2, size // 4)


def _text_block_origin(position: str, height: int, block_height: int, margin: int) -> int:
    if position.startswith("top"):
        return margin
    if position.startswith("bottom"):
        return max(margin, height - block_height - margin)
    return max(margin, (height - block_height) // 2)


def _text_align(position: str) -> str:
    if position.endswith("_left"):
        return "left"
    if position.endswith("_right"):
        return "right"
    return "center"


def _draw_lines(
    drawer: ImageDraw.ImageDraw,
    lines: Sequence[str],
    font: Any,
    canvas_width: int,
    origin_y: int,
    line_height: int,
    gap: int,
    fill: tuple[int, int, int, int],
    stroke: tuple[int, int, int, int] | None,
    stroke_width: int,
    align: str = "center",
    margin: int = 0,
) -> None:
    for index, line in enumerate(lines):
        text_width = drawer.textlength(line, font=font)
        if align == "left":
            x = margin
        elif align == "right":
            x = max(margin, canvas_width - margin - text_width)
        else:
            x = max(0, (canvas_width - text_width) / 2)
        y = origin_y + index * (line_height + gap)
        if stroke and stroke_width > 0:
            drawer.text((x, y), line, font=font, fill=fill, stroke_width=stroke_width, stroke_fill=stroke)
        else:
            drawer.text((x, y), line, font=font, fill=fill)


def _watermark(image: Image.Image, params: Params) -> Image.Image:
    rgba = _as_rgba(image)
    text = str(params.get("text") or "").strip()
    if not text:
        raise MediaOperationError("请给出水印文字")
    position = str(params.get("position") or "bottom_right")
    opacity = _clamp_int(params.get("opacity"), 45, 5, 100)
    color = _rgba_tuple(params.get("color"), (255, 255, 255, 255))
    alpha = round(255 * opacity / 100)
    fill = (color[0], color[1], color[2], min(alpha, color[3]))

    size_ratio = _clamp_float(params.get("size_ratio"), 0.06, 0.02, 0.3)
    font = load_font(max(12, min(160, round(min(rgba.size) * size_ratio))), hint=params.get("font_hint"))
    overlay = Image.new("RGBA", rgba.size, (0, 0, 0, 0))
    drawer = ImageDraw.Draw(overlay)

    if position == "tile":
        return Image.alpha_composite(rgba, _tiled_watermark(rgba.size, text, font, fill))

    margin = max(6, round(min(rgba.size) * 0.03))
    ascent, descent = _font_metrics(font)
    text_width = drawer.textlength(text, font=font)
    text_height = ascent + descent
    if position.startswith("top"):
        y = margin
    elif position.startswith("bottom"):
        y = max(margin, rgba.height - text_height - margin)
    else:
        y = max(margin, (rgba.height - text_height) // 2)
    if position.endswith("_left"):
        x = margin
    elif position.endswith("_right"):
        x = max(margin, rgba.width - text_width - margin)
    else:
        x = max(0, (rgba.width - text_width) / 2)
    shadow = (0, 0, 0, min(alpha, 150))
    drawer.text((x, y), text, font=font, fill=fill, stroke_width=max(1, text_height // 22), stroke_fill=shadow)
    return Image.alpha_composite(rgba, overlay)


def _tiled_watermark(
    size: tuple[int, int],
    text: str,
    font: Any,
    fill: tuple[int, int, int, int],
) -> Image.Image:
    width, height = size
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    text_width = max(1, round(probe.textlength(text, font=font)))
    ascent, descent = _font_metrics(font)
    text_height = ascent + descent
    pad_x = max(24, text_width // 2)
    pad_y = max(24, text_height)
    stamp = Image.new("RGBA", (text_width + pad_x, text_height + pad_y), (0, 0, 0, 0))
    ImageDraw.Draw(stamp).text((pad_x // 2, pad_y // 2), text, font=font, fill=fill)
    stamp = stamp.rotate(30, resample=Image.Resampling.BICUBIC, expand=True)
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    step_x, step_y = stamp.width, stamp.height
    for row, y in enumerate(range(-step_y, height + step_y, step_y)):
        offset = (row % 2) * (step_x // 2)
        for x in range(-step_x + offset, width + step_x, step_x):
            overlay.alpha_composite(stamp, (x, y))
    return overlay


# ---------------------------------------------------------------------------
# effect registry
# ---------------------------------------------------------------------------


def _spec(
    key: str,
    label: str,
    transform: FrameTransform,
    static_format: str = "PNG",
) -> tuple[str, EffectSpec]:
    return key, EffectSpec(key=key, label=label, transform=transform, static_format=static_format)


FRAME_EFFECTS: dict[str, EffectSpec] = dict(
    (
        _spec("grayscale", "黑白", _on_rgb(_grayscale), "JPEG"),
        _spec("sepia", "怀旧", _on_rgb(_sepia), "JPEG"),
        _spec("blur", "模糊", _on_rgb(_blur)),
        _spec("pixelate", "像素化", _pixelate),
        _spec("sharpen", "锐化", _on_rgb(_sharpen)),
        _spec("adjust", "调色", _on_rgb(_adjust)),
        _spec("emboss", "浮雕", _on_rgb(_emboss), "JPEG"),
        _spec("posterize", "色阶", _on_rgb(_posterize)),
        _spec("line_art", "线稿", _on_rgb(_line_art), "JPEG"),
        _spec("vignette", "暗角", _vignette),
        _spec("glitch", "故障", _glitch),
        _spec("scanline", "扫描线", _scanline),
        _spec("invert", "反色", _invert),
        _spec("flip_h", "左右翻转", _flip_horizontal),
        _spec("flip_v", "上下翻转", _flip_vertical),
        _spec("rotate_cw", "顺时针", _rotate_clockwise),
        _spec("rotate_ccw", "逆时针", _rotate_counterclockwise),
        _spec("rotate", "旋转", _rotate_free),
        _spec("mirror_left", "左对称", _mirror_left),
        _spec("mirror_right", "右对称", _mirror_right),
        _spec("mirror_top", "上对称", _mirror_top),
        _spec("mirror_bottom", "下对称", _mirror_bottom),
        _spec("scale", "缩放", _scale),
        _spec("border", "描边", _border),
        _spec("rounded", "圆角", _rounded),
        _spec("circle", "裁圆", _circle),
        _spec("dewhite", "抠白", _dewhite),
        _spec("caption", "配字", _caption),
        _spec("watermark", "水印", _watermark),
    )
)


def effect_keys() -> tuple[str, ...]:
    return tuple(FRAME_EFFECTS)


def apply_frame_effect(
    data: bytes,
    effect: str,
    params: Params | None,
    options: MediaOptions,
    *,
    output_format: str | None = None,
    static_format: str | None = None,
    over_budget: str = "raise",
) -> tuple[bytes, str]:
    """Run a registered per-frame effect over static images or every animation frame."""

    spec = FRAME_EFFECTS.get(effect)
    if spec is None:
        raise MediaOperationError(f"未知的图片效果：{effect}")

    frames, durations, animated = _animation_frames(data, options)
    total = len(frames)
    processed: list[Image.Image] = []
    for index, frame in enumerate(frames):
        # Per frame, not per call: a 200-frame effect is where the budget actually
        # goes, and stopping at frame 40 keeps 160 frames of RGBA unallocated.
        check_deadline()
        frame_params = dict(params or {})
        frame_params.setdefault("max_side", options.max_side)
        frame_params["_index"] = index
        frame_params["_total"] = total
        processed.append(_as_rgba(spec.transform(frame, frame_params)))
    processed = _normalise_sizes(processed)

    if animated:
        target = (output_format or "GIF").upper()
        payload, reduced = encode_animation(
            processed, durations, options, target, over_budget=over_budget
        )
        note = "，已自动压缩" if reduced else ""
        return payload, f"✅ {spec.label}完成（{total} 帧，{target}，{_format_file_size(len(payload))}{note}）"

    payload = encode_static(processed[0], static_format or spec.static_format)
    width, height = processed[0].size
    return payload, f"✅ {spec.label}完成（{width}x{height}，{_format_file_size(len(payload))}）"


def _normalise_sizes(frames: list[Image.Image]) -> list[Image.Image]:
    """Effects such as 旋转 can change the canvas size; pad every frame to the largest box."""

    if len(frames) <= 1:
        return frames
    widths = {frame.width for frame in frames}
    heights = {frame.height for frame in frames}
    if len(widths) == 1 and len(heights) == 1:
        return frames
    target_width, target_height = max(widths), max(heights)
    normalised: list[Image.Image] = []
    for frame in frames:
        canvas = Image.new("RGBA", (target_width, target_height), (0, 0, 0, 0))
        canvas.paste(frame, ((target_width - frame.width) // 2, (target_height - frame.height) // 2), frame)
        normalised.append(canvas)
    return normalised


# ---------------------------------------------------------------------------
# animation level operations
# ---------------------------------------------------------------------------


def _require_animated(data: bytes, options: MediaOptions, action: str):
    frames, durations, animated = _animation_frames(data, options)
    if not animated or len(frames) < 2:
        raise MediaOperationError(f"{action}需要动图（GIF / APNG / 动态 WebP）")
    return frames, durations


def boomerang(
    data: bytes,
    options: MediaOptions,
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Append a reversed copy so the animation plays forward and back seamlessly."""

    frames, durations = _require_animated(data, options, "回旋")
    middle_frames = frames[1:-1][::-1]
    middle_durations = durations[1:-1][::-1]
    combined = frames + middle_frames
    combined_durations = durations + middle_durations
    if len(combined) > options.max_frames:
        keep = max(2, options.max_frames)
        step = len(combined) / keep
        indices = sorted({min(len(combined) - 1, int(index * step)) for index in range(keep)})
        combined = [combined[index] for index in indices]
        combined_durations = [combined_durations[index] for index in indices]
    payload, reduced = encode_animation(combined, combined_durations, options, output_format.upper())
    note = "，已自动压缩" if reduced else ""
    return payload, f"✅ 回旋完成（{len(frames)} 帧 → {len(combined)} 帧{note}）"


def drop_frames(
    data: bytes,
    options: MediaOptions,
    keep_every: int,
    *,
    keep_duration: bool = True,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Keep one frame out of every 「keep_every」, folding dropped time into the survivors."""

    keep_every = _clamp_int(keep_every, 2, 2, 12)
    frames, durations = _require_animated(data, options, "抽帧")
    kept_frames: list[Image.Image] = []
    kept_durations: list[int] = []
    bucket = 0
    for index, frame in enumerate(frames):
        if index % keep_every == 0:
            kept_frames.append(frame)
            kept_durations.append(durations[index] + bucket)
            bucket = 0
        elif keep_duration:
            bucket += durations[index]
    if bucket and kept_durations:
        kept_durations[-1] += bucket
    if len(kept_frames) < 2:
        raise MediaOperationError("抽帧后剩余帧不足，请调小间隔")
    kept_durations = [max(20, min(10_000, value)) for value in kept_durations]
    payload, reduced = encode_animation(kept_frames, kept_durations, options, output_format.upper())
    note = "，已自动压缩" if reduced else ""
    return payload, f"✅ 抽帧完成（每 {keep_every} 帧留 1，{len(frames)} → {len(kept_frames)} 帧{note}）"


def interpolate_frames(
    data: bytes,
    options: MediaOptions,
    factor: int,
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Insert cross-faded in-between frames so playback looks smoother at the same speed."""

    factor = _clamp_int(factor, 2, 2, 4)
    frames, durations = _require_animated(data, options, "补帧")
    projected = (len(frames) - 1) * factor + 1
    if projected > options.max_frames:
        raise MediaOperationError(
            f"补帧后会有 {projected} 帧，超过上限 {options.max_frames} 帧，请先抽帧或降低倍数"
        )
    frames = _normalise_sizes(list(frames))
    result_frames: list[Image.Image] = []
    result_durations: list[int] = []
    for index in range(len(frames) - 1):
        current, following = frames[index], frames[index + 1]
        slot = max(20, durations[index]) / factor
        for step in range(factor):
            if step == 0:
                result_frames.append(current)
            else:
                result_frames.append(Image.blend(current, following, step / factor))
            result_durations.append(max(20, round(slot)))
    result_frames.append(frames[-1])
    result_durations.append(max(20, durations[-1]))
    payload, reduced = encode_animation(result_frames, result_durations, options, output_format.upper())
    note = "，已自动压缩" if reduced else ""
    return payload, f"✅ 补帧完成（x{factor}，{len(frames)} → {len(result_frames)} 帧{note}）"


def set_loop_count(
    data: bytes,
    options: MediaOptions,
    loop: int,
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Rewrite the loop counter; 0 means play forever."""

    loop = _clamp_int(loop, 0, 0, 65_535)
    frames, durations = _require_animated(data, options, "定循环")
    payload, reduced = encode_animation(frames, durations, options, output_format.upper(), loop=loop)
    note = "，已自动压缩" if reduced else ""
    label = "无限循环" if loop == 0 else f"播放 {loop} 次后停住"
    return payload, f"✅ 循环设置完成（{label}{note}）"


_SHRINK_PLANS: tuple[tuple[float, int, int], ...] = (
    (1.00, 256, 1),
    (0.90, 200, 1),
    (0.80, 160, 1),
    (0.70, 128, 1),
    (0.70, 96, 2),
    (0.60, 80, 2),
    (0.50, 64, 2),
    (0.50, 48, 3),
    (0.40, 32, 3),
    (0.32, 24, 4),
)


def shrink_animation(
    data: bytes,
    options: MediaOptions,
    target_bytes: int,
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Search a small, deterministic ladder of quality plans for the first fit under the target."""

    target_bytes = max(64 * 1024, int(target_bytes))
    frames, durations = _require_animated(data, options, "动图瘦身")
    original = len(data)
    if original <= target_bytes:
        return data, (
            f"✅ 原图已经只有 {_format_file_size(original)}，小于目标 "
            f"{_format_file_size(target_bytes)}，无需瘦身"
        )
    best: bytes | None = None
    best_plan: tuple[float, int, int] | None = None
    for scale, colors, step in _SHRINK_PLANS:
        plan_frames = frames[::step]
        plan_durations = [sum(durations[index : index + step]) or durations[index] for index in range(0, len(durations), step)]
        plan_durations = [max(20, min(10_000, value)) for value in plan_durations]
        if len(plan_frames) < 2:
            continue
        if scale < 1.0:
            plan_frames = [
                frame.resize(
                    (max(1, round(frame.width * scale)), max(1, round(frame.height * scale))),
                    _resample(),
                )
                for frame in plan_frames
            ]
        budget = MediaOptions(
            max_side=options.max_side,
            max_frames=options.max_frames,
            gif_max_colors=colors,
            max_output_bytes=target_bytes,
        )
        # This function *is* the size ladder, so it wants best-effort bytes back
        # rather than an error on the rungs that overshoot.
        payload, _ = encode_animation(
            plan_frames, plan_durations, budget, output_format.upper(), over_budget="allow"
        )
        if best is None or len(payload) < len(best):
            best, best_plan = payload, (scale, colors, step)
        if len(payload) <= target_bytes:
            break
    if best is None or best_plan is None:
        raise MediaOperationError("动图瘦身失败，源文件可能已损坏")
    if len(best) >= original:
        return data, (
            f"✅ 重新编码反而变大了（{_format_file_size(original)} → {_format_file_size(len(best))}），"
            "已保留原图"
        )
    scale, colors, step = best_plan
    verdict = "达到目标" if len(best) <= target_bytes else "已尽力压缩"
    return best, (
        f"✅ 动图瘦身{verdict}（{_format_file_size(original)} → {_format_file_size(len(best))}，"
        f"缩放 {scale:.2f}、{colors} 色、每 {step} 帧留 1）"
    )


def convert_format(
    data: bytes,
    options: MediaOptions,
    output_format: str,
) -> tuple[bytes, str]:
    """Convert between animated containers, or flatten an animation to a still frame."""

    target = (output_format or "GIF").upper()
    frames, durations, animated = _animation_frames(data, options)
    if target in {"PNG", "JPEG", "JPG"}:
        payload = encode_static(frames[0], "JPEG" if target in {"JPEG", "JPG"} else "PNG")
        source = "动图首帧" if animated else "图片"
        return payload, f"✅ 已转为 {target}（{source}，{_format_file_size(len(payload))}）"
    if target not in {"GIF", "APNG", "WEBP"}:
        raise MediaOperationError("只支持转成 gif / apng / webp / png / jpg")
    if not animated:
        frames = frames * 2
        durations = [max(100, durations[0])] * 2
    payload, reduced = encode_animation(frames, durations, options, target)
    note = "，已自动压缩" if reduced else ""
    return payload, f"✅ 已转为 {target}（{len(frames)} 帧，{_format_file_size(len(payload))}{note}）"


def collage_images(
    images: Sequence[bytes],
    options: MediaOptions,
    rows: int,
    columns: int,
    gap: int = 0,
    background: tuple[int, int, int, int] = (255, 255, 255, 255),
) -> tuple[bytes, str]:
    """Lay still images out on a grid, letterboxing each cell to keep aspect ratios."""

    if not images:
        raise MediaOperationError("请至少提供 2 张图片")
    rows = max(1, int(rows))
    columns = max(1, int(columns))
    if rows * columns < len(images):
        raise MediaOperationError(f"{rows}x{columns} 放不下 {len(images)} 张图")
    gap = max(0, min(64, int(gap)))

    loaded = [fit_within(_first_frame(payload, options), options.max_side) for payload in images]
    cell_width = max(frame.width for frame in loaded)
    cell_height = max(frame.height for frame in loaded)
    limit = options.max_side
    scale = min(1.0, limit / max(1, cell_width * columns), limit / max(1, cell_height * rows))
    if scale < 1.0:
        cell_width = max(1, round(cell_width * scale))
        cell_height = max(1, round(cell_height * scale))

    total_width = cell_width * columns + gap * (columns + 1)
    total_height = cell_height * rows + gap * (rows + 1)
    canvas = Image.new("RGBA", (total_width, total_height), background)
    for index, frame in enumerate(loaded):
        row, column = divmod(index, columns)
        fitted = _fit_into_cell(frame, cell_width, cell_height)
        origin_x = gap + column * (cell_width + gap) + (cell_width - fitted.width) // 2
        origin_y = gap + row * (cell_height + gap) + (cell_height - fitted.height) // 2
        canvas.alpha_composite(fitted, (origin_x, origin_y))
    payload = encode_static(canvas, "PNG")
    return payload, f"✅ 拼图完成（{rows}x{columns}，{total_width}x{total_height}，{_format_file_size(len(payload))}）"


def _first_frame(data: bytes, options: MediaOptions) -> Image.Image:
    frames, _, _ = _animation_frames(data, options, indices=[0])
    return frames[0]


def _fit_into_cell(frame: Image.Image, cell_width: int, cell_height: int) -> Image.Image:
    ratio = min(cell_width / frame.width, cell_height / frame.height)
    width = max(1, round(frame.width * ratio))
    height = max(1, round(frame.height * ratio))
    return _as_rgba(frame).resize((width, height), _resample())


def animation_to_sprite_sheet(
    data: bytes,
    options: MediaOptions,
    columns: int | None = None,
) -> tuple[bytes, str]:
    """Pack every frame into one contact sheet so it can be shipped as a single PNG."""

    frames, _, animated = _animation_frames(data, options)
    if not animated or len(frames) < 2:
        raise MediaOperationError("导出精灵图需要动图（GIF / APNG / 动态 WebP）")
    count = len(frames)
    if columns is None or columns <= 0:
        columns = max(1, min(count, math.ceil(math.sqrt(count))))
    columns = max(1, min(count, int(columns)))
    rows = math.ceil(count / columns)

    cell_width = max(frame.width for frame in frames)
    cell_height = max(frame.height for frame in frames)
    scale = min(1.0, options.max_side * 2 / max(1, cell_width * columns), options.max_side * 2 / max(1, cell_height * rows))
    if scale < 1.0:
        cell_width = max(1, round(cell_width * scale))
        cell_height = max(1, round(cell_height * scale))

    canvas = Image.new("RGBA", (cell_width * columns, cell_height * rows), (0, 0, 0, 0))
    for index, frame in enumerate(frames):
        row, column = divmod(index, columns)
        fitted = _fit_into_cell(frame, cell_width, cell_height)
        canvas.alpha_composite(
            fitted,
            (column * cell_width + (cell_width - fitted.width) // 2, row * cell_height + (cell_height - fitted.height) // 2),
        )
    payload = encode_static(canvas, "PNG")
    return payload, (
        f"✅ 精灵图导出完成（{rows}x{columns}，共 {count} 帧，"
        f"单格 {cell_width}x{cell_height}，{_format_file_size(len(payload))}）\n"
        f"用「精灵图 {rows}x{columns}」可以还原成动图"
    )


def animation_to_video(
    data: bytes,
    options: MediaOptions,
    *,
    fps: int | None = None,
    container: str = "mp4",
    prefer_subprocess: bool = True,
) -> tuple[bytes, str]:
    """Re-encode an animation as video, which most chat clients preview inline.

    Two engines sit behind this one call:

    * ffmpeg out-of-process (default when the binary is there).  It streams frames,
      so peak memory tracks resolution rather than frame count, and the cost lands
      in a child process instead of the bot heap.  It is also the only path that
      can emit WebM.
    * The in-process imageio writer, kept as a fallback so the command still works
      when ffmpeg is missing or has been switched off in the config.
    """

    wanted = str(container).strip().lower() or "mp4"
    if prefer_subprocess and ffmpeg_ops.available():
        return ffmpeg_ops.animation_to_video(data, options, fps=fps, container=wanted)
    if wanted != "mp4":
        raise MediaOperationError("WebM 需要 ffmpeg 加速，请先在配置里打开或安装 imageio[ffmpeg]")

    if imageio is None:
        raise MediaOperationError("缺少 imageio[ffmpeg]，无法导出视频")
    try:
        import numpy
    except ImportError as exc:  # pragma: no cover - numpy ships with imageio
        raise MediaOperationError("缺少 numpy，无法导出视频") from exc

    import tempfile
    from pathlib import Path as _Path

    frames, durations = _require_animated(data, options, "动图转视频")
    average = sum(durations) / len(durations)
    target_fps = _clamp_int(fps if fps else round(1000 / max(20, average)), 12, 1, 50)

    # libx264 with yuv420p needs even dimensions.
    width = frames[0].width - (frames[0].width % 2)
    height = frames[0].height - (frames[0].height % 2)
    if width < 2 or height < 2:
        raise MediaOperationError("动图尺寸太小，无法导出视频")

    arrays = []
    for frame in frames:
        flattened = Image.new("RGB", frame.size, (0, 0, 0))
        flattened.paste(frame, mask=frame.getchannel("A"))
        if flattened.size != (width, height):
            flattened = flattened.resize((width, height), _resample())
        arrays.append(numpy.asarray(flattened))

    with tempfile.TemporaryDirectory(prefix="gif_toolbox_mp4_") as directory:
        output_path = _Path(directory) / "output.mp4"
        try:
            imageio.mimwrite(
                str(output_path),
                arrays,
                format="FFMPEG",
                fps=target_fps,
                codec="libx264",
                quality=7,
                macro_block_size=1,
                pixelformat="yuv420p",
            )
        except Exception as exc:
            raise MediaOperationError(f"视频编码失败：{exc}") from exc
        payload = output_path.read_bytes()

    if len(payload) > options.max_output_bytes * 4:
        raise MediaOperationError("导出的视频过大，请先给动图瘦身")
    return payload, (
        f"✅ 动图转视频完成（{len(frames)} 帧 · {width}x{height}@{target_fps}fps · MP4，"
        f"{_format_file_size(len(payload))}）"
    )


def select_frames(
    data: bytes,
    options: MediaOptions,
    indices: Iterable[int],
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Rebuild an animation from an explicit frame order (used by the WebUI frame editor)."""

    order = [int(value) for value in indices]
    if len(order) < 2:
        raise MediaOperationError("至少要保留 2 帧")
    if len(order) > options.max_frames:
        raise MediaOperationError(f"最多保留 {options.max_frames} 帧")
    frames, durations, _ = _animation_frames(data, options)
    total = len(frames)
    if any(index < 0 or index >= total for index in order):
        raise MediaOperationError(f"帧编号超出范围（共 {total} 帧）")
    picked = [frames[index] for index in order]
    picked_durations = [durations[index] for index in order]
    payload, reduced = encode_animation(picked, picked_durations, options, output_format.upper())
    note = "，已自动压缩" if reduced else ""
    return payload, f"✅ 帧序列已重建（{len(picked)} 帧{note}）"


def retime_animation(
    data: bytes,
    options: MediaOptions,
    durations_ms: Sequence[int],
    *,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Replace per-frame durations, letting the WebUI fine-tune timing frame by frame."""

    frames, _original, _ = _animation_frames(data, options)
    if len(durations_ms) != len(frames):
        raise MediaOperationError(f"时长数量（{len(durations_ms)}）与帧数（{len(frames)}）不一致")
    cleaned = [max(20, min(10_000, int(value))) for value in durations_ms]
    payload, reduced = encode_animation(frames, cleaned, options, output_format.upper())
    note = "，已自动压缩" if reduced else ""
    total = sum(cleaned)
    return payload, f"✅ 帧时长已更新（{len(frames)} 帧，总时长 {total / 1000:.2f}s{note}）"
