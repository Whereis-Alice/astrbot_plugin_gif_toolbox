"""HTML template for the GIF Toolbox help card.

The layout is a full redesign (not a recolour): an editorial hero band with the
plugin logo mark, a live prefix hint strip, a two-column category board where
every command is a typographic row, and a three-column footer.

Public API::

    build_card_html(theme, prefix="/", version="v3.2.0") -> str
    LOGO_SVG        # standalone 512x512 logo, also written to assets/logo.svg
    LOGO_ICON_SVG   # full-bleed 512x512 app icon, baked into the root logo.png that
                    # AstrBot's dashboard picks up for the plugin card
    CARD_WIDTH      # nominal CSS width; render at scale 2 for retina output
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from html import escape

from .. import catalog
from .themes import Theme, resolve_theme

CARD_WIDTH = 1560
CARD_COLUMNS = 3
MAX_ALIASES = 3

REPO_URL = "https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox"

# --------------------------------------------------------------------------- #
# Logo
# --------------------------------------------------------------------------- #

LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512" role="img" aria-label="GIF Toolbox">
  <defs>
    <linearGradient id="gtBase" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#12b8d4"/>
      <stop offset=".48" stop-color="#4de2ff"/>
      <stop offset="1" stop-color="#a86bff"/>
    </linearGradient>
    <linearGradient id="gtSheen" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity=".38"/>
      <stop offset=".55" stop-color="#ffffff" stop-opacity="0"/>
    </linearGradient>
    <linearGradient id="gtFrame" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity=".96"/>
      <stop offset="1" stop-color="#e6f6ff" stop-opacity=".88"/>
    </linearGradient>
    <linearGradient id="gtPlay" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#1b2a55"/>
      <stop offset="1" stop-color="#6d3bb5"/>
    </linearGradient>
    <filter id="gtShadow" x="-30%" y="-30%" width="160%" height="160%">
      <feDropShadow dx="0" dy="10" stdDeviation="14" flood-color="#06121f" flood-opacity=".34"/>
    </filter>
  </defs>

  <rect x="24" y="24" width="464" height="464" rx="116" fill="url(#gtBase)"/>
  <rect x="24" y="24" width="464" height="464" rx="116" fill="url(#gtSheen)"/>
  <rect x="24" y="24" width="464" height="464" rx="116" fill="none" stroke="#ffffff" stroke-opacity=".34" stroke-width="4"/>

  <g filter="url(#gtShadow)">
    <rect x="118" y="112" width="230" height="176" rx="30" fill="#ffffff" fill-opacity=".24"/>
    <rect x="118" y="112" width="230" height="176" rx="30" fill="none" stroke="#ffffff" stroke-opacity=".5" stroke-width="5"/>
    <rect x="150" y="150" width="230" height="176" rx="30" fill="#ffffff" fill-opacity=".4"/>
    <rect x="150" y="150" width="230" height="176" rx="30" fill="none" stroke="#ffffff" stroke-opacity=".62" stroke-width="5"/>
    <rect x="182" y="188" width="230" height="176" rx="30" fill="url(#gtFrame)"/>
    <path d="M243 236.5 L243 315.5 L311 276 Z" fill="url(#gtPlay)"/>
  </g>

  <g fill="#0d1b2e" fill-opacity=".2">
    <rect x="150" y="392" width="212" height="18" rx="9"/>
  </g>
  <g fill="#ffffff" fill-opacity=".9">
    <rect x="150" y="392" width="212" height="18" rx="9" fill-opacity=".34"/>
    <rect x="150" y="392" width="96" height="18" rx="9"/>
    <circle cx="246" cy="401" r="17" fill="#ffffff"/>
    <circle cx="246" cy="401" r="7" fill="#6d3bb5" fill-opacity=".85"/>
  </g>

  <path d="M394 96 L404 128 L436 138 L404 148 L394 180 L384 148 L352 138 L384 128 Z"
        fill="#ffffff" fill-opacity=".96"/>
  <path d="M330 66 L335.5 82 L351 87.5 L335.5 93 L330 109 L324.5 93 L309 87.5 L324.5 82 Z"
        fill="#ffffff" fill-opacity=".74"/>
</svg>
"""

LOGO_MARK = """<svg class="mark" viewBox="0 0 512 512" role="img" aria-label="logo">
  <defs>
    <linearGradient id="mkBase" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#12b8d4"/>
      <stop offset=".48" stop-color="#4de2ff"/>
      <stop offset="1" stop-color="#a86bff"/>
    </linearGradient>
    <linearGradient id="mkPlay" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#16244a"/>
      <stop offset="1" stop-color="#6d3bb5"/>
    </linearGradient>
  </defs>
  <rect x="24" y="24" width="464" height="464" rx="116" fill="url(#mkBase)"/>
  <rect x="24" y="24" width="464" height="464" rx="116" fill="none" stroke="#ffffff" stroke-opacity=".34" stroke-width="6"/>
  <rect x="122" y="120" width="226" height="172" rx="30" fill="#ffffff" fill-opacity=".26"/>
  <rect x="154" y="158" width="226" height="172" rx="30" fill="#ffffff" fill-opacity=".44"/>
  <rect x="186" y="196" width="226" height="172" rx="30" fill="#ffffff" fill-opacity=".95"/>
  <path d="M247 244 L247 320 L313 282 Z" fill="url(#mkPlay)"/>
  <path d="M396 100 L406 130 L436 140 L406 150 L396 180 L386 150 L356 140 L386 130 Z"
        fill="#ffffff" fill-opacity=".95"/>
</svg>"""


LOGO_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512" role="img" aria-label="GIF Toolbox">
  <defs>
    <linearGradient id="icBase" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#0cc4e8"/>
      <stop offset=".42" stop-color="#4de2ff"/>
      <stop offset="1" stop-color="#9b4dff"/>
    </linearGradient>
    <linearGradient id="icSheen" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#ffffff" stop-opacity=".3"/>
      <stop offset=".52" stop-color="#ffffff" stop-opacity="0"/>
    </linearGradient>
    <radialGradient id="icVignette" cx=".5" cy=".5" r=".72">
      <stop offset=".68" stop-color="#160736" stop-opacity="0"/>
      <stop offset="1" stop-color="#160736" stop-opacity=".26"/>
    </radialGradient>
    <linearGradient id="icCard" x1="0" y1="0" x2=".32" y2="1">
      <stop offset="0" stop-color="#ffffff"/>
      <stop offset="1" stop-color="#e6f4ff"/>
    </linearGradient>
    <linearGradient id="icPlay" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#122350"/>
      <stop offset="1" stop-color="#6b32bd"/>
    </linearGradient>
    <filter id="icDrop" x="-40%" y="-40%" width="180%" height="180%">
      <feDropShadow dx="0" dy="14" stdDeviation="18" flood-color="#071227" flood-opacity=".34"/>
    </filter>
  </defs>

  <rect width="512" height="512" fill="url(#icBase)"/>
  <rect width="512" height="512" fill="url(#icSheen)"/>
  <rect width="512" height="512" fill="url(#icVignette)"/>

  <g filter="url(#icDrop)">
    <rect x="96" y="110" width="252" height="196" rx="36" fill="#ffffff" fill-opacity=".3"/>
    <rect x="96" y="110" width="252" height="196" rx="36" fill="none" stroke="#ffffff" stroke-opacity=".55" stroke-width="7"/>
    <rect x="138" y="174" width="252" height="196" rx="36" fill="url(#icCard)"/>
  </g>
  <path d="M240 230 L240 314 L318 272 Z" fill="url(#icPlay)"/>

  <path d="M378 62 L390 94 L422 106 L390 118 L378 150 L366 118 L334 106 L366 94 Z"
        fill="#ffffff" fill-opacity=".96"/>
</svg>
"""

# --------------------------------------------------------------------------- #
# Stylesheet
# --------------------------------------------------------------------------- #

_CSS = """
*, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }
html { background: __CANVAS_BASE__; }
body {
  width: __WIDTHpx__;
  font-family: var(--font-body);
  color: var(--text);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
  font-variant-numeric: tabular-nums;
}
ul, ol { list-style: none; }
code, .mono { font-family: var(--font-mono); }

.canvas {
  position: relative;
  width: __WIDTHpx__;
  padding: 42px 40px 34px;
  /* the texture layer sits on top of the gradient but below every child */
  background: var(--overlay), var(--canvas);
  overflow: hidden;
}
.sheet { position: relative; display: flex; flex-direction: column; gap: 22px; }

/* ---------- hero ---------- */
.hero {
  position: relative;
  display: grid;
  grid-template-columns: 104px minmax(0, 1fr);
  gap: 26px;
  align-items: start;
  padding: 30px 32px;
  border: 1px solid var(--border-strong);
  border-radius: calc(var(--radius) + 8px);
  background: var(--hero);
  box-shadow: var(--shadow);
  overflow: hidden;
}
.hero::before {
  content: "";
  position: absolute;
  left: 0; right: 0; top: 0;
  height: 3px;
  background: linear-gradient(90deg, var(--accent), var(--accent-alt), transparent);
}
.hero .mark {
  margin-top: 6px;
  width: 104px;
  height: 104px;
  display: block;
  filter: drop-shadow(0 14px 26px rgba(4, 12, 24, 0.32));
}
.eyebrow {
  font-family: var(--font-mono);
  font-size: 11.5px;
  letter-spacing: 0.26em;
  text-transform: uppercase;
  color: var(--accent);
}
.hero h1 {
  margin-top: 8px;
  font-family: var(--font-heading);
  font-size: 44px;
  font-weight: 700;
  line-height: 1.06;
  letter-spacing: var(--heading-spacing);
}
.hero h1 .thin { font-weight: 300; color: var(--muted); }
.hero .sub {
  margin-top: 9px;
  font-size: 15px;
  line-height: 1.6;
  color: var(--muted);
  max-width: 80ch;
}
.chips { margin-top: 14px; display: flex; flex-wrap: wrap; gap: 8px; }
.chip {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 6px 12px;
  border-radius: 999px;
  background: var(--chip);
  border: 1px solid var(--border);
  font-size: 12.5px;
  color: var(--chip-text);
}
.chip b { font-family: var(--font-mono); font-size: 13.5px; color: var(--text); }
.hero-side {
  position: absolute;
  top: 30px;
  right: 32px;
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 9px;
}
.badge {
  padding: 7px 15px;
  border-radius: 999px;
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--accent-ink);
  background: linear-gradient(135deg, var(--accent), var(--accent-alt));
  box-shadow: var(--accent-shadow);
}
.theme-tag {
  font-size: 12px;
  color: var(--faint);
  font-family: var(--font-mono);
  letter-spacing: 0.1em;
}

/* ---------- distribution meter ---------- */
.meter { margin-top: 18px; max-width: 96%; }
.meter-bar {
  display: flex;
  height: 9px;
  border-radius: 999px;
  overflow: hidden;
  background: var(--code);
  box-shadow: inset 0 0 0 1px var(--border);
}
.meter-bar span { display: block; height: 100%; }
.meter-legend {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  font-size: 12px;
  color: var(--muted);
}
.meter-legend .item { display: inline-flex; align-items: center; gap: 6px; }
.meter-legend .swatch {
  width: 8px;
  height: 8px;
  border-radius: 3px;
  display: inline-block;
}
.meter-legend b { font-family: var(--font-mono); font-size: 12px; color: var(--text); }

/* ---------- prefix strip ---------- */
.prefix {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 13px 20px;
  border-radius: calc(var(--radius) - 6px);
  border: 1px solid var(--border);
  border-left: 3px solid var(--accent);
  background: var(--surface-alt);
  font-size: 13px;
  color: var(--muted);
}
.prefix .label {
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  color: var(--faint);
}
.prefix code {
  padding: 3px 9px;
  border-radius: 7px;
  background: var(--code);
  color: var(--code-text);
  border: 1px solid var(--border);
  font-size: 12.5px;
}
.prefix .dot { color: var(--border-strong); }

/* ---------- category board ---------- */
.board {
  display: grid;
  grid-template-columns: repeat(__COLUMNS__, minmax(0, 1fr));
  gap: 20px;
  align-items: start;
}
.col { display: flex; flex-direction: column; gap: 20px; min-width: 0; }
.cat {
  margin: 0;
  padding: 20px 22px 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface-css);
  box-shadow: var(--shadow);
}
.cat-head {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr) auto;
  gap: 14px;
  align-items: center;
  padding-bottom: 14px;
  border-bottom: 1px solid var(--border);
}
.cat-icon {
  width: 48px;
  height: 48px;
  border-radius: 15px;
  display: grid;
  place-items: center;
  font-size: 22px;
  line-height: 1;
  color: var(--accent-ink);
  background: linear-gradient(145deg, var(--accent), var(--accent-alt));
  box-shadow: var(--accent-shadow);
}
.cat-title {
  font-family: var(--font-heading);
  font-size: 20px;
  font-weight: 650;
  letter-spacing: var(--heading-spacing);
}
.cat-blurb { margin-top: 3px; font-size: 12.5px; color: var(--faint); }
.cat-count {
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--muted);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 4px 10px;
  white-space: nowrap;
}

.cmd {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 0 10px;
  padding: 11px 0;
  border-bottom: 1px solid var(--border);
}
.cmd:last-child { border-bottom: none; }
.idx {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--faint);
  padding-top: 5px;
  letter-spacing: 0.02em;
}
.cmd-top { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
.name { font-size: 15px; font-weight: 650; letter-spacing: 0.01em; }
.usage {
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--code-text);
  background: var(--code);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 3px 8px;
}
.alias {
  font-family: var(--font-mono);
  font-size: 10.5px;
  color: var(--chip-text);
  background: var(--chip);
  border-radius: 6px;
  padding: 2px 7px;
}
.cmd-sum { margin-top: 6px; font-size: 12.8px; line-height: 1.6; color: var(--muted); }

/* ---------- footer ---------- */
.footer {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 20px;
  padding: 22px 24px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--surface-alt);
}
.foot-h {
  font-family: var(--font-mono);
  font-size: 11px;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  color: var(--accent);
  margin-bottom: 10px;
}
.foot-list li {
  font-size: 12.4px;
  line-height: 1.75;
  color: var(--muted);
  padding-left: 12px;
  position: relative;
}
.foot-list li::before {
  content: "";
  position: absolute;
  left: 0;
  top: 9px;
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--accent-alt);
}
.foot-list code {
  font-size: 11.5px;
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--code);
  color: var(--code-text);
}
.stamp {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  font-family: var(--font-mono);
  font-size: 11.5px;
  color: var(--faint);
  padding: 0 6px;
}
.stamp .rule { flex: 1; height: 1px; background: var(--border); }
"""

_GLASS_CSS = """
.cat, .footer, .prefix { backdrop-filter: blur(20px) saturate(150%); }
"""


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #


def _fmt_prefix(prefix: str) -> str:
    cleaned = (prefix or "").strip()
    return cleaned


def _text_width(value: str, unit: float) -> float:
    """Rough pixel width of 「value」 counting CJK glyphs as double width."""

    total = 0.0
    for char in value:
        total += unit * (2.0 if ord(char) > 0x2E80 else 1.0)
    return total


def _row_weight(command: catalog.Command, prefix: str, column_px: float) -> float:
    """Estimate the rendered height of one command row (in CSS pixels)."""

    inline = _text_width(command.name, 7.6) + 8
    inline += _text_width(prefix + command.usage, 7.1) + 26
    for alias in command.aliases[:MAX_ALIASES]:
        inline += _text_width(alias, 6.0) + 22
    if len(command.aliases) > MAX_ALIASES:
        inline += 34
    top_lines = max(1, math.ceil(inline / max(120.0, column_px)))
    sum_lines = max(1, math.ceil(_text_width(command.summary, 6.6) / max(120.0, column_px)))
    return 22 + 22 * top_lines + 21 * sum_lines


def _category_weight(
    category: catalog.Category, prefix: str, column_px: float
) -> float:
    rows = sum(_row_weight(command, prefix, column_px) for command in category.commands)
    return 92 + rows


def pack_columns(
    categories: Sequence[catalog.Category], columns: int, prefix: str, column_px: float
) -> list[list[catalog.Category]]:
    """Greedy longest-processing-time packing so every column ends up similar.

    Pure CSS multi-column balancing leaves a ragged tail once one category is
    much taller than the rest, so the layout is decided up front instead.
    """

    count = max(1, int(columns))
    buckets: list[list[catalog.Category]] = [[] for _ in range(count)]
    loads = [0.0] * count
    ordered = sorted(
        categories,
        key=lambda item: _category_weight(item, prefix, column_px),
        reverse=True,
    )
    for category in ordered:
        target = min(range(count), key=lambda index: loads[index])
        buckets[target].append(category)
        loads[target] += _category_weight(category, prefix, column_px) + 20
    original = {category.key: number for number, category in enumerate(categories)}
    for bucket in buckets:
        bucket.sort(key=lambda item: original[item.key])
    return [bucket for bucket in buckets if bucket]


def _meter(theme: Theme, categories: Sequence[catalog.Category]) -> str:
    """Stacked bar showing how the commands are spread across categories."""

    from .themes import blend

    total = sum(len(category.commands) for category in categories) or 1
    span = max(1, len(categories) - 1)
    segments: list[str] = []
    legend: list[str] = []
    for number, category in enumerate(categories):
        colour = blend(theme.palette.accent_alt, theme.palette.accent, number / span)
        share = len(category.commands) / total * 100
        segments.append(
            f'<span style="width:{share:.3f}%;background:{colour}"></span>'
        )
        legend.append(
            '<span class="item">'
            f'<i class="swatch" style="background:{colour}"></i>'
            f"{escape(category.title)} <b>{len(category.commands)}</b>"
            "</span>"
        )
    return (
        '<div class="meter">'
        f'<div class="meter-bar">{"".join(segments)}</div>'
        f'<div class="meter-legend">{"".join(legend)}</div>'
        "</div>"
    )


def _command_row(index: int, command: catalog.Command, prefix: str) -> str:
    aliases: Iterable[str] = command.aliases[:MAX_ALIASES]
    alias_html = "".join(
        f'<span class="alias">{escape(alias)}</span>' for alias in aliases
    )
    extra = len(command.aliases) - MAX_ALIASES
    if extra > 0:
        alias_html += f'<span class="alias">+{extra}</span>'
    usage = escape(prefix + command.usage)
    return (
        '<div class="cmd">'
        f'<span class="idx">{index:02d}</span>'
        "<div>"
        '<div class="cmd-top">'
        f'<span class="name">{escape(command.name)}</span>'
        f'<code class="usage">{usage}</code>'
        f"{alias_html}"
        "</div>"
        f'<div class="cmd-sum">{escape(command.summary)}</div>'
        "</div>"
        "</div>"
    )


def _category_block(category: catalog.Category, prefix: str) -> str:
    rows = "".join(
        _command_row(number, command, prefix)
        for number, command in enumerate(category.commands, start=1)
    )
    return (
        '<section class="cat">'
        '<div class="cat-head">'
        f'<div class="cat-icon">{escape(category.icon)}</div>'
        "<div>"
        f'<div class="cat-title">{escape(category.title)}</div>'
        f'<div class="cat-blurb">{escape(category.blurb)}</div>'
        "</div>"
        f'<div class="cat-count">{len(category.commands)} 项</div>'
        "</div>"
        f"{rows}"
        "</section>"
    )


def _hero(theme: Theme, version: str, theme_total: int) -> str:
    chips = (
        f'<span class="chip"><b>{catalog.command_count()}</b> 条指令</span>'
        f'<span class="chip"><b>{catalog.category_count()}</b> 个分类</span>'
        f'<span class="chip"><b>{theme_total}</b> 套主题</span>'
        '<span class="chip">GIF · APNG · WebP · PNG · JPEG · MP4</span>'
    )
    return (
        '<header class="hero">'
        f"{LOGO_MARK}"
        "<div>"
        '<div class="eyebrow">AstrBot Plugin · Motion Studio</div>'
        '<h1>GIF 工具箱 <span class="thin">Toolbox</span></h1>'
        '<p class="sub">动图与静图的一站式流水线：节奏、剪辑、变换、滤镜、文字、合成，'
        "全部可在聊天里一句话完成，也可以在面板 WebUI 里可视化调参。</p>"
        f'<div class="chips">{chips}</div>'
        f"{_meter(theme, catalog.CATEGORIES)}"
        "</div>"
        '<div class="hero-side">'
        f'<span class="badge">{escape(version)}</span>'
        f'<span class="theme-tag">{escape(theme.name)}</span>'
        "</div>"
        "</header>"
    )


def _prefix_strip(prefix: str) -> str:
    shown = escape(prefix) if prefix else "（无前缀）"
    sample = escape(prefix + "调速 1.5")
    fallback = escape(prefix + "工具箱 主题 极光")
    return (
        '<div class="prefix">'
        '<span class="label">指令前缀</span>'
        f"<code>{shown}</code>"
        '<span class="dot">·</span>'
        f"<span>示例 <code>{sample}</code></span>"
        '<span class="dot">·</span>'
        f"<span>换主题 <code>{fallback}</code></span>"
        '<span class="dot">·</span>'
        "<span>图片来源：直接附图 / 引用回复 / @成员头像 / 图片直链</span>"
        "</div>"
    )


def _footer(theme: Theme, prefix: str, theme_names: Iterable[str]) -> str:
    names = " · ".join(escape(name) for name in theme_names)
    col_source = (
        "<li>指令后直接附上图片或动图</li>"
        "<li>引用回复一条含图消息</li>"
        "<li>@某人则取其头像</li>"
        "<li>粘贴公网图片直链（已做 SSRF 校验）</li>"
    )
    col_params = (
        f"<li>倍率 <code>{escape(prefix)}加速 2.5</code></li>"
        f"<li>尺寸 <code>{escape(prefix)}缩放 480x270</code></li>"
        f"<li>比例 <code>{escape(prefix)}动图裁剪 16:9 居中</code></li>"
        f"<li>取帧 <code>{escape(prefix)}动图截取 5-20帧</code></li>"
    )
    col_studio = (
        "<li>面板侧栏打开「GIF 工具箱」可视化工作台</li>"
        "<li>支持链式管线：上传一次，连续叠加多步</li>"
        f"<li>主题 {names}</li>"
        f"<li>当前 <code>{escape(theme.key)}</code></li>"
    )
    return (
        '<footer class="footer">'
        f'<div><div class="foot-h">怎么给图</div><ul class="foot-list">{col_source}</ul></div>'
        f'<div><div class="foot-h">参数速记</div><ul class="foot-list">{col_params}</ul></div>'
        f'<div><div class="foot-h">工作台 &amp; 主题</div><ul class="foot-list">{col_studio}</ul></div>'
        "</footer>"
    )


def build_card_html(
    theme: Theme | str,
    *,
    prefix: str = "/",
    version: str = "v3.2.0",
    width: int = CARD_WIDTH,
    columns: int = CARD_COLUMNS,
) -> str:
    """Render the standalone help-card HTML document for 「theme」."""

    from .themes import THEMES  # local import keeps the module import graph flat

    resolved = theme if isinstance(theme, Theme) else resolve_theme(str(theme))
    clean_prefix = _fmt_prefix(prefix)
    theme_names = [item.name for item in THEMES.values()]

    css = (
        _CSS.replace("__WIDTHpx__", f"{width}px")
        .replace("__CANVAS_BASE__", resolved.palette.canvas_from)
        .replace("__COLUMNS__", str(max(1, int(columns))))
    )
    if resolved.glass:
        css += _GLASS_CSS

    column_px = (width - 80 - (columns - 1) * 20) / max(1, columns) - 70
    board = "".join(
        '<div class="col">'
        + "".join(_category_block(category, clean_prefix) for category in bucket)
        + "</div>"
        for bucket in pack_columns(
            catalog.CATEGORIES, columns, clean_prefix, column_px
        )
    )
    stamp = (
        '<div class="stamp">'
        f"<span>{escape(REPO_URL.replace('https://', ''))}</span>"
        '<span class="rule"></span>'
        f"<span>{escape(resolved.tagline)}</span>"
        "</div>"
    )

    return (
        "<!DOCTYPE html>"
        '<html lang="zh-CN"><head><meta charset="utf-8">'
        f"<title>GIF 工具箱 · {escape(resolved.name)}</title>"
        "<style>:root{"
        + resolved.css_variable_block("").strip()
        + "}"
        + css
        + "</style></head><body>"
        '<div class="canvas"><div class="sheet">'
        + _hero(resolved, version, len(theme_names))
        + _prefix_strip(clean_prefix)
        + f'<div class="board">{board}</div>'
        + _footer(resolved, clean_prefix, theme_names)
        + stamp
        + "</div></div></body></html>"
    )


__all__ = [
    "CARD_COLUMNS",
    "CARD_WIDTH",
    "LOGO_ICON_SVG",
    "LOGO_MARK",
    "LOGO_SVG",
    "REPO_URL",
    "build_card_html",
    "pack_columns",
]
