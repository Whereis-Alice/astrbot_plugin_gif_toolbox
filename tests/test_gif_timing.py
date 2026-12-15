"""Timing edits must preserve GIF pixels, disposal, metadata and size limits."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import media_ops
from astrbot_plugin_gif_toolbox.gif_timing import retime_gif
from astrbot_plugin_gif_toolbox.media_effects import boomerang
from astrbot_plugin_gif_toolbox.media_ops import MediaOptions, RenderTimeout


def animation(*, transparent=False, disposal=1, duration=(80, 120, 160)):
    frames = []
    for index in range(3):
        frame = Image.new("RGBA", (32, 32), (0, 0, 0, 0) if transparent else "white")
        ImageDraw.Draw(frame).rectangle(
            (index * 6, 4, index * 6 + 8, 12), fill=(255 - 80 * index, 80 * index, 40, 255)
        )
        frames.append(frame)
    output = io.BytesIO()
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=list(duration),
        disposal=disposal,
        loop=3,
        comment=b"keep comment, including fake GCE \x21\xf9\x04\x04\x08\x00\x00\x00",
        optimize=True,
    )
    return output.getvalue()


def facts(data):
    with Image.open(io.BytesIO(data)) as image:
        pixels, durations = [], []
        for index in range(image.n_frames):
            image.seek(index)
            pixels.append(image.convert("RGBA").tobytes())
            durations.append(image.info.get("duration", 100))
        return pixels, durations, image.info.copy()


class GifTimingTests(unittest.TestCase):
    def retime(self, data, **changes):
        args = {
            "max_side": 1280,
            "max_frames": 160,
            "max_colors": 256,
            "max_pixels": 32e6,
            "max_bytes": 10 * 1024 * 1024,
            "allow_frame_drop": False,
            "check": lambda: None,
        }
        args.update(changes)
        return retime_gif(data, 2, **args)

    def test_speed_keeps_pixels_and_extensions_without_decoding(self):
        for transparent in (False, True):
            for disposal in (1, 2, 3):
                with self.subTest(transparent=transparent, disposal=disposal):
                    source = animation(transparent=transparent, disposal=disposal)
                    with patch.object(
                        media_ops, "_animation_frames", side_effect=AssertionError("decode")
                    ):
                        output, _ = media_ops.change_gif_speed(
                            source, 2, MediaOptions(auto_compress=False)
                        )
                    before, _old, metadata = facts(source)
                    after, new, updated = facts(output)
                    self.assertEqual(after, before)
                    self.assertEqual(new, [40, 60, 80])
                    self.assertEqual(updated["loop"], 3)
                    self.assertEqual(updated["comment"], metadata["comment"])
                    self.assertEqual(len(source), len(output))
                    self.assertEqual(sum(a != b for a, b in zip(source, output, strict=True)), 3)

    def test_each_safety_limit_can_require_full_processing(self):
        source = animation()
        for bounds in (
            {"max_side": 16},
            {"max_frames": 2},
            {"max_pixels": 1024},
            {"max_colors": 2},
            {"max_bytes": len(source) - 1},
        ):
            with self.subTest(bounds=bounds):
                self.assertIsNone(self.retime(source, **bounds))
        self.assertIsNotNone(self.retime(source, max_bytes=len(source)))
        with patch.object(
            media_ops, "_animation_frames", wraps=media_ops._animation_frames
        ) as decoder:
            media_ops.change_gif_speed(source, 2, MediaOptions(max_side=16))
            decoder.assert_called_once()

    def test_extreme_speed_with_frame_dropping_uses_full_processing(self):
        source = animation(duration=(20, 20, 20))
        self.assertIsNone(self.retime(source, allow_frame_drop=True))
        output, _ = media_ops.change_gif_speed(source, 2, MediaOptions(), allow_frame_drop=True)
        self.assertLess(len(facts(output)[0]), 3)

    def test_missing_delays_use_existing_default_and_add_controls(self):
        frames = [Image.new("RGB", (8, 8), c) for c in ("red", "blue")]
        buffer = io.BytesIO()
        frames[0].save(
            buffer, format="GIF", save_all=True, append_images=frames[1:], optimize=False
        )
        source = buffer.getvalue()
        output, _, _ = self.retime(source)
        self.assertEqual(facts(output)[0], facts(source)[0])
        self.assertEqual(facts(output)[1], [50, 50])
        self.assertIsNone(self.retime(source, max_bytes=len(source)))

    def test_malformed_inputs_defer_and_timeout_propagates(self):
        source = animation()
        for end in range(0, len(source), 7):
            self.assertIsNone(self.retime(source[:end]))
        with self.assertRaises(RenderTimeout):
            self.retime(source, check=lambda: (_ for _ in ()).throw(RenderTimeout("expired")))


class GifEncodingTests(unittest.TestCase):
    def test_boomerang_preserves_order_and_duration(self):
        source = animation(duration=(40, 80, 120))
        output, _ = boomerang(source, MediaOptions(auto_compress=False))
        original, durations, _ = facts(source)
        actual, timing, _ = facts(output)
        self.assertEqual(actual, original + original[1:-1][::-1])
        self.assertEqual(timing, durations + durations[1:-1][::-1])

    def test_identical_frames_stay_animated_when_reusing_return_leg(self):
        frames = [Image.new("RGB", (16, 16), "blue") for _ in range(4)]
        combined = frames + frames[1:-1][::-1]
        output, _ = media_ops.encode_animation(
            combined, [40] * 6, MediaOptions(auto_compress=False)
        )
        pixels, timing, _ = facts(output)
        self.assertEqual(len(pixels), 6)
        self.assertEqual(timing, [40] * 6)

    def test_resized_gradient_retains_detail_and_color_limit(self):
        frame = Image.new("RGB", (600, 600))
        frame.putdata(
            [
                (x * 255 // 599, y * 255 // 599, (x + y) * 255 // 1198)
                for y in range(600)
                for x in range(600)
            ]
        )
        payload = media_ops._encode_animation_once([frame], [100], "GIF", 128, scale=0.5)
        with Image.open(io.BytesIO(payload)) as output:
            self.assertEqual(output.size, (300, 300))
            self.assertLessEqual(len(output.getcolors()), 128)
            reference = frame.resize((300, 300), Image.Resampling.LANCZOS)
            error = ImageStat.Stat(ImageChops.difference(output.convert("RGB"), reference)).mean
            self.assertLess(max(error), 7)

    def test_later_timeout_returns_valid_result_but_never_oversized_result(self):
        options = MediaOptions(max_output_bytes=100, compression_target_bytes=10)
        frames = [Image.new("RGB", (8, 8), "red")]
        for size in (20, 101):
            with (
                patch.object(media_ops, "remaining_seconds", return_value=60),
                patch.object(
                    media_ops,
                    "_encode_animation_once",
                    side_effect=[b"x" * size, RenderTimeout("retry")],
                ),
            ):
                if size > 100:
                    with self.assertRaises(RenderTimeout):
                        media_ops.encode_animation(frames, [100], options)
                else:
                    output, _ = media_ops.encode_animation(frames, [100], options)
                    self.assertEqual(len(output), 20)

    def test_adaptive_compression_keeps_user_size_and_color_floors(self):
        options = MediaOptions(
            max_output_bytes=100,
            compression_target_bytes=1,
            compression_min_scale=0.7,
            compression_min_colors=160,
        )
        with patch.object(media_ops, "_encode_animation_once", return_value=b"x" * 20) as encoder:
            media_ops.encode_animation([Image.new("RGB", (8, 8))], [100], options)
        self.assertEqual(encoder.call_args_list[-1].args[3], 160)
        self.assertEqual(encoder.call_args_list[-1].args[5], 0.7)
        for call in encoder.call_args_list:
            self.assertGreaterEqual(call.args[3], 160)
            self.assertGreaterEqual(call.args[5], 0.7)
