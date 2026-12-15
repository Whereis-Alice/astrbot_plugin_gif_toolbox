"""Offline Pillow renderer for the help card.

This is the third rung of the card ladder (bundled asset -> AstrBot html_render
-> local raster -> plain text). It re-implements the same visual language as
「cards/template.py」 with pure Pillow drawing so a deployment without any
network access or browser still gets a designed card instead of a wall of text.

Everything is drawn at 「SUPERSAMPLE」x and downscaled with LANCZOS, which is what
gives the rounded corners, hairline borders and small type clean edges.
"""

from __future__ import annotations

import io
import re
from collections.abc import Sequence
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from .. import catalog
from ..fonts import font_supports, load_font, load_symbol_font
from .template import CARD_COLUMNS, CARD_WIDTH, MAX_ALIASES, REPO_URL
from .themes import Theme, hex_to_rgba, resolve_theme

SUPERSAMPLE = 2
PAGE_PAD = 40
COLUMN_GAP = 20
BLOCK_GAP = 20

RGBA = tuple[int, int, int, int]
AnyFont = ImageFont.FreeTypeFont | ImageFont.ImageFont

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[._:/-][A-Za-z0-9]+)*|\s+|.", re.S)


# --------------------------------------------------------------------------- #
# Small drawing helpers
# --------------------------------------------------------------------------- #


def _rgba(value: str, alpha: float = 1.0) -> RGBA:
    red, green, blue, opacity = hex_to_rgba(value)
    return (red, green, blue, max(0, min(255, round(opacity * alpha))))


def _mix(top: str, bottom: str, ratio: float) -> RGBA:
    tr, tg, tb, _ = hex_to_rgba(top)
    br, bg, bb, _ = hex_to_rgba(bottom)
    ratio = max(0.0, min(1.0, ratio))
    return (
        round(tr * ratio + br * (1 - ratio)),
        round(tg * ratio + bg * (1 - ratio)),
        round(tb * ratio + bb * (1 - ratio)),
        255,
    )


def _tint(base: str, accent: str, ratio: float) -> RGBA:
    """Blend 「accent」 into 「base」 while keeping 「base」's own alpha."""

    red, green, blue, _ = _mix(accent, base, ratio)
    return (red, green, blue, hex_to_rgba(base)[3])


def _vertical_gradient(size: tuple[int, int], stops: Sequence[tuple[float, RGBA]]) -> Image.Image:
    """Paint a top-to-bottom gradient through 「stops」 given as (offset, rgba)."""

    width, height = size
    ordered = sorted(stops, key=lambda item: item[0])
    strip = Image.new("RGBA", (1, max(1, height)))
    pixels = strip.load()
    for row in range(max(1, height)):
        position = row / max(1, height - 1)
        lower = ordered[0]
        upper = ordered[-1]
        for index in range(len(ordered) - 1):
            if ordered[index][0] <= position <= ordered[index + 1][0]:
                lower, upper = ordered[index], ordered[index + 1]
                break
        span = max(1e-6, upper[0] - lower[0])
        local = (position - lower[0]) / span
        pixels[0, row] = tuple(
            round(lower[1][channel] * (1 - local) + upper[1][channel] * local)
            for channel in range(4)
        )
    return strip.resize((max(1, width), max(1, height)), Image.NEAREST)


def _horizontal_gradient(size: tuple[int, int], left: RGBA, right: RGBA) -> Image.Image:
    width, height = size
    strip = Image.new("RGBA", (max(1, width), 1))
    pixels = strip.load()
    for column in range(max(1, width)):
        local = column / max(1, width - 1)
        pixels[column, 0] = tuple(
            round(left[channel] * (1 - local) + right[channel] * local)
            for channel in range(4)
        )
    return strip.resize((max(1, width), max(1, height)), Image.NEAREST)


def _radial_glow(size: tuple[int, int], colour: RGBA) -> Image.Image:
    """Soft radial highlight whose alpha reaches exactly zero at the layer edge.

    A blurred ellipse would leave a visible seam where the layer is clipped, so the
    falloff is computed analytically from the normalised radius instead.
    """

    width, height = size
    if width < 4 or height < 4:
        return Image.new("RGBA", (max(1, width), max(1, height)), (0, 0, 0, 0))
    steps = 64
    mask = Image.new("L", (steps, steps), 0)
    pixels = mask.load()
    peak = colour[3]
    centre = (steps - 1) / 2
    for row in range(steps):
        dy = (row - centre) / centre
        for column in range(steps):
            dx = (column - centre) / centre
            radius = (dx * dx + dy * dy) ** 0.5
            if radius >= 1.0:
                continue
            falloff = (1.0 - radius) ** 2
            pixels[column, row] = round(peak * falloff)
    mask = mask.resize((width, height), Image.BICUBIC)
    layer = Image.new("RGBA", (width, height), (*colour[:3], 0))
    layer.putalpha(mask)
    return layer


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


def _drop_shadow(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    *,
    blur: int,
    offset: int,
    opacity: int,
) -> None:
    left, top, right, bottom = box
    pad = blur * 3
    width = right - left + pad * 2
    height = bottom - top + pad * 2
    if width <= 0 or height <= 0:
        return
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (pad, pad, pad + (right - left), pad + (bottom - top)), radius=radius, fill=opacity
    )
    mask = mask.filter(ImageFilter.GaussianBlur(blur))
    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow.putalpha(mask)
    canvas.alpha_composite(shadow, (left - pad, top - pad + offset))


# --------------------------------------------------------------------------- #
# Fonts and text primitives
# --------------------------------------------------------------------------- #

_FONTS: dict[tuple[int, bool, bool], AnyFont] = {}


def _px(value: float) -> int:
    """CSS pixels -> device pixels of the supersampled canvas."""

    return round(value * SUPERSAMPLE)


def _font(size: float, *, mono: bool = False, bold: bool = False) -> AnyFont:
    key = (_px(size), mono, bold)
    cached = _FONTS.get(key)
    if cached is None:
        cached = load_font(key[0], monospace=mono, bold=bold)
        _FONTS[key] = cached
    return cached


def _mono(size: float, text: str, *, bold: bool = False) -> AnyFont:
    """Monospace looks great for ASCII, but Latin-only faces render CJK as tofu.

    Command usage strings mix both, so pick per string: real mono when the text is
    pure ASCII, otherwise the CJK-capable proportional face.
    """

    return _font(size, mono=text.isascii(), bold=bold)


_SYMBOL_FONTS: dict[int, object] = {}

#: CJK stand-ins for the category glyphs, used when no symbol font is installed.
_ICON_FALLBACK: dict[str, str] = {
    "tempo": "速",
    "edit": "剪",
    "transform": "变",
    "filter": "镜",
    "text": "字",
    "compose": "合",
    "meta": "箱",
}


def _icon_font(size: float, glyph: str) -> tuple[AnyFont, str]:
    """Resolve (font, text) for a category icon, degrading to a CJK stand-in."""

    key = _px(size)
    if key not in _SYMBOL_FONTS:
        _SYMBOL_FONTS[key] = load_symbol_font(key)
    symbol = _SYMBOL_FONTS[key]
    if symbol is not None and font_supports(symbol, glyph):  # type: ignore[arg-type]
        return symbol, glyph  # type: ignore[return-value]
    sans = _font(size, bold=True)
    if font_supports(sans, glyph):
        return sans, glyph
    return sans, ""


def _advance(font: AnyFont, text: str) -> int:
    if not text:
        return 0
    try:
        return round(font.getlength(text))
    except AttributeError:  # pragma: no cover - bitmap fallback font
        return font.getbbox(text)[2]


def _metrics(font: AnyFont) -> tuple[int, int]:
    try:
        ascent, descent = font.getmetrics()
    except AttributeError:  # pragma: no cover - bitmap fallback font
        size = getattr(font, "size", 12)
        ascent, descent = int(size * 0.8), int(size * 0.2)
    return ascent, descent


def _line(
    draw: ImageDraw.ImageDraw,
    origin: tuple[int, int],
    text: str,
    font: AnyFont,
    fill: RGBA,
    *,
    height: int | None = None,
    tracking: int = 0,
) -> None:
    """Draw one line of text, vertically centred inside 「height」."""

    if not text:
        return
    left, top = origin
    ascent, descent = _metrics(font)
    box = height if height is not None else ascent + descent
    baseline = top + (box + ascent - descent) // 2
    if tracking <= 0:
        draw.text((left, baseline), text, font=font, fill=fill, anchor="ls")
        return
    cursor = left
    for glyph in text:
        draw.text((cursor, baseline), glyph, font=font, fill=fill, anchor="ls")
        cursor += _advance(font, glyph) + tracking


def _tracked_width(font: AnyFont, text: str, tracking: int) -> int:
    if not text:
        return 0
    return _advance(font, text) + tracking * max(0, len(text) - 1)


def _wrap(text: str, font: AnyFont, max_width: int) -> list[str]:
    """Greedy wrap that treats ASCII words as atoms and CJK per character."""

    lines: list[str] = []
    current = ""
    for token in _WORD_RE.findall(text.strip()):
        if token.isspace():
            if "\n" in token:
                lines.append(current.rstrip())
                current = ""
            elif current:
                current += " "
            continue
        if not current or _advance(font, current + token) <= max_width:
            current += token
        else:
            lines.append(current.rstrip())
            current = token
    if current.strip():
        lines.append(current.rstrip())
    return lines or [""]


def _pill(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    *,
    fill: RGBA | None,
    radius: int,
    border: RGBA | None = None,
) -> None:
    """Rounded rectangle painted on its own layer so alpha blends correctly."""

    left, top, right, bottom = box
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    pen = ImageDraw.Draw(layer)
    shape = (0, 0, width - 1, height - 1)
    pen.rounded_rectangle(shape, radius=radius, fill=fill, outline=border, width=SUPERSAMPLE)
    canvas.alpha_composite(layer, (left, top))


def _hairline(
    canvas: Image.Image, start: tuple[int, int], length: int, colour: RGBA
) -> None:
    if length <= 0:
        return
    layer = Image.new("RGBA", (length, SUPERSAMPLE), colour)
    canvas.alpha_composite(layer, start)


# --------------------------------------------------------------------------- #
# Logo mark
# --------------------------------------------------------------------------- #

_LOGO_STOPS: tuple[tuple[float, str], ...] = (
    (0.0, "#12b8d4"),
    (0.55, "#4de2ff"),
    (1.0, "#a86bff"),
)


def _diagonal_gradient(size: int, stops: Sequence[tuple[float, str]]) -> Image.Image:
    steps = 72
    small = Image.new("RGBA", (steps, steps))
    pixels = small.load()
    ordered = sorted(stops, key=lambda item: item[0])
    for row in range(steps):
        for column in range(steps):
            position = (row + column) / (2 * (steps - 1))
            lower = ordered[0]
            upper = ordered[-1]
            for index in range(len(ordered) - 1):
                if ordered[index][0] <= position <= ordered[index + 1][0]:
                    lower, upper = ordered[index], ordered[index + 1]
                    break
            span = max(1e-6, upper[0] - lower[0])
            ratio = (position - lower[0]) / span
            pixels[column, row] = _mix(upper[1], lower[1], ratio)
    return small.resize((size, size), Image.LANCZOS)


def _star(draw: ImageDraw.ImageDraw, centre: tuple[float, float], radius: float, fill: RGBA) -> None:
    cx, cy = centre
    waist = radius * 0.26
    draw.polygon(
        [
            (cx, cy - radius),
            (cx + waist, cy - waist),
            (cx + radius, cy),
            (cx + waist, cy + waist),
            (cx, cy + radius),
            (cx - waist, cy + waist),
            (cx - radius, cy),
            (cx - waist, cy - waist),
        ],
        fill=fill,
    )


def _draw_logo(canvas: Image.Image, origin: tuple[int, int], size: int) -> None:
    """Pillow twin of 「template.LOGO_SVG」: cascading frames plus a play head."""

    tile = _diagonal_gradient(size, _LOGO_STOPS)
    tile.putalpha(_rounded_mask((size, size), round(size * 0.26)))

    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).ellipse(
        (-size * 0.35, -size * 0.55, size * 0.85, size * 0.35), fill=(255, 255, 255, 46)
    )
    tile.alpha_composite(Image.composite(sheen, Image.new("RGBA", (size, size)), tile.split()[3]))

    pen = ImageDraw.Draw(tile)
    frame_w, frame_h = size * 0.44, size * 0.36
    radius = max(2, round(size * 0.075))
    for index, alpha in ((2, 58), (1, 112), (0, 236)):
        left = size * (0.16 + 0.08 * index)
        top = size * (0.34 - 0.10 * index)
        pen.rounded_rectangle(
            (left, top, left + frame_w, top + frame_h),
            radius=radius,
            fill=(255, 255, 255, alpha),
        )

    left, top = size * 0.16, size * 0.34
    cx, cy = left + frame_w / 2, top + frame_h / 2
    reach = min(frame_w, frame_h) * 0.30
    pen.polygon(
        [
            (cx - reach * 0.72, cy - reach),
            (cx - reach * 0.72, cy + reach),
            (cx + reach, cy),
        ],
        fill=(18, 24, 48, 235),
    )

    bar_left, bar_right = size * 0.16, size * 0.84
    bar_top = size * 0.805
    bar_h = max(2, round(size * 0.048))
    pen.rounded_rectangle(
        (bar_left, bar_top, bar_right, bar_top + bar_h),
        radius=bar_h / 2,
        fill=(255, 255, 255, 92),
    )
    head = bar_left + (bar_right - bar_left) * 0.56
    pen.rounded_rectangle(
        (bar_left, bar_top, head, bar_top + bar_h), radius=bar_h / 2, fill=(255, 255, 255, 238)
    )
    dot = size * 0.052
    pen.ellipse(
        (head - dot, bar_top + bar_h / 2 - dot, head + dot, bar_top + bar_h / 2 + dot),
        fill=(255, 255, 255, 255),
    )

    _star(pen, (size * 0.795, size * 0.185), size * 0.072, (255, 255, 255, 232))
    _star(pen, (size * 0.905, size * 0.315), size * 0.042, (255, 255, 255, 176))

    canvas.alpha_composite(tile, origin)


# --------------------------------------------------------------------------- #
# Inline flow layout (chips + text that wrap like HTML inline boxes)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _Inline:
    text: str
    font: AnyFont
    fill: RGBA
    pad: int = 0
    radius: int = 0
    background: RGBA | None = None
    border: RGBA | None = None
    tracking: int = 0

    @property
    def width(self) -> int:
        return _tracked_width(self.font, self.text, self.tracking) + self.pad * 2


@dataclass(frozen=True)
class _Flow:
    height: int
    placements: tuple[tuple[_Inline, int, int], ...]


def _flow(
    items: Sequence[_Inline], max_width: int, *, gap: int, line_height: int, chip_height: int
) -> _Flow:
    placements: list[tuple[_Inline, int, int]] = []
    cursor_x = 0
    cursor_y = 0
    for item in items:
        span = item.width
        if cursor_x and cursor_x + gap + span > max_width:
            cursor_x = 0
            cursor_y += line_height
        elif cursor_x:
            cursor_x += gap
        placements.append((item, cursor_x, cursor_y))
        cursor_x += span
    height = cursor_y + (chip_height if placements else 0)
    return _Flow(height=max(height, line_height if placements else 0), placements=tuple(placements))


def _paint_flow(canvas: Image.Image, flow: _Flow, origin: tuple[int, int], chip_height: int) -> None:
    draw = ImageDraw.Draw(canvas)
    base_x, base_y = origin
    for item, offset_x, offset_y in flow.placements:
        left = base_x + offset_x
        top = base_y + offset_y
        if item.background is not None or item.border is not None:
            _pill(
                canvas,
                (left, top, left + item.width, top + chip_height),
                fill=item.background,
                radius=item.radius or chip_height // 2,
                border=item.border,
            )
        _line(
            draw,
            (left + item.pad, top),
            item.text,
            item.font,
            item.fill,
            height=chip_height,
            tracking=item.tracking,
        )


# --------------------------------------------------------------------------- #
# Block planning: every planner returns (height, painter)
# --------------------------------------------------------------------------- #

Painter = "callable"  # documented alias; kept loose to avoid a typing import


@dataclass(frozen=True)
class _Block:
    height: int
    paint: object  # Callable[[Image.Image, int, int], None]


def _plan_command(
    theme: Theme,
    index: int,
    command: catalog.Command,
    prefix: str,
    width: int,
    *,
    last: bool,
) -> _Block:
    palette = theme.palette
    gutter = _px(30)
    pad_y = _px(11)
    inner = max(_px(80), width - gutter)
    chip_h = _px(22)

    name_font = _font(15, bold=True)
    usage_text = prefix + command.usage
    usage_font = _mono(12, usage_text)
    alias_font = _font(10.5)
    summary_font = _font(13)
    index_font = _font(10.5, mono=True)

    items: list[_Inline] = [
        _Inline(command.name, name_font, _rgba(palette.text)),
        _Inline(
            usage_text,
            usage_font,
            _rgba(palette.code_text),
            pad=_px(7),
            radius=_px(7),
            background=_rgba(palette.code),
        ),
    ]
    aliases = list(command.aliases[:MAX_ALIASES])
    extra = len(command.aliases) - MAX_ALIASES
    if extra > 0:
        aliases.append(f"+{extra}")
    for alias in aliases:
        items.append(
            _Inline(
                alias,
                alias_font,
                _rgba(palette.chip_text),
                pad=_px(6),
                radius=_px(6),
                background=_rgba(palette.chip),
            )
        )

    top = _flow(items, inner, gap=_px(7), line_height=_px(26), chip_height=chip_h)
    summary_lines = _wrap(command.summary, summary_font, inner)
    summary_lh = _px(21)
    height = pad_y * 2 + top.height + _px(6) + summary_lh * len(summary_lines)

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        draw = ImageDraw.Draw(canvas)
        _line(
            draw,
            (left, top_y + pad_y),
            f"{index:02d}",
            index_font,
            _rgba(palette.faint),
            height=chip_h,
        )
        _paint_flow(canvas, top, (left + gutter, top_y + pad_y), chip_h)
        cursor = top_y + pad_y + top.height + _px(6)
        for text in summary_lines:
            _line(draw, (left + gutter, cursor), text, summary_font, _rgba(palette.muted), height=summary_lh)
            cursor += summary_lh
        if not last:
            _hairline(canvas, (left, top_y + height - SUPERSAMPLE), width, _rgba(palette.border))

    return _Block(height=height, paint=paint)


def _plan_category(theme: Theme, category: catalog.Category, prefix: str, width: int) -> _Block:
    palette = theme.palette
    pad_x = _px(22)
    pad_top = _px(20)
    pad_bottom = _px(10)
    inner = width - pad_x * 2
    radius = _px(theme.radius)

    icon_size = _px(48)
    icon_gap = _px(14)
    title_font = _font(20, bold=True)
    blurb_font = _font(12.5)
    count_font = _font(11.5)

    count_text = f"{len(category.commands)} 项"
    count_w = _advance(count_font, count_text) + _px(18)
    count_h = _px(24)

    head_text_left = icon_size + icon_gap
    head_text_width = inner - head_text_left - count_w - _px(12)
    title_lh = _px(27)
    blurb_lines = _wrap(category.blurb, blurb_font, max(_px(60), head_text_width))
    blurb_lh = _px(18)
    head_height = max(icon_size, title_lh + _px(2) + blurb_lh * len(blurb_lines))
    head_gap = _px(14)

    rows: list[_Block] = []
    total = len(category.commands)
    for number, command in enumerate(category.commands, start=1):
        rows.append(
            _plan_command(theme, number, command, prefix, inner, last=number == total)
        )
    rows_height = sum(row.height for row in rows)
    height = pad_top + head_height + head_gap + SUPERSAMPLE + rows_height + pad_bottom

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        _drop_shadow(
            canvas,
            (left, top_y, left + width, top_y + height),
            radius,
            blur=_px(9),
            offset=_px(5),
            opacity=52 if theme.is_dark else 30,
        )
        _pill(
            canvas,
            (left, top_y, left + width, top_y + height),
            fill=_rgba(palette.surface),
            radius=radius,
            border=_rgba(palette.border),
        )
        draw = ImageDraw.Draw(canvas)
        icon_left = left + pad_x
        icon_top = top_y + pad_top
        badge = Image.new("RGBA", (icon_size, icon_size), (0, 0, 0, 0))
        badge.paste(
            _horizontal_gradient(
                (icon_size, icon_size), _rgba(palette.accent_alt), _rgba(palette.accent)
            ),
            (0, 0),
        )
        badge.putalpha(_rounded_mask((icon_size, icon_size), _px(15)))
        canvas.alpha_composite(badge, (icon_left, icon_top))
        icon_font, icon_text = _icon_font(23, category.icon)
        if not icon_text:
            icon_text = _ICON_FALLBACK.get(category.key, category.title[:1])
            icon_font = _font(21, bold=True)
        icon_w = _advance(icon_font, icon_text)
        _line(
            draw,
            (icon_left + (icon_size - icon_w) // 2, icon_top),
            icon_text,
            icon_font,
            _rgba(palette.accent_ink),
            height=icon_size,
        )

        text_left = icon_left + head_text_left
        _line(draw, (text_left, icon_top), category.title, title_font, _rgba(palette.text), height=title_lh)
        cursor = icon_top + title_lh + _px(2)
        for text in blurb_lines:
            _line(draw, (text_left, cursor), text, blurb_font, _rgba(palette.faint), height=blurb_lh)
            cursor += blurb_lh

        count_left = left + width - pad_x - count_w
        _pill(
            canvas,
            (count_left, icon_top + _px(2), count_left + count_w, icon_top + _px(2) + count_h),
            fill=_rgba(palette.chip),
            radius=count_h // 2,
            border=None,
        )
        count_x = count_left + (count_w - _advance(count_font, count_text)) // 2
        _line(draw, (count_x, icon_top + _px(2)), count_text, count_font, _rgba(palette.chip_text), height=count_h)

        line_y = top_y + pad_top + head_height + head_gap
        _hairline(canvas, (left + pad_x, line_y), inner, _rgba(palette.border_strong))
        cursor = line_y + SUPERSAMPLE
        for row in rows:
            row.paint(canvas, left + pad_x, cursor)  # type: ignore[operator]
            cursor += row.height

    return _Block(height=height, paint=paint)


def _plan_hero(theme: Theme, width: int, *, version: str, theme_total: int) -> _Block:
    palette = theme.palette
    pad_x = _px(32)
    pad_y = _px(30)
    radius = _px(theme.radius + 4)

    logo_size = _px(104)
    logo_top = _px(6)
    logo_gap = _px(26)

    badge_font = _font(13, mono=True, bold=True)
    tag_font = _font(12)
    badge_w = _advance(badge_font, version) + _px(22)
    tag_w = _advance(tag_font, theme.name) + _px(20)
    side_w = max(badge_w, tag_w)
    side_h = _px(28) + _px(8) + _px(24)

    text_width = width - pad_x * 2 - logo_size - logo_gap - side_w - _px(26)
    text_width = max(_px(320), text_width)

    eyebrow_font = _font(12, bold=True)
    eyebrow_text = "ASTRBOT PLUGIN · MOTION STUDIO"
    eyebrow_lh = _px(16)
    title_font = _font(44, bold=True)
    title_thin = _font(44)
    title_lh = _px(47)
    sub_font = _font(15)
    sub_lh = _px(24)
    sub_lines = _wrap(
        "动图与静图的一站式流水线：节奏、剪辑、变换、滤镜、文字、合成，"
        "全部可在聊天里一句话完成，也可以在面板 WebUI 里可视化调参。",
        sub_font,
        text_width,
    )

    chip_font = _font(12.5)
    chip_h = _px(30)
    chip_items = [
        _Inline(
            text,
            chip_font,
            _rgba(palette.chip_text),
            pad=_px(13),
            radius=chip_h // 2,
            background=_rgba(palette.chip),
        )
        for text in (
            f"{catalog.command_count()} 条指令",
            f"{catalog.category_count()} 个分类",
            f"{theme_total} 套主题",
            "GIF · APNG · WebP · PNG · JPEG · MP4",
        )
    ]
    chips = _flow(chip_items, text_width, gap=_px(9), line_height=_px(38), chip_height=chip_h)

    from .themes import blend

    bar_h = _px(9)
    legend_font = _font(11.5)
    legend_bold = _font(11.5, bold=True)
    legend_lh = _px(18)
    dot = _px(9)
    span = max(1, len(catalog.CATEGORIES) - 1)
    legend: list[tuple[str, str, RGBA, int]] = []
    for number, category in enumerate(catalog.CATEGORIES):
        colour = _rgba(blend(palette.accent_alt, palette.accent, number / span))
        label = category.title
        count = str(len(category.commands))
        item_w = (
            dot
            + _px(6)
            + _advance(legend_font, label + " ")
            + _advance(legend_bold, count)
        )
        legend.append((label, count, colour, item_w))

    legend_rows: list[list[tuple[str, str, RGBA, int, int]]] = [[]]
    cursor = 0
    for label, count, colour, item_w in legend:
        gap = _px(16) if cursor else 0
        if cursor and cursor + gap + item_w > text_width:
            legend_rows.append([])
            cursor = 0
            gap = 0
        legend_rows[-1].append((label, count, colour, item_w, cursor + gap))
        cursor += gap + item_w
    meter_h = bar_h + _px(10) + legend_lh * len(legend_rows)

    text_h = (
        eyebrow_lh
        + _px(8)
        + title_lh
        + _px(9)
        + sub_lh * len(sub_lines)
        + _px(14)
        + chips.height
        + _px(18)
        + meter_h
    )
    height = pad_y * 2 + max(logo_size + logo_top, text_h, side_h)

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        box = (left, top_y, left + width, top_y + height)
        _drop_shadow(canvas, box, radius, blur=_px(14), offset=_px(7), opacity=64 if theme.is_dark else 34)
        panel = _vertical_gradient(
            (width, height),
            (
                (0.0, _tint(palette.surface_alt, palette.accent_alt, 0.18)),
                (0.45, _rgba(palette.surface_alt)),
                (1.0, _rgba(palette.surface)),
            ),
        )
        glow_size = (round(width * 0.62), round(height * 2.1))
        panel.alpha_composite(
            _radial_glow(glow_size, (*_rgba(palette.accent)[:3], 46)),
            (width - glow_size[0], -round(height * 0.55)),
        )
        panel.putalpha(
            ImageChops.multiply(panel.split()[3], _rounded_mask((width, height), radius))
        )
        canvas.alpha_composite(panel, (left, top_y))
        _pill(canvas, box, fill=None, radius=radius, border=_rgba(palette.border_strong))

        accent_bar = _horizontal_gradient(
            (width - radius * 2, _px(3)), _rgba(palette.accent_alt), _rgba(palette.accent)
        )
        accent_bar.putalpha(_rounded_mask(accent_bar.size, _px(2)))
        canvas.alpha_composite(accent_bar, (left + radius, top_y + SUPERSAMPLE))

        _draw_logo(canvas, (left + pad_x, top_y + pad_y + logo_top), logo_size)

        draw = ImageDraw.Draw(canvas)
        text_left = left + pad_x + logo_size + logo_gap
        cursor_y = top_y + pad_y
        _line(
            draw,
            (text_left, cursor_y),
            eyebrow_text,
            eyebrow_font,
            _rgba(palette.accent),
            height=eyebrow_lh,
            tracking=_px(1.6),
        )
        cursor_y += eyebrow_lh + _px(8)
        head = "GIF 工具箱 "
        _line(draw, (text_left, cursor_y), head, title_font, _rgba(palette.text), height=title_lh)
        _line(
            draw,
            (text_left + _advance(title_font, head), cursor_y),
            "Toolbox",
            title_thin,
            _rgba(palette.faint),
            height=title_lh,
        )
        cursor_y += title_lh + _px(9)
        for text in sub_lines:
            _line(draw, (text_left, cursor_y), text, sub_font, _rgba(palette.muted), height=sub_lh)
            cursor_y += sub_lh
        cursor_y += _px(14)
        _paint_flow(canvas, chips, (text_left, cursor_y), chip_h)
        cursor_y += chips.height + _px(18)

        bar = Image.new("RGBA", (text_width, bar_h), (0, 0, 0, 0))
        bar_pen = ImageDraw.Draw(bar)
        total = sum(len(item.commands) for item in catalog.CATEGORIES) or 1
        offset = 0.0
        for number, category in enumerate(catalog.CATEGORIES):
            share = len(category.commands) / total * text_width
            colour = _rgba(blend(palette.accent_alt, palette.accent, number / span))
            bar_pen.rectangle((round(offset), 0, round(offset + share), bar_h), fill=colour)
            offset += share
        bar.putalpha(_rounded_mask((text_width, bar_h), bar_h // 2))
        canvas.alpha_composite(bar, (text_left, cursor_y))
        cursor_y += bar_h + _px(10)
        for row in legend_rows:
            for label, count, colour, _item_w, offset_x in row:
                dot_top = cursor_y + (legend_lh - dot) // 2
                ImageDraw.Draw(canvas).ellipse(
                    (
                        text_left + offset_x,
                        dot_top,
                        text_left + offset_x + dot,
                        dot_top + dot,
                    ),
                    fill=colour,
                )
                label_x = text_left + offset_x + dot + _px(6)
                _line(draw, (label_x, cursor_y), label + " ", legend_font, _rgba(palette.muted), height=legend_lh)
                _line(
                    draw,
                    (label_x + _advance(legend_font, label + " "), cursor_y),
                    count,
                    legend_bold,
                    _rgba(palette.text),
                    height=legend_lh,
                )
            cursor_y += legend_lh

        side_left = left + width - pad_x - side_w
        badge_top = top_y + pad_y + _px(2)
        _pill(
            canvas,
            (side_left + side_w - badge_w, badge_top, side_left + side_w, badge_top + _px(28)),
            fill=_rgba(palette.accent),
            radius=_px(14),
        )
        _line(
            draw,
            (side_left + side_w - badge_w + _px(11), badge_top),
            version,
            badge_font,
            _rgba(palette.accent_ink),
            height=_px(28),
        )
        tag_top = badge_top + _px(28) + _px(8)
        _pill(
            canvas,
            (side_left + side_w - tag_w, tag_top, side_left + side_w, tag_top + _px(24)),
            fill=None,
            radius=_px(12),
            border=_rgba(palette.border_strong),
        )
        _line(
            draw,
            (side_left + side_w - tag_w + _px(10), tag_top),
            theme.name,
            tag_font,
            _rgba(palette.muted),
            height=_px(24),
        )

    return _Block(height=height, paint=paint)


def _plan_prefix(theme: Theme, prefix: str, width: int) -> _Block:
    palette = theme.palette
    pad_x = _px(20)
    pad_y = _px(13)
    radius = _px(min(theme.radius, 18))
    chip_h = _px(24)
    label_font = _font(11.5, bold=True)
    text_font = _font(12)

    def code(text: str) -> _Inline:
        return _Inline(
            text,
            _mono(12, text),
            _rgba(palette.code_text),
            pad=_px(8),
            radius=_px(7),
            background=_rgba(palette.code),
        )

    def plain(text: str) -> _Inline:
        return _Inline(text, text_font, _rgba(palette.muted))

    items = [
        _Inline(
            "指令前缀",
            label_font,
            _rgba(palette.accent_ink),
            pad=_px(11),
            radius=chip_h // 2,
            background=_rgba(palette.accent),
        ),
        code(prefix if prefix else "（无前缀）"),
        _Inline("·", text_font, _rgba(palette.faint)),
        plain("示例"),
        code(prefix + "调速 1.5"),
        _Inline("·", text_font, _rgba(palette.faint)),
        plain("换主题"),
        code(prefix + "工具箱 主题 极光"),
        _Inline("·", text_font, _rgba(palette.faint)),
        plain("图片来源：直接附图 / 引用回复 / @成员头像 / 图片直链"),
    ]
    flow = _flow(items, width - pad_x * 2, gap=_px(8), line_height=_px(32), chip_height=chip_h)
    height = pad_y * 2 + flow.height

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        _pill(
            canvas,
            (left, top_y, left + width, top_y + height),
            fill=_rgba(palette.surface),
            radius=radius,
            border=_rgba(palette.border),
        )
        _paint_flow(canvas, flow, (left + pad_x, top_y + pad_y), chip_h)

    return _Block(height=height, paint=paint)


_FOOTER_COLUMNS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "怎么给图",
        (
            ("指令后直接附上图片或动图", ""),
            ("引用回复一条含图消息", ""),
            ("@某人则取其头像", ""),
            ("粘贴公网图片直链（已做 SSRF 校验）", ""),
        ),
    ),
    (
        "参数速记",
        (
            ("倍率", "{p}加速 2.5"),
            ("尺寸", "{p}缩放 480x270"),
            ("比例", "{p}动图裁剪 16:9 居中"),
            ("取帧", "{p}动图截取 5-20帧"),
        ),
    ),
    (
        "工作台 & 主题",
        (
            ("面板侧栏打开「GIF 工具箱」可视化工作台", ""),
            ("支持链式管线：上传一次，连续叠加多步", ""),
            ("__THEMES__", ""),
            ("当前", "__KEY__"),
        ),
    ),
)


def _plan_footer(theme: Theme, prefix: str, theme_names: Sequence[str], width: int) -> _Block:
    palette = theme.palette
    pad_x = _px(24)
    pad_y = _px(22)
    radius = _px(min(theme.radius, 18))
    gap = _px(24)
    column_count = len(_FOOTER_COLUMNS)
    col_w = (width - pad_x * 2 - gap * (column_count - 1)) // column_count

    head_font = _font(11, bold=True)
    head_lh = _px(15)
    body_font = _font(12)
    body_lh = _px(21)
    bullet = _px(12)

    columns: list[tuple[str, list[_Flow]]] = []
    for heading, entries in _FOOTER_COLUMNS:
        flows: list[_Flow] = []
        for text, code_text in entries:
            label = text.replace("__THEMES__", "主题 " + " · ".join(theme_names))
            items: list[_Inline] = []
            for chunk in _wrap(label, body_font, col_w - bullet):
                items.append(_Inline(chunk, body_font, _rgba(palette.muted)))
            if code_text:
                snippet = code_text.replace("{p}", prefix).replace("__KEY__", theme.key)
                items.append(
                    _Inline(
                        snippet,
                        _mono(11.5, snippet),
                        _rgba(palette.code_text),
                        pad=_px(7),
                        radius=_px(6),
                        background=_rgba(palette.code),
                    )
                )
            flows.append(
                _flow(items, col_w - bullet, gap=_px(6), line_height=body_lh, chip_height=body_lh)
            )
        columns.append((heading, flows))

    body_heights = [
        sum(flow.height for flow in flows) + _px(4) * (len(flows) - 1) for _heading, flows in columns
    ]
    height = pad_y * 2 + head_lh + _px(10) + max(body_heights)

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        _pill(
            canvas,
            (left, top_y, left + width, top_y + height),
            fill=_rgba(palette.surface),
            radius=radius,
            border=_rgba(palette.border),
        )
        draw = ImageDraw.Draw(canvas)
        for index, (heading, flows) in enumerate(columns):
            col_left = left + pad_x + index * (col_w + gap)
            _line(
                draw,
                (col_left, top_y + pad_y),
                heading,
                head_font,
                _rgba(palette.accent),
                height=head_lh,
                tracking=_px(1.2),
            )
            cursor = top_y + pad_y + head_lh + _px(10)
            for flow in flows:
                dot_top = cursor + (body_lh - _px(4)) // 2
                draw.ellipse(
                    (col_left, dot_top, col_left + _px(4), dot_top + _px(4)),
                    fill=_rgba(palette.faint),
                )
                _paint_flow(canvas, flow, (col_left + bullet, cursor), body_lh)
                cursor += flow.height + _px(4)

    return _Block(height=height, paint=paint)


def _plan_stamp(theme: Theme, width: int) -> _Block:
    palette = theme.palette
    font = _font(11.5, mono=True)
    tag_font = _font(11.5)
    height = _px(26)
    repo = REPO_URL.replace("https://", "")

    def paint(canvas: Image.Image, left: int, top_y: int) -> None:
        draw = ImageDraw.Draw(canvas)
        repo_w = _advance(font, repo)
        tag_w = _advance(tag_font, theme.tagline)
        rule = _px(46)
        total = repo_w + _px(14) + rule + _px(14) + tag_w
        cursor = left + (width - total) // 2
        _line(draw, (cursor, top_y), repo, font, _rgba(palette.faint), height=height)
        cursor += repo_w + _px(14)
        _hairline(canvas, (cursor, top_y + height // 2), rule, _rgba(palette.border_strong))
        cursor += rule + _px(14)
        _line(draw, (cursor, top_y), theme.tagline, tag_font, _rgba(palette.faint), height=height)

    return _Block(height=height, paint=paint)


# --------------------------------------------------------------------------- #
# Canvas + assembly
# --------------------------------------------------------------------------- #


def _canvas(theme: Theme, size: tuple[int, int]) -> Image.Image:
    palette = theme.palette
    width, height = size
    base = _vertical_gradient(
        size,
        (
            (0.0, _rgba(palette.canvas_from)),
            (0.5, _rgba(palette.canvas_mid)),
            (1.0, _rgba(palette.canvas_to)),
        ),
    )
    strength = 74 if theme.is_dark else 40
    glow = _radial_glow((width, round(height * 0.55)), (*_rgba(palette.accent)[:3], strength))
    base.alpha_composite(glow, (0, -round(height * 0.18)))
    glow_alt = _radial_glow(
        (round(width * 0.8), round(height * 0.4)), (*_rgba(palette.accent_alt)[:3], strength - 18)
    )
    base.alpha_composite(glow_alt, (round(width * 0.2), height - round(height * 0.32)))

    if "repeating-linear" in theme.overlay_css:
        grid = Image.new("RGBA", size, (0, 0, 0, 0))
        pen = ImageDraw.Draw(grid)
        colour = (*_rgba(palette.border_strong)[:3], 30)
        step = _px(34)
        for x in range(0, width, step):
            pen.line((x, 0, x, height), fill=colour, width=SUPERSAMPLE)
        for y in range(0, height, step):
            pen.line((0, y, width, y), fill=colour, width=SUPERSAMPLE)
        base.alpha_composite(grid)
    return base


def _pack(blocks: Sequence[_Block], columns: int) -> list[list[int]]:
    """Longest-processing-time packing, then restore reading order per column."""

    buckets: list[list[int]] = [[] for _ in range(columns)]
    loads = [0] * columns
    order = sorted(range(len(blocks)), key=lambda index: blocks[index].height, reverse=True)
    for index in order:
        target = min(range(columns), key=lambda slot: loads[slot])
        buckets[target].append(index)
        loads[target] += blocks[index].height + BLOCK_GAP
    return [sorted(bucket) for bucket in buckets]


def render_card_image(
    theme: Theme | str,
    *,
    prefix: str = "/",
    version: str = "v3.5.1",
    width: int = CARD_WIDTH,
    columns: int = CARD_COLUMNS,
) -> bytes:
    """Render the help card entirely offline with Pillow and return PNG bytes."""

    from .themes import THEMES

    resolved = theme if isinstance(theme, Theme) else resolve_theme(str(theme))
    clean_prefix = (prefix or "").strip()
    theme_names = [item.name for item in THEMES.values()]
    column_count = max(1, int(columns))

    dev_width = _px(width)
    pad = _px(PAGE_PAD)
    content = dev_width - pad * 2

    hero = _plan_hero(resolved, content, version=version, theme_total=len(theme_names))
    strip = _plan_prefix(resolved, clean_prefix, content)
    column_gap = _px(COLUMN_GAP)
    block_gap = _px(BLOCK_GAP)
    col_width = (content - column_gap * (column_count - 1)) // column_count

    blocks = [
        _plan_category(resolved, category, clean_prefix, col_width)
        for category in catalog.CATEGORIES
    ]
    buckets = _pack(blocks, column_count)
    board_height = max(
        (
            sum(blocks[index].height for index in bucket) + block_gap * max(0, len(bucket) - 1)
            for bucket in buckets
        ),
        default=0,
    )

    footer = _plan_footer(resolved, clean_prefix, theme_names, content)
    stamp = _plan_stamp(resolved, content)

    total_height = (
        pad
        + hero.height
        + _px(18)
        + strip.height
        + _px(22)
        + board_height
        + _px(22)
        + footer.height
        + _px(16)
        + stamp.height
        + pad
    )

    canvas = _canvas(resolved, (dev_width, total_height))
    cursor = pad
    hero.paint(canvas, pad, cursor)  # type: ignore[operator]
    cursor += hero.height + _px(18)
    strip.paint(canvas, pad, cursor)  # type: ignore[operator]
    cursor += strip.height + _px(22)
    for slot, bucket in enumerate(buckets):
        column_left = pad + slot * (col_width + column_gap)
        column_top = cursor
        for index in bucket:
            blocks[index].paint(canvas, column_left, column_top)  # type: ignore[operator]
            column_top += blocks[index].height + block_gap
    cursor += board_height + _px(22)
    footer.paint(canvas, pad, cursor)  # type: ignore[operator]
    cursor += footer.height + _px(16)
    stamp.paint(canvas, pad, cursor)  # type: ignore[operator]

    flat = Image.new("RGB", canvas.size, _rgba(resolved.palette.canvas_from)[:3])
    flat.paste(canvas, (0, 0), canvas)
    final = flat.resize(
        (width, max(1, round(total_height / SUPERSAMPLE))), Image.LANCZOS
    )
    buffer = io.BytesIO()
    final.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


__all__ = ["SUPERSAMPLE", "render_card_image"]
