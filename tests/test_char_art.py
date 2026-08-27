"""Tests for the character-art renderer."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.char_art import (
    DEFAULT_RAMP,
    MAX_TEXT_COLUMNS,
    RAMPS,
    available_ramps,
    character_art,
    character_text,
    render_text,
    resolve_ramp,
)
from astrbot_plugin_gif_toolbox.media_ops import MediaOperationError, MediaOptions


def gradient_png(size: tuple[int, int] = (64, 48)) -> bytes:
    width, height = size
    image = Image.new("RGB", size)
    pixels = image.load()
    for x in range(width):
        for y in range(height):
            pixels[x, y] = (int(255 * x / max(1, width - 1)), 40, 200)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def gradient_gif(frames: int = 3) -> bytes:
    images = []
    for index in range(frames):
        shade = 40 + index * 60
        images.append(Image.new("RGB", (48, 36), (shade, shade, shade)))
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=90,
        loop=0,
    )
    return buffer.getvalue()


class RampTests(unittest.TestCase):
    def test_default_ramp_is_registered(self) -> None:
        self.assertIn(DEFAULT_RAMP, RAMPS)
        self.assertEqual(tuple(available_ramps()), tuple(RAMPS))

    def test_named_ramps_resolve(self) -> None:
        for name in RAMPS:
            with self.subTest(name=name):
                self.assertEqual(resolve_ramp(name), RAMPS[name])

    def test_chinese_aliases(self) -> None:
        self.assertEqual(resolve_ramp("标准"), RAMPS["standard"])
        self.assertEqual(resolve_ramp("精细"), RAMPS["dense"])
        self.assertEqual(resolve_ramp("方块"), RAMPS["blocks"])
        self.assertEqual(resolve_ramp("极简"), RAMPS["minimal"])

    def test_custom_ramp_is_passed_through(self) -> None:
        self.assertEqual(resolve_ramp("@#. "), "@#. ")

    def test_blank_falls_back_to_default(self) -> None:
        self.assertEqual(resolve_ramp(""), RAMPS[DEFAULT_RAMP])
        self.assertEqual(resolve_ramp(None), RAMPS[DEFAULT_RAMP])

    def test_single_character_ramp_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            resolve_ramp("x")


class TextRenderTests(unittest.TestCase):
    def test_render_text_respects_columns(self) -> None:
        with Image.open(io.BytesIO(gradient_png())) as image:
            text = render_text(image.convert("RGB"), columns=24, ramp=RAMPS["minimal"], invert=False)
        lines = text.splitlines()
        self.assertTrue(lines)
        self.assertTrue(all(len(line) == 24 for line in lines))

    def test_character_text_is_clamped(self) -> None:
        text = character_text(gradient_png(), MediaOptions(), columns=999)
        widths = {len(line) for line in text.splitlines()}
        self.assertEqual(widths, {MAX_TEXT_COLUMNS})

    def test_invert_changes_output(self) -> None:
        options = MediaOptions()
        normal = character_text(gradient_png(), options, columns=32)
        inverted = character_text(gradient_png(), options, columns=32, invert=True)
        self.assertNotEqual(normal, inverted)


class CharacterArtTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=320, max_frames=8)

    def test_static_image_produces_png(self) -> None:
        data, message = character_art(gradient_png(), self.options, columns=40, output_format="PNG")
        self.assertTrue(data)
        self.assertTrue(message)
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "PNG")

    def test_animation_keeps_frames(self) -> None:
        data, _message = character_art(gradient_gif(4), self.options, columns=32, output_format="GIF")
        with Image.open(io.BytesIO(data)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertGreater(getattr(image, "n_frames", 1), 1)

    def test_colored_mode_renders(self) -> None:
        data, _message = character_art(
            gradient_png(), self.options, columns=32, colored=True, output_format="PNG"
        )
        with Image.open(io.BytesIO(data)) as image:
            colors = image.convert("RGB").getcolors(maxcolors=100000) or []
        self.assertGreater(len(colors), 2)

    def test_custom_ramp_is_accepted(self) -> None:
        data, _message = character_art(
            gradient_png(), self.options, columns=24, ramp="方块", output_format="PNG"
        )
        self.assertTrue(data)


if __name__ == "__main__":
    unittest.main()
