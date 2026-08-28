"""Unit tests for the natural-language argument parsers."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.media_ops import MediaOperationError
from astrbot_plugin_gif_toolbox.parsing import (
    FORMAT_ALIASES,
    clean,
    first_number,
    parse_adjustments,
    parse_animation_crop,
    parse_animation_trim,
    parse_bounded_float,
    parse_bounded_int,
    parse_clip_options,
    parse_collage_layout,
    parse_color,
    parse_crop_anchor,
    parse_duration_ms,
    parse_factor,
    parse_frame_selection,
    parse_grid,
    parse_margins,
    parse_output_format,
    parse_palette_options,
    parse_position,
    parse_scale_spec,
    parse_video_container,
    parse_video_options,
    parse_watermark,
    split_caption,
    split_caption_style,
)


class HelperTests(unittest.TestCase):
    def test_clean_handles_none_and_whitespace(self) -> None:
        self.assertEqual(clean(None), "")
        self.assertEqual(clean("  a  b  "), "a b")

    def test_first_number_falls_back(self) -> None:
        self.assertAlmostEqual(first_number("abc12.5", 0.0), 12.5)
        self.assertAlmostEqual(first_number("abc", 3.5), 3.5)

    def test_parse_factor_accepts_chinese_suffix(self) -> None:
        self.assertAlmostEqual(parse_factor("2倍", 1.0), 2.0)
        self.assertAlmostEqual(parse_factor("", 1.5), 1.5)

    def test_bounded_helpers_clamp(self) -> None:
        self.assertEqual(parse_bounded_int("50", 10, 1, 20), 20)
        self.assertEqual(parse_bounded_int("", 10, 1, 20), 10)
        self.assertAlmostEqual(parse_bounded_float("9.5", 1.0, 0.1, 3.0), 3.0)

    def test_parse_duration_ms(self) -> None:
        self.assertEqual(parse_duration_ms("120ms", 100), 120)
        self.assertEqual(parse_duration_ms("", 100), 100)

    def test_parse_grid(self) -> None:
        self.assertEqual(parse_grid("3x4", (2, 2)), (3, 4))
        self.assertEqual(parse_grid("", (2, 2)), (2, 2))


class TrimTests(unittest.TestCase):
    def test_drop_first(self) -> None:
        request = parse_animation_trim("前10帧")
        self.assertEqual((request.drop_first, request.drop_last, request.keep_range), (10, 0, None))

    def test_drop_last(self) -> None:
        request = parse_animation_trim("去尾5")
        self.assertEqual((request.drop_first, request.drop_last, request.keep_range), (0, 5, None))

    def test_keep_range(self) -> None:
        for text in ("5-12", "第5到12帧", "保留5-12"):
            with self.subTest(text=text):
                self.assertEqual(parse_animation_trim(text).keep_range, (5, 12))

    def test_empty_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_animation_trim("")


class CropTests(unittest.TestCase):
    def test_aspect_ratio(self) -> None:
        request = parse_animation_crop("16:9")
        self.assertEqual(request.aspect_ratio, (16, 9))
        self.assertEqual(request.anchor, "center")

    def test_target_size(self) -> None:
        self.assertEqual(parse_animation_crop("300x200").target_size, (300, 200))

    def test_anchor_is_recognised(self) -> None:
        self.assertEqual(parse_animation_crop("2:3 顶部").anchor, "top")

    def test_margins_without_keyword(self) -> None:
        request = parse_animation_crop("左20 右20 上10 下10")
        self.assertEqual(request.margins, (20, 10, 20, 10))

    def test_empty_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_animation_crop("")

    def test_crop_anchor_alias(self) -> None:
        self.assertEqual(parse_crop_anchor("左上"), "top_left")
        self.assertEqual(parse_crop_anchor("未知"), "center")


class MarginTests(unittest.TestCase):
    def test_per_side_with_keyword(self) -> None:
        self.assertEqual(parse_margins("上边距20 左边距10"), (10, 20, 0, 0))

    def test_bare_keyword_applies_to_all_sides(self) -> None:
        self.assertEqual(parse_margins("边距8"), (8, 8, 8, 8))

    def test_bare_side_number(self) -> None:
        self.assertEqual(parse_margins("左20 右20 上10 下10"), (20, 10, 20, 10))

    def test_grid_text_is_not_a_margin(self) -> None:
        self.assertEqual(parse_margins("3x4"), (0, 0, 0, 0))


class WatermarkTests(unittest.TestCase):
    def test_text_only_uses_defaults(self) -> None:
        self.assertEqual(parse_watermark("hello"), ("hello", "bottom_right", 45))

    def test_position_and_opacity(self) -> None:
        self.assertEqual(parse_watermark("hello 右下 60"), ("hello", "bottom_right", 60))

    def test_tile_position(self) -> None:
        text, position, _opacity = parse_watermark("水印文本 平铺")
        self.assertEqual((text, position), ("水印文本", "tile"))

    def test_bare_number_stays_text(self) -> None:
        """Regression: a lone number must be treated as the watermark text."""

        self.assertEqual(parse_watermark("60"), ("60", "bottom_right", 45))


class CollageTests(unittest.TestCase):
    def test_explicit_layout(self) -> None:
        self.assertEqual(parse_collage_layout("2x3", 6), (2, 3, 0))

    def test_bare_number_is_gap(self) -> None:
        """Regression: a lone number is the gap, not a row/column count."""

        self.assertEqual(parse_collage_layout("3", 6), (1, 6, 3))

    def test_default_is_single_row(self) -> None:
        self.assertEqual(parse_collage_layout("", 6), (1, 6, 0))

    def test_layout_too_small_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_collage_layout("2x2", 6)


class ColorAndPositionTests(unittest.TestCase):
    def test_named_color(self) -> None:
        red = parse_color("红", (0, 0, 0, 255))
        self.assertEqual(red[3], 255)
        self.assertGreater(red[0], red[1])

    def test_hex_with_alpha(self) -> None:
        self.assertEqual(parse_color("#ff8800ff", (0, 0, 0, 255)), (255, 136, 0, 255))

    def test_empty_returns_default(self) -> None:
        self.assertEqual(parse_color("", (1, 2, 3, 4)), (1, 2, 3, 4))

    def test_positions(self) -> None:
        self.assertEqual(parse_position("右下", "bottom"), "bottom_right")
        self.assertEqual(parse_position("平铺", "bottom"), "tile")
        self.assertEqual(parse_position("看不懂", "bottom"), "bottom")

    def test_split_caption(self) -> None:
        self.assertEqual(split_caption("你好 顶部"), ("你好", "top"))
        self.assertEqual(split_caption("你好"), ("你好", "bottom"))

    def test_split_caption_style_defaults(self) -> None:
        self.assertEqual(split_caption_style("你好"), ("你好", "bottom", "inline"))

    def test_split_caption_style_order_agnostic(self) -> None:
        for text in ("你好 顶部 底板", "你好 底板 顶部"):
            with self.subTest(text=text):
                self.assertEqual(split_caption_style(text), ("你好", "top", "plate"))

    def test_split_caption_style_layout_only(self) -> None:
        self.assertEqual(split_caption_style("你好 渐隐"), ("你好", "bottom", "shade"))
        self.assertEqual(split_caption_style("你好 色带"), ("你好", "bottom", "band"))

    def test_split_caption_style_keeps_body_words(self) -> None:
        # A position/layout word in the middle of the caption must stay put.
        self.assertEqual(
            split_caption_style("上山 下海 中"), ("上山 下海", "center", "inline")
        )

    def test_split_caption_style_rejects_empty(self) -> None:
        with self.assertRaises(MediaOperationError):
            split_caption_style("   ")

    def test_split_caption_style_rejects_long(self) -> None:
        with self.assertRaises(MediaOperationError):
            split_caption_style("字" * 201)


class ScaleTests(unittest.TestCase):
    def test_percent(self) -> None:
        self.assertEqual(parse_scale_spec("50%"), (0.5, (None, None)))

    def test_target_size(self) -> None:
        self.assertEqual(parse_scale_spec("300x200"), (None, (300, 200)))

    def test_single_edge(self) -> None:
        self.assertEqual(parse_scale_spec("宽640"), (None, (640, None)))

    def test_empty_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_scale_spec("")


class AdjustmentTests(unittest.TestCase):
    def test_all_four_channels(self) -> None:
        result = parse_adjustments("亮度1.2 对比0.8 饱和1.5 锐度2")
        self.assertEqual(
            result,
            {"brightness": 1.2, "contrast": 0.8, "saturation": 1.5, "sharpness": 2.0},
        )

    def test_values_are_clamped(self) -> None:
        self.assertAlmostEqual(parse_adjustments("亮度99")["brightness"], 3.0)

    def test_empty_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_adjustments("")


class FrameSelectionTests(unittest.TestCase):
    def test_empty_selects_everything(self) -> None:
        self.assertEqual(parse_frame_selection("", 3), [0, 1, 2])
        self.assertEqual(parse_frame_selection("全部", 3), [0, 1, 2])

    def test_single_frame_is_one_based(self) -> None:
        self.assertEqual(parse_frame_selection("4", 10), [3])

    def test_range(self) -> None:
        self.assertEqual(parse_frame_selection("3-5", 10), [2, 3, 4])

    def test_mixed_list(self) -> None:
        self.assertEqual(parse_frame_selection("1,3,5-7", 10), [0, 2, 4, 5, 6])

    def test_odd_and_even(self) -> None:
        self.assertEqual(parse_frame_selection("奇数", 6), [0, 2, 4])
        self.assertEqual(parse_frame_selection("偶数", 6), [1, 3, 5])

    def test_range_is_clamped_to_total(self) -> None:
        self.assertEqual(parse_frame_selection("8-99", 10), [7, 8, 9])

    def test_zero_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_frame_selection("0", 5)


class FormatTests(unittest.TestCase):
    def test_aliases_resolve(self) -> None:
        self.assertEqual(parse_output_format("动图"), "GIF")
        self.assertEqual(parse_output_format("webp"), "WEBP")
        self.assertEqual(parse_output_format("图片"), "PNG")

    def test_unknown_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_output_format("bmp")

    def test_alias_table_values_are_canonical(self) -> None:
        self.assertTrue(set(FORMAT_ALIASES.values()) <= {"GIF", "APNG", "WEBP", "PNG", "JPEG"})


class VideoOptionTests(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(parse_video_options("", 12, 0.8), (0.0, None, 12, 0.8))

    def test_range_and_overrides(self) -> None:
        start, end, fps, scale = parse_video_options("3-8秒 帧率15 缩放0.6", 12, 0.8)
        self.assertEqual((start, end, fps), (3.0, 8.0, 15))
        self.assertAlmostEqual(scale, 0.6)

    def test_percent_scale(self) -> None:
        self.assertAlmostEqual(parse_video_options("缩放60", 12, 0.8)[3], 0.6)

    def test_invalid_range_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            parse_video_options("8-3秒", 12, 0.8)


class PaletteOptionTests(unittest.TestCase):
    def test_defaults_come_from_the_config(self) -> None:
        self.assertEqual(parse_palette_options("", "细腻"), ("sierra2_4a", None, "diff"))
        self.assertEqual(parse_palette_options("", "nonsense"), ("bayer", None, "diff"))

    def test_alias_and_colour_count(self) -> None:
        self.assertEqual(parse_palette_options("细腻 128色", "bayer"), ("sierra2_4a", 128, "diff"))

    def test_digits_inside_a_mode_name_are_not_read_as_colours(self) -> None:
        """bug #52 regression: sierra2_4a used to leak its 2 into the colour count."""

        self.assertEqual(parse_palette_options("sierra2_4a", "bayer"), ("sierra2_4a", None, "diff"))

    def test_scope_alias(self) -> None:
        self.assertEqual(parse_palette_options("全图", "bayer")[2], "full")
        self.assertEqual(parse_palette_options("差异", "bayer")[2], "diff")

    def test_bare_number_is_the_colour_count(self) -> None:
        self.assertEqual(parse_palette_options("64", "bayer")[1], 64)

    def test_out_of_range_colours_raise(self) -> None:
        for text in ("4色", "999色"):
            with self.subTest(text=text), self.assertRaises(MediaOperationError):
                parse_palette_options(text, "bayer")


class ClipOptionTests(unittest.TestCase):
    def test_defaults(self) -> None:
        self.assertEqual(parse_clip_options("", 0.8), (0.0, None, 0.8, False))

    def test_bare_seconds_become_the_end_point(self) -> None:
        self.assertEqual(parse_clip_options("8秒", 1.0)[:2], (0.0, 8.0))

    def test_range_scale_and_mute(self) -> None:
        start, end, scale, mute = parse_clip_options("2-8秒 缩放0.5 静音", 1.0)
        self.assertEqual((start, end), (2.0, 8.0))
        self.assertAlmostEqual(scale, 0.5)
        self.assertTrue(mute)

    def test_english_mute_tokens(self) -> None:
        for token in ("mute", "noaudio", "无声"):
            with self.subTest(token=token):
                self.assertTrue(parse_clip_options("3秒 " + token, 1.0)[3])


class VideoContainerTests(unittest.TestCase):
    def test_default_is_used_when_no_token_is_present(self) -> None:
        self.assertEqual(parse_video_container("fps 20", "webm"), ("webm", "fps 20"))
        self.assertEqual(parse_video_container("", "mkv"), ("mp4", ""))

    def test_token_wins_and_is_stripped(self) -> None:
        """bug #53 regression: the 4 in mp4 used to be parsed as the frame rate."""

        container, rest = parse_video_container("mp4", "webm")
        self.assertEqual(container, "mp4")
        self.assertEqual(rest, "")
        self.assertEqual(parse_video_container("WEBM 24", "mp4"), ("webm", "24"))


if __name__ == "__main__":
    unittest.main()
