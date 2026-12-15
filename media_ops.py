"""CPU-bound image and animation operations for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
This file is a modified work based on shskjw/astrbot_plugin_gifcaijian and
includes non-meme transform functionality informed by
lirundong093-glitch/astrbot_plugin_pic_toolbox. It is licensed under the
GNU Affero General Public License v3.0 or later.
See LICENSE for the complete license text.
"""

from __future__ import annotations

import io
import math
import time
import warnings
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import (
    Image,
    ImageChops,
    ImageEnhance,
    ImageFilter,
    ImageOps,
    ImageStat,
    UnidentifiedImageError,
)
from PIL.Image import DecompressionBombError, DecompressionBombWarning

from .gif_timing import retime_gif

try:
    import imageio.v2 as imageio
except ImportError:  # pragma: no cover - exercised when optional video support is absent
    imageio = None


class MediaOperationError(ValueError):
    """A user-facing media processing error."""


class RenderTimeout(MediaOperationError):
    """The cooperative deadline expired, possibly during a size retry."""


@dataclass(frozen=True)
class MediaOptions:
    """Validated limits shared by media operations."""

    max_side: int = 1280
    max_frames: int = 160
    gif_max_colors: int = 256
    max_output_bytes: int = 10 * 1024 * 1024
    #: Total decoded work allowed for one animation, in megapixel-frames
    #: (width * height * frames / 1e6).  ``max_side`` and ``max_frames`` only
    #: bound one axis each, but it is their product that decides peak RSS:
    #: 1280x1280x160 is 262 MPx-frames and needs multiple gigabytes, while a
    #: typical chat GIF (300x300x30) is 2.7.  This is the single limit that
    #: stops one message from OOM-killing a small VPS.
    max_pixel_budget_mpx: float = 32.0
    auto_compress: bool = True
    compression_target_bytes: int = 0  # 0 follows the hard output limit.
    compression_min_scale: float = 0.45
    compression_min_colors: int = 128


# ---------------------------------------------------------------------------
# cooperative deadlines
# ---------------------------------------------------------------------------


class Deadline:
    """A wall-clock budget shared by every stage of one media operation."""

    __slots__ = ("expires_at", "label")

    def __init__(self, seconds: float, label: str = "处理") -> None:
        self.expires_at = time.monotonic() + max(0.1, float(seconds))
        self.label = label

    def remaining(self) -> float:
        """Seconds left before this operation has to give up."""

        return max(0.0, self.expires_at - time.monotonic())

    def expired(self) -> bool:
        return time.monotonic() >= self.expires_at

    def check(self) -> None:
        if self.expired():
            raise RenderTimeout(
                f"{self.label}超时。请稍后重试，或在「性能与缓存」中调高「处理超时」"
            )


#: Installed by ``render_gate`` around every offloaded render.  Without it a
#: worker thread keeps burning CPU and RAM long after the caller's
#: ``asyncio.wait_for`` already reported a timeout, so an impatient user who
#: retries three times ends up with three live encoders instead of one.
DEADLINE: ContextVar[Deadline | None] = ContextVar("gif_toolbox_deadline", default=None)


def check_deadline() -> None:
    """Abort the current operation when its shared deadline has passed."""

    deadline = DEADLINE.get()
    if deadline is not None:
        deadline.check()


def remaining_seconds() -> float | None:
    """Seconds left in the active deadline, or ``None`` when unbounded."""

    deadline = DEADLINE.get()
    return None if deadline is None else deadline.remaining()


def _size_text(size: int) -> str:
    """Compact byte size, kept local so this module stays dependency-free."""

    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f}MB"
    if size >= 1024:
        return f"{size / 1024:.0f}KB"
    return f"{size}B"


def _open_image(data: bytes) -> Image.Image:
    """Open an image while turning Pillow's unsafe-image errors into a stable error."""

    if not data:
        raise MediaOperationError("图片内容为空")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DecompressionBombWarning)
            image = Image.open(io.BytesIO(data))
            image.load()
        return image
    except (UnidentifiedImageError, DecompressionBombError, DecompressionBombWarning) as exc:
        raise MediaOperationError("文件不是可处理的图片，或图片像素过大") from exc
    except OSError as exc:
        raise MediaOperationError("图片无法读取，可能已损坏") from exc


def _resample() -> int:
    try:
        return Image.Resampling.LANCZOS
    except AttributeError:  # pragma: no cover - compatibility with older Pillow
        return Image.LANCZOS


def fit_within(image: Image.Image, max_side: int) -> Image.Image:
    """Return a copy that does not exceed max_side on either dimension."""

    if max_side < 16:
        raise MediaOperationError("最大边长不能小于 16 像素")
    image = image.convert("RGBA")
    width, height = image.size
    largest = max(width, height)
    if largest <= max_side:
        return image.copy()
    ratio = max_side / largest
    target = (max(1, round(width * ratio)), max(1, round(height * ratio)))
    return image.resize(target, _resample())


def _sample_indices(total: int, maximum: int) -> list[int]:
    if total <= 0:
        return []
    if total <= maximum:
        return list(range(total))
    if maximum <= 1:
        return [0]
    return sorted({round(index * (total - 1) / (maximum - 1)) for index in range(maximum)})


def _fitted_size(size: tuple[int, int], max_side: int) -> tuple[int, int]:
    """Predict :func:`fit_within` output size without touching pixel data."""

    width, height = max(1, int(size[0])), max(1, int(size[1]))
    largest = max(width, height)
    if largest <= max_side:
        return width, height
    ratio = max_side / largest
    return max(1, round(width * ratio)), max(1, round(height * ratio))


def pixel_budget_pixels(options: MediaOptions) -> float:
    """The decode budget expressed in raw pixels."""

    return max(1.0, float(options.max_pixel_budget_mpx)) * 1_000_000.0


def _budget_frame_count(pixels_per_frame: int, requested: int, limit: float) -> int:
    """Frames that fit the budget, never trimming below a usable floor."""

    allowed = int(limit // max(1, pixels_per_frame))
    if allowed >= requested:
        return requested
    # Below the floor a "successful" result would be useless, so let the side
    # length shrink instead of reducing an animation to a slideshow.
    floor = min(requested, max(8, requested // 4))
    return max(1, min(requested, max(allowed, floor)))


def plan_decode_budget(
    size: tuple[int, int],
    selected: list[int],
    options: MediaOptions,
    *,
    allow_frame_drop: bool = True,
) -> tuple[list[int], int]:
    """Trim frames and then side length until the decode fits the pixel budget.

    This runs *before* any pixel is decoded, which is the only place a guard can
    still help: once 160 frames of 1280x1280 RGBA are resident the process has
    already committed to ~1 GB and no later ladder can win that back.
    """

    limit = pixel_budget_pixels(options)
    width, height = _fitted_size(size, options.max_side)
    count = len(selected)
    if allow_frame_drop and count > 1:
        allowed = _budget_frame_count(width * height, count, limit)
        if allowed < count:
            selected = [selected[position] for position in _sample_indices(count, allowed)]
            count = len(selected)
    side = options.max_side
    while count * width * height > limit and side > 16:
        side = max(16, int(side * 0.8))
        shrunk = _fitted_size(size, side)
        if shrunk == (width, height):
            break
        width, height = shrunk
    return selected, side


def _animation_frames(
    data: bytes,
    options: MediaOptions,
    indices: Iterable[int] | None = None,
) -> tuple[list[Image.Image], list[int], bool]:
    """Load composited frames, sampling all frames unless explicit indices are supplied."""

    image = _open_image(data)
    try:
        total = max(1, int(getattr(image, "n_frames", 1)))
        animated = bool(getattr(image, "is_animated", False) and total > 1)
        selected_indices = (
            _sample_indices(total, options.max_frames) if indices is None else list(indices)
        )
        if not selected_indices:
            raise MediaOperationError("图片中没有可用帧")
        if any(index < 0 or index >= total for index in selected_indices):
            raise MediaOperationError("动画帧索引超出范围")
        # Callers that pass explicit indices asked for those exact frames, so
        # only the side length may be reduced for them.
        selected_indices, side = plan_decode_budget(
            image.size, selected_indices, options, allow_frame_drop=indices is None
        )
        frames: list[Image.Image] = []
        durations: list[int] = []
        for index in selected_indices:
            check_deadline()
            image.seek(index)
            duration = int(image.info.get("duration", 100) or 100)
            frames.append(fit_within(image.copy(), side))
            durations.append(max(20, duration))
        if not frames:
            raise MediaOperationError("图片中没有可用帧")
        return frames, durations, animated
    except EOFError as exc:
        raise MediaOperationError("动画帧数据不完整") from exc
    finally:
        image.close()


def _animation_info(data: bytes) -> tuple[int, bool]:
    """Read animation metadata without decoding every source frame."""

    image = _open_image(data)
    try:
        total = max(1, int(getattr(image, "n_frames", 1)))
        return total, bool(getattr(image, "is_animated", False) and total > 1)
    finally:
        image.close()


def _frames_have_alpha(frames: list[Image.Image]) -> bool:
    """Report whether any frame needs a transparent palette slot.

    The previous implementation built ``[frame.convert("RGBA") for frame in frames]``
    just to answer this one question, which doubled peak RSS for the entire clip
    before a single byte was encoded.  Reading the alpha band costs one channel
    image per frame and is released immediately.
    """

    for frame in frames:
        check_deadline()
        if frame.mode in {"RGBA", "LA", "PA"}:
            if frame.getchannel("A").getextrema()[0] < 255:
                return True
        elif "transparency" in frame.info:
            return True
    return False


def _palette_frame(frame: Image.Image, colors: int, reserve_alpha: bool) -> Image.Image:
    """Quantize one RGBA frame for GIF, reserving index 255 for alpha if needed."""

    if not reserve_alpha:
        # Quantizing RGBA directly selects fast octree, causing visible colour
        # bands even with 256 slots. Opaque frames should use RGB median cut.
        return frame.convert("RGB").convert(
            "P",
            palette=Image.Palette.ADAPTIVE,
            colors=max(2, min(256, colors)),
        )
    # GIF has only one binary transparency index. Reserve 255 so visible
    # colors cannot be mistaken for transparent pixels after quantization.
    alpha = frame.getchannel("A")
    rgb = Image.new("RGB", frame.size, (0, 0, 0))
    rgb.paste(frame, mask=alpha)
    palette_frame = rgb.convert(
        "P",
        palette=Image.Palette.ADAPTIVE,
        colors=max(1, min(255, colors - 1)),
    )
    palette_frame.paste(255, mask=alpha.point(lambda value: 255 if value < 128 else 0))
    return palette_frame


def _iter_prepared_frames(frames: list[Image.Image], scale: float) -> Iterator[Image.Image]:
    """Lazily yield RGBA frames at ``scale``, keeping deliberate repeats intact.

    Pillow folds byte-identical consecutive frames into one, which silently
    breaks effects that repeat a frame on purpose. A two-pixel corner marker is
    visually negligible but survives palette quantisation more reliably than a
    single-channel nudge.

    Nothing is collected into a list here. The encoder keeps its own copy of
    every frame it accepts, so the old "resize into a list, convert into another
    list, quantize into a third list" pipeline held three full copies of the
    animation at once for no benefit.
    """

    previous_bytes: bytes | None = None
    compare = len(frames) > 1
    for index, source in enumerate(frames):
        check_deadline()
        frame = source
        if scale != 1.0:
            frame = frame.resize(
                (max(1, round(frame.width * scale)), max(1, round(frame.height * scale))),
                _resample(),
            )
        if frame.mode != "RGBA":
            frame = frame.convert("RGBA")
        if not compare:
            yield frame
            continue
        frame_bytes = frame.tobytes()
        if previous_bytes is not None and frame_bytes == previous_bytes:
            if frame is source:
                # Never mutate a frame the caller still owns.
                frame = frame.copy()
            marker_x = max(0, frame.width - 1)
            marker_y = max(0, frame.height - 1)
            red, green, blue, _ = frame.getpixel((marker_x, marker_y))
            marker = (
                (red + 97 * index) % 256,
                (green + 57 * index) % 256,
                (blue + 23 * index) % 256,
                255,
            )
            frame.putpixel((marker_x, marker_y), marker)
            if frame.width > 1:
                frame.putpixel((marker_x - 1, marker_y), marker)
            frame_bytes = frame.tobytes()
        previous_bytes = frame_bytes
        yield frame


@dataclass(frozen=True)
class _PreparedFrameTail:
    """PNG inspects append_images twice; a one-shot generator loses all frames.

    Recreate the bounded iterator instead of retaining another full frame list.
    """

    frames: list[Image.Image]
    scale: float

    def __iter__(self) -> Iterator[Image.Image]:
        prepared = _iter_prepared_frames(self.frames, self.scale)
        next(prepared)
        return prepared


def _gif_palette_frames(
    frames: list[Image.Image], scale: float, colors: int, reserve_alpha: bool
) -> Iterator[Image.Image]:
    """Reuse indexed frames on the return leg of a boomerang.

    Only identical source objects are reusable. Distinct images with matching
    pixels still go through the usual duplicate-frame marker logic.
    """
    half = len(frames) // 2
    mirror = (
        half >= 2
        and len(frames) % 2 == 0
        and all(frames[i] is frames[-i] for i in range(1, half))
        and len({id(frame) for frame in frames[: half + 1]}) == half + 1
    )
    forward = frames[: half + 1] if mirror else frames
    returning = []
    for index, frame in enumerate(_iter_prepared_frames(forward, scale)):
        # Lanczos creates many intermediate colors. Learn a suitable palette
        # from a bounded sample, then map the full frame to it. Flat artwork
        # and transparent frames retain their existing exact/alpha paths.
        if (
            scale < 1.0
            and not reserve_alpha
            and frame.width * frame.height >= 65536
            and frame.getcolors(colors) is None
        ):
            rgb = frame.convert("RGB")
            sample = rgb.copy()
            sample.thumbnail((128, 128), Image.Resampling.NEAREST)
            # Palette builders favor different color distributions. Choose
            # from a tiny preview by reconstruction error so gradients and
            # photographic frames each get a suitable palette quickly.
            palette = None
            palette_error = float("inf")
            for method in (
                Image.Quantize.MEDIANCUT,
                Image.Quantize.MAXCOVERAGE,
                Image.Quantize.FASTOCTREE,
            ):
                candidate = sample.quantize(colors=colors, method=method)
                preview = sample.quantize(palette=candidate, dither=Image.Dither.NONE).convert(
                    "RGB"
                )
                difference = ImageChops.difference(sample, preview)
                stats = ImageStat.Stat(difference)
                error = sum(value * value for value in stats.rms)
                if error < palette_error:
                    palette = candidate
                    palette_error = error
            assert palette is not None
            indexed = rgb.quantize(palette=palette, dither=Image.Dither.NONE)
        else:
            indexed = _palette_frame(frame, colors, reserve_alpha)
        if mirror and 0 < index < half:
            returning.append(indexed)
        yield indexed
    while returning:
        check_deadline()
        yield returning.pop()


def _encode_animation_once(
    frames: list[Image.Image],
    durations: list[int],
    output_format: str,
    colors: int,
    loop: int = 0,
    scale: float = 1.0,
) -> bytes:
    if not frames:
        raise MediaOperationError("没有可写入的动画帧")

    format_name = output_format.upper()
    if format_name not in {"GIF", "APNG", "WEBP"}:
        format_name = "GIF"
    duration_arg: int | list[int] = durations[0] if len(set(durations)) == 1 else durations
    output = io.BytesIO()
    prepared = _iter_prepared_frames(frames, scale)

    try:
        if format_name == "GIF":
            reserve_alpha = _frames_have_alpha(frames)
            palette_frames = _gif_palette_frames(frames, scale, colors, reserve_alpha)
            first = next(palette_frames)
            save_kwargs: dict[str, Any] = {
                "save_all": True,
                "append_images": palette_frames,
                "duration": duration_arg,
                "loop": max(0, int(loop)),
                "disposal": 2 if reserve_alpha else 1,
                "optimize": False,
            }
            if reserve_alpha:
                save_kwargs["transparency"] = 255
            first.save(output, format="GIF", **save_kwargs)
        elif format_name == "APNG":
            first = next(prepared)
            first.save(
                output,
                format="PNG",
                save_all=True,
                append_images=_PreparedFrameTail(frames, scale),
                duration=duration_arg,
                loop=max(0, int(loop)),
                disposal=2,
            )
        else:
            first = next(prepared)
            first.save(
                output,
                format="WEBP",
                save_all=True,
                append_images=prepared,
                duration=duration_arg,
                loop=max(0, int(loop)),
                lossless=False,
                quality=80,
                method=4,
            )
    except OSError as exc:
        raise MediaOperationError("动画编码失败") from exc
    return output.getvalue()


def _encode_budget_scale(frames: list[Image.Image], options: MediaOptions) -> float:
    """Extra downscale for frame lists that were built in-process.

    拼图 / 精灵图 / 多图合成 assemble their own canvases and never pass through
    the decode guard, so a 20-image collage could still hand the encoder more
    pixels than the machine can hold.
    """

    total = sum(frame.width * frame.height for frame in frames)
    limit = pixel_budget_pixels(options)
    if total <= limit:
        return 1.0
    return max(0.2, (limit / total) ** 0.5)


def encode_animation(
    frames: list[Image.Image],
    durations: list[int],
    options: MediaOptions,
    output_format: str = "GIF",
    loop: int = 0,
    *,
    over_budget: str = "raise",
) -> tuple[bytes, bool]:
    """Encode an animation and make bounded, deterministic reductions when needed.

    Pass ``over_budget="allow"`` when the caller runs its own size ladder and
    wants best-effort bytes back (动图瘦身, WebUI 预览). Everyone else gets a
    clear error instead of an oversized payload the platform would reject.
    """

    if len(frames) != len(durations):
        raise MediaOperationError("动画帧和时长数量不一致")
    if not frames:
        raise MediaOperationError("没有可写入的动画帧")

    budget_scale = _encode_budget_scale(frames, options)
    best = b""
    best_reduced = budget_scale < 1.0
    rung_seconds = 0.0
    target = compression_target(options)
    plans = compression_ladder(options, output_format)
    next_scale = 1.0
    for index, (scale, colors) in enumerate(plans):
        if scale > next_scale and scale > plans[-1][0]:
            continue
        remaining = remaining_seconds()
        if (
            best
            and len(best) <= options.max_output_bytes
            and remaining is not None
            and remaining <= max(2.0, rung_seconds + 0.5)
        ):
            break
        started = time.monotonic()
        try:
            check_deadline()
            result = _encode_animation_once(
                frames, durations, output_format, colors, loop, scale * budget_scale
            )
        except RenderTimeout:
            if best and len(best) <= options.max_output_bytes:
                return best, best_reduced
            raise
        rung_seconds = max(rung_seconds, time.monotonic() - started)
        reduced = budget_scale < 1.0 or scale < 1.0 or colors < options.gif_max_colors
        if not best or len(result) < len(best):
            best, best_reduced = result, reduced
        if len(result) <= target:
            return result, reduced
        if output_format.upper() == "GIF" and len(result) > 2 * target and index + 1 < len(plans):
            # Estimate by area, trying the next *larger* rung for headroom.
            # Never skip the minimum size or any of the configured color steps.
            estimate = scale * math.sqrt(target / len(result))
            next_scale = min((s for s, _ in plans if s >= estimate), default=scale)

    if over_budget == "allow" or len(best) <= options.max_output_bytes:
        return best, best_reduced
    if not options.auto_compress:
        raise MediaOperationError(
            f"自动压缩已关闭，结果 {_size_text(len(best))} 超过 {_size_text(options.max_output_bytes)} 输出上限；"
            "请降低尺寸/帧率、开启 animation_auto_compress，或调大 max_output_mb"
        )
    raise MediaOperationError(
        f"已压到 {_size_text(len(best))}，仍超过 {_size_text(options.max_output_bytes)} 上限；"
        "试试更短的动图、更少的帧，或调大 max_output_mb"
    )


def compression_target(options: MediaOptions) -> int:
    if not options.auto_compress:
        return options.max_output_bytes
    return min(
        options.max_output_bytes, options.compression_target_bytes or options.max_output_bytes
    )


def compression_ladder(
    options: MediaOptions, output_format: str = "GIF"
) -> tuple[tuple[float, int], ...]:
    """Prefer keeping colours and timing; never silently drop animation frames."""
    colors = max(8, min(256, options.gif_max_colors))
    if not options.auto_compress:
        return ((1.0, colors),)
    minimum = max(0.2, min(1.0, options.compression_min_scale))
    scales = list(
        dict.fromkeys([1.0, *(s for s in (0.85, 0.70, 0.55, 0.45) if s > minimum), minimum])
    )
    plans = [(s, colors) for s in scales]
    if output_format.upper() == "GIF":
        floor = min(colors, max(8, options.compression_min_colors))
        plans += [
            (minimum, c) for c in (192, 160, 128, 96, 64, 48, 32, 16, 8) if floor < c < colors
        ]
        if floor < colors:
            plans.append((minimum, floor))
    return tuple(plans)


def change_gif_speed(
    data: bytes,
    factor: float,
    options: MediaOptions,
    allow_frame_drop: bool = False,
) -> tuple[bytes, str]:
    """Change GIF speed, optionally dropping frames once 20ms frame timing is reached."""

    # ``/减速 20`` is represented internally as a 0.05 playback factor.
    # Keep the public 0.1-20 command multiplier range usable in both directions.
    if not 0.05 <= factor <= 20:
        raise MediaOperationError("倍速必须在 0.05 到 20 之间")
    check_deadline()
    direct = retime_gif(
        data,
        factor,
        max_side=options.max_side,
        max_frames=options.max_frames,
        max_colors=options.gif_max_colors,
        max_pixels=pixel_budget_pixels(options),
        max_bytes=compression_target(options),
        allow_frame_drop=allow_frame_drop,
        check=check_deadline,
    )
    if direct is not None:
        result, source_duration, output_duration = direct
        actual_factor = source_duration / output_duration
        if actual_factor + 0.05 < factor:
            return result, f"✅ GIF 已调速至约 {actual_factor:g} 倍（受 20ms 最小帧间隔限制）"
        return result, f"✅ GIF 已调整为 {factor:g} 倍速度"
    frames, durations, animated = _animation_frames(data, options)
    if not animated:
        raise MediaOperationError("这不是 GIF/APNG/WebP 动图")

    adjusted = [max(20, round(duration / factor)) for duration in durations]
    source_duration = sum(durations)
    target_duration = source_duration / factor
    selected_indices = list(range(len(frames)))

    # A GIF frame cannot reliably use an interval below 20ms on common
    # platforms. When enabled, retain evenly spaced frames until the encoded
    # duration can approach the requested playback time without breaking that
    # minimum interval.
    if allow_frame_drop and sum(adjusted) > target_duration:
        average_adjusted = sum(adjusted) / len(adjusted)
        keep_count = max(1, min(len(frames), int(target_duration // average_adjusted)))
        selected_indices = _sample_indices(len(frames), keep_count)
        while len(selected_indices) > 1:
            selected_duration = sum(adjusted[index] for index in selected_indices)
            if selected_duration <= target_duration:
                break
            selected_indices = _sample_indices(len(frames), len(selected_indices) - 1)

    selected_frames = [frames[index] for index in selected_indices]
    selected_durations = [adjusted[index] for index in selected_indices]
    result, reduced = encode_animation(selected_frames, selected_durations, options, "GIF")
    output_duration = sum(selected_durations)
    actual_factor = source_duration / output_duration if output_duration else factor
    suffix = "，已为控制体积自动压缩" if reduced else ""
    if len(selected_indices) < len(frames):
        return (
            result,
            (
                "✅ GIF 已调速至 "
                f"约 {actual_factor:g} 倍（为突破 20ms 帧间隔，已均匀丢弃 "
                f"{len(frames) - len(selected_indices)} 帧）{suffix}"
            ),
        )
    if actual_factor + 0.05 < factor:
        return (
            result,
            f"✅ GIF 已调速至约 {actual_factor:g} 倍（受 20ms 最小帧间隔限制）{suffix}",
        )
    return result, f"✅ GIF 已调整为 {factor:g} 倍速度{suffix}"


def reverse_animation(data: bytes, options: MediaOptions) -> tuple[bytes, str]:
    """Reverse an animation while keeping every frame paired with its duration."""

    total, animated = _animation_info(data)
    frames, durations, _ = _animation_frames(data, options)
    if not animated:
        raise MediaOperationError("这不是 GIF/APNG/WebP 动图")

    result, reduced = encode_animation(frames[::-1], durations[::-1], options, "GIF")
    sampling = (
        f"（原始 {total} 帧，均匀采样为 {len(frames)} 帧）"
        if len(frames) < total
        else f"（{len(frames)} 帧）"
    )
    suffix = "，已为控制体积自动压缩" if reduced else ""
    return result, f"✅ 动图已倒放{sampling}{suffix}"


_CROP_ANCHORS: dict[str, tuple[str, str]] = {
    "top_left": ("left", "top"),
    "top": ("center", "top"),
    "top_right": ("right", "top"),
    "left": ("left", "center"),
    "center": ("center", "center"),
    "right": ("right", "center"),
    "bottom_left": ("left", "bottom"),
    "bottom": ("center", "bottom"),
    "bottom_right": ("right", "bottom"),
}

_CROP_ANCHOR_LABELS = {
    "top_left": "左上",
    "top": "上方",
    "top_right": "右上",
    "left": "左侧",
    "center": "居中",
    "right": "右侧",
    "bottom_left": "左下",
    "bottom": "下方",
    "bottom_right": "右下",
}


def _crop_offset(available: int, alignment: str) -> int:
    if alignment == "left" or alignment == "top":
        return 0
    if alignment == "right" or alignment == "bottom":
        return available
    return available // 2


def _anchored_crop_box(
    width: int,
    height: int,
    crop_width: int,
    crop_height: int,
    anchor: str,
) -> tuple[int, int, int, int]:
    try:
        horizontal, vertical = _CROP_ANCHORS[anchor]
    except KeyError as exc:
        raise MediaOperationError("不支持的裁剪位置") from exc
    if not 1 <= crop_width <= width or not 1 <= crop_height <= height:
        raise MediaOperationError("裁剪尺寸超出动图画布")
    x0 = _crop_offset(width - crop_width, horizontal)
    y0 = _crop_offset(height - crop_height, vertical)
    return x0, y0, x0 + crop_width, y0 + crop_height


def crop_animation(
    data: bytes,
    options: MediaOptions,
    *,
    aspect_ratio: tuple[int, int] | None = None,
    target_size: tuple[int, int] | None = None,
    margins: tuple[int, int, int, int] | None = None,
    anchor: str = "center",
) -> tuple[bytes, str]:
    """Crop every frame of an animation with one shared crop box.

    Exactly one of ``aspect_ratio``, ``target_size`` or ``margins`` must be
    supplied. The input is composited before cropping, so GIF disposal and
    transparency are preserved consistently across frames.
    """

    modes = sum(value is not None for value in (aspect_ratio, target_size, margins))
    if modes != 1:
        raise MediaOperationError("请指定一种动图裁剪方式")
    if anchor not in _CROP_ANCHORS:
        raise MediaOperationError("不支持的裁剪位置")
    frames, durations, animated = _animation_frames(data, options)
    if not animated:
        raise MediaOperationError("这不是 GIF/APNG/WebP 动图")

    width, height = frames[0].size
    if aspect_ratio is not None:
        ratio_width, ratio_height = aspect_ratio
        if ratio_width < 1 or ratio_height < 1:
            raise MediaOperationError("裁剪比例必须为正数")
        if width * ratio_height >= height * ratio_width:
            crop_width = max(1, min(width, height * ratio_width // ratio_height))
            crop_height = height
        else:
            crop_width = width
            crop_height = max(1, min(height, width * ratio_height // ratio_width))
        crop_box = _anchored_crop_box(width, height, crop_width, crop_height, anchor)
        detail = f"比例 {ratio_width}:{ratio_height}，{_CROP_ANCHOR_LABELS[anchor]}"
    elif target_size is not None:
        crop_width, crop_height = target_size
        if crop_width < 1 or crop_height < 1:
            raise MediaOperationError("裁剪尺寸必须为正数")
        crop_box = _anchored_crop_box(width, height, crop_width, crop_height, anchor)
        detail = f"尺寸 {crop_width}×{crop_height}，{_CROP_ANCHOR_LABELS[anchor]}"
    else:
        assert margins is not None
        left, top, right, bottom = margins
        if min(margins) < 0:
            raise MediaOperationError("边距不能为负数")
        crop_width = width - left - right
        crop_height = height - top - bottom
        if crop_width < 1 or crop_height < 1:
            raise MediaOperationError("边距超过动图画布")
        crop_box = (left, top, left + crop_width, top + crop_height)
        detail = f"边距 左{left} 上{top} 右{right} 下{bottom}"

    cropped = [frame.crop(crop_box) for frame in frames]
    output, reduced = encode_animation(cropped, durations, options, "GIF")
    suffix = "，已为控制体积自动压缩" if reduced else ""
    crop_width = crop_box[2] - crop_box[0]
    crop_height = crop_box[3] - crop_box[1]
    return (
        output,
        f"✅ 动图已整体裁剪为 {crop_width}×{crop_height}（{detail}，{len(cropped)} 帧）{suffix}",
    )


def trim_animation(
    data: bytes,
    options: MediaOptions,
    *,
    drop_first: int = 0,
    drop_last: int = 0,
    keep_range: tuple[int, int] | None = None,
) -> tuple[bytes, str]:
    """Remove leading/trailing frames or keep an inclusive, one-based frame range."""

    if drop_first < 0 or drop_last < 0:
        raise MediaOperationError("要移除的帧数不能为负数")
    if keep_range is not None and (drop_first or drop_last):
        raise MediaOperationError("保留范围不能和前后删帧同时使用")

    total, animated = _animation_info(data)
    if not animated:
        raise MediaOperationError("这不是 GIF/APNG/WebP 动图")

    if keep_range is not None:
        start_frame, end_frame = keep_range
        if start_frame < 1 or end_frame < 1 or start_frame > end_frame:
            raise MediaOperationError("保留帧范围无效")
        if end_frame > total:
            raise MediaOperationError(f"结束帧不能超过动图总帧数 {total}")
        keep_start = start_frame - 1
        keep_end = end_frame
        detail = f"已截取第 {start_frame} 至 {end_frame} 帧"
    else:
        keep_start = drop_first
        keep_end = total - drop_last
        actions: list[str] = []
        if drop_first:
            actions.append(f"移除前 {drop_first} 帧")
        if drop_last:
            actions.append(f"移除后 {drop_last} 帧")
        if not actions:
            raise MediaOperationError("请指定要移除的前帧、后帧或保留范围")
        detail = "、".join(actions)

    kept_count = keep_end - keep_start
    if kept_count < 2:
        raise MediaOperationError("截取后至少需要保留 2 帧动图")

    output_count = min(kept_count, options.max_frames)
    selected_indices = [keep_start + index for index in _sample_indices(kept_count, output_count)]
    frames, durations, _ = _animation_frames(data, options, selected_indices)
    output, reduced = encode_animation(frames, durations, options, "GIF")
    sampling = f"，已从保留范围均匀采样为 {len(frames)} 帧" if len(frames) < kept_count else ""
    suffix = "，已为控制体积自动压缩" if reduced else ""
    return output, f"✅ {detail}（保留 {kept_count}/{total} 帧）{sampling}{suffix}"


def _format_file_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size / (1024 * 1024):.2f} MiB"


def _format_duration(duration_ms: int) -> str:
    if duration_ms < 1000:
        return f"{duration_ms} ms"
    if duration_ms < 60_000:
        return f"{duration_ms / 1000:.2f} 秒"
    minutes, milliseconds = divmod(duration_ms, 60_000)
    return f"{minutes} 分 {milliseconds / 1000:.2f} 秒"


def inspect_animation(data: bytes, duration_sample_limit: int = 5_000) -> str:
    """Return safe, human-readable container and frame metadata for an image."""

    if duration_sample_limit < 1:
        raise MediaOperationError("信息读取的抽样帧数必须至少为 1")
    image = _open_image(data)
    try:
        metadata = dict(image.info)
        format_name = image.format or "未知"
        width, height = image.size
        total = max(1, int(getattr(image, "n_frames", 1)))
        animated = bool(getattr(image, "is_animated", False) and total > 1)
        sampled_indices = _sample_indices(total, min(total, duration_sample_limit))
        durations: list[int] = []
        for index in sampled_indices:
            image.seek(index)
            duration = int(image.info.get("duration", metadata.get("duration", 0)) or 0)
            durations.append(max(0, duration))

        loop = metadata.get("loop")
        if loop is None:
            loop_text = "未声明"
        elif loop == 0:
            loop_text = "无限循环"
        else:
            loop_text = f"{loop} 次"
        has_transparency = "A" in image.getbands() or "transparency" in metadata
        lines = [
            "✅ 动图信息",
            f"格式：{format_name}",
            f"尺寸：{width}×{height} px",
            f"文件大小：{_format_file_size(len(data))}",
            f"颜色模式：{image.mode}",
            f"透明度：{'有' if has_transparency else '无'}",
            f"动画：{'是' if animated else '否'}",
            f"帧数：{total}",
            f"循环：{loop_text}",
        ]
        if "version" in metadata:
            lines.append(f"容器版本：{metadata['version']}")
        if durations:
            average_duration = sum(durations) / len(durations)
            duration_prefix = (
                "帧时长" if len(durations) == total else f"帧时长（抽样 {len(durations)}/{total}）"
            )
            lines.append(
                f"{duration_prefix}：{min(durations)} 到 {max(durations)} ms，平均 {average_duration:.1f} ms"
            )
            if len(durations) == total:
                total_duration = sum(durations)
                lines.append(f"总时长：{_format_duration(total_duration)}")
                if total_duration > 0:
                    lines.append(f"平均帧率：{total * 1000 / total_duration:.2f} FPS")
        if "background" in metadata:
            lines.append(f"背景索引：{metadata['background']}")
        if "transparency" in metadata:
            lines.append(f"透明色索引：{metadata['transparency']}")
        if "dpi" in metadata:
            dpi = metadata["dpi"]
            if isinstance(dpi, tuple) and len(dpi) >= 2:
                lines.append(f"DPI：{dpi[0]:g}×{dpi[1]:g}")
        comment = metadata.get("comment")
        if isinstance(comment, bytes):
            lines.append(f"注释：{len(comment)} 字节")
        elif isinstance(comment, str) and comment:
            lines.append(f"注释：{len(comment.encode('utf-8'))} 字节")
        if metadata:
            lines.append("元数据键：" + "、".join(sorted(str(key) for key in metadata)))
        return "\n".join(lines)
    except EOFError as exc:
        raise MediaOperationError("动画帧数据不完整") from exc
    finally:
        image.close()


def _invert_rgba(image: Image.Image) -> Image.Image:
    red, green, blue, alpha = image.convert("RGBA").split()
    inverted = ImageOps.invert(Image.merge("RGB", (red, green, blue)))
    return Image.merge("RGBA", (*inverted.split(), alpha))


def _mirror_half(image: Image.Image, keep: str) -> Image.Image:
    """Mirror one half of an RGBA image while preserving odd-size centre pixels."""

    image = image.convert("RGBA")
    width, height = image.size
    result = Image.new("RGBA", image.size)
    if keep == "left":
        half_width = (width + 1) // 2
        half = image.crop((0, 0, half_width, height))
        result.alpha_composite(half, (0, 0))
        if width > 1:
            mirrored = half.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            result.alpha_composite(
                mirrored.crop((width % 2, 0, half_width, height)), (half_width, 0)
            )
    elif keep == "right":
        half_width = (width + 1) // 2
        x0 = width - half_width
        half = image.crop((x0, 0, width, height))
        if width > 1:
            mirrored = half.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            result.alpha_composite(mirrored.crop((0, 0, half_width - (width % 2), height)), (0, 0))
        result.alpha_composite(half, (x0, 0))
    elif keep == "top":
        half_height = (height + 1) // 2
        half = image.crop((0, 0, width, half_height))
        result.alpha_composite(half, (0, 0))
        if height > 1:
            mirrored = half.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            result.alpha_composite(
                mirrored.crop((0, height % 2, width, half_height)), (0, half_height)
            )
    elif keep == "bottom":
        half_height = (height + 1) // 2
        y0 = height - half_height
        half = image.crop((0, y0, width, height))
        if height > 1:
            mirrored = half.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            result.alpha_composite(mirrored.crop((0, 0, width, half_height - (height % 2))), (0, 0))
        result.alpha_composite(half, (0, y0))
    else:
        raise MediaOperationError("不支持的对称方向")
    return result


def transform_image(data: bytes, operation: str, options: MediaOptions) -> tuple[bytes, str]:
    """Apply a non-meme image transform to static or animated media."""

    transforms = {
        "invert": ("反色", _invert_rgba),
        "flip_horizontal": (
            "左右翻转",
            lambda image: image.convert("RGBA").transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        ),
        "flip_vertical": (
            "上下翻转",
            lambda image: image.convert("RGBA").transpose(Image.Transpose.FLIP_TOP_BOTTOM),
        ),
        "rotate_clockwise": (
            "顺时针旋转",
            lambda image: image.convert("RGBA").transpose(Image.Transpose.ROTATE_270),
        ),
        "rotate_counterclockwise": (
            "逆时针旋转",
            lambda image: image.convert("RGBA").transpose(Image.Transpose.ROTATE_90),
        ),
        "mirror_left": ("左对称", lambda image: _mirror_half(image, "left")),
        "mirror_right": ("右对称", lambda image: _mirror_half(image, "right")),
        "mirror_top": ("上对称", lambda image: _mirror_half(image, "top")),
        "mirror_bottom": ("下对称", lambda image: _mirror_half(image, "bottom")),
    }
    try:
        label, transform = transforms[operation]
    except KeyError as exc:
        raise MediaOperationError("不支持的图片变换") from exc

    frames, durations, animated = _animation_frames(data, options)
    transformed = [transform(frame) for frame in frames]
    if animated:
        result, reduced = encode_animation(transformed, durations, options, "GIF")
        suffix = "，已为控制体积自动压缩" if reduced else ""
        return result, f"✅ {label}完成（{len(transformed)} 帧）{suffix}"

    output = io.BytesIO()
    transformed[0].save(output, format="PNG")
    return output.getvalue(), f"✅ {label}完成"


def make_single_image_gif(
    data: bytes,
    duration_ms: int,
    frame_count: int,
    options: MediaOptions,
) -> tuple[bytes, str]:
    """Wrap the first frame of an image in an actual GIF animation."""

    if not 20 <= duration_ms <= 60_000:
        raise MediaOperationError("每帧时长必须在 20 到 60000 毫秒之间")
    if not 2 <= frame_count <= 12:
        raise MediaOperationError("GIF 帧数必须在 2 到 12 之间")
    frames, _, _ = _animation_frames(data, options)
    first = frames[0]
    repeated = [first.copy() for _ in range(frame_count)]
    result, reduced = encode_animation(
        repeated,
        [duration_ms] * frame_count,
        options,
        "GIF",
    )
    suffix = "，已为控制体积自动压缩" if reduced else ""
    return result, f"✅ 已转换为 GIF（{frame_count} 帧，每帧 {duration_ms}ms）{suffix}"


def sprite_sheet_to_animation(
    data: bytes,
    rows: int,
    columns: int,
    duration_ms: int,
    options: MediaOptions,
    output_format: str,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> tuple[bytes, str]:
    """Split a sprite sheet row-by-row and encode every tile as a frame."""

    if not 1 <= rows <= 30 or not 1 <= columns <= 30:
        raise MediaOperationError("网格行列数必须在 1 到 30 之间")
    if not 20 <= duration_ms <= 60_000:
        raise MediaOperationError("每帧时长必须在 20 到 60000 毫秒之间")
    image = fit_within(_open_image(data), options.max_side)
    left, top, right, bottom = margins
    if min(margins) < 0:
        raise MediaOperationError("边距不能为负数")
    usable_width = image.width - left - right
    usable_height = image.height - top - bottom
    if usable_width < columns or usable_height < rows:
        raise MediaOperationError("边距或网格参数超过图片尺寸")

    tile_width = usable_width // columns
    tile_height = usable_height // rows
    frames: list[Image.Image] = []
    for row in range(rows):
        for column in range(columns):
            x0 = left + column * tile_width
            y0 = top + row * tile_height
            frames.append(image.crop((x0, y0, x0 + tile_width, y0 + tile_height)))
    if len(frames) > options.max_frames:
        frames = [frames[index] for index in _sample_indices(len(frames), options.max_frames)]
    output, reduced = encode_animation(
        frames,
        [duration_ms] * len(frames),
        options,
        output_format,
    )
    suffix = "，已自动压缩" if reduced else ""
    return output, f"✅ 精灵图已合成，共 {len(frames)} 帧{suffix}"


def multi_image_to_gif(
    images: Iterable[bytes],
    duration_ms: int,
    options: MediaOptions,
) -> tuple[bytes, str]:
    """Place multiple source images on a common canvas and create a GIF."""

    if not 20 <= duration_ms <= 60_000:
        raise MediaOperationError("每帧时长必须在 20 到 60000 毫秒之间")
    source_frames: list[Image.Image] = []
    for data in images:
        if len(source_frames) >= options.max_frames:
            break
        frames, _, _ = _animation_frames(data, options)
        source_frames.append(frames[0])
    if not source_frames:
        raise MediaOperationError("没有可用图片")

    width = max(frame.width for frame in source_frames)
    height = max(frame.height for frame in source_frames)
    frames: list[Image.Image] = []
    for frame in source_frames:
        canvas = Image.new("RGBA", (width, height), (255, 255, 255, 0))
        x = (width - frame.width) // 2
        y = (height - frame.height) // 2
        canvas.alpha_composite(frame.convert("RGBA"), (x, y))
        frames.append(canvas)

    output, reduced = encode_animation(frames, [duration_ms] * len(frames), options, "GIF")
    suffix = "，已自动压缩" if reduced else ""
    return output, f"✅ 已将 {len(frames)} 张图片合成为 GIF{suffix}"


def crop_grid(
    data: bytes,
    rows: int,
    columns: int,
    margins: tuple[int, int, int, int],
    max_parts: int,
    options: MediaOptions | None = None,
) -> list[bytes]:
    """Crop an image into a grid and return PNG parts.

    When options are supplied the source is first bounded by max_side so a
    huge upload cannot fan out into dozens of huge tiles.
    """

    if not 1 <= rows <= 20 or not 1 <= columns <= 20:
        raise MediaOperationError("网格行列数必须在 1 到 20 之间")
    if rows * columns > max_parts:
        raise MediaOperationError(f"分块数量不能超过 {max_parts}")
    if options is None:
        image = _open_image(data).convert("RGBA")
    else:
        image = fit_within(_open_image(data), options.max_side)
    left, top, right, bottom = margins
    if min(margins) < 0:
        raise MediaOperationError("边距不能为负数")
    width = image.width - left - right
    height = image.height - top - bottom
    if width < columns or height < rows:
        raise MediaOperationError("边距或网格参数超过图片尺寸")
    cell_width = width // columns
    cell_height = height // rows
    result: list[bytes] = []
    for row in range(rows):
        for column in range(columns):
            x0 = left + column * cell_width
            y0 = top + row * cell_height
            output = io.BytesIO()
            image.crop((x0, y0, x0 + cell_width, y0 + cell_height)).save(output, format="PNG")
            result.append(output.getvalue())
    return result


def decompose_animation(
    data: bytes,
    options: MediaOptions,
    indices: Iterable[int] | None = None,
) -> list[bytes]:
    """Turn an animated image into PNG frame bytes.

    Supplying indices exports only the requested zero-based frames, which keeps
    a long animation from exploding into a huge forward message.
    """

    frames, _, animated = _animation_frames(data, options)
    if not animated:
        raise MediaOperationError("这不是 GIF/APNG/WebP 动图")
    if indices is not None:
        wanted = [index for index in indices if 0 <= index < len(frames)]
        if not wanted:
            raise MediaOperationError("指定的帧编号超出了动图范围")
        frames = [frames[index] for index in wanted]
    result: list[bytes] = []
    for frame in frames:
        output = io.BytesIO()
        frame.save(output, format="PNG")
        result.append(output.getvalue())
    return result


def image_to_line_art(data: bytes, options: MediaOptions) -> bytes:
    """Apply a local, deterministic edge-detection line-art effect."""

    image = fit_within(_open_image(data), options.max_side).convert("RGB")
    edges = image.convert("L").filter(ImageFilter.FIND_EDGES)
    result = ImageEnhance.Contrast(ImageOps.invert(edges)).enhance(3.0)
    output = io.BytesIO()
    result.save(output, format="JPEG", quality=90)
    return output.getvalue()


def _age_one_frame(image: Image.Image, times: int) -> Image.Image:
    result = image.convert("RGB")
    for index in range(times):
        if index % 3 == 0:
            red, green, blue = result.split()
            green = green.point(lambda value: min(255, value + 2))
            red = red.point(lambda value: max(0, value - 1))
            blue = blue.point(lambda value: max(0, value - 1))
            result = Image.merge("RGB", (red, green, blue))
        buffer = io.BytesIO()
        result.save(buffer, format="JPEG", quality=max(25, 70 - index * 3))
        buffer.seek(0)
        with Image.open(buffer) as compressed:
            result = compressed.convert("RGB")
        if index % 3 == 0:
            result = result.filter(ImageFilter.GaussianBlur(radius=0.2 + index / 30))
        if index % 2 == 0:
            result = ImageEnhance.Color(result).enhance(0.985)
        else:
            result = ImageEnhance.Contrast(result).enhance(0.99)
    return result


def age_image(data: bytes, times: int, options: MediaOptions) -> tuple[bytes, str]:
    """Apply the upstream's repeated-forwarding meme effect to static or animated media."""

    times = max(1, min(50, times))
    frames, durations, animated = _animation_frames(data, options)
    aged = [_age_one_frame(frame, times) for frame in frames]
    if animated:
        output, reduced = encode_animation(aged, durations, options, "GIF")
        suffix = "，已自动压缩" if reduced else ""
        return output, f"✅ 动图做旧完成（{len(aged)} 帧，{times} 次）{suffix}"
    output = io.BytesIO()
    aged[0].save(output, format="JPEG", quality=max(30, 70 - times * 3))
    return output.getvalue(), f"✅ 图片做旧完成（{times} 次）"


def video_to_animation(
    source: Path,
    start_seconds: float,
    end_seconds: float | None,
    fps: int,
    scale: float,
    options: MediaOptions,
    output_format: str,
    max_duration_seconds: float,
    dither: str = "bayer",
) -> tuple[bytes, str]:
    """Extract a bounded clip, preferring the streaming global-palette GIF path."""

    if not source.is_file():
        raise MediaOperationError("视频文件不存在")
    if not math.isfinite(scale) or not 0.1 <= scale <= 1.0:
        raise MediaOperationError("缩放比例必须在 0.1 到 1.0 之间")
    if not math.isfinite(fps) or not 1 <= fps <= 60:
        raise MediaOperationError("帧率必须在 1 到 60 之间")
    # Lazy imports: ffmpeg_ops itself imports the shared MediaOptions above.
    from . import ffmpeg_ops
    from .video_gif import clip_window, conversion_note, convert_video_gif

    if output_format.upper() == "GIF" and ffmpeg_ops.available():
        return convert_video_gif(
            source, start_seconds, end_seconds, fps, scale, options, max_duration_seconds, dither
        )
    if imageio is None:
        raise MediaOperationError("缺少 imageio[ffmpeg]，无法处理视频")

    reader = None
    try:
        reader = imageio.get_reader(str(source), format="FFMPEG")
        metadata = reader.get_meta_data()
        source_fps = float(metadata.get("fps") or 30)
        duration = float(metadata.get("duration") or 0)
        start, span = clip_window(duration, start_seconds, end_seconds, max_duration_seconds)
        if not math.isfinite(source_fps) or source_fps <= 0:
            raise MediaOperationError("无法读取视频帧率")
        target_fps = min(source_fps, float(fps), 50.0, options.max_frames / span)
        count = max(1, min(options.max_frames, round(span * target_fps)))
        frames: list[Image.Image] = []
        memory_scaled = False
        for index in range(count):
            check_deadline()
            source_index = min(
                max(0, math.ceil(duration * source_fps) - 1),
                round((start + index * span / count) * source_fps),
            )
            frame = Image.fromarray(reader.get_data(source_index))
            ratio = min(scale, options.max_side / max(frame.size))
            budget_ratio = min(
                1.0, (pixel_budget_pixels(options) / (frame.width * frame.height * count)) ** 0.5
            )
            memory_scaled |= budget_ratio < ratio
            ratio = min(ratio, budget_ratio)
            frames.append(
                frame.resize(
                    (max(1, int(frame.width * ratio)), max(1, int(frame.height * ratio))),
                    _resample(),
                ).convert("RGBA")
            )
        # Round cumulative timestamps, not each duration: 12 FPS needs 80/90ms
        # GIF delays, otherwise an error accumulates on every frame.
        unit = 10 if output_format.upper() == "GIF" else 1
        stamps = [
            round(index * max(span * 1000, count * 20) / count / unit) * unit
            for index in range(count + 1)
        ]
        output, reduced = encode_animation(
            frames,
            [stamps[index + 1] - stamps[index] for index in range(count)],
            options,
            output_format,
        )
        return output, conversion_note(
            output, reduced=reduced or memory_scaled, options=options, details="Pillow 编码"
        )
    except MediaOperationError:
        raise
    except Exception as exc:
        raise MediaOperationError(f"视频处理失败：{exc}") from exc
    finally:
        if reader is not None:
            reader.close()
