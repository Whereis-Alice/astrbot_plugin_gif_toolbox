"""Tests for the font inventory, the WebUI picker payload and the URL escape hatch."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import cards, fonts
from astrbot_plugin_gif_toolbox.settings import resolve_settings
from astrbot_plugin_gif_toolbox.webapi import (
    FONT_SOURCE_LABELS,
    OPS_BY_KEY,
    ToolboxService,
    ToolboxWebError,
    _effect_params,
    coerce_params,
)

#: Reading a whole font into memory is fine, but not a 20 MB CJK collection.
MAX_SAMPLE_BYTES = 4 * 1024 * 1024


def smallest_ttf() -> Path | None:
    """A real, small .ttf from this host, used as the payload for download tests."""

    best: tuple[int, Path] | None = None
    for entry in fonts.font_inventory():
        if entry.path.suffix.casefold() != ".ttf":
            continue
        try:
            size = entry.path.stat().st_size
        except OSError:
            continue
        if size <= 0 or size > MAX_SAMPLE_BYTES:
            continue
        if best is None or size < best[0]:
            best = (size, entry.path)
    return None if best is None else best[1]


def smallest_fonts(count: int) -> list[Path]:
    """The 「count」 smallest openable faces on this host, so cache tests stay cheap."""

    sized: list[tuple[int, Path]] = []
    seen: set[str] = set()
    for entry in fonts.font_inventory():
        key = str(entry.path).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            size = entry.path.stat().st_size
        except OSError:
            continue
        if size > 0:
            sized.append((size, entry.path))
    sized.sort(key=lambda item: item[0])
    picked: list[Path] = []
    for _size, path in sized:
        if fonts._load_cached(str(path), 24) is not None:
            picked.append(path)
        if len(picked) >= count:
            break
    fonts.clear_loaded_fonts()
    return picked


class FakeResponse:
    """Minimal stand-in for the object urlopen hands back."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self, _size: int = -1) -> bytes:
        return self.payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


class FontEntryTests(unittest.TestCase):
    def test_label_drops_noise_styles(self) -> None:
        plain = fonts.FontEntry(Path("a.ttf"), "Noto Sans SC", "Regular", "system", True)
        bold = fonts.FontEntry(Path("a.ttf"), "Noto Sans SC", "Bold", "system", True)
        self.assertEqual(plain.label, "Noto Sans SC")
        self.assertEqual(bold.label, "Noto Sans SC Bold")

    def test_payload_is_json_friendly(self) -> None:
        payload = fonts.FontEntry(Path("x/a.ttf"), "Demo", "", "bundled", False).payload()
        self.assertEqual(set(payload), {"value", "label", "file", "source", "cjk"})
        self.assertEqual(payload["file"], "a.ttf")
        self.assertIs(payload["cjk"], False)


class InventoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.inventory = fonts.font_inventory()
        if not self.inventory:
            self.skipTest("这台机器上没有可扫描的字体")

    def test_entries_are_unique_and_capped(self) -> None:
        paths = [str(entry.path).casefold() for entry in self.inventory]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertLessEqual(len(self.inventory), fonts.MAX_LISTED_FONTS)

    def test_entries_are_well_formed(self) -> None:
        for entry in self.inventory:
            with self.subTest(font=str(entry.path)):
                self.assertIn(entry.source, set(FONT_SOURCE_LABELS))
                self.assertTrue(entry.family)
                self.assertTrue(entry.label)
                self.assertIn(entry.path.suffix.casefold(), fonts.FONT_SUFFIXES)
                self.assertIsInstance(entry.cjk, bool)

    def test_choices_mirror_the_inventory(self) -> None:
        choices = fonts.font_choices()
        self.assertEqual(len(choices), len(self.inventory))
        self.assertEqual(choices[0]["value"], str(self.inventory[0].path))

    def test_system_bucket_puts_cjk_faces_first(self) -> None:
        flags = [entry.cjk for entry in self.inventory if entry.source == "system"]
        if not flags or all(flags) or not any(flags):
            self.skipTest("系统字体里没有中英混合的对照样本")
        self.assertLess(flags.index(False), len(flags))
        self.assertNotIn(True, flags[flags.index(False) :])

    def test_probe_results_are_cached(self) -> None:
        target = str(self.inventory[0].path)
        fonts.describe_font(target)
        hits_before = fonts._probe_font.cache_info().hits
        fonts.describe_font(target)
        self.assertGreater(fonts._probe_font.cache_info().hits, hits_before)


class ResolveTests(unittest.TestCase):
    def test_blank_and_auto_mean_follow_the_config(self) -> None:
        for spec in ("", "   ", None, "auto", "AUTO", "自动", "默认"):
            with self.subTest(spec=spec):
                self.assertIsNone(fonts.resolve_font_spec(spec))

    def test_url_detection(self) -> None:
        self.assertTrue(fonts.is_font_url("https://cdn.example.com/a.ttf"))
        self.assertTrue(fonts.is_font_url("  HTTP://cdn.example.com/a.ttf "))
        self.assertFalse(fonts.is_font_url("ftp://cdn.example.com/a.ttf"))
        self.assertFalse(fonts.is_font_url("C:/Windows/Fonts/msyh.ttc"))

    def test_download_can_be_refused(self) -> None:
        with self.assertRaises(fonts.FontResolveError):
            fonts.resolve_font_spec("https://cdn.example.com/a.ttf", allow_download=False)

    def test_unknown_name_raises_instead_of_falling_back(self) -> None:
        with self.assertRaises(fonts.FontResolveError):
            fonts.resolve_font_spec("这个字体一定不存在-zzz")

    def test_existing_path_is_used_as_is(self) -> None:
        entry = next(iter(fonts.font_inventory()), None)
        if entry is None:
            self.skipTest("这台机器上没有可扫描的字体")
        resolved = fonts.resolve_font_spec(str(entry.path))
        self.assertEqual(Path(str(resolved)), entry.path)

    def test_quoted_path_from_windows_copy_still_resolves(self) -> None:
        entry = next(iter(fonts.font_inventory()), None)
        if entry is None:
            self.skipTest("这台机器上没有可扫描的字体")
        quoted = "  \"" + str(entry.path) + "\"  "
        self.assertEqual(Path(str(fonts.resolve_font_spec(quoted))), entry.path)

    def test_family_and_file_names_resolve(self) -> None:
        entry = next(iter(fonts.font_inventory()), None)
        if entry is None:
            self.skipTest("这台机器上没有可扫描的字体")
        by_file = fonts.resolve_font_spec(entry.path.name)
        self.assertEqual(Path(str(by_file)).name.casefold(), entry.path.name.casefold())
        by_family = fonts.resolve_font_spec(entry.family)
        self.assertEqual(fonts.describe_font(str(by_family))[0], entry.family)


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = None
        sample = smallest_ttf()
        if sample is not None:
            self.payload = sample.read_bytes()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        fonts.set_font_cache_dir(self.cache)
        self.addCleanup(fonts.set_font_cache_dir, None)

    def require_payload(self) -> bytes:
        if self.payload is None:
            self.skipTest("这台机器上没有可读的 .ttf 样本")
        return self.payload

    def test_cache_dir_override_is_honoured(self) -> None:
        self.assertEqual(fonts.font_cache_dir(), self.cache)

    def test_download_writes_once_then_reuses_the_cache(self) -> None:
        payload = self.require_payload()
        url = "https://cdn.example.com/fonts/demo.ttf"
        calls: list[str] = []

        def fake_urlopen(request: object, timeout: float | None = None) -> FakeResponse:
            calls.append(getattr(request, "full_url", str(request)))
            return FakeResponse(payload)

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            first = fonts.download_font(url, allow_private_network=True)
            second = fonts.download_font(url, allow_private_network=True)
        self.assertEqual(first, second)
        self.assertEqual(calls, [url])
        self.assertEqual(first.parent, self.cache)
        self.assertEqual(first.suffix, ".ttf")
        self.assertEqual(first.read_bytes(), payload)
        self.assertEqual(list(self.cache.glob("*.part")), [])

    def test_downloaded_fonts_show_up_in_the_picker(self) -> None:
        payload = self.require_payload()
        (self.cache / "dropped.ttf").write_bytes(payload)
        fonts.reset_font_inventory()
        listed = {path.name for path in fonts.downloaded_fonts()}
        self.assertIn("dropped.ttf", listed)
        sources = {entry.source for entry in fonts.font_inventory(refresh=True)}
        self.assertIn("downloaded", sources)

    def test_suffixless_url_lands_on_ttf(self) -> None:
        payload = self.require_payload()
        with mock.patch("urllib.request.urlopen", lambda *_a, **_k: FakeResponse(payload)):
            target = fonts.download_font(
                "https://cdn.example.com/fonts/download?id=7", allow_private_network=True
            )
        self.assertEqual(target.suffix, ".ttf")

    def test_local_and_private_targets_are_refused(self) -> None:
        for url in (
            "http://127.0.0.1:8080/a.ttf",
            "http://localhost/a.ttf",
            "http://demo.localhost/a.ttf",
            "http://[::1]/a.ttf",
            "http://10.0.0.5/a.ttf",
            "http://192.168.1.9/a.ttf",
            "http://169.254.10.10/a.ttf",
        ):
            with self.subTest(url=url), self.assertRaises(fonts.FontResolveError):
                fonts.download_font(url)

    def test_other_schemes_are_refused(self) -> None:
        for url in ("ftp://cdn.example.com/a.ttf", "file:///C:/a.ttf", "https:///a.ttf"):
            with self.subTest(url=url), self.assertRaises(fonts.FontResolveError):
                fonts.download_font(url, allow_private_network=True)

    def test_empty_and_oversized_payloads_are_refused(self) -> None:
        with (
            mock.patch("urllib.request.urlopen", lambda *_a, **_k: FakeResponse(b"")),
            self.assertRaises(fonts.FontResolveError),
        ):
            fonts.download_font("https://cdn.example.com/a.ttf", allow_private_network=True)
        with (
            mock.patch.object(fonts, "MAX_FONT_BYTES", 8),
            mock.patch("urllib.request.urlopen", lambda *_a, **_k: FakeResponse(b"x" * 32)),
            self.assertRaises(fonts.FontResolveError),
        ):
            fonts.download_font("https://cdn.example.com/a.ttf", allow_private_network=True)
        self.assertEqual(list(self.cache.glob("*")), [])

    def test_non_font_payload_is_refused(self) -> None:
        with (
            mock.patch("urllib.request.urlopen", lambda *_a, **_k: FakeResponse(b"nope" * 8)),
            self.assertRaises(fonts.FontResolveError),
        ):
            fonts.download_font("https://cdn.example.com/a.ttf", allow_private_network=True)
        self.assertEqual(list(self.cache.glob("*")), [])

    def test_transport_errors_become_font_errors(self) -> None:
        def boom(*_args: object, **_kwargs: object) -> FakeResponse:
            raise OSError("connection reset")

        with mock.patch("urllib.request.urlopen", boom), self.assertRaises(fonts.FontResolveError):
            fonts.download_font("https://cdn.example.com/a.ttf", allow_private_network=True)

    def test_non_ascii_path_is_encoded_before_the_request(self) -> None:
        """图床 links keep the uploaded filename, and http.client can only send ASCII."""

        payload = self.require_payload()
        url = "https://img.example.com/file/1788596209025_萝莉体-DDC.yolan_常规.ttf"
        seen: list[str] = []

        def fake_urlopen(request: object, timeout: float | None = None) -> FakeResponse:
            seen.append(getattr(request, "full_url", str(request)))
            return FakeResponse(payload)

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            target = fonts.download_font(url, allow_private_network=True)
        self.assertEqual(
            seen,
            [
                "https://img.example.com/file/1788596209025_"
                "%E8%90%9D%E8%8E%89%E4%BD%93-DDC.yolan_%E5%B8%B8%E8%A7%84.ttf"
            ],
        )
        self.assertTrue(seen[0].isascii())
        self.assertEqual(target.suffix, ".ttf")
        self.assertEqual(target.read_bytes(), payload)

    def test_plain_ascii_links_keep_their_cache_key(self) -> None:
        """Normalising must be a no-op for links that already worked, or caches move."""

        for url in (
            "https://cdn.example.com/a.ttf",
            "https://cdn.example.com/dir/a.ttf?v=2&raw=1",
            "https://cdn.example.com/pre%20encoded%20%E4%B8%AD%E6%96%87.ttf",
            "https://user:pw@cdn.example.com:8443/a.ttf",
        ):
            with self.subTest(url=url):
                self.assertEqual(fonts._normalise_font_url(url), url)

    def test_spaces_are_encoded_and_fragments_dropped(self) -> None:
        self.assertEqual(
            fonts._normalise_font_url("https://cdn.example.com/my font.ttf"),
            "https://cdn.example.com/my%20font.ttf",
        )
        self.assertEqual(
            fonts._normalise_font_url("https://cdn.example.com/a.ttf#preview"),
            "https://cdn.example.com/a.ttf",
        )
        self.assertEqual(
            fonts._normalise_font_url("https://cdn.example.com/dl?name=萝莉体&v=2"),
            "https://cdn.example.com/dl?name=%E8%90%9D%E8%8E%89%E4%BD%93&v=2",
        )

    def test_non_ascii_host_becomes_punycode(self) -> None:
        self.assertEqual(
            fonts._normalise_font_url("https://例え.テスト/字体.ttf"),
            "https://xn--r8jz45g.xn--zckzah/%E5%AD%97%E4%BD%93.ttf",
        )

    def test_suffix_is_read_from_the_decoded_path(self) -> None:
        payload = self.require_payload()
        with mock.patch("urllib.request.urlopen", lambda *_a, **_k: FakeResponse(payload)):
            target = fonts.download_font(
                "https://cdn.example.com/字体%2Eotf", allow_private_network=True
            )
        self.assertEqual(target.suffix, ".otf")

    def test_malformed_links_become_font_errors(self) -> None:
        for url in ("https://[::1/a.ttf", "https://例え..テスト/a.ttf"):
            with self.subTest(url=url), self.assertRaises(fonts.FontResolveError):
                fonts.download_font(url, allow_private_network=True)

    def test_encoding_does_not_bypass_the_private_network_guard(self) -> None:
        for url in ("http://127.0.0.1/字体.ttf", "http://localhost/字体.ttf"):
            with self.subTest(url=url), self.assertRaises(fonts.FontResolveError):
                fonts.download_font(url)


class ServiceFontTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = ToolboxService(
            settings_provider=lambda: resolve_settings({}, cards.theme_keys())
        )

    def test_library_payload_shape(self) -> None:
        payload = self.service.font_library()
        self.assertEqual(
            set(payload),
            {"entries", "groups", "default", "cache_dir", "bundled_dir", "allow_download"},
        )
        self.assertTrue(payload["cache_dir"])
        self.assertTrue(payload["bundled_dir"])

    def test_groups_follow_picker_order_and_match_entries(self) -> None:
        payload = self.service.font_library()
        present = {str(entry["source"]) for entry in payload["entries"]}
        keys = [str(group["key"]) for group in payload["groups"]]
        self.assertEqual(keys, [key for key in FONT_SOURCE_LABELS if key in present])
        for group in payload["groups"]:
            self.assertEqual(group["label"], FONT_SOURCE_LABELS[str(group["key"])])

    def test_meta_carries_the_library(self) -> None:
        self.assertEqual(
            self.service.meta()["fonts"]["entries"], self.service.font_library()["entries"]
        )


class FontParamTests(unittest.TestCase):
    def test_caption_and_watermark_expose_a_font_param(self) -> None:
        for key in ("caption", "watermark"):
            with self.subTest(op=key):
                param = next(p for p in OPS_BY_KEY[key].params if p.key == "font")
                self.assertEqual(param.kind, "font")
                self.assertEqual(param.default, "")
                self.assertTrue(param.hint)

    def test_submitted_font_is_trimmed(self) -> None:
        values = coerce_params(OPS_BY_KEY["caption"], {"text": "hi", "font": "  auto  "})
        self.assertEqual(values["font"], "auto")

    def test_blank_font_leaves_the_chain_to_decide(self) -> None:
        values = _effect_params("caption", {"text": "hi", "font": ""})
        self.assertIsNone(values["font_hint"])
        self.assertNotIn("font", values)

    def test_picked_font_reaches_the_renderer(self) -> None:
        entry = next(iter(fonts.font_inventory()), None)
        if entry is None:
            self.skipTest("这台机器上没有可扫描的字体")
        values = _effect_params("caption", {"text": "hi", "font": str(entry.path)})
        self.assertEqual(Path(str(values["font_hint"])), entry.path)

    def test_unknown_font_is_reported_to_the_page(self) -> None:
        with self.assertRaises(ToolboxWebError):
            _effect_params("caption", {"text": "hi", "font": "这个字体一定不存在-zzz"})

    def test_config_default_is_used_when_the_field_is_empty(self) -> None:
        entry = next(iter(fonts.font_inventory()), None)
        if entry is None:
            self.skipTest("这台机器上没有可扫描的字体")
        settings = resolve_settings({"text_font_path": str(entry.path)}, cards.theme_keys())
        values = _effect_params("caption", {"text": "hi", "font": ""}, settings=settings)
        self.assertEqual(Path(str(values["font_hint"])), entry.path)


class FaceCacheTests(unittest.TestCase):
    """The face cache is bounded by *file*: one open CJK collection costs ~7 MB resident,

    so a cache keyed by (path, size) pairs let a WebUI browsing session pin ~440 MB.
    """

    def setUp(self) -> None:
        fonts.clear_loaded_fonts()
        self.addCleanup(fonts.clear_loaded_fonts)
        wanted = fonts.MAX_CACHED_FACES + 2
        self.samples = smallest_fonts(wanted)
        if len(self.samples) < wanted:
            self.skipTest("这台机器上可用字体太少，无法验证缓存淘汰")

    def test_distinct_files_are_capped(self) -> None:
        for path in self.samples:
            self.assertIsNotNone(fonts._load_cached(str(path), 24))
        stats = fonts.loaded_font_stats()
        self.assertEqual(stats["faces"], fonts.MAX_CACHED_FACES)
        self.assertEqual(stats["sizes"], fonts.MAX_CACHED_FACES)

    def test_the_coldest_file_is_dropped_first(self) -> None:
        for path in self.samples[: fonts.MAX_CACHED_FACES]:
            fonts._load_cached(str(path), 24)
        keep, doomed = str(self.samples[0]), str(self.samples[1])
        fonts._load_cached(keep, 24)  # touched again, so it is now the newest
        fonts._load_cached(str(self.samples[fonts.MAX_CACHED_FACES]), 24)
        self.assertIn(keep, fonts._face_cache)
        self.assertNotIn(doomed, fonts._face_cache)

    def test_many_sizes_share_one_open_file(self) -> None:
        path = str(self.samples[0])
        for size in range(12, 12 + fonts.MAX_CACHED_SIZES_PER_FACE + 4):
            fonts._load_cached(path, size)
        stats = fonts.loaded_font_stats()
        self.assertEqual(stats["faces"], 1)
        self.assertEqual(stats["sizes"], fonts.MAX_CACHED_SIZES_PER_FACE)

    def test_a_repeated_request_returns_the_same_face(self) -> None:
        path = str(self.samples[0])
        first = fonts._load_cached(path, 30)
        self.assertIsNotNone(first)
        self.assertIs(fonts._load_cached(path, 30), first)

    def test_broken_files_cannot_evict_a_working_face(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        good = str(self.samples[0])
        self.assertIsNotNone(fonts._load_cached(good, 24))
        junk_count = fonts.MAX_CACHED_FACES * 3
        for index in range(junk_count):
            junk = Path(tmp.name) / f"junk{index}.ttf"
            junk.write_bytes(b"not a font at all")
            self.assertIsNone(fonts._load_cached(str(junk), 24))
        stats = fonts.loaded_font_stats()
        self.assertEqual(stats["faces"], 1)
        self.assertEqual(stats["failures"], junk_count)
        self.assertIn(good, fonts._face_cache)

    def test_remembered_failures_are_capped(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.object(fonts, "MAX_CACHED_FONT_FAILURES", 2):
            for index in range(5):
                junk = Path(tmp.name) / f"junk{index}.ttf"
                junk.write_bytes(b"not a font at all")
                fonts._load_cached(str(junk), 24)
        self.assertEqual(fonts.loaded_font_stats()["failures"], 2)

    def test_clear_releases_everything(self) -> None:
        fonts._load_cached(str(self.samples[0]), 24)
        self.assertGreater(fonts.loaded_font_stats()["faces"], 0)
        fonts.clear_loaded_fonts()
        self.assertEqual(
            fonts.loaded_font_stats(), {"faces": 0, "sizes": 0, "failures": 0}
        )


class ProbeCacheTests(unittest.TestCase):
    """Probe results persist, so a restart no longer reopens every face on the host."""

    ghost = "C:/Windows/Fonts/这个字体不存在-zzz.ttf"

    def setUp(self) -> None:
        # Read the sample before redirecting the cache dir: the override resets the
        # inventory, and rescanning under a cold cache would cost ~2s per test.
        sample = next((entry.path for entry in fonts.font_inventory()), None)
        if sample is None:
            self.skipTest("这台机器上没有可扫描的字体")
        self.sample = str(sample)
        self.stamp = sample.stat()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name)
        fonts.set_font_cache_dir(self.cache)
        self.addCleanup(fonts.set_font_cache_dir, None)

    def record(self, *, mtime_shift: int = 0) -> None:
        fonts._probe_cache()[self.sample] = [
            self.stamp.st_size,
            self.stamp.st_mtime_ns + mtime_shift,
            "缓存字体",
            "Cached",
            True,
        ]
        fonts._probe_font.cache_clear()

    def test_a_matching_record_short_circuits_the_probe(self) -> None:
        self.record()
        self.assertEqual(fonts.describe_font(self.sample), ("缓存字体", "Cached"))
        self.assertTrue(fonts.font_covers_cjk(self.sample))

    def test_a_changed_file_is_probed_again(self) -> None:
        self.record(mtime_shift=1)
        self.assertNotEqual(fonts.describe_font(self.sample)[0], "缓存字体")

    def test_records_round_trip_through_the_file(self) -> None:
        fonts._probe_font.cache_clear()
        fonts.describe_font(self.sample)
        fonts._flush_probe_cache()
        target = fonts._probe_cache_path()
        self.assertTrue(target.is_file())
        payload = json.loads(target.read_text("utf-8"))
        self.assertEqual(payload["version"], fonts._PROBE_CACHE_VERSION)
        self.assertIn(self.sample, payload["fonts"])
        fonts._probe_disk = None  # a fresh process reads the same records back
        self.assertIn(self.sample, fonts._probe_cache())

    def test_a_corrupt_file_is_ignored(self) -> None:
        fonts._probe_cache_path().write_text("{ not json", "utf-8")
        fonts._probe_disk = None
        self.assertEqual(fonts._probe_cache(), {})

    def test_an_older_format_is_ignored(self) -> None:
        stale = {"version": fonts._PROBE_CACHE_VERSION - 1, "fonts": {self.sample: []}}
        fonts._probe_cache_path().write_text(json.dumps(stale), "utf-8")
        fonts._probe_disk = None
        self.assertEqual(fonts._probe_cache(), {})

    def test_the_record_file_is_never_offered_as_a_font(self) -> None:
        self.record()
        fonts._probe_disk_dirty = True
        fonts._flush_probe_cache()
        self.assertTrue(fonts._probe_cache_path().is_file())
        self.assertEqual(fonts.downloaded_fonts(), [])

    def test_an_unwritable_directory_is_tolerated(self) -> None:
        self.record()
        fonts._probe_disk_dirty = True
        with mock.patch.object(Path, "mkdir", side_effect=OSError("read-only")):
            fonts._flush_probe_cache()
        self.assertFalse(fonts._probe_cache_path().exists())

    def test_a_full_scan_drops_records_for_fonts_that_vanished(self) -> None:
        self.record()
        fonts._probe_cache()[self.ghost] = [1, 1, "Ghost", "", False]
        fonts._probe_disk_dirty = True
        fonts._flush_probe_cache()
        sample = Path(self.sample)
        with mock.patch.object(fonts, "_grouped_sources", lambda: (("curated", [sample]),)):
            inventory = fonts.font_inventory(refresh=True)
        self.assertEqual([entry.path for entry in inventory], [sample])
        payload = json.loads(fonts._probe_cache_path().read_text("utf-8"))
        self.assertEqual(list(payload["fonts"]), [self.sample])


if __name__ == "__main__":
    unittest.main()
