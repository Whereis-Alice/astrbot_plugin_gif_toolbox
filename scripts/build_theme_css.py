"""Generate the WebUI theme stylesheet from :mod:cards.themes.

The WebUI reuses the exact same palette as the help cards so that a screenshot
of the Dashboard and a rendered card always look like the same product.  Run
this script after touching 「cards/themes.py」::

    python astrbot_plugin_gif_toolbox/scripts/build_theme_css.py

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from astrbot_plugin_gif_toolbox.cards.themes import (
    DEFAULT_THEME,
    THEMES,
    Theme,
)

OUTPUT = PLUGIN_ROOT / "pages" / "toolbox" / "theme.css"

HEADER = """/* ---------------------------------------------------------------------------
 * GENERATED FILE - do not edit by hand.
 * Source: astrbot_plugin_gif_toolbox/cards/themes.py
 * Rebuild: python astrbot_plugin_gif_toolbox/scripts/build_theme_css.py
 *
 * Every theme exposes the same 28 custom properties as the help-card renderer,
 * plus a handful of WebUI-only extras derived from the palette.
 * ------------------------------------------------------------------------- */
"""


def extras(theme: Theme) -> dict[str, str]:
    """WebUI-only variables that have no meaning on a static card."""

    dark = theme.is_dark
    return {
        "--mode": theme.mode,
        "--glass-blur": "20px" if theme.glass else "10px",
        "--rail": theme.palette.canvas_from if dark else theme.palette.surface_alt,
        "--track": "rgba(255, 255, 255, 0.10)" if dark else "rgba(15, 23, 42, 0.10)",
        "--hairline": "rgba(255, 255, 255, 0.06)" if dark else "rgba(15, 23, 42, 0.05)",
        "--lift": "rgba(255, 255, 255, 0.05)" if dark else "rgba(255, 255, 255, 0.72)",
        "--sunken": "rgba(0, 0, 0, 0.28)" if dark else "rgba(15, 23, 42, 0.045)",
        "--checker": "rgba(255, 255, 255, 0.055)" if dark else "rgba(15, 23, 42, 0.055)",
        "--danger": "#ff7a86" if dark else "#d02c46",
        "--success": "#54e3ae" if dark else "#12855f",
        "--warn": "#ffc46b" if dark else "#a35c05",
    }


def block(selector: str, variables: dict[str, str], *, scheme: str | None = None) -> str:
    """Render one CSS rule from a mapping of custom properties."""

    lines = [f"{selector} {{"]
    lines.extend(f"  {name}: {value};" for name, value in variables.items())
    if scheme:
        lines.append(f"  color-scheme: {scheme};")
    lines.append("}")
    return "\n".join(lines)


def render() -> str:
    """Build the whole stylesheet: a :root fallback plus one rule per theme."""

    chunks = [HEADER]
    default = THEMES[DEFAULT_THEME]
    default_vars = {**default.css_variables(), **extras(default)}
    chunks.append("/* Fallback so the shell is styled before app.js boots. */")
    chunks.append(block(":root", default_vars, scheme=default.mode))
    for key, theme in THEMES.items():
        variables = {**theme.css_variables(), **extras(theme)}
        chunks.append(f"/* {theme.name} - {theme.tagline} */")
        chunks.append(block(f'[data-toolbox-theme="{key}"]', variables, scheme=theme.mode))
    return "\n\n".join(chunks) + "\n"


def main() -> int:
    css = render()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(css, encoding="utf-8")
    print(f"wrote {OUTPUT.relative_to(PLUGIN_ROOT)} ({len(css.encode('utf-8'))} bytes)")
    print(f"themes: {', '.join(THEMES)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
