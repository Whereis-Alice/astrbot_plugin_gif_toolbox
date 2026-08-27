"""Character (ASCII) art rendering with a pre-rendered glyph atlas.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

Compared with drawing every cell through 「ImageDraw.text」, building a small atlas of
fixed-size glyph masks once and then pasting them is both dramatically faster for
animations (one 「paste」 per cell instead of a full text layout pass) and immune to
proportional fonts breaking the grid, because every glyph is centred inside an
identical cell. A pure-text mode is also provided so that character art still works
on hosts without any usable TrueType font.
"""

from __future__ import annotations

import functools
from collections.abc import Sequence

from PIL import Image, ImageDraw

from .fonts import load_font
from .media_effects import encode_static
from .media_ops import (
    MediaOperationError,
    MediaOptions,
    _animation_frames,
    encode_animation,
)

#: Density ramps ordered from darkest to lightest ink coverage.
RAMPS: dict[str, str] = {
    "standard": "@%#*+=-:. ",
    "dense": "$@B%8&WM#*oahkbdpqwmZO0QLCJUYXzcvunxrjft/|()1{}[]?-_+~<>i!lI;:,\"^`'. ",
    "blocks": "\u2588\u2593\u2592\u2591 ",
    "minimal": "#+-. ",
}
DEFAULT_RAMP = "standard"

MIN_COLUMNS = 16
MAX_COLUMNS = 220
MAX_TEXT_COLUMNS = 90
DEFAULT_CELL_PIXELS = 14


class GlyphAtlas:
    """Fixed-size alpha masks for every glyph of one ramp."""

    __slots__ = ("cell_height", "cell_width", "masks", "ramp")

    def __init__(self, ramp: str, cell_width: int, cell_height: int, masks: list[Image.Image]) -> None:
        self.ramp = ramp
        self.cell_width = cell_width
        self.cell_height = cell_height
        self.masks = masks

    def mask_for(self, luminance: int) -> Image.Image:
        # Bucket by 256 so that near-white pixels reach the blank glyph instead of a dot.
        index = min(len(self.masks) - 1, max(0, luminance) * len(self.masks) // 256)
        return self.masks[index]


@functools.lru_cache(maxsize=32)
def build_atlas(ramp: str, cell_pixels: int, font_hint: str | None = None) -> GlyphAtlas:
    """Render each ramp glyph once, centred inside a uniform cell."""

    if not ramp:
        raise MediaOperationError("字符集不能为空")
    cell_pixels = max(6, min(48, int(cell_pixels)))
    font = load_font(cell_pixels, monospace=True, hint=font_hint)

    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    advance = max(
        (probe.textlength(character, font=font) for character in ramp if character.strip()),
        default=float(cell_pixels) * 0.6,
    )
    cell_width = max(3, round(advance))
    try:
        ascent, descent = font.getmetrics()
        cell_height = max(cell_width + 1, int(ascent) + int(descent))
    except AttributeError:  # pragma: no cover - bitmap fallback font
        cell_height = max(cell_width + 1, cell_pixels + cell_pixels // 4)

    masks: list[Image.Image] = []
    for character in ramp:
        cell = Image.new("L", (cell_width, cell_height), 0)
        if character.strip():
            drawer = ImageDraw.Draw(cell)
            width = drawer.textlength(character, font=font)
            drawer.text(((cell_width - width) / 2, 0), character, font=font, fill=255)
        masks.append(cell)
    return GlyphAtlas(ramp, cell_width, cell_height, masks)


_RAMP_ALIASES: dict[str, str] = {
    "标准": "standard",
    "默认": "standard",
    "精细": "dense",
    "细腻": "dense",
    "方块": "blocks",
    "色块": "blocks",
    "简约": "minimal",
    "极简": "minimal",
}


def resolve_ramp(name: str | None) -> str:
    """Accept a ramp preset name, a Chinese alias, or a literal custom ramp string."""

    if not name:
        return RAMPS[DEFAULT_RAMP]
    literal = str(name).strip("\r\n\t")
    key = literal.strip()
    if key in RAMPS:
        return RAMPS[key]
    if key in _RAMP_ALIASES:
        return RAMPS[_RAMP_ALIASES[key]]
    lowered = key.lower()
    if lowered in RAMPS:
        return RAMPS[lowered]
    if len(literal) >= 2:
        # A custom ramp keeps its outer spaces on purpose: they render as blanks.
        return literal
    if len(key) >= 2:
        return key
    raise MediaOperationError("字符集至少需要 2 个字符")


def _grid_size(image: Image.Image, columns: int, atlas: GlyphAtlas) -> tuple[int, int]:
    aspect = atlas.cell_width / atlas.cell_height
    rows = max(1, round(columns * image.height / image.width * aspect))
    return columns, rows


def _sample_grid(image: Image.Image, columns: int, rows: int) -> tuple[Image.Image, Image.Image]:
    """Downsample once into a columns x rows grid; returns (luma, colour)."""

    rgba = image if image.mode == "RGBA" else image.convert("RGBA")
    flattened = Image.new("RGB", rgba.size, (255, 255, 255))
    flattened.paste(rgba, mask=rgba.getchannel("A"))
    small = flattened.resize((max(1, columns), max(1, rows)), Image.Resampling.BOX)
    return small.convert("L"), small


def render_frame(
    image: Image.Image,
    *,
    columns: int,
    ramp: str,
    cell_pixels: int,
    ink: tuple[int, int, int, int],
    background: tuple[int, int, int, int],
    colored: bool,
    invert: bool,
    font_hint: str | None,
) -> Image.Image:
    """Convert one frame into character art."""

    atlas = build_atlas(ramp, cell_pixels, font_hint)
    columns, rows = _grid_size(image, columns, atlas)
    luma, colour = _sample_grid(image, columns, rows)
    canvas = Image.new(
        "RGBA",
        (columns * atlas.cell_width, rows * atlas.cell_height),
        background,
    )
    luma_pixels = luma.load()
    colour_pixels = colour.load() if colored else None
    for row in range(rows):
        top = row * atlas.cell_height
        for column in range(columns):
            value = luma_pixels[column, row]
            # Bright pixels map to sparse glyphs unless the ramp is inverted.
            mask = atlas.mask_for(255 - value if invert else value)
            if mask.getbbox() is None:
                continue
            if colour_pixels is not None:
                red, green, blue = colour_pixels[column, row]
                fill = (red, green, blue, ink[3])
            else:
                fill = ink
            canvas.paste(fill, (column * atlas.cell_width, top), mask)
    return canvas


def render_text(
    image: Image.Image,
    *,
    columns: int,
    ramp: str,
    invert: bool,
    cell_aspect: float = 0.5,
) -> str:
    """Convert one frame into a plain-text grid (no font required)."""

    columns = max(8, min(MAX_TEXT_COLUMNS, int(columns)))
    rows = max(1, round(columns * image.height / image.width * cell_aspect))
    luma, _ = _sample_grid(image, columns, rows)
    pixels = luma.load()
    steps = len(ramp) - 1
    lines: list[str] = []
    for row in range(rows):
        line = []
        for column in range(columns):
            value = pixels[column, row]
            if invert:
                value = 255 - value
            line.append(ramp[min(steps, max(0, value) * len(ramp) // 256)])
        lines.append("".join(line).rstrip())
    return "\n".join(lines)


def _auto_cell_pixels(columns: int, max_long_side: int, ramp: str, font_hint: str | None) -> int:
    """Pick the largest cell size that keeps the rendered art within the size budget."""

    for cell_pixels in (DEFAULT_CELL_PIXELS, 12, 11, 10, 9, 8, 7, 6):
        atlas = build_atlas(ramp, cell_pixels, font_hint)
        if columns * atlas.cell_width <= max_long_side:
            return cell_pixels
    return 6


def character_art(
    data: bytes,
    options: MediaOptions,
    *,
    columns: int = 80,
    ramp: str | None = None,
    ink: tuple[int, int, int, int] = (236, 240, 248, 255),
    background: tuple[int, int, int, int] = (12, 14, 20, 255),
    colored: bool = False,
    invert: bool = False,
    font_hint: str | None = None,
    output_format: str = "GIF",
) -> tuple[bytes, str]:
    """Render character art for a still image or every frame of an animation."""

    columns = max(MIN_COLUMNS, min(MAX_COLUMNS, int(columns)))
    ramp_text = resolve_ramp(ramp)
    frames, durations, animated = _animation_frames(data, options)

    budget = max(720, min(2400, options.max_side * 2))
    if animated:
        # Animations multiply the cost by frame count, so keep the canvas tighter.
        budget = max(480, min(1280, options.max_side))
        columns = min(columns, 120)
    cell_pixels = _auto_cell_pixels(columns, budget, ramp_text, font_hint)

    rendered = [
        render_frame(
            frame,
            columns=columns,
            ramp=ramp_text,
            cell_pixels=cell_pixels,
            ink=ink,
            background=background,
            colored=colored,
            invert=invert,
            font_hint=font_hint,
        )
        for frame in frames
    ]
    atlas = build_atlas(ramp_text, cell_pixels, font_hint)
    grid_columns, grid_rows = _grid_size(frames[0], columns, atlas)

    if animated:
        payload, reduced = encode_animation(rendered, durations, options, output_format.upper())
        note = "，已自动压缩" if reduced else ""
        return payload, (
            f"✅ 字符画完成（{len(rendered)} 帧，{grid_columns}x{grid_rows} 字符网格，"
            f"字号 {cell_pixels}{note}）"
        )
    payload = encode_static(rendered[0], "PNG")
    return payload, (
        f"✅ 字符画完成（{grid_columns}x{grid_rows} 字符网格，"
        f"{rendered[0].width}x{rendered[0].height}，字号 {cell_pixels}）"
    )


def character_text(
    data: bytes,
    options: MediaOptions,
    *,
    columns: int = 60,
    ramp: str | None = None,
    invert: bool = False,
) -> str:
    """Render the first frame as monospace text, ready to send as a chat message."""

    ramp_text = resolve_ramp(ramp)
    frames, _, _ = _animation_frames(data, options, indices=[0])
    art = render_text(frames[0], columns=columns, ramp=ramp_text, invert=invert)
    if not art.strip():
        raise MediaOperationError("图片过于单一，无法生成字符文本")
    return art


def available_ramps() -> Sequence[str]:
    return tuple(RAMPS)
