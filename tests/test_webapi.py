"""Tests for the WebUI service layer: op registry, session store and pipelines."""

from __future__ import annotations

import base64
import io
import sys
import time
import unittest
from pathlib import Path
from random import Random
from typing import Any

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import cards
from astrbot_plugin_gif_toolbox.catalog import all_commands
from astrbot_plugin_gif_toolbox.settings import resolve_settings
from astrbot_plugin_gif_toolbox.webapi import (
    MAX_CHAIN_LENGTH,
    OPS,
    OPS_BY_KEY,
    PAGE_NAME,
    PLUGIN_NAME,
    SessionStore,
    ToolboxService,
    ToolboxWebApi,
    ToolboxWebError,
    coerce_params,
    probe_media,
)

EXPECTED_OPS = 52
EXPECTED_ROUTES = 16
PARAM_KINDS = {"float", "int", "bool", "text", "choice", "color", "textarea", "font"}
OP_KINDS = {"single", "text", "split", "compose"}


def png_bytes(size: tuple[int, int] = (48, 36), color: tuple[int, int, int] = (30, 90, 200)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def gif_bytes(frames: int = 4, size: tuple[int, int] = (48, 36)) -> bytes:
    images = [Image.new("RGB", size, (20 + index * 40, 90, 210 - index * 30)) for index in range(frames)]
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


def noise_png(size: tuple[int, int] = (640, 640), seed: int = 7) -> bytes:
    rng = Random(seed)
    image = Image.new("RGB", size)
    image.putdata([
        (rng.randrange(256), rng.randrange(256), rng.randrange(256))
        for _ in range(size[0] * size[1])
    ])
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", compress_level=0)
    return buffer.getvalue()


def noise_gif(
    frames: int = 40,
    size: tuple[int, int] = (400, 400),
    seed: int = 11,
) -> bytes:
    """A GIF big enough to force the preview encoder down its degradation ladder."""

    rng = Random(seed)
    images = []
    for _ in range(frames):
        frame = Image.new("RGB", size)
        frame.putdata([
            (rng.randrange(256), rng.randrange(256), rng.randrange(256))
            for _ in range(size[0] * size[1])
        ])
        images.append(frame)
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


def _decode_preview(preview: str) -> bytes:
    return base64.b64decode(str(preview).split(",", 1)[1])


def build_service(**kwargs: Any) -> ToolboxService:
    kwargs.setdefault("settings_provider", lambda: resolve_settings({}, cards.theme_keys()))
    return ToolboxService(**kwargs)


class OpRegistryTests(unittest.TestCase):
    def test_registry_size_and_index(self) -> None:
        self.assertEqual(len(OPS), EXPECTED_OPS)
        self.assertEqual(len(OPS_BY_KEY), EXPECTED_OPS)
        self.assertEqual({spec.key for spec in OPS}, set(OPS_BY_KEY))

    def test_specs_are_well_formed(self) -> None:
        for spec in OPS:
            with self.subTest(op=spec.key):
                self.assertTrue(spec.label)
                self.assertTrue(spec.summary)
                self.assertTrue(spec.category)
                self.assertIn(spec.kind, OP_KINDS)
                for param in spec.params:
                    self.assertIn(param.kind, PARAM_KINDS)
                    self.assertTrue(param.label)
                    if param.kind == "choice":
                        self.assertTrue(param.choices)
                        values = [
                            choice[0] if isinstance(choice, (tuple, list)) else choice
                            for choice in param.choices
                        ]
                        self.assertIn(param.default, values)
                    if param.kind == "color":
                        self.assertRegex(str(param.default), r"^#[0-9a-fA-F]{8}$")

    def test_payloads_are_json_friendly(self) -> None:
        for spec in OPS:
            with self.subTest(op=spec.key):
                payload = spec.payload()
                self.assertEqual(payload["key"], spec.key)
                self.assertEqual(len(payload["params"]), len(spec.params))

    def test_defaults_survive_coercion(self) -> None:
        for spec in OPS:
            with self.subTest(op=spec.key):
                defaults = {param.key: param.default for param in spec.params}
                coerced = coerce_params(spec, defaults)
                self.assertEqual(set(coerced), set(defaults))

    def test_missing_params_fall_back_to_defaults(self) -> None:
        for spec in OPS:
            with self.subTest(op=spec.key):
                coerced = coerce_params(spec, None)
                self.assertEqual(set(coerced), {param.key for param in spec.params})

    def test_numeric_params_are_clamped(self) -> None:
        spec = OPS_BY_KEY["blur"]
        param = next(item for item in spec.params if item.key == "radius")
        self.assertGreater(coerce_params(spec, {"radius": -999})["radius"], 0)
        self.assertLessEqual(coerce_params(spec, {"radius": 9999})["radius"], param.maximum)

    def test_caption_exposes_every_layout(self) -> None:
        spec = OPS_BY_KEY["caption"]
        param = next(item for item in spec.params if item.key == "layout")
        values = [choice[0] for choice in param.choices]
        self.assertEqual(values, ["inline", "plate", "shade", "band"])
        self.assertEqual(param.default, "inline")
        self.assertNotIn("band", {item.key for item in spec.params})

    def test_every_webui_hint_in_the_catalog_resolves(self) -> None:
        aliases = {"speed_up": "speed", "slow_down": "speed"}
        for command in all_commands():
            if not command.webui:
                continue
            with self.subTest(command=command.name):
                self.assertIn(aliases.get(command.webui, command.webui), OPS_BY_KEY)


class ProbeTests(unittest.TestCase):
    def test_static_image(self) -> None:
        self.assertEqual(probe_media(png_bytes()), ("PNG", 48, 36, 1, False))

    def test_animation(self) -> None:
        fmt, width, height, frames, animated = probe_media(gif_bytes(5))
        self.assertEqual((fmt, width, height, frames), ("GIF", 48, 36, 5))
        self.assertTrue(animated)

    def test_garbage_raises(self) -> None:
        with self.assertRaises(ToolboxWebError):
            probe_media(b"definitely not an image")


class SessionStoreTests(unittest.TestCase):
    def test_put_and_get(self) -> None:
        store = SessionStore()
        service = build_service()
        session = service.adopt(png_bytes(), name="a.png")
        self.assertIs(store.get(store.put(session).token), session)

    def test_unknown_token_raises(self) -> None:
        with self.assertRaises(ToolboxWebError):
            SessionStore().get("nope")

    def test_limits_have_sane_floors(self) -> None:
        store = SessionStore(max_bytes=1, max_entries=1, ttl_seconds=0.1)
        stats = store.stats()
        self.assertEqual(stats["max_bytes"], 1024 * 1024)
        self.assertEqual(stats["max_entries"], 4)
        self.assertEqual(stats["ttl_seconds"], 60.0)

    def test_entry_limit_evicts_oldest(self) -> None:
        service = build_service()
        store = SessionStore(max_entries=5)
        tokens = [
            store.put(service.adopt(png_bytes(), name=f"{index}.png")).token
            for index in range(8)
        ]
        self.assertEqual(store.stats()["entries"], 5)
        with self.assertRaises(ToolboxWebError):
            store.get(tokens[0])
        self.assertIsNotNone(store.get(tokens[-1]))

    def test_byte_budget_evicts(self) -> None:
        service = build_service()
        store = SessionStore(max_bytes=1024 * 1024)
        first = store.put(service.adopt(noise_png((640, 640), 11), name="one.png")).token
        store.put(service.adopt(noise_png((640, 640), 22), name="two.png"))
        stats = store.stats()
        self.assertLessEqual(stats["bytes"], stats["max_bytes"])
        with self.assertRaises(ToolboxWebError):
            store.get(first)

    def test_ttl_expires(self) -> None:
        service = build_service()
        store = SessionStore(ttl_seconds=60.0)
        session = service.adopt(png_bytes(), name="a.png")
        token = store.put(session).token
        self.assertIsNotNone(store.get(token))
        session.created_at = time.monotonic() - 120.0
        with self.assertRaises(ToolboxWebError):
            store.get(token)
        self.assertEqual(store.stats()["entries"], 0)

    def test_remove_and_clear(self) -> None:
        service = build_service()
        store = SessionStore()
        token = store.put(service.adopt(png_bytes(), name="a.png")).token
        self.assertEqual(store.remove(token), 1)
        self.assertEqual(store.remove(token), 0)
        store.put(service.adopt(png_bytes(), name="b.png"))
        self.assertEqual(store.clear(), 1)
        self.assertEqual(store.stats()["entries"], 0)

    def test_configure_applies_new_budget(self) -> None:
        store = SessionStore()
        store.configure(max_bytes=4 * 1024 * 1024, ttl_seconds=90.0)
        stats = store.stats()
        self.assertEqual(stats["max_bytes"], 4 * 1024 * 1024)
        self.assertEqual(stats["ttl_seconds"], 90.0)
        store.configure(max_bytes=None, ttl_seconds=None)
        self.assertEqual(store.stats()["max_bytes"], 4 * 1024 * 1024)

    def test_sessions_are_listed_newest_first(self) -> None:
        service = build_service()
        store = SessionStore()
        tokens = [
            store.put(service.adopt(png_bytes(), name=f"{index}.png")).token
            for index in range(3)
        ]
        self.assertEqual([item.token for item in store.sessions()], list(reversed(tokens)))

    def test_sessions_drops_expired_entries(self) -> None:
        service = build_service()
        store = SessionStore(ttl_seconds=60.0)
        stale = service.adopt(png_bytes(), name="stale.png")
        store.put(stale)
        fresh = store.put(service.adopt(png_bytes(), name="fresh.png"))
        stale.created_at = time.monotonic() - 120.0
        self.assertEqual([item.token for item in store.sessions()], [fresh.token])


class MetaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()

    def test_meta_shape(self) -> None:
        meta = self.service.meta()
        self.assertEqual(
            set(meta),
            {
                "plugin",
                "page",
                "version",
                "catalog",
                "themes",
                "theme_keys",
                "ops",
                "ramps",
                "fonts",
                "engine",
                "render",
                "formats",
                "limits",
                "defaults",
                "session",
            },
        )
        self.assertEqual(meta["plugin"], PLUGIN_NAME)
        self.assertEqual(meta["page"], PAGE_NAME)
        self.assertEqual(len(meta["ops"]), EXPECTED_OPS)
        self.assertEqual(meta["theme_keys"], list(cards.theme_keys()))
        self.assertEqual(meta["catalog"]["command_count"], len(all_commands()))

    def test_render_gate_state_is_reported(self) -> None:
        render = self.service.meta()["render"]
        self.assertGreaterEqual(render["max_concurrency"], 1)
        self.assertGreater(render["pixel_budget_mpx"], 0)
        self.assertGreater(render["timeout_seconds"], 0)
        self.assertLess(render["worker_deadline_seconds"], render["timeout_seconds"])

    def test_limits_are_positive_integers(self) -> None:
        for name, value in self.service.meta()["limits"].items():
            with self.subTest(limit=name):
                self.assertIsInstance(value, int)
                self.assertGreater(value, 0)

    def test_defaults_reference_known_values(self) -> None:
        defaults = self.service.meta()["defaults"]
        self.assertIn(defaults["card_theme"], cards.theme_keys())
        self.assertIn(defaults["webui_theme"], cards.theme_keys())
        self.assertIn(defaults["animation_output_format"], ("GIF", "APNG", "WEBP"))


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()

    def adopt(self, data: bytes, name: str = "input.png") -> str:
        return self.service.store.put(self.service.adopt(data, name=name)).token

    def test_describe_includes_a_preview(self) -> None:
        session = self.service.adopt(png_bytes(), name="a.png")
        payload = self.service.describe(session)
        self.assertEqual(payload["format"], "PNG")
        self.assertFalse(payload["animated"])
        self.assertTrue(str(payload["preview"]).startswith("data:image/"))

    def test_preview_is_cached_per_session(self) -> None:
        session = self.service.adopt(gif_bytes(), name="a.gif")
        first = self.service.preview(session)
        self.assertTrue(str(first).startswith("data:image/"))
        self.assertEqual(session.preview_cache, first)
        calls = 0
        original = self.service._build_preview

        def counting(target: Any) -> Any:
            nonlocal calls
            calls += 1
            return original(target)

        self.service._build_preview = counting  # type: ignore[method-assign]
        try:
            self.assertEqual(self.service.preview(session), first)
        finally:
            self.service._build_preview = original  # type: ignore[method-assign]
        self.assertEqual(calls, 0)

    def test_small_animation_preview_is_passed_through_untouched(self) -> None:
        data = gif_bytes(frames=6)
        session = self.service.adopt(data, name="small.gif")
        preview = self.service.preview(session)
        self.assertTrue(str(preview).startswith("data:image/gif;base64,"))
        self.assertFalse(session.preview_static)
        self.assertEqual(_decode_preview(preview), data)

    def test_large_animation_preview_keeps_moving(self) -> None:
        """Regression guard for the preview budget mismatch.

        ``_build_preview`` used to hand ``encode_animation`` a 12 MB budget while
        rejecting anything over 4.5 MB itself, so every non-trivial GIF silently
        degraded to a single-frame PNG and the WebUI looked frozen.
        """

        session = self.service.adopt(noise_gif(), name="heavy.gif")
        payload = self.service.describe(session)
        self.assertTrue(payload["animated"])
        preview = str(payload["preview"])
        self.assertTrue(preview.startswith("data:image/gif;base64,"), preview[:48])
        self.assertFalse(payload["preview_static"])
        with Image.open(io.BytesIO(_decode_preview(preview))) as image:
            self.assertEqual(image.format, "GIF")
            self.assertGreater(getattr(image, "n_frames", 1), 1)

    def test_single_step_chain(self) -> None:
        result = self.service.run_chain(self.adopt(png_bytes()), [{"op": "grayscale", "params": {}}])
        self.assertEqual(result["kind"], "media")
        self.assertEqual(result["applied"], ["黑白"])
        self.assertEqual(result["result"]["origin"], "process")

    def test_multi_step_chain_is_ordered(self) -> None:
        result = self.service.run_chain(
            self.adopt(png_bytes()),
            [
                {"op": "scale", "params": {"ratio": 0.5}},
                {"op": "border", "params": {"width": 4, "color": "#ff8800ff"}},
            ],
        )
        self.assertEqual(len(result["applied"]), 2)
        self.assertEqual(result["result"]["width"], 32)

    def test_text_op_returns_text(self) -> None:
        result = self.service.run_chain(self.adopt(gif_bytes(), "a.gif"), [{"op": "inspect", "params": {}}])
        self.assertEqual(result["kind"], "text")
        self.assertTrue(result["text"].strip())

    def test_output_format_override(self) -> None:
        result = self.service.run_chain(
            self.adopt(gif_bytes(), "a.gif"),
            [{"op": "grayscale", "params": {}}],
            output_format="WEBP",
        )
        self.assertEqual(result["result"]["format"], "WEBP")

    def test_empty_chain_raises(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.run_chain(self.adopt(png_bytes()), [])

    def test_chain_length_is_capped(self) -> None:
        steps = [{"op": "grayscale", "params": {}} for _ in range(MAX_CHAIN_LENGTH + 1)]
        with self.assertRaises(ToolboxWebError):
            self.service.run_chain(self.adopt(png_bytes()), steps)

    def test_unknown_op_raises(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.run_chain(self.adopt(png_bytes()), [{"op": "nope", "params": {}}])

    def test_animated_only_op_rejects_static_input(self) -> None:
        animated_only = next(spec for spec in OPS if spec.animated_only and spec.kind == "single")
        with self.assertRaises(ToolboxWebError):
            self.service.run_chain(self.adopt(png_bytes()), [{"op": animated_only.key, "params": {}}])


class FrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()
        self.token = self.service.store.put(self.service.adopt(gif_bytes(6), name="a.gif")).token

    def test_frames_are_one_based_with_previews(self) -> None:
        payload = self.service.frames(self.token)
        self.assertEqual((payload["total"], payload["returned"]), (6, 6))
        self.assertFalse(payload["truncated"])
        self.assertEqual([frame["index"] for frame in payload["frames"]], [1, 2, 3, 4, 5, 6])
        for frame in payload["frames"]:
            self.assertGreater(frame["duration"], 0)
            self.assertTrue(frame["thumbnail"].startswith("data:image/"))

    def test_frames_can_be_truncated(self) -> None:
        payload = self.service.frames(self.token, limit=2)
        self.assertEqual(payload["returned"], 2)
        self.assertTrue(payload["truncated"])

    def test_frames_accepts_static_images_as_one_frame(self) -> None:
        token = self.service.store.put(self.service.adopt(png_bytes(), name="a.png")).token
        payload = self.service.frames(token)
        self.assertEqual((payload["total"], payload["returned"]), (1, 1))
        self.assertFalse(payload["truncated"])

    def test_frames_clamps_the_limit(self) -> None:
        self.assertEqual(self.service.frames(self.token, limit=0)["returned"], 6)
        self.assertEqual(self.service.frames(self.token, limit=1)["returned"], 1)
        self.assertEqual(self.service.frames(self.token, limit=10_000)["returned"], 6)

    def test_edit_frames_rejects_static_images(self) -> None:
        token = self.service.store.put(self.service.adopt(png_bytes(), name="a.png")).token
        with self.assertRaises(ToolboxWebError):
            self.service.edit_frames(token, keep=[1, 2], durations=None)

    def test_edit_frames_rejects_non_numeric_input(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.edit_frames(self.token, keep=["x", "y"], durations=None)
        with self.assertRaises(ToolboxWebError):
            self.service.edit_frames(self.token, keep=None, durations=["fast"])

    def test_edit_frames_without_changes_raises(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.edit_frames(self.token, keep=None, durations=None)

    def test_edit_frames_keeps_a_subset(self) -> None:
        result = self.service.edit_frames(self.token, keep=[1, 3, 5], durations=None)
        self.assertEqual(result["result"]["frames"], 3)
        self.assertEqual(result["result"]["origin"], "frames")

    def test_edit_frames_retimes(self) -> None:
        result = self.service.edit_frames(self.token, keep=None, durations=[40] * 6)
        self.assertEqual(result["result"]["frames"], 6)

    def test_edit_frames_needs_two_frames(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.edit_frames(self.token, keep=[1], durations=None)

    def test_edit_frames_rejects_out_of_range(self) -> None:
        with self.assertRaises(ToolboxWebError) as caught:
            self.service.edit_frames(self.token, keep=[1, 99], durations=None)
        self.assertIn("99", caught.exception.message)

    def test_edit_frames_ignores_out_of_range_but_keeps_going(self) -> None:
        result = self.service.edit_frames(self.token, keep=[1, 3, 99], durations=None)
        self.assertEqual(result["result"]["frames"], 2)
        self.assertTrue(any("99" in note for note in result["notes"]))


class SplitAndComposeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_service()

    def token(self, data: bytes, name: str) -> str:
        return self.service.store.put(self.service.adopt(data, name=name)).token

    def test_decompose_yields_frames(self) -> None:
        payload = self.service.split(self.token(gif_bytes(4), "a.gif"), "decompose", {})
        self.assertEqual(payload["count"], 4)
        self.assertEqual(len(payload["results"]), 4)
        self.assertTrue(all(item["origin"] == "decompose" for item in payload["results"]))

    def test_grid_split(self) -> None:
        payload = self.service.split(
            self.token(png_bytes((90, 60)), "a.png"), "grid", {"rows": 2, "columns": 3}
        )
        self.assertEqual(payload["count"], 6)
        self.assertTrue(all(item["origin"] == "grid" for item in payload["results"]))

    def test_split_rejects_a_compose_op(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.split(self.token(gif_bytes(), "a.gif"), "collage", {})

    def test_multi_gif_compose(self) -> None:
        tokens = [self.token(png_bytes(color=(index * 60, 40, 90)), f"{index}.png") for index in range(3)]
        payload = self.service.compose(tokens, "multi_gif", {"duration": 120})
        self.assertEqual(payload["op"], "multi_gif")
        self.assertTrue(payload["result"]["animated"])
        self.assertEqual(payload["result"]["origin"], "multi_gif")

    def test_collage_compose(self) -> None:
        tokens = [self.token(png_bytes(), f"{index}.png") for index in range(4)]
        payload = self.service.compose(tokens, "collage", {"rows": 2, "columns": 2})
        self.assertEqual(payload["result"]["origin"], "collage")

    def test_compose_needs_two_inputs(self) -> None:
        with self.assertRaises(ToolboxWebError):
            self.service.compose([self.token(png_bytes(), "a.png")], "multi_gif", {})

    def test_compose_rejects_a_single_op(self) -> None:
        tokens = [self.token(png_bytes(), f"{index}.png") for index in range(2)]
        with self.assertRaises(ToolboxWebError):
            self.service.compose(tokens, "grayscale", {})


class CardTests(unittest.TestCase):
    def test_card_requires_a_renderer(self) -> None:
        with self.assertRaises(ToolboxWebError):
            build_service().card("midnight")

    def test_card_returns_png_bytes(self) -> None:
        seen: list[str] = []

        def renderer(theme: str) -> bytes:
            seen.append(theme)
            return cards.render_card_image(
                cards.resolve_theme(theme), width=680, columns=2
            )

        service = build_service(card_renderer=renderer)
        data = service.card("aurora")
        self.assertEqual(seen, ["aurora"])
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 1024)

    def test_card_defaults_to_the_configured_theme(self) -> None:
        seen: list[str] = []
        service = build_service(card_renderer=lambda theme: (seen.append(theme), b"x")[1])
        service.card(None)
        self.assertEqual(seen, [cards.DEFAULT_THEME])

    def test_unknown_theme_is_handed_to_the_renderer_verbatim(self) -> None:
        service = build_service(
            card_renderer=lambda theme: cards.render_card_image(
                cards.resolve_theme(theme), width=680, columns=2
            )
        )
        self.assertTrue(service.card("nope").startswith(b"\x89PNG"))


class StateTests(unittest.IsolatedAsyncioTestCase):
    async def test_state_roundtrip(self) -> None:
        storage: dict[str, Any] = {}

        async def loader() -> Any:
            return storage.get("state")

        async def saver(payload: Any) -> None:
            storage["state"] = payload

        service = build_service(state_loader=loader, state_saver=saver)
        self.assertEqual(await service.load_state(), {})
        await service.save_state({"theme": "aurora", "view": "studio"})
        self.assertEqual(await service.load_state(), {"theme": "aurora", "view": "studio"})

    async def test_state_without_backend_is_inert(self) -> None:
        service = build_service()
        self.assertEqual(await service.load_state(), {})
        self.assertEqual(await service.save_state({"theme": "aurora"}), {"theme": "aurora"})

    async def test_state_rejects_non_mappings_and_oversize_payloads(self) -> None:
        service = build_service()
        with self.assertRaises(ToolboxWebError):
            await service.save_state(["not", "a", "mapping"])  # type: ignore[arg-type]
        with self.assertRaises(ToolboxWebError):
            await service.save_state({"blob": "x" * 40_000})

    async def test_state_ignores_a_non_mapping_from_storage(self) -> None:
        async def loader() -> Any:
            return ["junk"]

        self.assertEqual(await build_service(state_loader=loader).load_state(), {})

    async def test_fetch_url_requires_a_fetcher(self) -> None:
        with self.assertRaises(ToolboxWebError):
            await build_service().fetch_url("https://example.com/a.png")

    async def test_fetch_url_adopts_the_payload(self) -> None:
        async def fetcher(url: str) -> bytes:
            self.assertTrue(url.startswith("https://"))
            return png_bytes()

        service = build_service(url_fetcher=fetcher)
        session = await service.fetch_url("https://example.com/a.png")
        self.assertEqual(session.origin, "url")


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.api = ToolboxWebApi(build_service())

    def test_route_table(self) -> None:
        routes = self.api.routes()
        self.assertEqual(len(routes), EXPECTED_ROUTES)
        seen: set[tuple[str, str]] = set()
        for route, handler, methods, description in routes:
            with self.subTest(route=route):
                self.assertTrue(route.startswith(f"/{PLUGIN_NAME}/"))
                self.assertTrue(callable(handler))
                self.assertTrue(methods)
                self.assertTrue(description)
                for method in methods:
                    self.assertIn(method, ("GET", "POST"))
                    self.assertNotIn((route, method), seen)
                    seen.add((route, method))

    def test_endpoints_match_the_frontend_contract(self) -> None:
        expected = {
            "meta",
            "library",
            "fonts",
            "upload",
            "url",
            "process",
            "frames",
            "frames/edit",
            "split",
            "compose",
            "release",
            "download",
            "card",
            "card/download",
            "state",
        }
        actual = {route.split(f"/{PLUGIN_NAME}/", 1)[1] for route, *_rest in self.api.routes()}
        self.assertEqual(actual, expected)

    def test_service_is_exposed(self) -> None:
        self.assertIsInstance(self.api.service, ToolboxService)
        self.assertIn(self.api.backend, ("astrbot", "quart", "none"))


if __name__ == "__main__":
    unittest.main()
