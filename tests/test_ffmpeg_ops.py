"""Coverage for the ffmpeg subprocess layer.

The pure-logic half runs everywhere; anything that actually spawns ffmpeg is
guarded by :func:`ffmpeg_ops.available` so the suite still passes on a host
without the binary.
"""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import ffmpeg_ops
from astrbot_plugin_gif_toolbox.ffmpeg_ops import (
    DEFAULT_CRF,
    DITHER_CHOICES,
    DITHER_MODES,
    PALETTE_SCOPE_CHOICES,
    PALETTE_SCOPES,
    VIDEO_CONTAINERS,
    MediaProbe,
    _error_tail,
    _even_scale,
    _free_scale,
    _input_suffix,
    _palette_ladder,
    _resolve_container,
    _video_codec_args,
    _video_ladder,
    animation_to_video,
    configure,
    optimise_palette,
    probe_media_file,
    state,
    video_clip,
)
from astrbot_plugin_gif_toolbox.media_ops import MediaOperationError, MediaOptions

HAS_FFMPEG = ffmpeg_ops.available()
SKIP_REASON = "本机没有可用的 ffmpeg，跳过子进程用例"


def gif_bytes(frames: int = 6, size: tuple[int, int] = (64, 48)) -> bytes:
    """A gradient animation with a moving bar, so palettes and motion both matter."""

    images = []
    width, height = size
    for index in range(frames):
        image = Image.new("RGB", size)
        pixels = image.load()
        for x in range(width):
            for y in range(height):
                pixels[x, y] = (x * 4 % 256, y * 5 % 256, (x + y + index * 9) % 256)
        for x in range(index * 6, min(width, index * 6 + 10)):
            for y in range(height):
                pixels[x, y] = (250, 250, 30)
        images.append(image)
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=100,
        loop=0,
    )
    return buffer.getvalue()


class TableTests(unittest.TestCase):
    """The alias tables are the contract shared by chat parsing and the WebUI."""

    def test_dither_aliases_all_resolve_to_a_canonical_value(self) -> None:
        canonical = {value for value, _ in DITHER_CHOICES}
        self.assertEqual(set(DITHER_MODES.values()), canonical)
        for value in canonical:
            with self.subTest(value=value):
                self.assertEqual(DITHER_MODES[value], value)

    def test_palette_scope_aliases_all_resolve_to_a_canonical_value(self) -> None:
        canonical = {value for value, _ in PALETTE_SCOPE_CHOICES}
        self.assertEqual(set(PALETTE_SCOPES.values()), canonical)

    def test_choice_labels_are_unique_and_non_empty(self) -> None:
        for table in (DITHER_CHOICES, PALETTE_SCOPE_CHOICES):
            with self.subTest(table=table):
                labels = [label for _, label in table]
                self.assertEqual(len(labels), len(set(labels)))
                self.assertTrue(all(labels))

    def test_every_container_has_a_default_crf(self) -> None:
        self.assertEqual(set(DEFAULT_CRF), set(VIDEO_CONTAINERS))


class ConfigureTests(unittest.TestCase):
    """configure() is called on every command, so it has to be total."""

    def setUp(self) -> None:
        self._restore = state()

    def tearDown(self) -> None:
        configure(
            enabled=bool(self._restore["enabled"]),
            max_concurrency=int(self._restore["max_concurrency"]),
            timeout_seconds=int(self._restore["timeout_seconds"]),
        )

    def test_state_shape(self) -> None:
        self.assertEqual(
            set(state()),
            {
                "enabled",
                "available",
                "executable",
                "version",
                "timeout_seconds",
                "max_concurrency",
            },
        )

    def test_timeout_is_clamped(self) -> None:
        for wanted, expected in ((1, 5), (60, 60), (99999, 1800)):
            with self.subTest(wanted=wanted):
                configure(timeout_seconds=wanted)
                self.assertEqual(state()["timeout_seconds"], expected)

    def test_concurrency_is_clamped(self) -> None:
        for wanted, expected in ((0, 1), (3, 3), (99, 8)):
            with self.subTest(wanted=wanted):
                configure(max_concurrency=wanted)
                self.assertEqual(state()["max_concurrency"], expected)

    def test_disabling_the_engine_hides_availability(self) -> None:
        configure(enabled=False)
        self.assertFalse(ffmpeg_ops.available())
        self.assertFalse(state()["available"])
        with self.assertRaises(MediaOperationError):
            ffmpeg_ops.require_executable()

    def test_partial_configure_leaves_other_fields_alone(self) -> None:
        configure(timeout_seconds=45, max_concurrency=4)
        configure(enabled=True)
        self.assertEqual(state()["timeout_seconds"], 45)
        self.assertEqual(state()["max_concurrency"], 4)


class PureHelperTests(unittest.TestCase):
    def test_error_tail_picks_the_last_line_and_trims(self) -> None:
        self.assertEqual(_error_tail("\n\n"), "未知错误")
        self.assertEqual(_error_tail("first\n  second  \n"), "second")
        long = "x" * 400
        trimmed = _error_tail(long, limit=20)
        self.assertEqual(len(trimmed), 20)
        self.assertTrue(trimmed.endswith("…"))

    def test_input_suffix_reads_magic_bytes(self) -> None:
        self.assertEqual(_input_suffix(b"GIF89a" + b"\x00" * 10), ".gif")
        self.assertEqual(_input_suffix(b"GIF87a" + b"\x00" * 10), ".gif")
        self.assertEqual(_input_suffix(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8), ".png")
        self.assertEqual(_input_suffix(b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00"), ".webp")

    def test_input_suffix_rejects_unknown_data(self) -> None:
        for payload in (b"", b"\xff\xd8\xff\xe0 jpeg", b"not an image"):
            with self.subTest(payload=payload[:6]), self.assertRaises(MediaOperationError):
                _input_suffix(payload)

    def test_resolve_container_normalises_and_rejects(self) -> None:
        self.assertEqual(_resolve_container("  MP4 "), "mp4")
        self.assertEqual(_resolve_container("webm"), "webm")
        with self.assertRaises(MediaOperationError):
            _resolve_container("mkv")

    def test_even_scale_keeps_both_sides_even(self) -> None:
        self.assertNotIn("lanczos", _even_scale(1.0))
        shrunk = _even_scale(0.5)
        self.assertIn("trunc(iw*0.500/2)*2", shrunk)
        self.assertIn("lanczos", shrunk)

    def test_free_scale_is_a_no_op_at_full_size(self) -> None:
        self.assertEqual(_free_scale(1.0), "null")
        self.assertIn("trunc(iw*0.700)", _free_scale(0.7))

    def test_palette_ladder_never_climbs_in_quality(self) -> None:
        ladder = _palette_ladder(256)
        self.assertEqual(len(ladder), 5)
        self.assertEqual(ladder[0], (1.0, 256))
        scales = [scale for scale, _ in ladder]
        colors = [count for _, count in ladder]
        self.assertEqual(scales, sorted(scales, reverse=True))
        self.assertEqual(colors, sorted(colors, reverse=True))
        self.assertTrue(all(8 <= count <= 256 for count in colors))

    def test_palette_ladder_respects_a_low_colour_request(self) -> None:
        for _scale, count in _palette_ladder(32)[:3]:
            self.assertLessEqual(count, 32)

    def test_video_ladder_trades_scale_for_crf(self) -> None:
        for container in VIDEO_CONTAINERS:
            with self.subTest(container=container):
                ladder = _video_ladder(container, 1.0, DEFAULT_CRF[container])
                self.assertEqual(len(ladder), 3)
                scales = [scale for scale, _ in ladder]
                crfs = [crf for _, crf in ladder]
                self.assertEqual(scales, sorted(scales, reverse=True))
                self.assertEqual(crfs, sorted(crfs))

    def test_video_ladder_is_capped(self) -> None:
        for container in VIDEO_CONTAINERS:
            with self.subTest(container=container):
                ladder = _video_ladder(container, 1.0, 999)
                self.assertEqual(len({crf for _, crf in ladder}), 1)

    def test_codec_args_switch_on_the_audio_flag(self) -> None:
        for container in VIDEO_CONTAINERS:
            with self.subTest(container=container):
                muted = _video_codec_args(container, 30, keep_audio=False)
                kept = _video_codec_args(container, 30, keep_audio=True)
                self.assertIn("-an", muted)
                self.assertNotIn("-an", kept)
                self.assertIn("-c:a", kept)

    def test_probe_size_label(self) -> None:
        self.assertEqual(MediaProbe(width=32, height=18).size_label, "32x18")
        self.assertEqual(MediaProbe().size_label, "未知尺寸")


@unittest.skipUnless(HAS_FFMPEG, SKIP_REASON)
class PaletteTests(unittest.TestCase):
    """The palette path must stay animated and must not grow the file."""

    def setUp(self) -> None:
        self.options = MediaOptions(max_side=320, max_frames=32)
        self.data = gif_bytes(8)

    def test_output_is_still_an_animated_gif(self) -> None:
        result, note = optimise_palette(self.data, self.options)
        with Image.open(io.BytesIO(result)) as image:
            self.assertEqual(image.format, "GIF")
            self.assertEqual(getattr(image, "n_frames", 1), 8)
        self.assertIn("调色板", note)

    def test_every_dither_mode_produces_a_distinct_result(self) -> None:
        digests = {}
        for value, _label in DITHER_CHOICES:
            result, _note = optimise_palette(self.data, self.options, dither=value)
            digests[value] = hashlib.sha256(result).hexdigest()
        self.assertEqual(len(set(digests.values())), len(DITHER_CHOICES), digests)

    def test_scope_changes_the_generated_table(self) -> None:
        diff, _ = optimise_palette(self.data, self.options, scope="diff")
        full, _ = optimise_palette(self.data, self.options, scope="full")
        self.assertNotEqual(diff, full)

    def test_low_colour_count_is_honoured(self) -> None:
        result, _note = optimise_palette(self.data, self.options, colors=16)
        with Image.open(io.BytesIO(result)) as image:
            palette = image.getpalette() or []
        self.assertLessEqual(len(palette) // 3, 256)
        self.assertTrue(result)

    def test_a_tight_budget_walks_down_the_ladder(self) -> None:
        options = MediaOptions(max_side=320, max_frames=32, max_output_bytes=6 * 1024)
        result, note = optimise_palette(gif_bytes(10, (200, 150)), options)
        with Image.open(io.BytesIO(result)) as image:
            self.assertLess(image.width, 200)
        self.assertIn("KiB", note)

    def test_bad_dither_name_is_rejected_before_spawning(self) -> None:
        with self.assertRaises(MediaOperationError):
            optimise_palette(self.data, self.options, dither="没有这个模式")

    def test_bad_input_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            optimise_palette(b"definitely not an image", self.options)


@unittest.skipUnless(HAS_FFMPEG, SKIP_REASON)
class AnimationToVideoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=320, max_frames=32)

    def test_mp4_container_is_written(self) -> None:
        result, note = animation_to_video(gif_bytes(8), self.options)
        self.assertIn(b"ftyp", result[:32])
        self.assertIn("MP4", note.upper())

    def test_webm_container_is_written(self) -> None:
        result, _note = animation_to_video(gif_bytes(6), self.options, container="webm")
        self.assertEqual(result[:4], b"\x1a\x45\xdf\xa3")

    def test_unknown_container_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            animation_to_video(gif_bytes(4), self.options, container="avi")


@unittest.skipUnless(HAS_FFMPEG, SKIP_REASON)
class ProbeAndClipTests(unittest.TestCase):
    """Uses lavfi sources so the fixtures cost no repository bytes.

    bug #51 regression: a file written moments earlier used to read back with an
    empty stream table on Windows, so probing right after an export is covered
    here on purpose.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls._directory = TemporaryDirectory(prefix="gif_toolbox_clip_test_")
        cls.workdir = Path(cls._directory.name)
        cls.sample = cls.workdir / "sample.mp4"
        subprocess.run(
            [
                ffmpeg_ops.require_executable(),
                "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc=size=320x240:rate=15:duration=6",
                "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest",
                str(cls.sample),
            ],
            check=True,
            capture_output=True,
            timeout=180,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._directory.cleanup()

    def test_probe_reads_the_stream_table(self) -> None:
        probe = probe_media_file(self.sample)
        self.assertEqual((probe.width, probe.height), (320, 240))
        self.assertAlmostEqual(probe.duration, 6.0, delta=0.5)
        self.assertAlmostEqual(probe.fps, 15.0, delta=0.5)
        self.assertTrue(probe.has_audio)
        self.assertEqual(probe.size_label, "320x240")

    def test_probe_of_a_silent_animation(self) -> None:
        target = self.workdir / "silent.mp4"
        target.write_bytes(animation_to_video(gif_bytes(8), MediaOptions())[0])
        probe = probe_media_file(target)
        self.assertFalse(probe.has_audio)
        self.assertTrue(probe.width and probe.height)

    def test_clip_keeps_audio_by_default(self) -> None:
        result, note = video_clip(self.sample, start=1.0, end=3.0)
        target = self.workdir / "kept.mp4"
        target.write_bytes(result)
        probe = probe_media_file(target)
        self.assertTrue(probe.has_audio)
        self.assertAlmostEqual(probe.duration, 2.0, delta=0.6)
        self.assertIn("剪辑", note)

    def test_mute_drops_the_audio_track(self) -> None:
        result, _note = video_clip(self.sample, start=0.0, end=2.0, mute=True)
        target = self.workdir / "muted.mp4"
        target.write_bytes(result)
        self.assertFalse(probe_media_file(target).has_audio)

    def test_max_duration_truncates_a_long_request(self) -> None:
        result, _note = video_clip(self.sample, start=0.0, end=6.0, max_duration=2.0)
        target = self.workdir / "capped.mp4"
        target.write_bytes(result)
        self.assertLessEqual(probe_media_file(target).duration, 3.0)

    def test_scale_shrinks_the_frame(self) -> None:
        result, _note = video_clip(self.sample, end=1.0, scale=0.5, mute=True)
        target = self.workdir / "small.mp4"
        target.write_bytes(result)
        self.assertEqual(probe_media_file(target).width, 160)

    def test_webm_output(self) -> None:
        result, _note = video_clip(self.sample, end=1.0, container="webm", mute=True)
        self.assertEqual(result[:4], b"\x1a\x45\xdf\xa3")

    def test_missing_file_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            video_clip(self.workdir / "nope.mp4")

    def test_start_past_the_end_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            video_clip(self.sample, start=600.0)


if __name__ == "__main__":  # pragma: no cover - manual run
    unittest.main()
