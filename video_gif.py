"""Streaming, two-pass video-to-GIF conversion (no full clip in Python RAM).

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import io
import math
import tempfile
import time
from pathlib import Path

from PIL import Image

from . import ffmpeg_ops
from .media_ops import (
    MediaOperationError,
    MediaOptions,
    _size_text,
    check_deadline,
    compression_ladder,
    compression_target,
)


def clip_window(
    duration: float, start: float, end: float | None, limit: float
) -> tuple[float, float]:
    """Validate a bounded selection, returning its start and duration."""
    if not all(math.isfinite(v) for v in (duration, start, limit)) or (
        end is not None and not math.isfinite(end)
    ):
        raise MediaOperationError("视频时间必须是有限数字")
    if duration <= 0 or limit <= 0:
        raise MediaOperationError("无法读取视频时长，或最长截取时长无效")
    begin = max(0.0, start)
    stop = min(duration, end if end is not None else duration, begin + limit)
    if begin >= duration or stop <= begin:
        raise MediaOperationError("视频时间范围无效或开始时间超出视频时长")
    return begin, stop - begin


def conversion_note(
    payload: bytes, *, reduced: bool, options: MediaOptions, details: str = ""
) -> str:
    """Report what was actually encoded, not the requested/estimated frame rate."""
    with Image.open(io.BytesIO(payload)) as image:
        width, height = image.size
        count = image.n_frames
        milliseconds = 0.0
        for index in range(count):
            check_deadline()
            image.seek(index)
            if image.format == "WEBP":
                image.load()  # WebP exposes frame duration only after decode.
            milliseconds += float(image.info.get("duration", 0))
    seconds = milliseconds / 1000
    rate = count / seconds if seconds else 0
    state = "已自动压缩" if reduced else "未追加体积压缩"
    if not options.auto_compress:
        state = "自动压缩已关闭" + ("；已按像素安全预算缩小" if reduced else "")
    if options.auto_compress and len(payload) > compression_target(options):
        state += "；未达到目标体积，已保留质量下限以内的结果"
    extra = f" · {details}" if details else ""
    return (
        f"✅ 视频转换完成（{width}×{height} · {count} 帧 · {seconds:.2f} 秒 · "
        f"{rate:.1f} FPS · {_size_text(len(payload))}{extra}），{state}"
    )


def convert_video_gif(
    source: Path,
    start: float,
    end: float | None,
    fps: float,
    scale: float,
    options: MediaOptions,
    max_duration: float,
    dither: str,
) -> tuple[bytes, str]:
    """Global palette, correct timestamps and a quality-bounded size ladder.

    Each attempt decodes twice rather than using split+palettegen (which can
    retain the entire clip). Child RAM still counts towards the host limit.
    """
    dither_name = ffmpeg_ops.DITHER_MODES.get(dither.lower())
    if not dither_name:
        raise MediaOperationError("无效的视频 GIF 抖动模式")
    probe = ffmpeg_ops.probe_media_file(source)
    if not probe.width or not probe.height:
        raise MediaOperationError("文件里没有可读取的视频画面")
    begin, span = clip_window(probe.duration, start, end, max_duration)
    # GIF delays have 10ms precision and <20ms is unreliable in chat clients.
    # A frame-count cap lowers the sampling rate, never truncates the clip.
    rate = min(float(fps), 50.0, probe.fps or float(fps), options.max_frames / span)
    if rate <= 0 or not math.isfinite(rate):
        raise MediaOperationError("视频帧率或帧数上限无效")
    frame_count = max(1, min(options.max_frames, round(span * rate)))
    target = compression_target(options)
    best: bytes | None = None
    best_plan = (1.0, options.gif_max_colors)
    rung_seconds = 0.0
    with tempfile.TemporaryDirectory(prefix="gif_toolbox_video_") as directory:
        workdir = Path(directory)
        palette, output = workdir / "palette.png", workdir / "output.gif"
        for factor, colors in compression_ladder(options):
            if (
                best is not None
                and len(best) <= options.max_output_bytes
                and not ffmpeg_ops._rung_affordable(rung_seconds + 0.5)
            ):
                break
            check_deadline()
            started = time.monotonic()
            # iw/ih refer to the auto-rotated decoded frame. This also avoids
            # stretching phone videos whose coded dimensions are landscape.
            ratio = (
                f"min({scale:.8f},min({options.max_side}/iw,{options.max_side}/ih))*{factor:.8f}"
            )
            body = (
                f"setpts=PTS-STARTPTS,fps={rate:.10f}:start_time=0:eof_action=pass,trim=end_frame={frame_count},"
                f"scale=w='max(1,round(iw*({ratio})))':h='max(1,round(ih*({ratio})))':flags=lanczos"
            )
            inputs = [
                "-y",
                "-threads",
                "1",
                "-ss",
                f"{begin:.8f}",
                "-t",
                f"{span:.8f}",
                "-i",
                str(source),
            ]
            ffmpeg_ops.run_ffmpeg(
                [
                    *inputs,
                    "-filter_threads",
                    "1",
                    "-vf",
                    f"{body},palettegen=max_colors={colors}:stats_mode=full:reserve_transparent=0",
                    "-frames:v",
                    "1",
                    "-threads",
                    "1",
                    str(palette),
                ],
                label="视频全局调色板统计",
            )
            graph = f"[0:v:0]{body}[v];[v][1:v:0]paletteuse=dither={dither_name}:bayer_scale=3:diff_mode=rectangle[out]"
            ffmpeg_ops.run_ffmpeg(
                [
                    *inputs,
                    "-i",
                    str(palette),
                    "-filter_complex_threads",
                    "1",
                    "-filter_complex",
                    graph,
                    "-map",
                    "[out]",
                    "-an",
                    "-threads",
                    "1",
                    "-loop",
                    "0",
                    str(output),
                ],
                label="视频 GIF 编码",
            )
            payload = output.read_bytes()
            if payload and (best is None or len(payload) < len(best)):
                best, best_plan = payload, (factor, colors)
            if payload and len(payload) <= target:
                best, best_plan = payload, (factor, colors)
                break
            rung_seconds = max(rung_seconds, time.monotonic() - started)
    if not best:
        raise MediaOperationError("选定的视频片段没有可编码的画面")
    if len(best) > options.max_output_bytes:
        state = "自动压缩已关闭" if not options.auto_compress else "已达到配置的压缩质量下限"
        raise MediaOperationError(
            f"{state}，结果 {_size_text(len(best))} 超过 {_size_text(options.max_output_bytes)} 输出上限；"
            "请缩短片段、降低尺寸/帧率，或调整自动压缩与 max_output_mb 配置"
        )
    factor, colors = best_plan
    details = f"全局调色板 · {colors} 色"
    if rate + 0.01 < fps:
        details += " · 受原帧率/帧数上限约束"
    return best, conversion_note(
        best,
        reduced=factor < 1 or colors < options.gif_max_colors,
        options=options,
        details=details,
    )
