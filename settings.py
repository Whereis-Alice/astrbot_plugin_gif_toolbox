"""Runtime settings resolution for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .config_layout import FIELD_PATHS
from .ffmpeg_ops import DITHER_CHOICES, VIDEO_CONTAINERS
from .media_ops import MediaOptions

DEFAULT_MAX_INPUT_MB = 30.0
DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_MAX_OUTPUT_MB = 10.0
DEFAULT_MAX_FORWARD_PARTS = 40
DEFAULT_MAX_MULTI_IMAGES = 20
#: 640x640x80 frames is 32.8 MPx-frames and already peaks around 200 MB.
DEFAULT_PIXEL_BUDGET_MPX = 32.0
#: One in-process render at a time; ffmpeg has its own separate gate.
DEFAULT_RENDER_CONCURRENCY = 1


def config_value(config: Mapping[str, Any] | Any, key: str, default: Any) -> Any:
    """Read grouped settings, with flat compatibility for scripts and old data."""

    if config is None:
        return default
    getter = getattr(config, "get", None)
    if callable(getter):
        try:
            current = config
            for group in FIELD_PATHS.get(key, ()):
                current = current.get(group, None)
                if not isinstance(current, Mapping):
                    break
            else:
                if current is not config and current.get(key) is not None:
                    return current[key]
            value = getter(key, default)
        except TypeError:  # pragma: no cover - exotic mapping implementations
            value = default
        return default if value is None else value
    value = getattr(config, key, default)
    return default if value is None else value


def as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    """Coerce a config value into a bounded integer."""

    try:
        result = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, result))


def as_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    """Coerce a config value into a bounded float."""

    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(result):
        return default
    return max(minimum, min(maximum, result))


def as_bool(value: Any, default: bool) -> bool:
    """Coerce a config value into a boolean, accepting common string spellings."""

    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on", "y", "是", "开", "开启"}:
            return True
        if lowered in {"0", "false", "no", "off", "n", "否", "关", "关闭"}:
            return False
    return default


def as_choice(value: Any, default: str, allowed: tuple[str, ...]) -> str:
    """Coerce a config value into one of a fixed set of lowercase choices."""

    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in allowed:
            return lowered
    return default


@dataclass(frozen=True)
class RuntimeSettings:
    """All tunables resolved once per invocation from the plugin config."""

    max_input_bytes: int
    timeout_seconds: int
    max_side: int
    max_frames: int
    gif_max_colors: int
    max_pixel_budget_mpx: float
    render_max_concurrency: int
    max_output_bytes: int
    animation_auto_compress: bool
    animation_target_bytes: int
    animation_min_scale: float
    animation_min_colors: int
    video_gif_dither: str
    max_forward_parts: int
    max_multi_images: int
    default_speed_factor: float
    default_grid_rows: int
    default_grid_columns: int
    default_frame_duration_ms: int
    default_gif_frames: int
    video_max_duration_seconds: float
    video_default_fps: int
    video_default_scale: float
    animation_output_format: str
    enable_at_avatar: bool
    speed_allow_frame_drop: bool
    age_default_times: int
    char_art_default_width: int
    char_art_font_path: str
    text_font_path: str
    card_theme: str
    card_renderer: str
    allow_private_network: bool
    webui_enabled: bool
    webui_theme: str
    webui_session_bytes: int
    webui_session_ttl_seconds: int
    ffmpeg_enabled: bool
    ffmpeg_max_concurrency: int
    ffmpeg_timeout_seconds: int
    palette_default_dither: str
    video_clip_max_seconds: float
    video_clip_format: str

    def media_options(self) -> MediaOptions:
        """Project the settings onto the media layer's validated limits."""

        return MediaOptions(
            max_side=self.max_side,
            max_frames=self.max_frames,
            gif_max_colors=self.gif_max_colors,
            max_output_bytes=self.max_output_bytes,
            max_pixel_budget_mpx=self.max_pixel_budget_mpx,
            auto_compress=self.animation_auto_compress,
            compression_target_bytes=self.animation_target_bytes,
            compression_min_scale=self.animation_min_scale,
            compression_min_colors=self.animation_min_colors,
        )


CARD_RENDERERS: tuple[str, ...] = ("auto", "asset", "html", "raster", "text")
ANIMATION_FORMATS: tuple[str, ...] = ("gif", "apng", "webp")

#: Canonical dither keys accepted by the palette settings.
DITHER_KEYS: tuple[str, ...] = tuple(value for value, _ in DITHER_CHOICES)


def resolve_settings(config: Mapping[str, Any] | Any, theme_keys: tuple[str, ...]) -> RuntimeSettings:
    """Build a :class:`RuntimeSettings` from the raw plugin config."""

    max_input_mb = as_float(
        config_value(config, "max_input_mb", DEFAULT_MAX_INPUT_MB), DEFAULT_MAX_INPUT_MB, 1.0, 200.0
    )
    max_output_mb = as_float(
        config_value(config, "max_output_mb", DEFAULT_MAX_OUTPUT_MB), DEFAULT_MAX_OUTPUT_MB, 1.0, 60.0
    )
    default_theme = theme_keys[0] if theme_keys else "midnight"
    return RuntimeSettings(
        max_input_bytes=int(max_input_mb * 1024 * 1024),
        timeout_seconds=as_int(
            config_value(config, "timeout_seconds", DEFAULT_TIMEOUT_SECONDS),
            DEFAULT_TIMEOUT_SECONDS,
            10,
            600,
        ),
        max_side=as_int(config_value(config, "max_side", 1280), 1280, 64, 4096),
        max_frames=as_int(config_value(config, "max_frames", 160), 160, 2, 600),
        gif_max_colors=as_int(config_value(config, "gif_max_colors", 256), 256, 8, 256),
        max_pixel_budget_mpx=as_float(
            config_value(config, "max_pixel_budget_mpx", DEFAULT_PIXEL_BUDGET_MPX),
            DEFAULT_PIXEL_BUDGET_MPX,
            4.0,
            512.0,
        ),
        render_max_concurrency=as_int(
            config_value(config, "render_max_concurrency", DEFAULT_RENDER_CONCURRENCY),
            DEFAULT_RENDER_CONCURRENCY,
            1,
            8,
        ),
        max_output_bytes=int(max_output_mb * 1024 * 1024),
        animation_auto_compress=as_bool(config_value(config, "animation_auto_compress", True), True),
        animation_target_bytes=int(as_float(config_value(config, "animation_target_mb", 3.0), 3.0, 0.1, 60.0) * 1024 * 1024),
        animation_min_scale=as_float(config_value(config, "animation_min_scale", 0.45), 0.45, 0.2, 1.0),
        animation_min_colors=as_int(config_value(config, "animation_min_colors", 128), 128, 8, 256),
        video_gif_dither=as_choice(config_value(config, "video_gif_dither", "bayer"), "bayer", DITHER_KEYS),
        max_forward_parts=as_int(
            config_value(config, "max_forward_parts", DEFAULT_MAX_FORWARD_PARTS),
            DEFAULT_MAX_FORWARD_PARTS,
            1,
            200,
        ),
        max_multi_images=as_int(
            config_value(config, "max_multi_images", DEFAULT_MAX_MULTI_IMAGES),
            DEFAULT_MAX_MULTI_IMAGES,
            2,
            60,
        ),
        default_speed_factor=as_float(
            config_value(config, "default_speed_factor", 2.0), 2.0, 0.1, 20.0
        ),
        default_grid_rows=as_int(config_value(config, "default_grid_rows", 6), 6, 1, 20),
        default_grid_columns=as_int(config_value(config, "default_grid_columns", 6), 6, 1, 20),
        default_frame_duration_ms=as_int(
            config_value(config, "default_frame_duration_ms", 100), 100, 20, 60_000
        ),
        default_gif_frames=as_int(config_value(config, "default_gif_frames", 3), 3, 2, 12),
        video_max_duration_seconds=as_float(
            config_value(config, "video_max_duration_seconds", 8.0), 8.0, 1.0, 60.0
        ),
        video_default_fps=as_int(config_value(config, "video_default_fps", 12), 12, 1, 60),
        video_default_scale=as_float(
            config_value(config, "video_default_scale", 0.6), 0.6, 0.1, 1.0
        ),
        animation_output_format=as_choice(
            config_value(config, "animation_output_format", "gif"), "gif", ANIMATION_FORMATS
        ).upper(),
        enable_at_avatar=as_bool(config_value(config, "enable_at_avatar", True), True),
        speed_allow_frame_drop=as_bool(
            config_value(config, "speed_allow_frame_drop", True), True
        ),
        age_default_times=as_int(config_value(config, "age_default_times", 10), 10, 1, 50),
        char_art_default_width=as_int(
            config_value(config, "char_art_default_width", 80), 80, 20, 200
        ),
        char_art_font_path=str(config_value(config, "char_art_font_path", "") or "").strip(),
        text_font_path=str(config_value(config, "text_font_path", "") or "").strip(),
        card_theme=as_choice(config_value(config, "card_theme", default_theme), default_theme, theme_keys),
        card_renderer=as_choice(config_value(config, "card_renderer", "auto"), "auto", CARD_RENDERERS),
        allow_private_network=as_bool(config_value(config, "allow_private_network", False), False),
        webui_enabled=as_bool(config_value(config, "webui_enabled", True), True),
        webui_theme=as_choice(
            config_value(config, "webui_theme", default_theme), default_theme, theme_keys
        ),
        webui_session_bytes=int(
            as_float(config_value(config, "webui_session_mb", 192.0), 192.0, 16.0, 2048.0)
            * 1024
            * 1024
        ),
        webui_session_ttl_seconds=as_int(
            config_value(config, "webui_session_ttl_seconds", 3600), 3600, 60, 86_400
        ),
        ffmpeg_enabled=as_bool(config_value(config, "ffmpeg_enabled", True), True),
        ffmpeg_max_concurrency=as_int(
            config_value(config, "ffmpeg_max_concurrency", 2), 2, 1, 8
        ),
        ffmpeg_timeout_seconds=as_int(
            config_value(config, "ffmpeg_timeout_seconds", 120), 120, 15, 900
        ),
        palette_default_dither=as_choice(
            config_value(config, "palette_default_dither", "bayer"), "bayer", DITHER_KEYS
        ),
        video_clip_max_seconds=as_float(
            config_value(config, "video_clip_max_seconds", 15.0), 15.0, 1.0, 120.0
        ),
        video_clip_format=as_choice(
            config_value(config, "video_clip_format", "mp4"), "mp4", VIDEO_CONTAINERS
        ),
    )
