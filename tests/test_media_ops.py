from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.media_ops import (
    MediaOperationError,
    MediaOptions,
    change_gif_speed,
    crop_animation,
    decompose_animation,
    inspect_animation,
    make_single_image_gif,
    multi_image_to_gif,
    reverse_animation,
    transform_image,
    trim_animation,
)


def image_bytes(color: tuple[int, int, int, int]) -> bytes:
    image = Image.new("RGBA", (32, 24), color)
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


class MediaOperationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=256, max_frames=20, max_output_bytes=1024 * 1024)

    def test_single_image_conversion_is_animated_gif(self) -> None:
        output, _ = make_single_image_gif(image_bytes((255, 0, 0, 255)), 250, 2, self.options)
        self.assertIn(output[:6], {b"GIF87a", b"GIF89a"})
        with Image.open(io.BytesIO(output)) as image:
            self.assertGreaterEqual(image.n_frames, 2)

    def test_speed_change_scales_each_frame_duration(self) -> None:
        frames = [
            Image.new("RGBA", (32, 24), (255, 0, 0, 255)),
            Image.new("RGBA", (32, 24), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 200],
            loop=0,
            disposal=2,
        )
        output, _ = change_gif_speed(source.getvalue(), 2, self.options)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.n_frames, 2)
            image.seek(0)
            self.assertEqual(image.info["duration"], 50)
            image.seek(1)
            self.assertEqual(image.info["duration"], 100)

    def test_speed_change_supports_twentyfold_slowdown(self) -> None:
        frames = [
            Image.new("RGBA", (32, 24), (255, 0, 0, 255)),
            Image.new("RGBA", (32, 24), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 200],
            loop=0,
            disposal=2,
        )

        output, _ = change_gif_speed(source.getvalue(), 0.05, self.options)
        with Image.open(io.BytesIO(output)) as image:
            image.seek(0)
            self.assertEqual(image.info["duration"], 2000)
            image.seek(1)
            self.assertEqual(image.info["duration"], 4000)

    def test_reverse_animation_reverses_frames_and_frame_durations(self) -> None:
        frames = [
            Image.new("RGBA", (16, 16), (255, 0, 0, 255)),
            Image.new("RGBA", (16, 16), (0, 255, 0, 255)),
            Image.new("RGBA", (16, 16), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[80, 120, 160],
            loop=0,
            disposal=2,
        )

        output, message = reverse_animation(source.getvalue(), self.options)
        self.assertIn("倒放", message)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.n_frames, 3)
            observed: list[tuple[int, int, int]] = []
            durations: list[int] = []
            for index in range(image.n_frames):
                image.seek(index)
                red, green, blue, _ = image.convert("RGBA").getpixel((0, 0))
                observed.append((red, green, blue))
                durations.append(image.info["duration"])
        self.assertEqual(observed, [(0, 0, 255), (0, 255, 0), (255, 0, 0)])
        self.assertEqual(durations, [160, 120, 80])
        with self.assertRaisesRegex(MediaOperationError, "这不是"):
            reverse_animation(image_bytes((255, 0, 0, 255)), self.options)

    def test_reverse_animation_preserves_transparent_pixels(self) -> None:
        frames = [Image.new("RGBA", (8, 8), (0, 0, 0, 0)) for _ in range(2)]
        frames[0].putpixel((2, 2), (255, 0, 0, 255))
        frames[1].putpixel((5, 2), (0, 0, 255, 255))
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 120],
            loop=0,
            disposal=2,
            transparency=0,
        )

        output, _ = reverse_animation(source.getvalue(), self.options)
        with Image.open(io.BytesIO(output)) as image:
            self.assertIsNotNone(image.info.get("transparency"))
            image.seek(0)
            first_frame = image.convert("RGBA")
            self.assertEqual(first_frame.getpixel((0, 0))[3], 0)
            self.assertEqual(first_frame.getpixel((5, 2)), (0, 0, 255, 255))

    def test_duplicate_inputs_keep_multi_image_gif_animated(self) -> None:
        source = image_bytes((0, 255, 0, 255))
        output, _ = multi_image_to_gif([source, source], 100, self.options)
        with Image.open(io.BytesIO(output)) as image:
            self.assertGreaterEqual(image.n_frames, 2)

    def test_decompose_returns_one_png_per_source_frame(self) -> None:
        frames = [
            Image.new("RGBA", (16, 16), (255, 0, 0, 255)),
            Image.new("RGBA", (16, 16), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 100],
            loop=0,
            disposal=2,
        )
        self.assertEqual(len(decompose_animation(source.getvalue(), self.options)), 2)

    def test_animation_crop_uses_one_anchor_box_and_preserves_timing(self) -> None:
        frames: list[Image.Image] = []
        for blue in (40, 180):
            frame = Image.new("RGBA", (6, 4))
            for y in range(frame.height):
                for x in range(frame.width):
                    frame.putpixel((x, y), (x * 30, y * 40, blue, 255))
            frames.append(frame)
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[80, 120],
            loop=0,
            disposal=2,
        )

        output, message = crop_animation(
            source.getvalue(),
            self.options,
            aspect_ratio=(1, 1),
            anchor="top_right",
        )
        self.assertIn("整体裁剪为 4×4", message)
        self.assertIn("比例 1:1，右上", message)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.size, (4, 4))
            self.assertEqual(image.n_frames, 2)
            image.seek(0)
            self.assertEqual(image.info["duration"], 80)
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (60, 0, 40, 255))
            image.seek(1)
            self.assertEqual(image.info["duration"], 120)
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (60, 0, 180, 255))

    def test_animation_crop_supports_size_and_margins_and_rejects_static_images(self) -> None:
        frames = [
            Image.new("RGBA", (6, 4), (255, 0, 0, 255)),
            Image.new("RGBA", (6, 4), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 100],
            loop=0,
            disposal=2,
        )

        sized, _ = crop_animation(
            source.getvalue(),
            self.options,
            target_size=(3, 2),
            anchor="bottom_left",
        )
        margined, _ = crop_animation(
            source.getvalue(),
            self.options,
            margins=(1, 1, 2, 1),
        )
        with Image.open(io.BytesIO(sized)) as image:
            self.assertEqual(image.size, (3, 2))
        with Image.open(io.BytesIO(margined)) as image:
            self.assertEqual(image.size, (3, 2))

        with self.assertRaisesRegex(MediaOperationError, "动图"):
            crop_animation(image_bytes((255, 0, 0, 255)), self.options, aspect_ratio=(1, 1))
        with self.assertRaisesRegex(MediaOperationError, "超出"):
            crop_animation(source.getvalue(), self.options, target_size=(7, 2))
        with self.assertRaisesRegex(MediaOperationError, "位置"):
            crop_animation(source.getvalue(), self.options, aspect_ratio=(1, 1), anchor="unknown")

    def test_animation_trim_removes_requested_frames_and_preserves_durations(self) -> None:
        frames = [
            Image.new("RGBA", (8, 8), (index * 40, 0, 0, 255))
            for index in range(5)
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[60, 80, 100, 120, 140],
            loop=0,
            disposal=2,
        )

        output, message = trim_animation(
            source.getvalue(),
            self.options,
            drop_first=1,
            drop_last=1,
        )
        self.assertIn("移除前 1 帧、移除后 1 帧", message)
        self.assertIn("保留 3/5 帧", message)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.n_frames, 3)
            for index, expected in enumerate(((40, 80), (80, 100), (120, 120))):
                image.seek(index)
                red, duration = expected
                self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (red, 0, 0, 255))
                self.assertEqual(image.info["duration"], duration)

        ranged, message = trim_animation(source.getvalue(), self.options, keep_range=(2, 4))
        self.assertIn("第 2 至 4 帧", message)
        with Image.open(io.BytesIO(ranged)) as image:
            self.assertEqual(image.n_frames, 3)
            image.seek(0)
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (40, 0, 0, 255))
            image.seek(2)
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (120, 0, 0, 255))

    def test_animation_trim_samples_only_after_the_kept_range(self) -> None:
        frames = [
            Image.new("RGBA", (8, 8), (index * 20, 0, 0, 255))
            for index in range(8)
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100] * len(frames),
            loop=0,
            disposal=2,
        )
        limited = MediaOptions(max_side=256, max_frames=3, max_output_bytes=1024 * 1024)

        output, message = trim_animation(source.getvalue(), limited, drop_first=2)
        self.assertIn("均匀采样为 3 帧", message)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.n_frames, 3)
            colors: list[int] = []
            for index in range(image.n_frames):
                image.seek(index)
                colors.append(image.convert("RGBA").getpixel((0, 0))[0])
            self.assertEqual(colors, [40, 80, 140])

        with self.assertRaisesRegex(MediaOperationError, "至少需要保留 2 帧"):
            trim_animation(source.getvalue(), self.options, drop_first=7)
        with self.assertRaisesRegex(MediaOperationError, "结束帧"):
            trim_animation(source.getvalue(), self.options, keep_range=(2, 9))

    def test_animation_info_reports_frame_metadata(self) -> None:
        frames = [
            Image.new("RGBA", (12, 8), (255, 0, 0, 255)),
            Image.new("RGBA", (12, 8), (0, 255, 0, 255)),
            Image.new("RGBA", (12, 8), (0, 0, 255, 255)),
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100, 200, 300],
            loop=0,
            disposal=2,
        )

        info = inspect_animation(source.getvalue())
        self.assertIn("格式：GIF", info)
        self.assertIn("尺寸：12×8 px", info)
        self.assertIn("帧数：3", info)
        self.assertIn("循环：无限循环", info)
        self.assertIn("总时长：600 ms", info)
        self.assertIn("平均帧率：5.00 FPS", info)
        static_info = inspect_animation(image_bytes((255, 0, 0, 255)))
        self.assertIn("动画：否", static_info)
        self.assertIn("帧数：1", static_info)

    def test_static_transforms_preserve_alpha_and_odd_sized_symmetry(self) -> None:
        source_image = Image.new("RGBA", (5, 1))
        for x, red in enumerate((10, 20, 30, 40, 50)):
            source_image.putpixel((x, 0), (red, 20, 30, 80))
        source = io.BytesIO()
        source_image.save(source, format="PNG")

        inverted, _ = transform_image(source.getvalue(), "invert", self.options)
        with Image.open(io.BytesIO(inverted)) as image:
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (245, 235, 225, 80))

        flipped, _ = transform_image(source.getvalue(), "flip_horizontal", self.options)
        with Image.open(io.BytesIO(flipped)) as image:
            self.assertEqual(image.convert("RGBA").getpixel((0, 0)), (50, 20, 30, 80))

        mirrored_left, _ = transform_image(source.getvalue(), "mirror_left", self.options)
        with Image.open(io.BytesIO(mirrored_left)) as image:
            self.assertEqual(
                [image.convert("RGBA").getpixel((x, 0))[0] for x in range(5)],
                [10, 20, 30, 20, 10],
            )

        mirrored_right, _ = transform_image(source.getvalue(), "mirror_right", self.options)
        with Image.open(io.BytesIO(mirrored_right)) as image:
            self.assertEqual(
                [image.convert("RGBA").getpixel((x, 0))[0] for x in range(5)],
                [50, 40, 30, 40, 50],
            )

        vertical = Image.new("RGBA", (1, 5))
        for y, red in enumerate((10, 20, 30, 40, 50)):
            vertical.putpixel((0, y), (red, 20, 30, 80))
        vertical_source = io.BytesIO()
        vertical.save(vertical_source, format="PNG")
        mirrored_top, _ = transform_image(vertical_source.getvalue(), "mirror_top", self.options)
        with Image.open(io.BytesIO(mirrored_top)) as image:
            self.assertEqual(
                [image.convert("RGBA").getpixel((0, y))[0] for y in range(5)],
                [10, 20, 30, 20, 10],
            )
        mirrored_bottom, _ = transform_image(vertical_source.getvalue(), "mirror_bottom", self.options)
        with Image.open(io.BytesIO(mirrored_bottom)) as image:
            self.assertEqual(
                [image.convert("RGBA").getpixel((0, y))[0] for y in range(5)],
                [50, 40, 30, 40, 50],
            )

    def test_rotate_and_transform_animated_images(self) -> None:
        static = Image.new("RGBA", (3, 2), (12, 34, 56, 255))
        static_source = io.BytesIO()
        static.save(static_source, format="PNG")
        rotated, _ = transform_image(static_source.getvalue(), "rotate_clockwise", self.options)
        with Image.open(io.BytesIO(rotated)) as image:
            self.assertEqual(image.size, (2, 3))
        rotated_back, _ = transform_image(static_source.getvalue(), "rotate_counterclockwise", self.options)
        with Image.open(io.BytesIO(rotated_back)) as image:
            self.assertEqual(image.size, (2, 3))

        frames = [
            Image.new("RGBA", (3, 2), (255, 0, 0, 255)),
            Image.new("RGBA", (3, 2), (0, 0, 255, 255)),
        ]
        animated_source = io.BytesIO()
        frames[0].save(
            animated_source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[80, 120],
            loop=0,
            disposal=2,
        )
        transformed, _ = transform_image(animated_source.getvalue(), "flip_vertical", self.options)
        with Image.open(io.BytesIO(transformed)) as image:
            self.assertEqual(image.n_frames, 2)
            image.seek(0)
            self.assertEqual(image.info["duration"], 80)
            image.seek(1)
            self.assertEqual(image.info["duration"], 120)

    def test_frame_drop_mode_can_exceed_minimum_frame_interval_limit(self) -> None:
        frames = [
            Image.new("RGBA", (8, 8), (index * 20, 0, 255 - index * 20, 255))
            for index in range(8)
        ]
        source = io.BytesIO()
        frames[0].save(
            source,
            format="GIF",
            save_all=True,
            append_images=frames[1:],
            duration=[100] * len(frames),
            loop=0,
            disposal=2,
        )

        output, message = change_gif_speed(source.getvalue(), 10, self.options, allow_frame_drop=True)
        self.assertIn("丢弃", message)
        with Image.open(io.BytesIO(output)) as image:
            self.assertEqual(image.n_frames, 4)
            self.assertEqual(image.info["duration"], 20)


if __name__ == "__main__":
    unittest.main()
