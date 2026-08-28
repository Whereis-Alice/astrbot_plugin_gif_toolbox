"""Build script: pre-render help cards and logo raster assets.

Run from the repository parent directory so the plugin package is importable::

    python -m astrbot_plugin_gif_toolbox.scripts.render_cards

or directly::

    python astrbot_plugin_gif_toolbox/scripts/render_cards.py

Outputs
-------
* `assets/cards/help_<theme>.webp` -- one card per theme, used by the
  `asset` card renderer and by the README preview gallery.
* `assets/logo.png` -- transparent raster logo for README / plugin market listings.
* `logo.png` (plugin root) -- opaque full-bleed app icon.  AstrBot only looks for
  `<plugin_dir>/logo.png`, so this is the file the dashboard plugin card shows.

Chromium is driven through Playwright.  Because bundled headless-shell builds
often mismatch the installed Playwright version, an explicit browser binary can
be supplied via `--chromium` or the `GIF_TOOLBOX_CHROMIUM` environment
variable; otherwise a best-effort auto-probe of the local Playwright cache runs
before falling back to Playwright's own resolution.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import os
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

from astrbot_plugin_gif_toolbox.cards import (
    CARD_WIDTH,
    LOGO_ICON_SVG,
    LOGO_SVG,
    build_card_html,
    resolve_theme,
    theme_keys,
)

CARD_DIR = PLUGIN_ROOT / "assets" / "cards"
LOGO_PNG = PLUGIN_ROOT / "assets" / "logo.png"
#: AstrBot resolves plugin logos as ``<plugin_dir>/logo.png`` and nothing else.
ICON_PNG = PLUGIN_ROOT / "logo.png"

TARGET_WIDTH = 1950
WEBP_QUALITY = 88
WEBP_METHOD = 6
RENDER_SCALE = 2
LOGO_SIZE = 512

CHROMIUM_ENV = "GIF_TOOLBOX_CHROMIUM"


def _probe_chromium() -> str | None:
    """Look for a full Chromium build inside the local Playwright cache."""

    explicit = os.environ.get(CHROMIUM_ENV)
    if explicit and Path(explicit).exists():
        return explicit

    roots: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "ms-playwright")
    home = Path.home()
    roots.append(home / "AppData" / "Local" / "ms-playwright")
    roots.append(home / ".cache" / "ms-playwright")
    roots.append(Path("/ms-playwright"))

    relatives = (
        Path("chrome-win64") / "chrome.exe",
        Path("chrome-win") / "chrome.exe",
        Path("chrome-linux") / "chrome",
        Path("Chromium.app") / "Contents" / "MacOS" / "Chromium",
    )

    candidates: list[tuple[int, Path]] = []
    for root in roots:
        if not root.is_dir():
            continue
        for entry in root.iterdir():
            name = entry.name
            if not name.startswith("chromium-"):
                continue
            if "headless" in name:
                continue
            suffix = name.split("-", 1)[1]
            revision = int(suffix) if suffix.isdigit() else 0
            for relative in relatives:
                binary = entry / relative
                if binary.exists():
                    candidates.append((revision, binary))
                    break
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return str(candidates[0][1])


def _encode_webp(png_bytes: bytes, destination: Path, *, target_width: int) -> int:
    from PIL import Image

    with Image.open(io.BytesIO(png_bytes)) as raw:
        image = raw.convert("RGB")
    if target_width and image.width > target_width:
        height = max(1, round(image.height * target_width / image.width))
        image = image.resize((target_width, height), Image.LANCZOS)
    destination.parent.mkdir(parents=True, exist_ok=True)
    image.save(
        destination,
        format="WEBP",
        quality=WEBP_QUALITY,
        method=WEBP_METHOD,
    )
    return destination.stat().st_size


def _logo_html(svg: str, size: int) -> str:
    svg = svg.strip()
    return (
        "<!doctype html><html><head><meta charset=\"utf-8\"><style>"
        "html,body{margin:0;padding:0;background:transparent;}"
        f"body{{width:{size}px;height:{size}px;}}"
        f"svg{{display:block;width:{size}px;height:{size}px;}}"
        "</style></head><body>" + svg + "</body></html>"
    )


async def _render(
    keys: Sequence[str],
    *,
    chromium: str | None,
    prefix: str,
    version: str,
    columns: int,
    target_width: int,
    logo: bool,
) -> list[str]:
    from playwright.async_api import async_playwright

    report: list[str] = []
    launch_kwargs: dict[str, object] = {"args": ["--force-color-profile=srgb"]}
    if chromium:
        launch_kwargs["executable_path"] = chromium

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context(
                viewport={"width": CARD_WIDTH, "height": 1400},
                device_scale_factor=RENDER_SCALE,
            )
            page = await context.new_page()

            for key in keys:
                theme = resolve_theme(key)
                html = build_card_html(
                    theme,
                    prefix=prefix,
                    version=version,
                    width=CARD_WIDTH,
                    columns=columns,
                )
                await page.set_content(html, wait_until="load")
                await page.wait_for_timeout(160)
                shot = await page.screenshot(type="png", full_page=True)
                destination = CARD_DIR / f"help_{theme.key}.webp"
                size = _encode_webp(shot, destination, target_width=target_width)
                report.append(f"{destination.name}: {size / 1024:.0f} KiB")

            if logo:
                logo_context = await browser.new_context(
                    viewport={"width": LOGO_SIZE, "height": LOGO_SIZE},
                    device_scale_factor=1,
                )
                logo_page = await logo_context.new_page()
                targets = (
                    (LOGO_PNG, LOGO_SVG, True),
                    (ICON_PNG, LOGO_ICON_SVG, False),
                )
                for destination, svg, transparent in targets:
                    await logo_page.set_content(
                        _logo_html(svg, LOGO_SIZE), wait_until="load"
                    )
                    await logo_page.wait_for_timeout(120)
                    shot = await logo_page.screenshot(
                        type="png", omit_background=transparent
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(shot)
                    label = destination.relative_to(PLUGIN_ROOT).as_posix()
                    report.append(f"{label}: {len(shot) / 1024:.0f} KiB")
                await logo_context.close()
        finally:
            await browser.close()
    return report


def _resolve_keys(requested: Iterable[str] | None) -> list[str]:
    available = theme_keys()
    if not requested:
        return list(available)
    resolved: list[str] = []
    for name in requested:
        key = resolve_theme(name).key
        if key not in resolved:
            resolved.append(key)
    return resolved


def _default_version() -> str:
    """Read the version label from metadata.yaml so cards never show a stale one."""
    try:
        text = (PLUGIN_ROOT / "metadata.yaml").read_text(encoding="utf-8")
    except OSError:
        return "v0.0.0"
    for line in text.splitlines():
        if not line.startswith("version:"):
            continue
        value = line.split(":", 1)[1].strip().strip("\"'")
        if value:
            return value
    return "v0.0.0"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render GIF Toolbox help cards.")
    parser.add_argument("themes", nargs="*", help="theme keys (default: all)")
    parser.add_argument("--chromium", default=None, help="Chromium executable path")
    parser.add_argument("--prefix", default="/", help="command prefix shown on the card")
    parser.add_argument("--version", default=_default_version(), help="version label")
    parser.add_argument("--columns", type=int, default=3, help="card column count")
    parser.add_argument(
        "--width",
        type=int,
        default=TARGET_WIDTH,
        help="output width in pixels (0 keeps the raw render size)",
    )
    parser.add_argument(
        "--no-logo", action="store_true", help="skip logo.png / assets/logo.png"
    )
    args = parser.parse_args(argv)

    chromium = args.chromium or _probe_chromium()
    if chromium:
        print(f"chromium: {chromium}")
    else:
        print("chromium: (playwright default)")

    keys = _resolve_keys(args.themes)
    print("themes: " + ", ".join(keys))

    report = asyncio.run(
        _render(
            keys,
            chromium=chromium,
            prefix=args.prefix,
            version=args.version,
            columns=max(1, args.columns),
            target_width=max(0, args.width),
            logo=not args.no_logo,
        )
    )
    for line in report:
        print("  " + line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
