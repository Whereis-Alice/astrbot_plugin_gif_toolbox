"""Coverage for the frame-effect registry and the animation utilities."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from random import Random as _Random

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.media_effects import (
    FRAME_EFFECTS,
    animation_to_sprite_sheet,
    apply_frame_effect,
    boomerang,
    collage_images,
    convert_format,
    drop_frames,
    effect_keys,
    encode_static,
    interpolate_frames,
    resolve_scale_target,
    retime_animation,
    select_frames,
    set_loop_count,
    shrink_animation,
)
from astrbot_plugin_gif_toolbox.media_ops import MediaOperationError, MediaOptions

EXPECTED_EFFECTS = 29

#: Extra parameters for effects that cannot run on their defaults alone.
EFFECT_PARAMS: dict[str, dict[str, object]] = {
    "scale": {"ratio": 0.5},
    "caption": {"text": "测试字幕"},
    "watermark": {"text": "watermark"},
    "rotate": {"angle": 33},
}


def png_bytes(size: tuple[int, int] = (48, 36)) -> bytes:
    image = Image.new("RGBA", size)
    pixels = image.load()
    width, height = size
    for x in range(width):
        for y in range(height):
            pixels[x, y] = (x * 5 % 256, y * 7 % 256, (x + y) * 3 % 256, 255)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def gif_bytes(frames: int = 4, size: tuple[int, int] = (48, 36), duration: int = 100) -> bytes:
    images = []
    for index in range(frames):
        image = Image.new("RGB", size, (20 + index * 40, 90, 200 - index * 30))
        for x in range(index * 4, min(size[0], index * 4 + 8)):
            for y in range(size[1]):
                image.putpixel((x, y), (250, 250, 40))
        images.append(image)
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=duration,
        loop=0,
    )
    return buffer.getvalue()


def noise_gif(frames: int = 12, size: tuple[int, int] = (320, 240)) -> bytes:
    """Build an intentionally incompressible animation so size limits actually bite."""

    random = _Random(1234)
    images = []
    for _ in range(frames):
        payload = bytes(random.getrandbits(8) for _ in range(size[0] * size[1] * 3))
        images.append(Image.frombytes("RGB", size, payload))
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=80,
        loop=0,
    )
    return buffer.getvalue()


def open_bytes(data: bytes) -> Image.Image:
    return Image.open(io.BytesIO(data))


def frame_count(data: bytes) -> int:
    with open_bytes(data) as image:
        return getattr(image, "n_frames", 1)


def durations(data: bytes) -> list[int]:
    values: list[int] = []
    with open_bytes(data) as image:
        for index in range(getattr(image, "n_frames", 1)):
            image.seek(index)
            values.append(int(image.info.get("duration", 0)))
    return values


class RegistryTests(unittest.TestCase):
    def test_registry_size_and_keys(self) -> None:
        self.assertEqual(len(FRAME_EFFECTS), EXPECTED_EFFECTS)
        self.assertEqual(set(effect_keys()), set(FRAME_EFFECTS))

    def test_every_spec_is_well_formed(self) -> None:
        for key, spec in FRAME_EFFECTS.items():
            with self.subTest(effect=key):
                self.assertEqual(spec.key, key)
                self.assertTrue(spec.label)
                self.assertTrue(callable(spec.transform))
                self.assertIn(spec.static_format, ("PNG", "JPEG", "WEBP"))

    def test_encode_static_formats(self) -> None:
        with open_bytes(png_bytes()) as image:
            png = encode_static(image, "PNG")
            jpeg = encode_static(image.convert("RGB"), "JPEG")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))


class EffectSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=160, max_frames=8)

    def test_every_effect_handles_a_static_image(self) -> None:
        source = png_bytes()
        for key in sorted(FRAME_EFFECTS):
            with self.subTest(effect=key):
                data, message = apply_frame_effect(
                    source, key, dict(EFFECT_PARAMS.get(key, {})), self.options
                )
                self.assertTrue(data)
                self.assertTrue(message)
                with open_bytes(data) as image:
                    self.assertGreater(image.width, 0)

    def test_every_effect_handles_an_animation(self) -> None:
        source = gif_bytes(3)
        for key in sorted(FRAME_EFFECTS):
            with self.subTest(effect=key):
                data, _message = apply_frame_effect(
                    source, key, dict(EFFECT_PARAMS.get(key, {})), self.options
                )
                with open_bytes(data) as image:
                    self.assertEqual(image.format, "GIF")
                    self.assertGreaterEqual(getattr(image, "n_frames", 1), 1)

    def test_unknown_effect_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            apply_frame_effect(png_bytes(), "no_such_effect", {}, self.options)

    def test_geometry_effects_change_orientation(self) -> None:
        source = png_bytes((60, 30))
        for key in ("rotate_cw", "rotate_ccw"):
            with self.subTest(effect=key):
                data, _message = apply_frame_effect(source, key, {}, self.options)
                with open_bytes(data) as image:
                    self.assertEqual((image.width, image.height), (30, 60))

    def test_mirror_effects_are_symmetric(self) -> None:
        data, _message = apply_frame_effect(png_bytes((60, 30)), "mirror_left", {}, self.options)
        with open_bytes(data) as image:
            rgb = image.convert("RGB")
            width = rgb.width
            for y in (0, rgb.height // 2):
                self.assertEqual(rgb.getpixel((0, y)), rgb.getpixel((width - 1, y)))

    def test_scale_respects_ratio(self) -> None:
        data, _message = apply_frame_effect(png_bytes((80, 40)), "scale", {"ratio": 0.5}, self.options)
        with open_bytes(data) as image:
            self.assertEqual((image.width, image.height), (40, 20))

    def test_border_grows_the_canvas(self) -> None:
        data, _message = apply_frame_effect(
            png_bytes((40, 40)), "border", {"width": 6, "color": "#ff0000ff"}, self.options
        )
        with open_bytes(data) as image:
            self.assertEqual((image.width, image.height), (52, 52))

    def test_invert_flips_pixels(self) -> None:
        source = png_bytes((16, 16))
        data, _message = apply_frame_effect(source, "invert", {}, self.options)
        with open_bytes(source) as before, open_bytes(data) as after:
            first = before.convert("RGB").getpixel((3, 3))
            second = after.convert("RGB").getpixel((3, 3))
        self.assertEqual([255 - value for value in first], list(second))

    def test_dewhite_produces_transparency(self) -> None:
        white = Image.new("RGB", (24, 24), (255, 255, 255))
        white.paste((10, 20, 30), (4, 4, 12, 12))
        buffer = io.BytesIO()
        white.save(buffer, format="PNG")
        data, _message = apply_frame_effect(buffer.getvalue(), "dewhite", {}, self.options)
        with open_bytes(data) as image:
            self.assertEqual(image.convert("RGBA").getpixel((0, 0))[3], 0)

    def test_output_format_override(self) -> None:
        data, _message = apply_frame_effect(
            gif_bytes(3), "grayscale", {}, self.options, output_format="WEBP"
        )
        with open_bytes(data) as image:
            self.assertEqual(image.format, "WEBP")


class ScaleTargetTests(unittest.TestCase):
    def test_ratio(self) -> None:
        self.assertEqual(
            resolve_scale_target((100, 50), ratio=0.5, width=None, height=None, max_side=1280),
            (50, 25),
        )

    def test_single_edge_keeps_aspect(self) -> None:
        self.assertEqual(
            resolve_scale_target((100, 50), ratio=None, width=200, height=None, max_side=1280),
            (200, 100),
        )

    def test_max_side_clamps(self) -> None:
        width, height = resolve_scale_target(
            (100, 50), ratio=10.0, width=None, height=None, max_side=200
        )
        self.assertLessEqual(max(width, height), 200)

    def test_no_target_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            resolve_scale_target((100, 50), ratio=None, width=None, height=None, max_side=1280)


class AnimationUtilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=160, max_frames=64)

    def test_boomerang_extends_the_loop(self) -> None:
        data, _message = boomerang(gif_bytes(4), self.options)
        self.assertEqual(frame_count(data), 6)

    def test_drop_frames_keeps_total_duration(self) -> None:
        data, _message = drop_frames(gif_bytes(8, duration=100), self.options, 2)
        self.assertEqual(frame_count(data), 4)
        self.assertEqual(sum(durations(data)), 800)

    def test_drop_frames_can_speed_up(self) -> None:
        data, _message = drop_frames(gif_bytes(8, duration=100), self.options, 2, keep_duration=False)
        self.assertEqual(sum(durations(data)), 400)

    def test_interpolate_frames_multiplies(self) -> None:
        # in-betweens are inserted between consecutive pairs: (n - 1) * factor + 1
        data, _message = interpolate_frames(gif_bytes(3, duration=120), self.options, 2)
        self.assertEqual(frame_count(data), 5)
        self.assertEqual(sum(durations(data)), 360)

    def test_interpolate_clamps_the_factor(self) -> None:
        low = interpolate_frames(gif_bytes(3), self.options, 1)[0]
        high = interpolate_frames(gif_bytes(3), self.options, 99)[0]
        self.assertEqual(frame_count(low), 5)
        self.assertEqual(frame_count(high), 9)

    def test_interpolate_rejects_static_images(self) -> None:
        with self.assertRaises(MediaOperationError):
            interpolate_frames(png_bytes(), self.options, 2)

    def test_interpolate_respects_the_frame_ceiling(self) -> None:
        with self.assertRaises(MediaOperationError):
            interpolate_frames(gif_bytes(8), MediaOptions(max_side=160, max_frames=10), 4)

    def test_set_loop_count(self) -> None:
        data, _message = set_loop_count(gif_bytes(3), self.options, 3)
        with open_bytes(data) as image:
            self.assertEqual(int(image.info.get("loop", 0)), 3)

    def test_select_frames_uses_zero_based_indices(self) -> None:
        data, _message = select_frames(gif_bytes(6), self.options, [0, 2, 4])
        self.assertEqual(frame_count(data), 3)

    def test_select_frames_rejects_empty(self) -> None:
        with self.assertRaises(MediaOperationError):
            select_frames(gif_bytes(4), self.options, [])

    def test_retime_animation(self) -> None:
        data, _message = retime_animation(gif_bytes(3), self.options, [40, 40, 40])
        self.assertEqual(durations(data), [40, 40, 40])

    def test_shrink_animation_gets_smaller(self) -> None:
        """Regression: shrinking used to be able to grow the file."""

        source = noise_gif(24, size=(400, 300))
        self.assertGreater(len(source), 64 * 1024)
        options = MediaOptions(max_side=480, max_frames=64)
        data, message = shrink_animation(source, options, 64 * 1024)
        self.assertLess(len(data), len(source))
        self.assertTrue(message)

    def test_shrink_animation_keeps_small_files_untouched(self) -> None:
        source = gif_bytes(4)
        data, message = shrink_animation(source, self.options, 1)
        self.assertEqual(data, source)
        self.assertIn("无需瘦身", message)

    def test_convert_format_between_containers(self) -> None:
        for output in ("WEBP", "APNG"):
            with self.subTest(output=output):
                data, _message = convert_format(gif_bytes(3), self.options, output)
                with open_bytes(data) as image:
                    self.assertEqual(image.format, "WEBP" if output == "WEBP" else "PNG")

    def test_convert_animation_to_static(self) -> None:
        data, _message = convert_format(gif_bytes(3), self.options, "PNG")
        with open_bytes(data) as image:
            self.assertEqual(image.format, "PNG")

    def test_sprite_sheet_export(self) -> None:
        data, message = animation_to_sprite_sheet(gif_bytes(6, size=(40, 30)), self.options, columns=3)
        self.assertTrue(message)
        with open_bytes(data) as image:
            self.assertEqual(image.width % 3, 0)
            self.assertGreaterEqual(image.height, 2)

    def test_sprite_sheet_rejects_static_images(self) -> None:
        with self.assertRaises(MediaOperationError):
            animation_to_sprite_sheet(png_bytes(), self.options)


class CollageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.options = MediaOptions(max_side=400)

    def test_grid_layout(self) -> None:
        images = [png_bytes((40, 30)) for _ in range(4)]
        data, message = collage_images(images, self.options, 2, 2, gap=4)
        self.assertTrue(message)
        with open_bytes(data) as image:
            self.assertGreater(image.width, 40)
            self.assertGreater(image.height, 30)

    def test_layout_must_fit(self) -> None:
        with self.assertRaises(MediaOperationError):
            collage_images([png_bytes() for _ in range(5)], self.options, 2, 2)

    def test_empty_input_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            collage_images([], self.options, 1, 1)


class CaptionLayoutTests(unittest.TestCase):
    """配字的四种排版：只有「色带」允许改画布尺寸，其余必须内嵌。"""

    def setUp(self) -> None:
        self.source = Image.new("RGB", (160, 120), (30, 90, 140))

    def _run(self, **params: object) -> Image.Image:
        payload: dict[str, object] = {"text": "命运的安排"}
        payload.update(params)
        return FRAME_EFFECTS["caption"].transform(self.source.copy(), payload)

    def test_inline_is_the_default(self) -> None:
        self.assertEqual(self._run().size, self.source.size)

    def test_inline_layouts_keep_the_canvas(self) -> None:
        for layout in ("inline", "plate", "shade"):
            for position in ("top", "center", "bottom"):
                with self.subTest(layout=layout, position=position):
                    result = self._run(layout=layout, position=position)
                    self.assertEqual(result.size, self.source.size)

    def test_band_grows_the_canvas(self) -> None:
        for position in ("top", "bottom"):
            with self.subTest(position=position):
                result = self._run(layout="band", position=position)
                self.assertEqual(result.width, self.source.width)
                self.assertGreater(result.height, self.source.height)

    def test_band_falls_back_to_inline_when_centred(self) -> None:
        # There is no sensible place to bolt a caption strip onto for 居中.
        self.assertEqual(self._run(layout="band", position="center").size, self.source.size)

    def test_legacy_band_boolean_still_works(self) -> None:
        self.assertGreater(self._run(band=True).height, self.source.height)
        self.assertEqual(self._run(band=False).size, self.source.size)

    def test_layout_aliases_from_the_bool_spelling(self) -> None:
        self.assertGreater(self._run(layout="true").height, self.source.height)
        self.assertEqual(self._run(layout="off").size, self.source.size)

    def test_unknown_layout_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            self._run(layout="毛玻璃")

    def test_plate_darkens_behind_the_text(self) -> None:
        plain = self._run(layout="inline", plate_opacity=0)
        plated = self._run(layout="plate", plate_color="#000000ff", plate_opacity=100)
        row = self.source.height - 18
        plain_row = sum(sum(plain.convert("RGB").getpixel((x, row))) for x in range(160))
        plate_row = sum(sum(plated.convert("RGB").getpixel((x, row))) for x in range(160))
        self.assertLess(plate_row, plain_row)

    def test_transparent_plate_draws_no_backdrop(self) -> None:
        # 底板不透明度 0 只应留下文字本身，画面其余部分要和原图一致。
        empty = self._run(layout="plate", plate_opacity=0).convert("RGB")
        self.assertEqual(empty.getpixel((4, 4)), self.source.getpixel((4, 4)))
        self.assertEqual(empty.size, self.source.size)

    def test_shade_is_strongest_at_the_caption_edge(self) -> None:
        shaded = self._run(layout="shade", position="bottom", plate_opacity=100).convert("RGB")
        top_row = sum(sum(shaded.getpixel((x, 2))) for x in range(160))
        bottom_row = sum(sum(shaded.getpixel((x, 118))) for x in range(160))
        self.assertLess(bottom_row, top_row)


class DewhiteTests(unittest.TestCase):
    """抠白必须只吃背景白，不能顺手把浅色主体一起抹掉。"""

    def setUp(self) -> None:
        self.options = MediaOptions()

    @staticmethod
    def _card() -> bytes:
        """White paper, a pastel subject in the middle, and a white hole inside it.

        The pastel patches are exactly the colours that used to vanish: every one of
        them saturates at least one channel, so a max(R, G, B) whiteness test called
        them background.
        """

        image = Image.new("RGB", (64, 64), (255, 255, 255))
        image.paste((207, 210, 255), (12, 12, 52, 52))  # pale lavender body
        image.paste((255, 201, 255), (12, 12, 52, 24))  # pale pink top band
        image.paste((255, 255, 255), (28, 30, 38, 42))  # white sock inside the body
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    def _alpha(self, data: bytes) -> Image.Image:
        with open_bytes(data) as image:
            return image.convert("RGBA").getchannel("A").copy()

    def test_background_white_goes_transparent(self) -> None:
        alpha = self._alpha(
            apply_frame_effect(self._card(), "dewhite", {}, self.options)[0]
        )
        for corner in ((0, 0), (63, 0), (0, 63), (63, 63)):
            self.assertEqual(alpha.getpixel(corner), 0, corner)

    def test_pastel_subject_survives(self) -> None:
        alpha = self._alpha(
            apply_frame_effect(self._card(), "dewhite", {}, self.options)[0]
        )
        for point in ((32, 18), (16, 32), (16, 48), (48, 48)):
            self.assertEqual(alpha.getpixel(point), 255, point)

    def test_enclosed_white_is_kept_by_default(self) -> None:
        alpha = self._alpha(
            apply_frame_effect(self._card(), "dewhite", {}, self.options)[0]
        )
        self.assertEqual(alpha.getpixel((33, 36)), 255)

    def test_scope_all_also_removes_enclosed_white(self) -> None:
        alpha = self._alpha(
            apply_frame_effect(self._card(), "dewhite", {"scope": "all"}, self.options)[0]
        )
        self.assertEqual(alpha.getpixel((33, 36)), 0)
        self.assertEqual(alpha.getpixel((16, 48)), 255)

    def test_zero_tolerance_only_touches_pure_white(self) -> None:
        image = Image.new("RGB", (32, 32), (255, 255, 255))
        image.paste((236, 236, 236), (0, 0, 32, 8))  # light-grey top strip
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        alpha = self._alpha(
            apply_frame_effect(
                buffer.getvalue(), "dewhite", {"tolerance": 0, "feather": 0}, self.options
            )[0]
        )
        self.assertEqual(alpha.getpixel((16, 4)), 255)
        self.assertEqual(alpha.getpixel((16, 24)), 0)

    def test_higher_tolerance_removes_off_white(self) -> None:
        image = Image.new("RGB", (32, 32), (243, 240, 236))  # warm-grey paper
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        alpha = self._alpha(
            apply_frame_effect(
                buffer.getvalue(), "dewhite", {"tolerance": 60}, self.options
            )[0]
        )
        self.assertEqual(alpha.getpixel((16, 16)), 0)

    def test_animation_keeps_every_frame(self) -> None:
        data, _message = apply_frame_effect(gif_bytes(5), "dewhite", {}, self.options)
        with open_bytes(data) as image:
            self.assertGreater(getattr(image, "n_frames", 1), 1)


if __name__ == "__main__":
    unittest.main()
