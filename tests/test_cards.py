"""Tests for the quick-reference card renderers and theme system."""

from __future__ import annotations

import inspect
import io
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.cards import (
    CARD_COLUMNS,
    CARD_WIDTH,
    DEFAULT_THEME,
    LOGO_ICON_SVG,
    THEMES,
    asset_card_path,
    available_asset_themes,
    blend,
    build_card_html,
    hex_to_rgba,
    pack_columns,
    render_card_image,
    resolve_theme,
    theme_keys,
    themes_payload,
    to_css,
)
from astrbot_plugin_gif_toolbox.catalog import CATEGORIES

EXPECTED_THEMES = ("midnight", "aurora", "sakura", "blueprint", "paper", "sunset")
CSS_VARIABLE_COUNT = 28


class ColorHelperTests(unittest.TestCase):
    def test_hex_to_rgba_forms(self) -> None:
        self.assertEqual(hex_to_rgba("#0af"), (0, 170, 255, 255))
        self.assertEqual(hex_to_rgba("#ff8800"), (255, 136, 0, 255))
        self.assertEqual(hex_to_rgba("#ff880080")[3], 128)

    def test_hex_to_rgba_rejects_garbage(self) -> None:
        with self.assertRaises(ValueError):
            hex_to_rgba("#12345")

    def test_to_css_only_uses_rgba_when_translucent(self) -> None:
        self.assertEqual(to_css("#ff8800"), "#ff8800")
        self.assertTrue(to_css("#ff880080").startswith("rgba("))

    def test_blend_flattens_to_opaque(self) -> None:
        self.assertEqual(blend("#ffffff80", "#000000ff"), "#808080ff")
        self.assertEqual(blend("#ffffffff", "#000000ff", 0.0), "#000000ff")
        self.assertEqual(blend("#ffffff00", "#000000ff", 1.0), "#ffffffff")


class ThemeTests(unittest.TestCase):
    def test_theme_keys(self) -> None:
        self.assertEqual(theme_keys(), EXPECTED_THEMES)
        self.assertEqual(set(THEMES), set(EXPECTED_THEMES))
        self.assertIn(DEFAULT_THEME, THEMES)

    def test_resolve_theme_never_raises(self) -> None:
        for candidate in ("", None, "midnight", "MIDNIGHT", "  午夜  ", "不存在的主题", 42):
            with self.subTest(candidate=candidate):
                theme = resolve_theme(candidate)  # type: ignore[arg-type]
                self.assertIn(theme.key, EXPECTED_THEMES)

    def test_default_fallback(self) -> None:
        self.assertEqual(resolve_theme("nope").key, DEFAULT_THEME)

    def test_theme_metadata_is_complete(self) -> None:
        for theme in THEMES.values():
            with self.subTest(theme=theme.key):
                self.assertTrue(theme.name)
                self.assertTrue(theme.tagline)
                self.assertIn(theme.mode, ("dark", "light"))
                self.assertEqual(theme.mode == "dark", theme.is_dark)
                self.assertTrue(theme.canvas_css)
                self.assertTrue(theme.surface_css)
                self.assertTrue(theme.hero_css)
                self.assertTrue(theme.keywords)

    def test_css_variables_cover_every_slot(self) -> None:
        for theme in THEMES.values():
            with self.subTest(theme=theme.key):
                variables = theme.css_variables()
                self.assertEqual(len(variables), CSS_VARIABLE_COUNT)
                self.assertTrue(all(name.startswith("--") for name in variables))
                self.assertTrue(all(str(value).strip() for value in variables.values()))

    def test_css_variable_block_indentation(self) -> None:
        """Regression: the block used to indent only the first declaration."""

        block = resolve_theme("aurora").css_variable_block(4)
        lines = block.splitlines()
        self.assertGreater(len(lines), 1)
        for line in lines:
            self.assertTrue(line.startswith("    "))
            self.assertFalse(line.startswith("     "))
            self.assertTrue(line.rstrip().endswith(";"))

    def test_payload_shape(self) -> None:
        payload = themes_payload()
        self.assertEqual([item["key"] for item in payload], list(EXPECTED_THEMES))
        for item in payload:
            with self.subTest(theme=item["key"]):
                self.assertEqual(len(item["swatches"]), 4)
                self.assertTrue(
                    all(
                        swatch.startswith(("#", "rgba("))
                        for swatch in item["swatches"]
                    )
                )
                self.assertEqual(len(item["variables"]), CSS_VARIABLE_COUNT)
                self.assertIn(item["mode"], ("dark", "light"))

    def test_payload_can_be_filtered(self) -> None:
        payload = themes_payload(["sakura"])
        self.assertEqual([item["key"] for item in payload], ["sakura"])


class LayoutTests(unittest.TestCase):
    def test_pack_columns_preserves_every_category(self) -> None:
        columns = pack_columns(CATEGORIES, CARD_COLUMNS, "/", 420)
        self.assertEqual(len(columns), CARD_COLUMNS)
        flattened = [entry for column in columns for entry in column]
        self.assertEqual(len(flattened), len(CATEGORIES))


class HtmlCardTests(unittest.TestCase):
    def test_html_contains_hero_and_commands(self) -> None:
        html = build_card_html(resolve_theme("midnight"), prefix="/", version="v3.0.0")
        self.assertIn("GIF 工具箱", html)
        self.assertIn("</b> 条指令", html)
        self.assertIn("</b> 个分类", html)
        self.assertIn("AstrBot Plugin · Motion Studio", html)
        self.assertIn("v3.0.0", html)
        self.assertIn("<svg", html)
        for category in CATEGORIES:
            self.assertIn(category.title, html)

    def test_html_honours_prefix(self) -> None:
        html = build_card_html(resolve_theme("paper"), prefix="!")
        self.assertIn("!倒放", html)

    def test_overlay_is_layered_over_canvas(self) -> None:
        """Regression: the texture layer used to replace the gradient."""

        for key in EXPECTED_THEMES:
            with self.subTest(theme=key):
                theme = resolve_theme(key)
                if not theme.overlay_css:
                    continue
                html = build_card_html(theme)
                self.assertIn("var(--overlay), var(--canvas)", html)

    def test_every_theme_renders_html(self) -> None:
        for key in EXPECTED_THEMES:
            with self.subTest(theme=key):
                html = build_card_html(resolve_theme(key))
                self.assertGreater(len(html), 5000)
                self.assertIn("--accent", html)


class RasterCardTests(unittest.TestCase):
    def test_render_returns_png_of_expected_width(self) -> None:
        data = render_card_image(resolve_theme("midnight"), prefix="/", version="v3.0.0")
        self.assertTrue(data.startswith(b"\x89PNG"))
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, CARD_WIDTH)
            self.assertGreater(image.height, 600)

    def test_every_theme_renders_raster(self) -> None:
        for key in EXPECTED_THEMES:
            with self.subTest(theme=key):
                data = render_card_image(resolve_theme(key), width=780, columns=2)
                with Image.open(io.BytesIO(data)) as image:
                    self.assertEqual(image.width, 780)
                    colors = image.convert("RGB").getcolors(maxcolors=200000) or []
                self.assertGreater(len(colors), 32)


class AssetTests(unittest.TestCase):
    def test_prerendered_cards_exist_for_every_theme(self) -> None:
        self.assertEqual(set(available_asset_themes()), set(EXPECTED_THEMES))

    def test_asset_paths_are_readable(self) -> None:
        for key in available_asset_themes():
            with self.subTest(theme=key):
                path = asset_card_path(key)
                self.assertIsNotNone(path)
                assert path is not None
                self.assertTrue(path.is_file())
                self.assertGreater(path.stat().st_size, 1024)

    def test_unknown_theme_falls_back_to_the_default_asset(self) -> None:
        path = asset_card_path("not-a-theme")
        self.assertIsNotNone(path)
        assert path is not None
        self.assertEqual(path, asset_card_path(DEFAULT_THEME))


class PluginLogoTests(unittest.TestCase):
    """AstrBot 只认 「<插件目录>/logo.png」，别的位置一律不显示。"""

    #: 与 「astrbot.core.star.star_manager.StarManager.logo_fname」 保持一致。
    LOGO_FNAME = "logo.png"

    @property
    def plugin_root(self) -> Path:
        return Path(__file__).resolve().parents[1]

    def test_dashboard_logo_sits_at_the_plugin_root(self) -> None:
        logo = self.plugin_root / self.LOGO_FNAME
        self.assertTrue(logo.is_file(), "缺少插件根目录的 logo.png，Dashboard 会显示空白图标")
        self.assertGreater(logo.stat().st_size, 4096)

    def test_dashboard_logo_is_a_square_opaque_png(self) -> None:
        with Image.open(self.plugin_root / self.LOGO_FNAME) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.width, image.height)
            self.assertGreaterEqual(image.width, 256)
            corners = image.convert("RGBA").getchannel("A")
        # 满幅不透明：Dashboard 自己裁圆角，图标留透明边会显得缩水一圈。
        self.assertEqual(corners.getextrema(), (255, 255))

    def test_readme_logo_keeps_its_transparent_twin(self) -> None:
        transparent = self.plugin_root / "assets" / "logo.png"
        self.assertTrue(transparent.is_file())
        with Image.open(transparent) as image:
            self.assertEqual(image.convert("RGBA").getchannel("A").getextrema()[0], 0)

    def test_icon_artwork_is_full_bleed(self) -> None:
        self.assertIn('viewBox="0 0 512 512"', LOGO_ICON_SVG)
        self.assertIn('<rect width="512" height="512"', LOGO_ICON_SVG)


class VersionDriftTests(unittest.TestCase):
    """metadata.yaml 是唯一版本来源，其余地方的默认值必须跟着它。"""

    @staticmethod
    def declared() -> str:
        text = (Path(__file__).resolve().parents[1] / "metadata.yaml").read_text(
            encoding="utf-8"
        )
        for line in text.splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("\"'")
        raise AssertionError("metadata.yaml 缺少 version 字段")

    def test_card_renderer_defaults_match_metadata(self) -> None:
        declared = self.declared()
        for func in (build_card_html, render_card_image):
            with self.subTest(func=func.__name__):
                default = inspect.signature(func).parameters["version"].default
                self.assertEqual(default, declared)

    def test_webapi_meta_version_matches_metadata(self) -> None:
        from astrbot_plugin_gif_toolbox import webapi

        self.assertEqual(webapi.PLUGIN_VERSION, self.declared().lstrip("vV"))

    def test_render_script_default_matches_metadata(self) -> None:
        from astrbot_plugin_gif_toolbox.scripts import render_cards

        self.assertEqual(render_cards._default_version(), self.declared())


if __name__ == "__main__":
    unittest.main()
