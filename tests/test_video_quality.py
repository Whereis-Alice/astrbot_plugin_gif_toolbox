"""Video conversion timing, size policy and real FFmpeg integration regressions."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import ffmpeg_ops, media_ops
from astrbot_plugin_gif_toolbox.media_ops import (
    MediaOperationError,
    MediaOptions,
    compression_ladder,
    compression_target,
    encode_animation,
    video_to_animation,
)
from astrbot_plugin_gif_toolbox.settings import resolve_settings
from astrbot_plugin_gif_toolbox.video_gif import clip_window


def facts(payload):
    with Image.open(io.BytesIO(payload)) as image:
        durations = []
        for index in range(image.n_frames):
            image.seek(index)
            image.load()
            durations.append(image.info.get("duration", 0))
        return image.size, image.n_frames, sum(durations), durations


class CompressionPolicyTests(unittest.TestCase):
    def test_off_means_one_attempt(self):
        options = MediaOptions(auto_compress=False, compression_target_bytes=1)
        self.assertEqual(compression_ladder(options), ((1.0, 256),))
        self.assertEqual(compression_target(options), options.max_output_bytes)
        with patch.object(media_ops, "_encode_animation_once", return_value=b"result") as encoder:
            self.assertEqual(
                encode_animation([Image.new("RGB", (2, 2))], [100], options), (b"result", False)
            )
            self.assertEqual(encoder.call_count, 1)

    def test_off_does_not_bypass_hard_limit(self):
        with patch.object(
            media_ops, "_encode_animation_once", return_value=b"too large"
        ) as encoder:
            with self.assertRaisesRegex(MediaOperationError, "自动压缩已关闭"):
                encode_animation(
                    [Image.new("RGB", (2, 2))],
                    [100],
                    MediaOptions(auto_compress=False, max_output_bytes=1),
                )
            self.assertEqual(encoder.call_count, 1)

    def test_prefer_colors_before_downquantizing(self):
        ladder = compression_ladder(
            MediaOptions(compression_min_scale=0.7, compression_min_colors=160)
        )
        self.assertEqual(ladder, ((1.0, 256), (0.85, 256), (0.7, 256), (0.7, 192), (0.7, 160)))

    def test_quality_floors_and_container(self):
        options = MediaOptions(compression_min_scale=1, compression_min_colors=256)
        self.assertEqual(compression_ladder(options), ((1.0, 256),))
        for container in ("APNG", "WEBP"):
            self.assertTrue(
                all(colors == 256 for _, colors in compression_ladder(MediaOptions(), container))
            )
        self.assertTrue(
            all(colors == 32 for _, colors in compression_ladder(MediaOptions(gif_max_colors=32)))
        )

    def test_target_is_not_hard_limit_and_timing_is_not_dropped(self):
        options = MediaOptions(max_output_bytes=100, compression_target_bytes=10)
        frames = [Image.new("RGB", (8, 8), "red"), Image.new("RGB", (8, 8), "blue")]
        with patch.object(media_ops, "_encode_animation_once", return_value=b"x" * 20) as encoder:
            result, _ = encode_animation(frames, [80, 90], options)
            self.assertEqual(len(result), 20)
            for call in encoder.call_args_list:
                self.assertEqual(call.args[0], frames)
                self.assertEqual(call.args[1], [80, 90])
        self.assertEqual(compression_target(replace(options, compression_target_bytes=200)), 100)

    def test_settings_and_schema_defaults(self):
        schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8"))
        settings = resolve_settings({}, ("midnight",))
        def defaults(items):
            return {
                key: defaults(spec["items"]) if spec["type"] == "object" else spec["default"]
                for key, spec in items.items()
            }

        grouped = defaults(schema)
        self.assertTrue(grouped["compression"]["animation_auto_compress"])
        self.assertEqual(grouped["video"]["video_gif_dither"], "bayer")
        self.assertEqual(settings, resolve_settings(grouped, ("midnight",)))
        self.assertTrue(settings.animation_auto_compress)
        self.assertEqual(settings.animation_target_bytes, 3 * 1024 * 1024)
        self.assertEqual(settings.video_gif_dither, "bayer")
        disabled = resolve_settings(
            {
                "animation_auto_compress": "false",
                "animation_min_scale": 0,
                "animation_min_colors": 999,
                "video_gif_dither": "wrong",
                "animation_target_mb": float("nan"),
                "max_frames": float("inf"),
            },
            (),
        )
        self.assertFalse(disabled.media_options().auto_compress)
        self.assertEqual(disabled.animation_min_scale, 0.2)
        self.assertEqual(disabled.animation_min_colors, 256)
        self.assertEqual(disabled.animation_target_bytes, 3 * 1024 * 1024)
        self.assertEqual(disabled.video_gif_dither, "bayer")

    def test_new_config_has_translations(self):
        root = Path(__file__).parents[1]
        keys = (
            "animation_auto_compress",
            "animation_target_mb",
            "animation_min_scale",
            "animation_min_colors",
            "video_gif_dither",
        )
        for lang in ("zh-CN", "en-US"):
            entries = json.loads((root / f".astrbot-plugin/i18n/{lang}.json").read_text("utf-8"))[
                "config"
            ]
            for key in keys:
                group = "video" if key == "video_gif_dither" else "compression"
                self.assertTrue(entries[group][key]["hint"])

    def test_time_validation(self):
        self.assertEqual(clip_window(3, 1, None, 1), (1, 1))
        for args in (
            (3, 3, None, 8),
            (3, 1, 0, 8),
            (3, 0, float("nan"), 8),
            (float("inf"), 0, None, 8),
        ):
            with self.subTest(args=args), self.assertRaises(MediaOperationError):
                clip_window(*args)

    def test_soft_target_stops_when_time_is_short(self):
        options = MediaOptions(max_output_bytes=100, compression_target_bytes=10)
        with (
            patch.object(media_ops, "_encode_animation_once", return_value=b"x" * 20) as encoder,
            patch.object(media_ops, "remaining_seconds", return_value=0.1),
        ):
            output, _ = encode_animation([Image.new("RGB", (2, 2))], [100], options)
        self.assertEqual(encoder.call_count, 1)
        self.assertEqual(len(output), 20)

    def test_ffmpeg_queue_respects_shared_deadline(self):
        gate = threading.BoundedSemaphore(1)
        gate.acquire()
        token = media_ops.DEADLINE.set(media_ops.Deadline(0.1))
        started = time.monotonic()
        try:
            with (
                patch.object(ffmpeg_ops, "_GATE", gate),
                patch.object(ffmpeg_ops, "require_executable", return_value="ffmpeg"),
                patch.object(ffmpeg_ops.subprocess, "run") as run,
            ):
                with self.assertRaises(MediaOperationError):
                    ffmpeg_ops.run_ffmpeg(["-version"])
                run.assert_not_called()
            self.assertLess(time.monotonic() - started, 0.8)
        finally:
            media_ops.DEADLINE.reset(token)
            gate.release()


class FakeReader:
    def __init__(self):
        self.indices = []
        self.closed = False

    def get_meta_data(self):
        return {"fps": 29.97, "duration": 2.97}

    def get_data(self, index):
        self.indices.append(index)
        result = np.zeros((90, 160, 3), dtype=np.uint8)
        result[:, :, 0] = index * 2
        result[:, :, 1] = 140
        return result

    def close(self):
        self.closed = True


class FallbackTests(unittest.TestCase):
    def test_non_integral_sampling_scale_and_total_duration(self):
        reader = FakeReader()
        with (
            tempfile.NamedTemporaryFile() as source,
            patch.object(ffmpeg_ops, "available", return_value=False),
            patch.object(media_ops.imageio, "get_reader", return_value=reader),
        ):
            output, _ = video_to_animation(
                Path(source.name), 0, None, 12, 0.5, MediaOptions(auto_compress=False), "GIF", 8
            )
        size, count, milliseconds, durations = facts(output)
        self.assertEqual(size, (80, 45))
        self.assertEqual(count, 36)
        self.assertEqual(milliseconds, 2970)
        self.assertEqual(set(durations), {80, 90})
        self.assertGreater(reader.indices[-1], 80)
        self.assertTrue(reader.closed)

    def test_frame_cap_covers_selected_duration(self):
        reader = FakeReader()
        with (
            tempfile.NamedTemporaryFile() as source,
            patch.object(ffmpeg_ops, "available", return_value=False),
            patch.object(media_ops.imageio, "get_reader", return_value=reader),
        ):
            output, _ = video_to_animation(
                Path(source.name), 0.5, 2.5, 12, 0.5, MediaOptions(max_frames=4), "APNG", 8
            )
        _, count, milliseconds, _ = facts(output)
        self.assertEqual(count, 4)
        self.assertEqual(milliseconds, 2000)
        self.assertGreater(reader.indices[-1], 55)

    def test_reader_closed_on_failure(self):
        reader = FakeReader()
        with (
            tempfile.NamedTemporaryFile() as source,
            patch.object(ffmpeg_ops, "available", return_value=False),
            patch.object(media_ops.imageio, "get_reader", return_value=reader),
            patch.object(reader, "get_data", side_effect=OSError("bad frame")),
            self.assertRaises(MediaOperationError),
        ):
            video_to_animation(Path(source.name), 0, None, 12, 0.5, MediaOptions(), "WEBP", 8)
        self.assertTrue(reader.closed)

    def test_webp_note_reads_actual_frame_durations(self):
        reader = FakeReader()
        with (
            tempfile.NamedTemporaryFile() as source,
            patch.object(ffmpeg_ops, "available", return_value=False),
            patch.object(media_ops.imageio, "get_reader", return_value=reader),
        ):
            output, note = video_to_animation(
                Path(source.name), 0, None, 12, 0.5, MediaOptions(max_frames=5), "WEBP", 8
            )
        self.assertAlmostEqual(facts(output)[2], 2970, delta=1)
        self.assertIn("2.97 秒", note)

    def test_pixel_budget_applied_before_collecting_frames(self):
        reader = FakeReader()
        captured = []
        original_encode = encode_animation

        def capture(frames, *args):
            captured.append(sum(frame.width * frame.height for frame in frames))
            return original_encode(frames, *args)

        with (
            tempfile.NamedTemporaryFile() as source,
            patch.object(ffmpeg_ops, "available", return_value=False),
            patch.object(media_ops.imageio, "get_reader", return_value=reader),
            patch.object(reader, "get_data", return_value=np.zeros((900, 1200, 3), dtype=np.uint8)),
            patch.object(media_ops, "encode_animation", side_effect=capture),
        ):
            video_to_animation(
                Path(source.name), 0, None, 12, 1.0, MediaOptions(max_pixel_budget_mpx=1), "GIF", 8
            )
        self.assertLessEqual(captured[0], 1_000_000)


@unittest.skipUnless(ffmpeg_ops.available(), "FFmpeg is not installed")
class NativeVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.source = Path(cls.directory.name) / "video.mp4"
        ffmpeg_ops.run_ffmpeg(
            [
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=30000/1001",
                "-t",
                "2.97",
                "-c:v",
                "libx264",
                "-threads",
                "1",
                "-pix_fmt",
                "yuv420p",
                str(cls.source),
            ]
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def convert(self, **kwargs):
        args = {
            "source": self.source,
            "start_seconds": 0,
            "end_seconds": None,
            "fps": 12,
            "scale": 0.5,
            "options": MediaOptions(auto_compress=False),
            "output_format": "GIF",
            "max_duration_seconds": 8,
        }
        args.update(kwargs)
        return video_to_animation(**args)

    def test_real_duration_and_scale(self):
        output, note = self.convert()
        size, count, milliseconds, durations = facts(output)
        self.assertEqual(size, (80, 45))
        self.assertEqual(count, 36)
        self.assertAlmostEqual(milliseconds, 3000, delta=20)
        self.assertEqual(set(durations), {80, 90})
        self.assertIn("自动压缩已关闭", note)
        self.assertIn("80×45", note)
        with Image.open(io.BytesIO(output)) as im:
            self.assertEqual(im.info["loop"], 0)

    def test_frame_cap_preserves_duration(self):
        output, _ = self.convert(options=MediaOptions(max_frames=4, auto_compress=False))
        _, count, milliseconds, _ = facts(output)
        self.assertEqual(count, 4)
        self.assertAlmostEqual(milliseconds, 3000, delta=60)

    def test_clip_and_fps(self):
        output, _ = self.convert(start_seconds=0.5, end_seconds=2.5, fps=15)
        _, count, milliseconds, _ = facts(output)
        self.assertEqual(count, 30)
        self.assertAlmostEqual(milliseconds, 2000, delta=20)

    def test_max_side_and_color_mode(self):
        output, _ = self.convert(scale=1.0, options=MediaOptions(max_side=64), dither="sierra2_4a")
        self.assertEqual(facts(output)[0], (64, 36))

    def test_very_short_clip_keeps_one_frame(self):
        output, _ = self.convert(end_seconds=0.01)
        self.assertEqual(facts(output)[1], 1)

    def test_disable_compression_hard_limit(self):
        with self.assertRaisesRegex(MediaOperationError, "自动压缩已关闭"):
            self.convert(options=MediaOptions(auto_compress=False, max_output_bytes=50))

    def test_unmet_soft_target_is_explained(self):
        output, note = self.convert(
            options=MediaOptions(
                compression_target_bytes=50, compression_min_scale=1, compression_min_colors=256
            )
        )
        self.assertEqual(facts(output)[0], (80, 45))
        self.assertIn("未达到目标体积", note)

    def test_invalid_arguments(self):
        for arg in (
            {"scale": float("nan")},
            {"fps": float("inf")},
            {"start_seconds": 4},
            {"end_seconds": 0},
            {"dither": "wrong"},
        ):
            with self.subTest(arg=arg), self.assertRaises(MediaOperationError):
                self.convert(**arg)

    def test_native_errors_do_not_silently_fallback(self):
        with (
            patch.object(
                ffmpeg_ops, "run_ffmpeg", side_effect=MediaOperationError("native failed")
            ),
            patch.object(media_ops.imageio, "get_reader") as fallback,
        ):
            with self.assertRaisesRegex(MediaOperationError, "native failed"):
                self.convert()
            fallback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
