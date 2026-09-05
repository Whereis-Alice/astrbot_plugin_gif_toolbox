"""Font discovery helpers shared by card rendering, captions and character art.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import functools
import hashlib
import ipaddress
import json
import socket
import threading
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import quote, unquote, urlsplit, urlunsplit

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

#: Container formats Pillow can open through FreeType.
FONT_SUFFIXES: frozenset[str] = frozenset({".ttf", ".otf", ".ttc", ".otc"})

#: Directories scanned when building the pickable inventory offered by the WebUI.
SYSTEM_FONT_DIRS: tuple[str, ...] = (
    "C:/Windows/Fonts",
    "~/AppData/Local/Microsoft/Windows/Fonts",
    "/System/Library/Fonts",
    "/System/Library/Fonts/Supplemental",
    "/Library/Fonts",
    "~/Library/Fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "~/.local/share/fonts",
    "data/fonts",
)

#: Hard caps so a host with thousands of fonts cannot stall the scan or bloat the payload.
MAX_LISTED_FONTS = 400
MAX_SCAN_PER_DIR = 400
MAX_SYSTEM_FONTS = 600

#: Distinct font *files* kept open at once. FreeType builds a glyph cache per face, so a
#: CJK collection costs ~7 MB resident once it has drawn text with it. Bounding the cache
#: by (path, size) pairs instead of by file is what used to make this plugin look like it
#: leaked: browsing 60 faces in the WebUI picker pinned ~440 MB until restart. One card
#: render legitimately wants sans + bold + mono + symbol, so six leaves room for a user
#: supplied 配字 face without thrashing.
MAX_CACHED_FACES = 6

#: Sizes kept per file. Re-opening a face costs 0.2-0.3 ms even for an 18 MB collection
#: while an extra size costs ~45 KB, so sizes are the cheap axis to keep and files are not.
MAX_CACHED_SIZES_PER_FACE = 16

#: Paths that failed to parse, remembered so a broken font is not re-opened per render.
#: Kept apart from the face cache so a folder of junk cannot evict a working face.
MAX_CACHED_FONT_FAILURES = 64

#: Downloading a face from an image host is the escape hatch when nothing local fits.
FONT_DOWNLOAD_TIMEOUT = 20.0
MAX_FONT_BYTES = 32 * 1024 * 1024
_USER_AGENT = "astrbot-plugin-gif-toolbox/font-fetch"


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


_face_lock = threading.Lock()
#: path -> size -> face, both levels LRU ordered with the coldest entry first.
_face_cache: OrderedDict[str, OrderedDict[int, ImageFont.FreeTypeFont]] = OrderedDict()
_face_failures: OrderedDict[str, None] = OrderedDict()


def _load_cached(path: str, size: int) -> ImageFont.FreeTypeFont | None:
    """Open 「path」 at 「size」 pixels, bounded by file first and by size second.

    Renders run on worker threads so both maps are guarded, but the open itself happens
    outside the lock: reading an 18 MB collection must not stall every other render. A
    duplicated concurrent open is harmless, both faces are valid and the loser is dropped.
    """

    with _face_lock:
        if path in _face_failures:
            return None
        sizes = _face_cache.get(path)
        if sizes is not None:
            _face_cache.move_to_end(path)
            cached = sizes.get(size)
            if cached is not None:
                sizes.move_to_end(size)
                return cached
    try:
        font = ImageFont.truetype(path, size)
    except (OSError, ValueError):
        # Size never decides whether a face parses, so remember the failure per path.
        with _face_lock:
            _face_failures[path] = None
            _face_failures.move_to_end(path)
            while len(_face_failures) > MAX_CACHED_FONT_FAILURES:
                _face_failures.popitem(last=False)
        return None
    with _face_lock:
        sizes = _face_cache.setdefault(path, OrderedDict())
        sizes[size] = font
        sizes.move_to_end(size)
        _face_cache.move_to_end(path)
        while len(sizes) > MAX_CACHED_SIZES_PER_FACE:
            sizes.popitem(last=False)
        while len(_face_cache) > MAX_CACHED_FACES:
            _face_cache.popitem(last=False)
    return font


def clear_loaded_fonts() -> None:
    """Release every open face, e.g. after a font file was replaced on disk."""

    with _face_lock:
        _face_cache.clear()
        _face_failures.clear()
    _supports_cached.cache_clear()


def loaded_font_stats() -> dict[str, int]:
    """What the face cache currently holds, for diagnostics and tests."""

    with _face_lock:
        return {
            "faces": len(_face_cache),
            "sizes": sum(len(sizes) for sizes in _face_cache.values()),
            "failures": len(_face_failures),
        }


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



# ---------------------------------------------------------------------------
# Pickable font inventory (WebUI dropdown, chat config, URL downloads)
# ---------------------------------------------------------------------------


class FontResolveError(RuntimeError):
    """Raised when a user supplied font spec cannot be turned into a usable file."""


#: Style names that add nothing to a label ("Noto Sans SC Regular" reads worse than plain).
_STYLE_NOISE = frozenset({"regular", "book", "normal", "标准", "常规"})


@dataclass(frozen=True)
class FontEntry:
    """One selectable font face together with where it came from."""

    path: Path
    family: str
    style: str
    source: str
    cjk: bool

    @property
    def label(self) -> str:
        style = self.style.strip()
        if style and style.casefold() not in _STYLE_NOISE:
            return f"{self.family} {style}"
        return self.family

    def payload(self) -> dict[str, object]:
        return {
            "value": str(self.path),
            "label": self.label,
            "file": self.path.name,
            "source": self.source,
            "cjk": self.cjk,
        }


_PLUGIN_ID = "astrbot_plugin_gif_toolbox"
_cache_dir_override: Path | None = None
_inventory: tuple[FontEntry, ...] | None = None


def set_font_cache_dir(path: str | Path | None) -> None:
    """Redirect downloaded fonts to an explicit directory (used by the plugin and tests)."""

    global _cache_dir_override
    _cache_dir_override = Path(path).expanduser() if path else None
    reset_font_inventory()


def _default_cache_dir() -> Path:
    """Mirror AstrBot's ``data/plugin_data/<plugin>`` layout without importing AstrBot.

    ``main`` overrides this with the exact directory via :func:`set_font_cache_dir`; the
    fallback keeps the module importable (and testable) on its own.
    """

    try:
        if Path("data").is_dir():
            return Path("data") / "plugin_data" / _PLUGIN_ID / "fonts"
    except OSError:  # pragma: no cover - unreadable working directory
        pass
    return Path(gettempdir()) / _PLUGIN_ID / "fonts"


def font_cache_dir() -> Path:
    """Directory holding fonts that were downloaded from a URL."""

    return _cache_dir_override or _default_cache_dir()


def _scan_dir(root: Path, *, recursive: bool = False, limit: int = MAX_SCAN_PER_DIR) -> list[Path]:
    found: list[Path] = []
    try:
        if not root.is_dir():
            return found
        walker = root.rglob("*") if recursive else root.iterdir()
        for candidate in walker:
            if len(found) >= limit:
                break
            if candidate.suffix.casefold() in FONT_SUFFIXES and candidate.is_file():
                found.append(candidate)
    except OSError:
        return found
    found.sort(key=lambda item: item.name.casefold())
    return found


def bundled_fonts() -> list[Path]:
    """Fonts shipped inside ``assets/fonts``."""

    return _scan_dir(BUNDLED_FONT_DIR, recursive=True)


def downloaded_fonts() -> list[Path]:
    """Fonts already fetched from a URL and cached on disk."""

    return _scan_dir(font_cache_dir())


#: Probing 「中」 separates a CJK face from a Latin-only one without reading the cmap.
_CJK_PROBE = "中"


#: Probe results are also kept on disk. Bump this when the probe changes meaning, so old
#: records are ignored instead of trusted.
_PROBE_CACHE_VERSION = 1
_PROBE_CACHE_NAME = ".probe-cache.json"

#: In-memory mirror of that file: path -> [size, mtime_ns, family, style, cjk].
_probe_disk: dict[str, list[object]] | None = None
_probe_disk_dirty = False


def _probe_cache_path() -> Path:
    """Where probe records live. 「downloaded_fonts」 filters by suffix, so it stays hidden."""

    return font_cache_dir() / _PROBE_CACHE_NAME


def _probe_cache() -> dict[str, list[object]]:
    """Read the probe records once per process, tolerating anything unreadable."""

    global _probe_disk
    if _probe_disk is not None:
        return _probe_disk
    records: dict[str, list[object]] = {}
    try:
        raw = json.loads(_probe_cache_path().read_text("utf-8"))
    except (OSError, ValueError):  # missing, truncated or hand-edited
        raw = None
    if isinstance(raw, dict) and raw.get("version") == _PROBE_CACHE_VERSION:
        stored = raw.get("fonts")
        if isinstance(stored, dict):
            records = {
                key: value
                for key, value in stored.items()
                if isinstance(key, str) and isinstance(value, list) and len(value) == 5
            }
    _probe_disk = records
    return records


def _flush_probe_cache() -> None:
    """Write the records back. Best effort: a read-only data directory is not an error."""

    global _probe_disk_dirty
    if not _probe_disk_dirty or _probe_disk is None:
        return
    _probe_disk_dirty = False
    target = _probe_cache_path()
    staging = target.with_suffix(".tmp")
    try:
        payload = json.dumps(
            {"version": _PROBE_CACHE_VERSION, "fonts": dict(_probe_disk)},
            ensure_ascii=False,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text(payload, "utf-8")
        staging.replace(target)
    except (OSError, RuntimeError, ValueError):  # pragma: no cover - unwritable dir
        return


def _file_stamp(path: str) -> tuple[int, int] | None:
    """Size and mtime, the pair that decides whether a stored probe is still valid."""

    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def _probe_font_file(path: str) -> tuple[str, str, bool]:
    """Open a face once and read both its name and its CJK coverage.

    Opening the file is by far the expensive part of an inventory scan, so name and
    glyph coverage share a single :class:`~PIL.ImageFont.FreeTypeFont` instance. That
    face deliberately stays out of the face cache: a scan touches hundreds of files and
    only a handful are ever drawn with.
    """

    fallback = Path(path).stem
    try:
        font = ImageFont.truetype(path, 12)
    except Exception:  # pragma: no cover - malformed or unsupported faces
        return (fallback, "", False)
    try:
        family, style = font.getname()
    except Exception:  # pragma: no cover - fonts without a name table
        family, style = (fallback, "")
    return (str(family or fallback), str(style or ""), _compare_glyph(font, _CJK_PROBE))


@functools.lru_cache(maxsize=1024)
def _probe_font(path: str) -> tuple[str, str, bool]:
    """Name and CJK coverage for one face, remembered in RAM and across restarts.

    Probing a few hundred system faces is ~2 s of pure disk IO on a cold cache, and it
    used to be paid on every boot. The record is keyed by size + mtime, so replacing a
    font file re-probes it.
    """

    global _probe_disk_dirty
    stamp = _file_stamp(path)
    records = _probe_cache()
    stored = records.get(path)
    if stamp is not None and stored is not None and stored[:2] == [stamp[0], stamp[1]]:
        return (str(stored[2]), str(stored[3]), bool(stored[4]))
    family, style, cjk = _probe_font_file(path)
    if stamp is not None:
        records[path] = [stamp[0], stamp[1], family, style, cjk]
        _probe_disk_dirty = True
    return (family, style, cjk)


def describe_font(path: str) -> tuple[str, str]:
    """Return ``(family, style)`` as reported by the font file itself."""

    family, style, _ = _probe_font(path)
    return (family, style)


def font_covers_cjk(path: str) -> bool:
    """Whether the face can actually render Chinese, measured rather than guessed."""

    return _probe_font(path)[2]


def reset_font_inventory() -> None:
    """Forget every cached font fact so the next lookup rescans the disk.

    Open faces go too: 「download_font」 can replace a file in place, and an inventory
    reset is the only signal we get that the bytes behind a path may have changed.
    """

    global _inventory, _probe_disk, _probe_disk_dirty
    _inventory = None
    _probe_font.cache_clear()
    _probe_disk = None
    _probe_disk_dirty = False
    clear_loaded_fonts()


def _system_font_paths() -> list[Path]:
    found: list[Path] = []
    for raw in SYSTEM_FONT_DIRS:
        if len(found) >= MAX_SYSTEM_FONTS:
            break
        try:
            root = Path(raw).expanduser()
        except (OSError, ValueError):
            continue
        found.extend(_scan_dir(root, recursive=True, limit=MAX_SYSTEM_FONTS - len(found)))
    return found


def _grouped_sources() -> tuple[tuple[str, list[Path]], ...]:
    """Font buckets in the order they should appear in a picker."""

    return (
        ("bundled", bundled_fonts()),
        ("downloaded", downloaded_fonts()),
        ("astrbot", _existing(ASTRBOT_FONT_HINTS)),
        ("curated", _existing(SANS_CANDIDATES + BOLD_CANDIDATES + MONO_CANDIDATES)),
        ("system", _system_font_paths()),
    )


def font_inventory(*, refresh: bool = False) -> tuple[FontEntry, ...]:
    """Every face we can offer in a picker, best-known ones first."""

    global _inventory, _probe_disk_dirty
    if refresh:
        reset_font_inventory()
    elif _inventory is not None:
        return _inventory
    entries: list[FontEntry] = []
    seen: set[str] = set()
    probed: set[str] = set()
    for source, paths in _grouped_sources():
        bucket: list[FontEntry] = []
        for path in paths:
            key = str(path).casefold()
            if key in seen:
                continue
            seen.add(key)
            probed.add(str(path))
            family, style, cjk = _probe_font(str(path))
            bucket.append(
                FontEntry(path=path, family=family, style=style, source=source, cjk=cjk)
            )
        if source == "system":
            # CJK-capable faces first: 配字 and 水印 almost always need Chinese glyphs.
            bucket.sort(key=lambda item: (not item.cjk, item.label.casefold()))
        entries.extend(bucket)
    # A full scan is the one moment we know which faces still exist, so records for fonts
    # that were uninstalled get dropped instead of accumulating forever.
    records = _probe_cache()
    stale = [key for key in records if key not in probed]
    if stale:
        for key in stale:
            records.pop(key, None)
        _probe_disk_dirty = True
    _flush_probe_cache()
    _inventory = tuple(entries[:MAX_LISTED_FONTS])
    return _inventory


def font_choices(*, refresh: bool = False) -> list[dict[str, object]]:
    """Inventory shaped for the WebUI dropdown."""

    return [entry.payload() for entry in font_inventory(refresh=refresh)]


def find_font(name: str) -> Path | None:
    """Look a face up by file name, stem or family, matching what the picker shows."""

    wanted = name.strip().casefold()
    if not wanted:
        return None
    inventory = font_inventory()
    for entry in inventory:
        if entry.path.name.casefold() == wanted:
            return entry.path
    for entry in inventory:
        if entry.path.stem.casefold() == wanted:
            return entry.path
    for entry in inventory:
        if wanted in {entry.family.casefold(), entry.label.casefold()}:
            return entry.path
    return None


_AUTO_FONT_WORDS = frozenset({"auto", "default", "自动", "默认", "跟随插件"})
#: Windows「复制文件地址」wraps the path in quotes; drop them before touching the disk.
_QUOTE_CHARS = "\"'"


def is_font_url(value: str) -> bool:
    """Whether the spec looks like an http(s) download target."""

    return value.strip().casefold().startswith(("http://", "https://"))


def resolve_font_spec(
    spec: str | None,
    *,
    allow_download: bool = True,
    allow_private_network: bool = False,
) -> str | None:
    """Turn a picker value, path, family name or URL into a local font path.

    ``None`` means "let the normal candidate chain decide", which is what an empty
    field should do. Anything the user typed but we cannot honour raises instead of
    silently falling back, so the WebUI can explain what went wrong.
    """

    text = (spec or "").strip().strip(_QUOTE_CHARS).strip()
    if not text or text.casefold() in _AUTO_FONT_WORDS:
        return None
    if is_font_url(text):
        if not allow_download:
            raise FontResolveError("当前不允许下载字体")
        return str(download_font(text, allow_private_network=allow_private_network))
    try:
        candidate: Path | None = Path(text).expanduser()
    except (OSError, ValueError):
        candidate = None
    if candidate is not None:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            pass
    match = find_font(text)
    if match is not None:
        return str(match)
    raise FontResolveError(f"找不到字体「{text}」，请检查路径或改用直链")


_LOCAL_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})


def _blocked_address(host: str) -> bool:
    """Sync mirror of :func:`sources.assert_public_url` for the font downloader."""

    cleaned = host.strip().strip("[]").casefold()
    if not cleaned or cleaned in _LOCAL_HOSTNAMES or cleaned.endswith(".localhost"):
        return True
    try:
        infos = socket.getaddrinfo(cleaned, None, 0, socket.SOCK_STREAM)
    except OSError:
        return True
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            return True
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            return True
    return False


def _assert_public_font_url(url: str, allow_private_network: bool) -> None:
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise FontResolveError("字体链接格式不正确") from exc
    if parsed.scheme.casefold() not in {"http", "https"}:
        raise FontResolveError("字体链接只支持 http/https")
    if not parsed.hostname:
        raise FontResolveError("字体链接缺少主机名")
    if allow_private_network:
        return
    if _blocked_address(parsed.hostname):
        raise FontResolveError("出于安全考虑，插件不会从内网或本机地址下载字体")


#: Characters an HTTP request line may carry verbatim inside a path or query. ``%`` is
#: listed so an already-encoded link is not encoded twice; everything outside this set
#: (non-ASCII, spaces, control bytes) is percent-encoded.
_URL_SAFE_CHARS = "%/:@?=&+$,;!*()[]~'"


def _encode_font_host(netloc: str) -> str:
    """IDNA-encode a non-ASCII host, leaving any userinfo and port untouched."""

    userinfo, at, hostport = netloc.rpartition("@")
    host, colon, port = hostport.partition(":")
    try:
        encoded = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError) as exc:
        raise FontResolveError("字体链接的域名不是合法的国际化域名") from exc
    return userinfo + at + encoded + colon + port


def _normalise_font_url(url: str) -> str:
    """Percent-encode a link so a non-ASCII filename survives the HTTP request line.

    ``http.client`` serialises the request line with ``str.encode("ascii")``, so a raw
    CJK filename — exactly what an image host hands back after you upload 萝莉体.ttf —
    raises ``UnicodeEncodeError`` before the request ever leaves the process. Encoding
    here also covers spaces, and leaves a plain ASCII link byte-identical so the cache
    key of an already-downloaded font does not move.
    """

    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise FontResolveError("字体链接格式不正确") from exc
    netloc = parts.netloc if parts.netloc.isascii() else _encode_font_host(parts.netloc)
    # A fragment is a client-side anchor: it never reaches the server, so keep it out
    # of both the request line and the cache key.
    return urlunsplit(
        (
            parts.scheme,
            netloc,
            quote(parts.path, safe=_URL_SAFE_CHARS),
            quote(parts.query, safe=_URL_SAFE_CHARS),
            "",
        )
    )


def download_font(
    url: str,
    *,
    allow_private_network: bool = False,
    timeout: float = FONT_DOWNLOAD_TIMEOUT,
) -> Path:
    """Fetch a font once and cache it under :func:`font_cache_dir`."""

    # Normalise before the SSRF check so the host we validate is the host we connect to.
    cleaned = _normalise_font_url(url.strip())
    _assert_public_font_url(cleaned, allow_private_network)
    suffix = Path(unquote(urlsplit(cleaned).path)).suffix.casefold()
    if suffix not in FONT_SUFFIXES:
        suffix = ".ttf"
    digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:16]
    target = font_cache_dir() / f"{digest}{suffix}"
    try:
        if target.is_file() and target.stat().st_size > 0:
            return target
    except OSError:  # pragma: no cover - unreadable cache dir
        pass
    request = urllib.request.Request(cleaned, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read(MAX_FONT_BYTES + 1)
    except (OSError, ValueError, HTTPException) as exc:
        raise FontResolveError(f"字体下载失败：{exc}") from exc
    if not payload:
        raise FontResolveError("字体下载失败：返回内容为空")
    if len(payload) > MAX_FONT_BYTES:
        raise FontResolveError(f"字体文件超过 {MAX_FONT_BYTES // (1024 * 1024)} MB 上限")
    try:
        ImageFont.truetype(BytesIO(payload), 12)
    except Exception as exc:
        raise FontResolveError("下载到的文件不是可用的字体") from exc
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_name(target.name + ".part")
        staging.write_bytes(payload)
        staging.replace(target)
    except OSError as exc:
        raise FontResolveError(f"字体写入失败：{exc}") from exc
    reset_font_inventory()
    return target


__all__ = [
    "ASTRBOT_FONT_HINTS",
    "BOLD_CANDIDATES",
    "BUNDLED_FONT_DIR",
    "FONT_DOWNLOAD_TIMEOUT",
    "FONT_SUFFIXES",
    "MAX_CACHED_FACES",
    "MAX_CACHED_FONT_FAILURES",
    "MAX_CACHED_SIZES_PER_FACE",
    "MAX_FONT_BYTES",
    "MAX_LISTED_FONTS",
    "MONO_CANDIDATES",
    "PLUGIN_DIR",
    "SANS_CANDIDATES",
    "SYMBOL_CANDIDATES",
    "SYSTEM_FONT_DIRS",
    "FontEntry",
    "FontResolveError",
    "bundled_fonts",
    "clear_loaded_fonts",
    "describe_font",
    "download_font",
    "downloaded_fonts",
    "find_font",
    "font_cache_dir",
    "font_candidates",
    "font_choices",
    "font_covers_cjk",
    "font_inventory",
    "font_supports",
    "has_scalable_font",
    "is_font_url",
    "load_font",
    "load_symbol_font",
    "loaded_font_stats",
    "reset_font_inventory",
    "resolve_font_spec",
    "set_font_cache_dir",
    "symbol_font_candidates",
]
