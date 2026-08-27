"""Font discovery helpers shared by card rendering, captions and character art.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import functools
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PLUGIN_DIR = Path(__file__).resolve().parent
BUNDLED_FONT_DIR = PLUGIN_DIR / "assets" / "fonts"

#: Fonts that ship with AstrBot itself (relative to the AstrBot working directory).
ASTRBOT_FONT_HINTS: tuple[str, ...] = (
    "data/font.ttf",
    "data/fonts/font.ttf",
)

#: Proportional faces with good CJK coverage, ordered by preference per platform.
SANS_CANDIDATES: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhl.ttc",
    "C:/Windows/Fonts/Deng.ttf",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/NotoSansSC-VF.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/arphic/uming.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)

#: Bold proportional faces, used for card headings when available.
BOLD_CANDIDATES: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    # Linux
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

#: Monospaced faces, required so that character art aligns on a fixed grid.
MONO_CANDIDATES: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/lucon.ttf",
    "C:/Windows/Fonts/cour.ttf",
    # macOS
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Monaco.ttf",
    "/System/Library/Fonts/SFNSMono.ttf",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansMono-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Regular.ttf",
    "/usr/share/fonts/truetype/ubuntu/UbuntuMono-R.ttf",
)

#: Faces that carry geometric/dingbat symbols used for the card category icons.
SYMBOL_CANDIDATES: tuple[str, ...] = (
    # Windows
    "C:/Windows/Fonts/seguisym.ttf",
    "C:/Windows/Fonts/seguiemj.ttf",
    # macOS
    "/System/Library/Fonts/Apple Symbols.ttf",
    "/System/Library/Fonts/Supplemental/Apple Symbols.ttf",
    # Linux
    "/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansSymbols2-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansSymbols-Regular.ttf",
    "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf",
    "/usr/share/fonts/truetype/Symbola.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/unifont/unifont.ttf",
)

_BUNDLED_SANS_NAMES = ("sans.ttf", "sans.otf", "ui.ttf", "font.ttf")
_BUNDLED_BOLD_NAMES = ("sans-bold.ttf", "bold.ttf", "sans.ttf", "font.ttf")
_BUNDLED_MONO_NAMES = ("mono.ttf", "mono.otf", "code.ttf")
_BUNDLED_SYMBOL_NAMES = ("symbol.ttf", "symbols.ttf")


def _existing(paths: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    for raw in paths:
        try:
            candidate = Path(raw)
        except (OSError, ValueError):
            continue
        try:
            if candidate.is_file():
                found.append(candidate)
        except OSError:
            continue
    return found


def _bundled(names: tuple[str, ...]) -> list[Path]:
    found: list[Path] = []
    try:
        if not BUNDLED_FONT_DIR.is_dir():
            return found
    except OSError:
        return found
    for name in names:
        candidate = BUNDLED_FONT_DIR / name
        try:
            if candidate.is_file():
                found.append(candidate)
        except OSError:
            continue
    return found


@functools.lru_cache(maxsize=8)
def _ordered_candidates(monospace: bool, bold: bool = False) -> tuple[Path, ...]:
    """Return the search order for a font family, most preferred first."""

    chain: list[Path] = []
    if monospace:
        chain.extend(_bundled(_BUNDLED_MONO_NAMES))
    elif bold:
        chain.extend(_bundled(_BUNDLED_BOLD_NAMES))
    else:
        chain.extend(_bundled(_BUNDLED_SANS_NAMES))
    chain.extend(_existing(ASTRBOT_FONT_HINTS))
    if monospace:
        chain.extend(_existing(MONO_CANDIDATES))
    elif bold:
        chain.extend(_existing(BOLD_CANDIDATES))
        chain.extend(_existing(SANS_CANDIDATES))
    else:
        chain.extend(_existing(SANS_CANDIDATES))
    if monospace:
        # A proportional CJK face still beats a Latin-only fallback for Chinese text.
        chain.extend(_existing(SANS_CANDIDATES))
    deduped: list[Path] = []
    seen: set[str] = set()
    for item in chain:
        key = str(item).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return tuple(deduped)


def font_candidates(
    monospace: bool = False,
    hint: str | None = None,
    bold: bool = False,
) -> tuple[Path, ...]:
    """Expose the resolution order, optionally prefixed with a user supplied path."""

    candidates = _ordered_candidates(monospace, bold)
    if hint:
        try:
            explicit = Path(hint).expanduser()
        except (OSError, ValueError):
            return candidates
        try:
            if explicit.is_file():
                return (explicit, *candidates)
        except OSError:
            return candidates
    return candidates


@functools.lru_cache(maxsize=64)
def _load_cached(path: str, size: int) -> ImageFont.FreeTypeFont | None:
    try:
        return ImageFont.truetype(path, size)
    except (OSError, ValueError):
        return None


def load_font(
    size: int,
    *,
    monospace: bool = False,
    hint: str | None = None,
    bold: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the best available font at 「size」 pixels, never raising on failure."""

    size = max(6, min(400, int(size)))
    for candidate in font_candidates(monospace=monospace, hint=hint, bold=bold):
        font = _load_cached(str(candidate), size)
        if font is not None:
            return font
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - Pillow < 10.1 has no size argument
        return ImageFont.load_default()


@functools.lru_cache(maxsize=1)
def symbol_font_candidates() -> tuple[Path, ...]:
    """Search order for symbol/dingbat faces, most preferred first."""

    chain = [*_bundled(_BUNDLED_SYMBOL_NAMES), *_existing(SYMBOL_CANDIDATES)]
    deduped: list[Path] = []
    seen: set[str] = set()
    for item in chain:
        key = str(item).lower()
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return tuple(deduped)


def load_symbol_font(size: int, *, hint: str | None = None) -> ImageFont.FreeTypeFont | None:
    """Load a symbol face, or 「None」 when the host has no suitable font."""

    size = max(6, min(400, int(size)))
    candidates = symbol_font_candidates()
    if hint:
        try:
            explicit = Path(hint).expanduser()
            if explicit.is_file():
                candidates = (explicit, *candidates)
        except (OSError, ValueError):
            pass
    for candidate in candidates:
        font = _load_cached(str(candidate), size)
        if font is not None:
            return font
    return None


#: A plane-15 private-use code point that no real font maps, used as the tofu probe.
_MISSING_PROBE = "\U000f0000"


def _glyph_signature(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, char: str) -> bytes:
    box = max(12, int(getattr(font, "size", 16) or 16) * 2)
    canvas = Image.new("L", (box, box), 0)
    ImageDraw.Draw(canvas).text((box // 8, box // 8), char, font=font, fill=255)
    return canvas.tobytes()


def _compare_glyph(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, char: str) -> bool:
    try:
        drawn = _glyph_signature(font, char)
    except Exception:  # pragma: no cover - broken fonts can raise anything
        return False
    if not any(drawn):
        return False
    try:
        tofu = _glyph_signature(font, _MISSING_PROBE)
    except Exception:  # pragma: no cover
        return True
    return drawn != tofu


@functools.lru_cache(maxsize=512)
def _supports_cached(path: str, size: int, char: str) -> bool:
    font = _load_cached(path, size)
    return False if font is None else _compare_glyph(font, char)


def font_supports(font: ImageFont.FreeTypeFont | ImageFont.ImageFont, char: str) -> bool:
    """Heuristic glyph coverage test.

    Pillow exposes no cmap API, so render 「char」 and compare it against a private-use
    code point that cannot exist: an identical bitmap means we got the 「.notdef」 box.
    """

    if not char:
        return False
    path = getattr(font, "path", None)
    size = int(getattr(font, "size", 0) or 0)
    if isinstance(path, str) and size:
        return _supports_cached(path, size, char)
    return _compare_glyph(font, char)


def has_scalable_font(
    monospace: bool = False,
    hint: str | None = None,
    bold: bool = False,
) -> bool:
    """Report whether a real TrueType face is available (used for graceful degradation)."""

    return bool(font_candidates(monospace=monospace, hint=hint, bold=bold))


__all__ = [
    "ASTRBOT_FONT_HINTS",
    "BOLD_CANDIDATES",
    "BUNDLED_FONT_DIR",
    "MONO_CANDIDATES",
    "PLUGIN_DIR",
    "SANS_CANDIDATES",
    "SYMBOL_CANDIDATES",
    "font_candidates",
    "font_supports",
    "has_scalable_font",
    "load_font",
    "load_symbol_font",
    "symbol_font_candidates",
]
