"""Help-card rendering for the GIF toolbox.

Three renderers share one visual language and one palette source:

* 「themes」   — the palette/typography definitions, also consumed by the WebUI.
* 「template」 — HTML for AstrBot's built-in 「html_render」 (and for the build script
  that bakes the bundled preview images).
* 「raster」   — a pure Pillow re-implementation used when no browser is reachable.

「asset_card_path」 exposes the pre-rendered images that ship with the plugin, which
is the fastest and most reliable path at runtime.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

from pathlib import Path

from .raster import render_card_image
from .template import (
    CARD_COLUMNS,
    CARD_WIDTH,
    LOGO_ICON_SVG,
    LOGO_SVG,
    MAX_ALIASES,
    REPO_URL,
    build_card_html,
    pack_columns,
)
from .themes import (
    DEFAULT_THEME,
    THEMES,
    Palette,
    Theme,
    blend,
    hex_to_rgba,
    resolve_theme,
    theme_keys,
    themes_payload,
    to_css,
)

#: Where 「scripts/render_cards.py」 writes the baked previews.
ASSET_DIR = Path(__file__).resolve().parent.parent / "assets" / "cards"


def asset_card_path(theme: str | Theme) -> Path | None:
    """Return the bundled preview for 「theme」, or 「None」 when it was not baked."""

    key = theme.key if isinstance(theme, Theme) else resolve_theme(str(theme)).key
    candidate = ASSET_DIR / f"help_{key}.webp"
    try:
        return candidate if candidate.is_file() else None
    except OSError:  # pragma: no cover - unreadable mount
        return None


def available_asset_themes() -> tuple[str, ...]:
    """Theme keys that have a bundled preview image."""

    return tuple(key for key in theme_keys() if asset_card_path(key) is not None)


__all__ = [
    "ASSET_DIR",
    "CARD_COLUMNS",
    "CARD_WIDTH",
    "DEFAULT_THEME",
    "LOGO_ICON_SVG",
    "LOGO_SVG",
    "MAX_ALIASES",
    "REPO_URL",
    "THEMES",
    "Palette",
    "Theme",
    "asset_card_path",
    "available_asset_themes",
    "blend",
    "build_card_html",
    "hex_to_rgba",
    "pack_columns",
    "render_card_image",
    "resolve_theme",
    "theme_keys",
    "themes_payload",
    "to_css",
]
