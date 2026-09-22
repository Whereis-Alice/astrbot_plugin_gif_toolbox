"""FFmpeg subprocess layer for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

Everything here shells out to the ffmpeg binary that ``imageio[ffmpeg]``
already ships, so the module adds **zero** new download weight.  Running
ffmpeg out-of-process buys three things the in-process Pillow path cannot:

* Peak memory lands in a child process instead of the bot heap.  Decoding an
  animation into ``list[Image]`` costs O(frames); ffmpeg streams frame by frame
  so its RSS tracks resolution only (measured: 80 -> 320 frames of 700x700 took
  Pillow from +186 MB to +713 MB while ffmpeg stayed at ~28 MB).
* Filters that have no Pillow equivalent (global palette generation, audio
  muxing, real video containers).
* A hard wall-clock timeout and a concurrency gate, because a child process can
  actually be killed.

The module deliberately imports nothing from :mod:`media_effects` so the
dependency arrow stays ``media_effects -> ffmpeg_ops -> media_ops``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .media_ops import (
    MediaOperationError,
    MediaOptions,
    _format_file_size,
    check_deadline,
    remaining_seconds,
)

#: Wall-clock ceiling for one ffmpeg invocation, overridable via :func:`configure`.
DEFAULT_TIMEOUT_SECONDS = 120

#: How many ffmpeg children may run at once.  Each one is cheap on memory but
#: expensive on CPU, so the gate protects the host more than the bot.
DEFAULT_MAX_CONCURRENCY = 2

#: Video containers we know how to mux.
VIDEO_CONTAINERS: tuple[str, ...] = ("mp4", "webm")

#: Palette dithering modes, mapped from user-facing aliases to ffmpeg names.
DITHER_MODES: dict[str, str] = {
    "bayer": "bayer",
    "有序": "bayer",
    "网点": "bayer",
    "sierra2_4a": "sierra2_4a",
    "细腻": "sierra2_4a",
    "精细": "sierra2_4a",
    "floyd_steinberg": "floyd_steinberg",
    "经典": "floyd_steinberg",
    "扩散": "floyd_steinberg",
    "atkinson": "atkinson",
    "复古": "atkinson",
    "none": "none",
    "无": "none",
    "硬边": "none",
    "关": "none",
}

#: Canonical dither values in menu order, with Chinese labels for the UIs.
DITHER_CHOICES: tuple[tuple[str, str], ...] = (
    ("bayer", "有序网点"),
    ("sierra2_4a", "细腻扩散"),
    ("floyd_steinberg", "经典扩散"),
    ("atkinson", "复古颗粒"),
    ("none", "硬边不抖"),
)

#: palettegen statistics scope aliases.
PALETTE_SCOPES: dict[str, str] = {
    "diff": "diff",
    "差异": "diff",
    "动态": "diff",
    "full": "full",
    "全图": "full",
    "整体": "full",
}

PALETTE_SCOPE_CHOICES: tuple[tuple[str, str], ...] = (
    ("diff", "只看变化区域"),
    ("full", "统计整幅画面"),
)

_STATE_LOCK = threading.Lock()
_ENABLED = True
_TIMEOUT_SECONDS = DEFAULT_TIMEOUT_SECONDS
_MAX_CONCURRENCY = DEFAULT_MAX_CONCURRENCY
_GATE = threading.BoundedSemaphore(DEFAULT_MAX_CONCURRENCY)
_EXE_CACHE: list[str | None] = []
_VERSION_CACHE: list[str | None] = []

#: Windows: keep ffmpeg from flashing a console window on every invocation.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def configure(
    *,
    enabled: bool | None = None,
    max_concurrency: int | None = None,
    timeout_seconds: int | None = None,
) -> None:
    """Apply runtime settings.  Cheap and idempotent, safe to call per command."""

    global _ENABLED, _TIMEOUT_SECONDS, _MAX_CONCURRENCY, _GATE
    with _STATE_LOCK:
        if enabled is not None:
            _ENABLED = bool(enabled)
        if timeout_seconds is not None:
            _TIMEOUT_SECONDS = max(5, min(1800, int(timeout_seconds)))
        if max_concurrency is not None:
            wanted = max(1, min(8, int(max_concurrency)))
            if wanted != _MAX_CONCURRENCY:
                _MAX_CONCURRENCY = wanted
                # Replacing the semaphore never strands a waiter: in-flight
                # children keep the old object alive until they release it.
                _GATE = threading.BoundedSemaphore(wanted)


def state() -> dict[str, object]:
    """Return the current engine state for diagnostics and the WebUI."""

    with _STATE_LOCK:
        enabled = _ENABLED
        timeout = _TIMEOUT_SECONDS
        concurrency = _MAX_CONCURRENCY
    executable = ffmpeg_executable()
    return {
        "enabled": enabled,
        "available": bool(executable) and enabled,
        "executable": Path(executable).name if executable else "",
        "version": ffmpeg_version() or "",
        "timeout_seconds": timeout,
        "max_concurrency": concurrency,
    }


def ffmpeg_executable() -> str | None:
    """Locate the ffmpeg binary once, preferring the one imageio already vendored."""

    if _EXE_CACHE:
        return _EXE_CACHE[0]
    found: str | None = None
    try:
        import imageio_ffmpeg

        candidate = imageio_ffmpeg.get_ffmpeg_exe()
        if candidate and Path(candidate).is_file():
            found = candidate
    except Exception:  # pragma: no cover - optional dependency / no binary
        found = None
    if found is None:
        found = shutil.which("ffmpeg")
    _EXE_CACHE.append(found)
    return found


def ffmpeg_version() -> str | None:
    """Return the short ffmpeg version banner, or None when unavailable."""

    if _VERSION_CACHE:
        return _VERSION_CACHE[0]
    executable = ffmpeg_executable()
    if not executable:
        _VERSION_CACHE.append(None)
        return None
    try:
        completed = subprocess.run(
            [executable, "-hide_banner", "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            creationflags=_NO_WINDOW,
        )
        first = completed.stdout.decode("utf-8", "replace").splitlines()[0]
        match = re.search(r"ffmpeg version (\S+)", first)
        _VERSION_CACHE.append(match.group(1) if match else first.strip() or None)
    except Exception:  # pragma: no cover - defensive
        _VERSION_CACHE.append(None)
    return _VERSION_CACHE[0]


def available() -> bool:
    """True when the ffmpeg path is both present and enabled by config."""

    with _STATE_LOCK:
        if not _ENABLED:
            return False
    return ffmpeg_executable() is not None


def require_executable() -> str:
    executable = ffmpeg_executable()
    if not executable:
        raise MediaOperationError("找不到 ffmpeg，请确认已安装 imageio[ffmpeg]")
    with _STATE_LOCK:
        if not _ENABLED:
            raise MediaOperationError("配置里关闭了 ffmpeg 加速，该功能暂不可用")
    return executable


def _invoke(
    arguments: list[str],
    *,
    timeout: float | None = None,
    label: str = "ffmpeg",
    loglevel: str = "error",
) -> tuple[int, str]:
    """Run ffmpeg under the concurrency gate and hand back (returncode, stderr).

    The return code is *not* judged here because probing relies on ffmpeg exiting
    non-zero: passing only an input with no output target is the only banner dump
    available without ffprobe, which imageio does not vendor.
    """

    check_deadline()
    executable = require_executable()
    with _STATE_LOCK:
        limit = _TIMEOUT_SECONDS if timeout is None else timeout
        gate = _GATE
    # Never outlive the caller: a 120 s ffmpeg run inside a 60 s request is pure
    # waste, and on a small host it is waste that competes for RAM with the retry.
    remaining = remaining_seconds()
    if remaining is not None:
        limit = max(0.001, min(float(limit), remaining))
    command = [executable, "-hide_banner", "-nostdin", "-loglevel", loglevel, *arguments]
    if not gate.acquire(timeout=max(0.001, float(limit))):
        check_deadline()
        raise MediaOperationError(f"{label}排队超时，请稍后重试")
    try:
        check_deadline()
        remaining = remaining_seconds()
        if remaining is not None:
            limit = min(float(limit), max(0.001, remaining))
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=limit,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        # When the shared budget is what ran out, its message is the useful one.
        check_deadline()
        raise MediaOperationError(
            f"{label}超时（超过 {int(limit)} 秒），请换更短或更小的素材"
        ) from exc
    except OSError as exc:
        raise MediaOperationError(f"{label}启动失败：{exc}") from exc
    finally:
        try:
            gate.release()
        except ValueError:  # pragma: no cover - gate was swapped mid-flight
            pass
    return completed.returncode, completed.stderr.decode("utf-8", "replace").strip()


def run_ffmpeg(
    arguments: list[str],
    *,
    timeout: float | None = None,
    label: str = "ffmpeg",
) -> str:
    """Run one ffmpeg command and raise a chat-friendly error on failure."""

    returncode, stderr = _invoke(arguments, timeout=timeout, label=label)
    if returncode != 0:
        raise MediaOperationError(f"{label}失败：{_error_tail(stderr)}")
    return stderr


def _error_tail(stderr: str, limit: int = 160) -> str:
    """Pick the most informative ffmpeg error line and keep it chat-sized."""

    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    if not lines:
        return "未知错误"
    tail = lines[-1]
    return tail if len(tail) <= limit else tail[: limit - 1] + "…"


@dataclass(frozen=True)
class MediaProbe:
    """The handful of stream facts our commands actually branch on."""

    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    video_codec: str = ""
    audio_codec: str = ""

    @property
    def size_label(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return "未知尺寸"


_DURATION_RE = re.compile(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)")
_VIDEO_RE = re.compile(r"Stream #\d+:\d+.*?: Video: (\w+).*?, (\d+)x(\d+)")
_FPS_RE = re.compile(r"([\d.]+) fps")
_AUDIO_RE = re.compile(r"Stream #\d+:\d+.*?: Audio: (\w+)")


def probe_media_file(source: Path) -> MediaProbe:
    """Read stream metadata by parsing the ffmpeg banner.

    imageio only vendors the ffmpeg binary, not ffprobe, so there is no JSON
    interface to lean on.  Handing ffmpeg an input with no output target makes it
    print the stream table and exit non-zero, which is exactly what we want.

    A file written moments ago can occasionally read back empty on Windows (the
    scanner that sits between us and the filesystem), so a blank stream table is
    retried once before it is believed.
    """

    probe = MediaProbe()
    for attempt in range(2):
        probe = _probe_once(source)
        if probe.width and probe.height:
            return probe
        if attempt == 0:
            time.sleep(0.15)
    return probe


def _probe_once(source: Path) -> MediaProbe:
    """One banner dump, parsed into a :class:`MediaProbe`."""

    _, stderr = _invoke(
        ["-i", str(source)],
        timeout=30,
        label="读取媒体信息",
        loglevel="info",
    )
    duration = 0.0
    stamp = _DURATION_RE.search(stderr)
    if stamp:
        hours, minutes, seconds = stamp.groups()
        duration = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    width = height = 0
    video_codec = ""
    video = _VIDEO_RE.search(stderr)
    if video:
        video_codec = video.group(1)
        width, height = int(video.group(2)), int(video.group(3))
    fps = 0.0
    rate = _FPS_RE.search(stderr)
    if rate:
        try:
            fps = float(rate.group(1))
        except ValueError:  # pragma: no cover - defensive
            fps = 0.0
    audio = _AUDIO_RE.search(stderr)
    return MediaProbe(
        duration=duration,
        width=width,
        height=height,
        fps=fps,
        has_audio=audio is not None,
        video_codec=video_codec,
        audio_codec=audio.group(1) if audio else "",
    )


def _input_suffix(data: bytes) -> str:
    """Map magic bytes to the suffix ffmpeg needs to pick a demuxer."""

    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise MediaOperationError("ffmpeg 加速只认 GIF / APNG / WebP 输入")


def _even_scale(scale: float) -> str:
    """Scale filter that keeps both sides even, which yuv420p demands."""

    if scale >= 0.999:
        return "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    return f"scale=trunc(iw*{scale:.3f}/2)*2:trunc(ih*{scale:.3f}/2)*2:flags=lanczos"


def _free_scale(scale: float) -> str:
    """Scale filter for palette formats, where odd dimensions are fine."""

    if scale >= 0.999:
        return "null"
    return f"scale=trunc(iw*{scale:.3f}):trunc(ih*{scale:.3f}):flags=lanczos"


def _palette_ladder(colors: int) -> tuple[tuple[float, int], ...]:
    """Quality rungs tried in order until the result fits the size budget."""

    return (
        (1.0, colors),
        (1.0, min(colors, 160)),
        (0.85, min(colors, 128)),
        (0.70, 96),
        (0.55, 64),
    )


def _rung_affordable(previous_seconds: float) -> bool:
    """Whether another ladder rung plausibly fits in the remaining budget.

    The previous rung is the only honest estimate available -- ffmpeg cost scales
    with pixels and frames, not with anything we can read up front -- and rungs
    get cheaper as the ladder scales down, so it is a safely pessimistic guess.
    """

    remaining = remaining_seconds()
    if remaining is None:
        return True
    return remaining > max(2.0, previous_seconds)


def optimise_palette(
    data: bytes,
    options: MediaOptions,
    *,
    dither: str = "bayer",
    colors: int | None = None,
    scope: str = "diff",
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Rebuild an animation colour table with a single global palette.

    Pillow quantises frame by frame, which wastes palette slots and makes flat
    areas crawl between frames.  The two-pass palettegen/paletteuse pipeline
    computes one table for the whole clip, so the result is usually smaller *and*
    cleaner than the in-process path, at a fraction of the memory.
    """

    require_executable()
    dither_name = DITHER_MODES.get(str(dither).strip().lower(), "")
    if not dither_name:
        names = "、".join(value for value, _ in DITHER_CHOICES)
        raise MediaOperationError(f"抖动模式只支持：{names}")
    scope_name = PALETTE_SCOPES.get(str(scope).strip().lower(), "")
    if not scope_name:
        raise MediaOperationError("统计范围只支持 diff（只看变化区域）或 full（统计整幅画面）")
    target_colors = max(8, min(256, int(colors or options.gif_max_colors)))
    suffix = _input_suffix(data)
    container = "gif" if output_format.upper() == "GIF" else "webp"
    original = len(data)
    dither_label = dict(DITHER_CHOICES).get(dither_name, dither_name)

    best: bytes | None = None
    best_plan: tuple[float, int] | None = None
    rung_seconds = 0.0
    with tempfile.TemporaryDirectory(prefix="gif_toolbox_pal_") as directory:
        workdir = Path(directory)
        source = workdir / f"input{suffix}"
        source.write_bytes(data)
        for index, (scale, plan_colors) in enumerate(_palette_ladder(target_colors)):
            # Two ffmpeg passes per rung, and on a big clip one rung can take
            # minutes.  Once we hold a usable result, stop climbing rather than
            # spend the rest of the budget chasing a few more kilobytes.
            if best is not None and not _rung_affordable(rung_seconds):
                break
            check_deadline()
            started = time.monotonic()
            palette = workdir / f"palette{index}.png"
            output = workdir / f"output{index}.{container}"
            body = _free_scale(scale)
            prefix = "" if body == "null" else f"{body},"
            # reserve_transparent eats one slot, so never ask for the full 256.
            wanted = min(255, plan_colors)
            run_ffmpeg(
                [
                    "-y",
                    "-i",
                    str(source),
                    "-vf",
                    (
                        f"{prefix}palettegen=max_colors={wanted}"
                        f":stats_mode={scope_name}:reserve_transparent=1"
                    ),
                    str(palette),
                ],
                label="调色板统计",
            )
            graph = (
                f"[0:v]{body}[v];[v][1:v]paletteuse=dither={dither_name}"
                ":bayer_scale=3:diff_mode=rectangle:alpha_threshold=128"
            )
            run_ffmpeg(
                ["-y", "-i", str(source), "-i", str(palette), "-lavfi", graph, "-loop", "0", str(output)],
                label="调色板重绘",
            )
            payload = output.read_bytes()
            if not payload:
                continue
            if best is None or len(payload) < len(best):
                best, best_plan = payload, (scale, plan_colors)
            if len(payload) <= options.max_output_bytes:
                break
            rung_seconds = max(rung_seconds, time.monotonic() - started)

    if best is None or best_plan is None:
        raise MediaOperationError("调色板重建失败，源文件可能已损坏")
    scale, plan_colors = best_plan
    trend = "小了" if len(best) < original else "大了"
    return best, (
        f"✅ 调色板重建完成（{dither_label} · {plan_colors} 色 · 缩放 {scale:.2f}，"
        f"{_format_file_size(original)} → {_format_file_size(len(best))}，{trend}）"
    )

#: Default constant-rate-factor per container, tuned for chat-sized clips.
DEFAULT_CRF: dict[str, int] = {"mp4": 23, "webm": 34}

#: Highest CRF we will climb to while chasing a size budget.
_CRF_CEILING: dict[str, int] = {"mp4": 45, "webm": 56}


def _video_codec_args(container: str, crf: int, *, keep_audio: bool) -> list[str]:
    """Encoder flags for one container, chosen for speed over the last 5% of size."""

    if container == "webm":
        arguments = [
            "-c:v", "libvpx-vp9",
            "-crf", str(crf),
            "-b:v", "0",
            "-deadline", "realtime",
            "-cpu-used", "5",
            "-row-mt", "1",
        ]
        arguments += ["-c:a", "libopus", "-b:a", "96k"] if keep_audio else ["-an"]
        return arguments
    arguments = [
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
    ]
    arguments += ["-c:a", "aac", "-b:a", "128k"] if keep_audio else ["-an"]
    return arguments


def _video_ladder(container: str, scale: float, crf: int) -> tuple[tuple[float, int], ...]:
    """Three rungs of (scale, crf); later rungs trade detail for bytes."""

    ceiling = _CRF_CEILING[container]
    return (
        (scale, min(ceiling, crf)),
        (scale * 0.8, min(ceiling, crf + 6)),
        (scale * 0.6, min(ceiling, crf + 12)),
    )


def _resolve_container(container: str) -> str:
    name = str(container).strip().lower()
    if name not in VIDEO_CONTAINERS:
        raise MediaOperationError("视频容器只支持 mp4 或 webm")
    return name


def video_clip(
    source: Path,
    *,
    start: float = 0.0,
    end: float | None = None,
    scale: float = 1.0,
    mute: bool = False,
    container: str = "mp4",
    crf: int | None = None,
    max_duration: float = 15.0,
    max_output_bytes: int = 10 * 1024 * 1024,
) -> tuple[bytes, str]:
    """Cut a segment out of a local video file, keeping the audio track by default.

    The seek flag sits *before* the input so ffmpeg jumps by keyframe instead of
    decoding everything up to the start point — the difference on a long file is
    seconds versus minutes.
    """

    require_executable()
    container = _resolve_container(container)
    if not source.is_file():
        raise MediaOperationError("找不到要剪辑的视频文件")
    probe = probe_media_file(source)
    if not probe.width or not probe.height:
        raise MediaOperationError("这个文件里找不到视频轨道")
    begin = max(0.0, float(start))
    ceiling = max(1.0, float(max_duration))
    if probe.duration and begin >= probe.duration:
        raise MediaOperationError(
            f"起点 {begin:.1f} 秒超出了视频长度（{probe.duration:.1f} 秒）"
        )
    stop = float(end) if end else begin + ceiling
    if stop <= begin:
        raise MediaOperationError("结束时间要比开始时间大")
    if probe.duration:
        stop = min(stop, probe.duration)
    span = min(stop - begin, ceiling)
    if span <= 0.05:
        raise MediaOperationError("裁出来的片段太短了，换个时间范围吧")
    scale = max(0.1, min(1.0, float(scale)))
    keep_audio = probe.has_audio and not mute
    base_crf = int(crf) if crf else DEFAULT_CRF[container]
    base_crf = max(0, min(_CRF_CEILING[container], base_crf))

    best: bytes | None = None
    best_plan: tuple[float, int] | None = None
    rung_seconds = 0.0
    with tempfile.TemporaryDirectory(prefix="gif_toolbox_clip_") as directory:
        workdir = Path(directory)
        for index, (plan_scale, plan_crf) in enumerate(_video_ladder(container, scale, base_crf)):
            if best is not None and not _rung_affordable(rung_seconds):
                break
            check_deadline()
            started = time.monotonic()
            output = workdir / f"clip{index}.{container}"
            arguments = [
                "-y",
                "-ss", f"{begin:.3f}",
                "-i", str(source),
                "-t", f"{span:.3f}",
                "-map", "0:v:0",
            ]
            if keep_audio:
                arguments += ["-map", "0:a:0?"]
            arguments += ["-vf", _even_scale(plan_scale)]
            arguments += _video_codec_args(container, plan_crf, keep_audio=keep_audio)
            arguments.append(str(output))
            run_ffmpeg(arguments, label="视频剪辑")
            payload = output.read_bytes()
            if not payload:
                continue
            if best is None or len(payload) < len(best):
                best, best_plan = payload, (plan_scale, plan_crf)
            if len(payload) <= max_output_bytes:
                break
            rung_seconds = max(rung_seconds, time.monotonic() - started)

    if best is None or best_plan is None:
        raise MediaOperationError("视频剪辑失败，源文件可能无法解码")
    plan_scale, plan_crf = best_plan
    audio_note = "含音轨" if keep_audio else "无音轨"
    quality_note = "" if plan_scale >= 0.999 else f" · 缩放 {plan_scale:.2f}"
    return best, (
        f"✅ 视频剪辑完成（{begin:.1f}s → {begin + span:.1f}s，共 {span:.1f} 秒 · "
        f"{container.upper()} · {audio_note}{quality_note}，{_format_file_size(len(best))}）"
    )


def animation_to_video(
    data: bytes,
    options: MediaOptions,
    *,
    fps: int | None = None,
    container: str = "mp4",
    crf: int | None = None,
) -> tuple[bytes, str]:
    """Transcode an animation to video without ever decoding it into Pillow frames.

    This is the memory-cheap twin of :func:`media_effects.animation_to_video`: ffmpeg
    streams frame by frame, so peak RSS tracks resolution rather than frame count
    and it all lands in a child process instead of the bot heap.
    """

    require_executable()
    container = _resolve_container(container)
    suffix = _input_suffix(data)
    budget = options.max_output_bytes * 4
    base_crf = int(crf) if crf else DEFAULT_CRF[container]
    base_crf = max(0, min(_CRF_CEILING[container], base_crf))

    best: bytes | None = None
    best_plan: tuple[float, int] | None = None
    rung_seconds = 0.0
    with tempfile.TemporaryDirectory(prefix="gif_toolbox_mp4_") as directory:
        workdir = Path(directory)
        source = workdir / f"input{suffix}"
        source.write_bytes(data)
        probe = probe_media_file(source)
        if not probe.width or not probe.height:
            raise MediaOperationError("ffmpeg 读不出这张动图的画面信息，文件可能已损坏")
        if probe.width < 2 or probe.height < 2:
            raise MediaOperationError("动图尺寸太小，无法导出视频")
        detected = round(probe.fps) if probe.fps else 0
        target_fps = max(1, min(50, int(fps) if fps else (detected or 12)))
        for index, (plan_scale, plan_crf) in enumerate(_video_ladder(container, 1.0, base_crf)):
            if best is not None and not _rung_affordable(rung_seconds):
                break
            check_deadline()
            started = time.monotonic()
            output = workdir / f"output{index}.{container}"
            arguments = [
                "-y",
                "-i", str(source),
                "-vf", f"fps={target_fps},{_even_scale(plan_scale)}",
                "-an",
            ]
            arguments += _video_codec_args(container, plan_crf, keep_audio=False)
            arguments.append(str(output))
            run_ffmpeg(arguments, label="动图转视频")
            payload = output.read_bytes()
            if not payload:
                continue
            if best is None or len(payload) < len(best):
                best, best_plan = payload, (plan_scale, plan_crf)
            if len(payload) <= budget:
                break
            rung_seconds = max(rung_seconds, time.monotonic() - started)

    if best is None or best_plan is None:
        raise MediaOperationError("动图转视频失败，源文件可能已损坏")
    plan_scale, _plan_crf = best_plan
    size_note = probe.size_label if plan_scale >= 0.999 else f"{probe.size_label} × {plan_scale:.2f}"
    return best, (
        f"✅ 动图转视频完成（{size_note} @ {target_fps}fps · {container.upper()} · ffmpeg 直转，"
        f"{_format_file_size(len(best))}）"
    )
