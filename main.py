"""Alice's GIF Toolbox — plugin entry point.

This module is deliberately thin: every pixel of real work lives in the sibling
modules (media_ops / media_effects / char_art / cards / webapi).  Here we only

* resolve runtime settings from the plugin config,
* turn chat messages into media bytes (via sources.MediaSourceResolver),
* register the 54 chat commands, and
* mount the Dashboard WebUI routes.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from tempfile import gettempdir
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star
from astrbot.core.utils.astrbot_path import get_astrbot_config_path, get_astrbot_plugin_path
from PIL import Image as PILImage

from . import catalog, char_art, ffmpeg_ops, fonts, media_effects, render_gate
from .cards import (
    asset_card_path,
    build_card_html,
    render_card_image,
    resolve_theme,
    theme_keys,
)
from .config_layout import migrate_config_file
from .media_ops import (
    MediaOperationError,
    age_image,
    change_gif_speed,
    crop_animation,
    crop_grid,
    decompose_animation,
    inspect_animation,
    make_single_image_gif,
    multi_image_to_gif,
    reverse_animation,
    sprite_sheet_to_animation,
    trim_animation,
    video_to_animation,
)
from .parsing import (
    clean,
    parse_adjustments,
    parse_animation_crop,
    parse_animation_trim,
    parse_bounded_float,
    parse_bounded_int,
    parse_clip_options,
    parse_collage_layout,
    parse_color,
    parse_duration_ms,
    parse_factor,
    parse_frame_selection,
    parse_grid,
    parse_margins,
    parse_output_format,
    parse_palette_options,
    parse_scale_spec,
    parse_video_container,
    parse_video_options,
    parse_watermark,
    split_caption_style,
)
from .settings import RuntimeSettings, resolve_settings
from .sources import MediaSourceResolver
from .webapi import ToolboxService, ToolboxWebApi, probe_media

PLUGIN_ID = "astrbot_plugin_gif_toolbox"
PLUGIN_VERSION = "v3.5.1"
PLUGIN_DISPLAY_NAME = "爱丽丝的 GIF 工具箱"
REPO_URL = "https://github.com/Whereis-Alice/astrbot_plugin_gif_toolbox"


# StarManager imports main before applying _conf_schema.json. Only migrate the
# installed plugin's own file, never a checkout imported by scripts or tests.
def _prepare_installed_config() -> None:
    folder = Path(__file__).parent
    if (Path(get_astrbot_plugin_path()) / folder.name).resolve() != folder.resolve():
        return
    path = Path(get_astrbot_config_path()) / f"{folder.name}_config.json"
    backup = migrate_config_file(path)
    if backup:
        logger.info("[%s] 已保留原配置并完成分组，备份文件 %s", PLUGIN_ID, backup.name)


_prepare_installed_config()

#: How long a failing 配字 font spec is remembered before the download is retried. A
#: dead link otherwise costs every single command the full download timeout.
FONT_HINT_RETRY_SECONDS = 300.0

#: How long the font inventory warm-up waits after load, so a few hundred stat() calls do
#: not compete with AstrBot booting the rest of its plugins.
FONT_WARM_DELAY_SECONDS = 8.0

#: Every trigger word, longest first, so _args() can strip the matched one.
TRIGGERS: tuple[str, ...] = tuple(
    sorted(
        {trigger for command in catalog.all_commands() for trigger in command.triggers},
        key=len,
        reverse=True,
    )
)

#: Ramp keywords recognised inside 字符画 / 字符文本 arguments.
RAMP_WORDS: tuple[str, ...] = (
    "标准",
    "精细",
    "细腻",
    "方块",
    "色块",
    "简约",
    "极简",
    "standard",
    "dense",
    "blocks",
    "minimal",
)

TEMP_DIR = Path(gettempdir()) / "astrbot_gif_toolbox"
TEMP_TTL_SECONDS = 900

BUSY_TEMPO = "⏱ 正在调节节奏…"
BUSY_EDIT = "✂️ 正在处理帧…"
BUSY_TRANSFORM = "⟲ 正在变换画面…"
BUSY_FILTER = "✦ 正在上滤镜…"
BUSY_TEXT = "✎ 正在排版文字…"
BUSY_COMPOSE = "▦ 正在合成…"


class GifToolboxPlugin(Star):
    """Chat commands plus a Dashboard workbench for GIF / APNG / WebP / PNG media."""

    def __init__(
        self,
        context: Context,
        config: AstrBotConfig | Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(context)
        self._config = config
        self._registered_routes: list[str] = []
        self._font_warm_task: asyncio.Task[None] | None = None
        #: spec -> monotonic time of its last resolve failure, see :meth:`_text_font_hint`.
        self._font_hint_failures: dict[str, float] = {}
        self._service = ToolboxService(
            settings_provider=self._settings,
            card_renderer=self._card_bytes_offline,
            state_loader=self._load_state,
            state_saver=self._save_state,
            url_fetcher=self._fetch_url,
        )
        self._webapi = ToolboxWebApi(self._service, logger=logger)
        self._mount_webapi()

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    async def initialize(self) -> None:
        self._configure_font_cache()
        duplicates = catalog.duplicate_triggers()
        if duplicates:  # pragma: no cover - defensive, catalog is tested
            logger.warning("[%s] duplicate command triggers: %s", PLUGIN_ID, duplicates)
        settings = self._settings()
        logger.info(
            "[%s] %s %s ready — %d 条指令 / %d 个分类 / 主题 %s / WebUI %s",
            PLUGIN_ID,
            PLUGIN_DISPLAY_NAME,
            PLUGIN_VERSION,
            catalog.command_count(),
            catalog.category_count(),
            settings.card_theme,
            "已挂载" if self._registered_routes else "未启用",
        )
        self._prune_temp()
        # Walking a few hundred system fonts costs ~1s, and only the WebUI font picker
        # wants the whole inventory — chat commands resolve a font by path or URL and
        # never scan. So warm it only when the WebUI is mounted, and let the first run
        # write a probe cache that later boots replay instead of reopening every face.
        if self._registered_routes:
            self._font_warm_task = asyncio.create_task(self._warm_fonts())

    async def terminate(self) -> None:
        task = self._font_warm_task
        if task is not None and not task.done():
            task.cancel()
        self._font_warm_task = None
        self._service.store.clear()
        render_gate.shutdown()
        self._prune_temp(force=True)

    # ------------------------------------------------------------------
    # fonts
    # ------------------------------------------------------------------
    def _configure_font_cache(self) -> None:
        """Keep downloaded fonts inside the plugin's own data directory."""

        try:
            from astrbot.core.star import StarTools

            fonts.set_font_cache_dir(Path(StarTools.get_data_dir(PLUGIN_ID)) / "fonts")
        except Exception:  # pragma: no cover - depends on the AstrBot build
            logger.debug(
                "[%s] 未能定位插件数据目录，字体缓存回落到默认路径", PLUGIN_ID, exc_info=True
            )

    async def _warm_fonts(self) -> None:
        try:
            await asyncio.sleep(FONT_WARM_DELAY_SECONDS)
            total = await asyncio.to_thread(lambda: len(fonts.font_inventory()))
        except asyncio.CancelledError:  # pragma: no cover - shutdown race
            raise
        except Exception:  # pragma: no cover - defensive
            logger.debug("[%s] 字体清单预热失败", PLUGIN_ID, exc_info=True)
            return
        logger.debug("[%s] 字体清单就绪，共 %d 个可选字体", PLUGIN_ID, total)

    async def _text_font_hint(self, settings: RuntimeSettings) -> str | None:
        """Resolve the configured 配字 / 水印 font, tolerating a bad value in chat.

        A chat user cannot fix a typo in the plugin config, so a bad spec degrades to
        the normal candidate chain with a warning instead of failing the command. A spec
        that just failed is remembered for :data:`FONT_HINT_RETRY_SECONDS` so an
        unreachable link costs one download timeout rather than one per message; editing
        the config to a different value bypasses the memo immediately.
        """

        spec = settings.text_font_path or settings.char_art_font_path
        if not spec:
            return None
        failed_at = self._font_hint_failures.get(spec)
        if failed_at is not None and time.monotonic() - failed_at < FONT_HINT_RETRY_SECONDS:
            return None
        try:
            resolved = await asyncio.to_thread(
                fonts.resolve_font_spec,
                spec,
                allow_private_network=settings.allow_private_network,
            )
        except fonts.FontResolveError as exc:
            self._font_hint_failures[spec] = time.monotonic()
            logger.warning("[%s] 字体「%s」不可用（%s），已回落到自动挑选", PLUGIN_ID, spec, exc)
            return None
        self._font_hint_failures.pop(spec, None)
        return resolved

    # ------------------------------------------------------------------
    # settings / infrastructure
    # ------------------------------------------------------------------
    def _settings(self) -> RuntimeSettings:
        settings = resolve_settings(self._config, theme_keys())
        # The ffmpeg layer keeps its own module state so worker threads can reach
        # it without a plugin handle; re-applying here is cheap and keeps a live
        # config edit in sync without a restart.
        ffmpeg_ops.configure(
            enabled=settings.ffmpeg_enabled,
            max_concurrency=settings.ffmpeg_max_concurrency,
            timeout_seconds=settings.ffmpeg_timeout_seconds,
        )
        # Same story for the in-process render pool: one slot by default so a
        # busy group queues instead of stacking full-resolution encodes.
        render_gate.configure(
            max_concurrency=settings.render_max_concurrency,
            timeout_seconds=settings.timeout_seconds,
        )
        return settings

    def _resolver(self, settings: RuntimeSettings | None = None) -> MediaSourceResolver:
        return MediaSourceResolver(settings or self._settings())

    def _mount_webapi(self) -> None:
        settings = self._settings()
        if not settings.webui_enabled:
            return
        if not self._webapi.available:
            logger.info(
                "[%s] 当前 AstrBot 未提供 Web API 运行时，WebUI 已跳过", PLUGIN_ID
            )
            return
        register = getattr(self.context, "register_web_api", None)
        if not callable(register):
            logger.info("[%s] 宿主不支持 register_web_api，WebUI 已跳过", PLUGIN_ID)
            return
        for route, handler, methods, description in self._webapi.routes():
            try:
                register(route, handler, methods, description)
            except Exception:  # pragma: no cover - host specific
                logger.exception("[%s] 注册 WebUI 路由失败：%s", PLUGIN_ID, route)
                continue
            self._registered_routes.append(route)
        if self._registered_routes:
            logger.info(
                "[%s] WebUI 已挂载 %d 条路由（backend=%s）",
                PLUGIN_ID,
                len(self._registered_routes),
                self._webapi.backend,
            )

    async def _load_state(self) -> Mapping[str, Any] | None:
        try:
            payload = await self.get_kv_data("webui_state", None)
        except Exception:  # pragma: no cover - KV backend optional
            logger.debug("[%s] 读取 WebUI 偏好失败", PLUGIN_ID, exc_info=True)
            return None
        return payload if isinstance(payload, Mapping) else None

    async def _save_state(self, payload: Mapping[str, Any]) -> None:
        try:
            await self.put_kv_data("webui_state", dict(payload))
        except Exception:  # pragma: no cover - KV backend optional
            logger.debug("[%s] 保存 WebUI 偏好失败", PLUGIN_ID, exc_info=True)

    async def _fetch_url(self, url: str) -> bytes:
        settings = self._settings()
        return await self._resolver(settings).download_http(url)

    # ------------------------------------------------------------------
    # temp files
    # ------------------------------------------------------------------
    def _prune_temp(self, *, force: bool = False) -> None:
        """Remove leftover exports; called on startup, shutdown and before每次导出."""

        try:
            entries = list(TEMP_DIR.iterdir())
        except OSError:
            return
        deadline = time.time() - (0 if force else TEMP_TTL_SECONDS)
        for entry in entries:
            try:
                if entry.is_file() and entry.stat().st_mtime < deadline:
                    entry.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - locked file on Windows
                continue

    def _write_temp(self, data: bytes, suffix: str) -> Path:
        self._prune_temp()
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        target = TEMP_DIR / f"{int(time.time())}_{secrets.token_hex(4)}{suffix}"
        target.write_bytes(data)
        return target

    # ------------------------------------------------------------------
    # message helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _args(event: AstrMessageEvent) -> str:
        """Return the argument tail with the matched trigger word removed."""

        raw = clean(getattr(event, "message_str", "") or "")
        if not raw:
            return ""
        body = raw.lstrip("/!#.。、 \t")
        for trigger in TRIGGERS:
            if body.startswith(trigger):
                return clean(body[len(trigger) :])
        return body

    @staticmethod
    def _image_result(event: AstrMessageEvent, text: str, data: bytes) -> Any:
        return event.chain_result([Comp.Plain(text), Comp.Image.fromBytes(data)])

    @staticmethod
    def _forward_result(event: AstrMessageEvent, label: str, parts: Sequence[bytes]) -> Any:
        nodes = [
            Comp.Node(
                name=PLUGIN_DISPLAY_NAME,
                content=[
                    Comp.Plain(f"{label} {index + 1}/{len(parts)}"),
                    Comp.Image.fromBytes(part),
                ],
            )
            for index, part in enumerate(parts)
        ]
        return event.chain_result([Comp.Nodes(nodes=nodes)])

    async def _run(
        self,
        event: AstrMessageEvent,
        worker: Callable[[], Awaitable[Any]],
        *,
        busy: str | None = None,
        failure: str = "这一步没做成，换个图或调下参数再试试",
        action: str = "command",
    ) -> AsyncIterator[Any]:
        """Shared driver: busy hint → worker → friendly errors → stop_event().

        Centralising this fixes the v2 inconsistency where roughly half of the
        handlers forgot to stop the event, letting other plugins double-handle
        the same message.
        """

        try:
            if busy:
                yield event.plain_result(busy)
            settings = self._settings()
            try:
                result = await asyncio.wait_for(worker(), timeout=settings.timeout_seconds)
            except asyncio.TimeoutError:
                yield event.plain_result(
                    f"⌛ 超过 {settings.timeout_seconds} 秒还没完成。"
                    "可在插件配置「性能与缓存 → 处理超时（秒）」中调高，或稍后重试"
                )
            except MediaOperationError as exc:
                yield event.plain_result(f"⚠️ {exc}")
            except (OSError, ValueError) as exc:
                logger.warning("[%s] %s rejected input: %s", PLUGIN_ID, action, exc)
                yield event.plain_result(f"⚠️ {exc}")
            except Exception:
                logger.exception("[%s] %s failed", PLUGIN_ID, action)
                yield event.plain_result(f"⚠️ {failure}")
            else:
                if result is not None:
                    yield result
        finally:
            event.stop_event()

    # ------------------------------------------------------------------
    # generic operation helpers
    # ------------------------------------------------------------------
    async def _load_image(self, settings: RuntimeSettings, event: AstrMessageEvent) -> bytes:
        return await self._resolver(settings).load_image(event)

    @staticmethod
    def _animation_target(data: bytes, settings: RuntimeSettings) -> str:
        """Keep the incoming animation container when possible, else use the config."""

        try:
            media_format, _, _, _, animated = probe_media(data)
        except Exception:  # pragma: no cover - probe is best effort
            return settings.animation_output_format
        if animated and media_format in {"GIF", "APNG", "WEBP"}:
            return media_format
        return settings.animation_output_format

    async def _effect(
        self,
        event: AstrMessageEvent,
        effect: str,
        params: Mapping[str, Any] | None = None,
        *,
        static_format: str | None = None,
    ) -> Any:
        """Apply one registered per-frame effect to the resolved image."""

        settings = self._settings()
        data = await self._load_image(settings, event)
        result, note = await render_gate.run_render(
            media_effects.apply_frame_effect,
            data,
            effect,
            dict(params or {}),
            settings.media_options(),
            output_format=self._animation_target(data, settings),
            static_format=static_format,
        )
        return self._image_result(event, note, result)

    def _effect_command(
        self,
        event: AstrMessageEvent,
        effect: str,
        params: Mapping[str, Any] | None = None,
        *,
        busy: str = BUSY_FILTER,
        static_format: str | None = None,
    ) -> AsyncIterator[Any]:
        return self._run(
            event,
            lambda: self._effect(event, effect, params, static_format=static_format),
            busy=busy,
            action=effect,
        )

    async def _animation(
        self,
        event: AstrMessageEvent,
        func: Callable[..., tuple[bytes, str]],
        *args: Any,
        pass_output_format: bool = True,
        **kwargs: Any,
    ) -> Any:
        """Run one of the animation-level helpers that return (bytes, note)."""

        settings = self._settings()
        data = await self._load_image(settings, event)
        if pass_output_format:
            kwargs.setdefault("output_format", self._animation_target(data, settings))
        result, note = await render_gate.run_render(
            func, data, settings.media_options(), *args, **kwargs
        )
        return self._image_result(event, note, result)

    # ------------------------------------------------------------------
    # help card
    # ------------------------------------------------------------------
    @staticmethod
    def _asset_card_png(theme: str) -> bytes | None:
        """Re-encode a baked WebP preview as PNG so every platform accepts it."""

        path = asset_card_path(theme)
        if path is None:
            return None
        try:
            with PILImage.open(path) as image:
                return media_effects.encode_static(image.convert("RGBA"), "PNG")
        except (OSError, ValueError):  # pragma: no cover - corrupted asset
            logger.warning("[%s] 预渲染卡片不可用：%s", PLUGIN_ID, path)
            return None

    def _card_bytes_offline(self, theme: str) -> bytes:
        """Synchronous renderer shared with the WebUI (no browser involved)."""

        key = resolve_theme(theme).key
        payload = self._asset_card_png(key)
        if payload is not None:
            return payload
        return render_card_image(key, prefix=self._command_prefix(), version=PLUGIN_VERSION)

    async def _render_help_card(self, settings: RuntimeSettings, theme: str) -> bytes | None:
        """Try the configured renderer chain and return PNG bytes, or None for text."""

        key = resolve_theme(theme).key
        prefix = self._command_prefix()
        mode = settings.card_renderer
        chain = (mode,) if mode != "auto" else ("asset", "html", "raster")
        for renderer in chain:
            if renderer == "text":
                return None
            try:
                if renderer == "asset":
                    payload = await asyncio.to_thread(self._asset_card_png, key)
                    if payload is not None:
                        return payload
                elif renderer == "html":
                    html = build_card_html(key, prefix=prefix, version=PLUGIN_VERSION)
                    path = await self.html_render(
                        html,
                        {},
                        return_url=False,
                        options={"type": "png", "full_page": True, "scale": 2},
                    )
                    if path:
                        data = await asyncio.to_thread(Path(str(path)).read_bytes)
                        if data:
                            return data
                elif renderer == "raster":
                    return await asyncio.to_thread(
                        render_card_image, key, prefix=prefix, version=PLUGIN_VERSION
                    )
            except Exception:
                logger.warning(
                    "[%s] 卡片渲染器 %s 失败，尝试下一个", PLUGIN_ID, renderer, exc_info=True
                )
                continue
        return None

    # ------------------------------------------------------------------
    # ⏱ 节奏
    # ------------------------------------------------------------------
    async def _speed(self, event: AstrMessageEvent, factor: float) -> Any:
        settings = self._settings()
        data = await self._load_image(settings, event)
        result, note = await render_gate.run_render(
            change_gif_speed,
            data,
            factor,
            settings.media_options(),
            allow_frame_drop=settings.speed_allow_frame_drop,
            label="调速",
        )
        return self._image_result(event, note, result)

    @filter.command("加速", alias={"变快", "gif加速"}, priority=10)
    async def cmd_speed_up(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """加速 [倍率] — 让动图跑得更快，默认 2 倍。"""

        factor = parse_factor(self._args(event), self._settings().default_speed_factor)
        async for item in self._run(
            event,
            lambda: self._speed(event, factor),
            busy=f"⏱ 正在把节奏拉快到 {factor:g} 倍…",
            action="speed_up",
        ):
            yield item

    @filter.command("减速", alias={"变慢", "gif减速"}, priority=10)
    async def cmd_slow_down(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """减速 [倍率] — 让动图慢下来，默认 2 倍。"""

        factor = parse_factor(self._args(event), self._settings().default_speed_factor)
        async for item in self._run(
            event,
            lambda: self._speed(event, 1.0 / factor if factor else 0.5),
            busy=f"⏱ 正在把节奏放慢到 1/{factor:g}…",
            action="slow_down",
        ):
            yield item

    @filter.command("调速", alias={"变速", "倍速", "gif调速"}, priority=10)
    async def cmd_speed(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """调速 [倍率] — 直接指定倍率，小于 1 就是变慢。"""

        factor = parse_factor(self._args(event), self._settings().default_speed_factor)
        async for item in self._run(
            event,
            lambda: self._speed(event, factor),
            busy=f"⏱ 正在把速度设为 {factor:g} 倍…",
            action="speed",
        ):
            yield item

    @filter.command("倒放", alias={"反放", "gif倒放", "动图倒放"}, priority=10)
    async def cmd_reverse(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """倒放 — 把帧顺序整体翻过来。"""

        async for item in self._run(
            event,
            lambda: self._animation(event, reverse_animation, pass_output_format=False),
            busy="⏱ 正在把时间倒过来…",
            action="reverse",
        ):
            yield item

    @filter.command("回旋", alias={"往复", "乒乓", "boomerang"}, priority=10)
    async def cmd_boomerang(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """回旋 — 正放接倒放，做成来回摆动的乒乓循环。"""

        async for item in self._run(
            event,
            lambda: self._animation(event, media_effects.boomerang),
            busy="⏱ 正在拼出来回摆动的循环…",
            action="boomerang",
        ):
            yield item

    @filter.command("抽帧", alias={"减帧", "跳帧"}, priority=10)
    async def cmd_drop_frames(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """抽帧 [每N帧留1] — 抽掉多余的帧来瘦身，默认每 2 帧留 1。"""

        keep_every = parse_bounded_int(self._args(event), 2, 2, 12)
        async for item in self._run(
            event,
            lambda: self._animation(event, media_effects.drop_frames, keep_every),
            busy=f"⏱ 正在每 {keep_every} 帧留 1 帧…",
            action="drop_frames",
        ):
            yield item

    @filter.command("补帧", alias={"插帧", "加帧"}, priority=10)
    async def cmd_interpolate(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """补帧 [倍数] — 在相邻帧之间插入过渡帧，让动作更顺，默认 2 倍。"""

        factor = parse_bounded_int(self._args(event), 2, 2, 4)
        async for item in self._run(
            event,
            lambda: self._animation(event, media_effects.interpolate_frames, factor),
            busy=f"⏱ 正在补出 {factor} 倍过渡帧…",
            action="interpolate",
        ):
            yield item

    @filter.command("定循环", alias={"循环次数", "设置循环"}, priority=10)
    async def cmd_loop(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """定循环 [次数] — 0 表示无限循环。"""

        loop = parse_bounded_int(self._args(event), 0, 0, 100)
        async for item in self._run(
            event,
            lambda: self._animation(event, media_effects.set_loop_count, loop),
            busy="⏱ 正在写入循环次数…",
            action="loop",
        ):
            yield item

    # ------------------------------------------------------------------
    # ✂️ 剪辑
    # ------------------------------------------------------------------
    @filter.command("动图裁剪", alias={"gif裁剪"}, priority=10)
    async def cmd_crop(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图裁剪 16:9 / 640x480 / 上边距20 [位置] — 按比例、尺寸或边距裁掉多余画面。"""

        request = parse_animation_crop(self._args(event))

        async def worker() -> Any:
            return await self._animation(
                event,
                crop_animation,
                pass_output_format=False,
                aspect_ratio=request.aspect_ratio,
                target_size=request.target_size,
                margins=request.margins,
                anchor=request.anchor,
            )

        async for item in self._run(event, worker, busy=BUSY_EDIT, action="crop"):
            yield item

    @filter.command("动图截取", alias={"gif截取"}, priority=10)
    async def cmd_trim(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图截取 前10帧 / 后10帧 / 5-20帧 — 只留下你要的那一段。"""

        request = parse_animation_trim(self._args(event))

        async def worker() -> Any:
            return await self._animation(
                event,
                trim_animation,
                pass_output_format=False,
                drop_first=request.drop_first,
                drop_last=request.drop_last,
                keep_range=request.keep_range,
            )

        async for item in self._run(event, worker, busy=BUSY_EDIT, action="trim"):
            yield item

    @filter.command("动图信息", alias={"gif信息", "gif详情", "图片信息"}, priority=10)
    async def cmd_inspect(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图信息 — 报告尺寸、帧数、时长、循环与体积。"""

        async def worker() -> Any:
            settings = self._settings()
            data = await self._load_image(settings, event)
            report = await asyncio.to_thread(inspect_animation, data)
            return event.plain_result(report)

        async for item in self._run(
            event, worker, busy="🔍 正在读取元信息…", action="inspect"
        ):
            yield item

    @filter.command("动图分解", alias={"gif分解", "拆帧"}, priority=10)
    async def cmd_decompose(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图分解 [编号或范围] — 逐帧导出 PNG，例如「动图分解 3-12」。"""

        selection = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            data = await self._load_image(settings, event)
            _, _, _, total, animated = probe_media(data)
            if not animated or total < 2:
                raise MediaOperationError("这张图只有一帧，没什么可分解的")
            indices = parse_frame_selection(selection, total)
            if len(indices) > settings.max_forward_parts:
                raise MediaOperationError(
                    f"一次最多导出 {settings.max_forward_parts} 帧，"
                    f"当前选中 {len(indices)} 帧，试试「动图分解 1-{settings.max_forward_parts}」"
                )
            frames = await render_gate.run_render(
                decompose_animation, data, settings.media_options(), indices
            )
            return self._forward_result(event, "第", frames)

        async for item in self._run(
            event, worker, busy="✂️ 正在逐帧拆开…", action="decompose"
        ):
            yield item

    @filter.command("动图瘦身", alias={"gif压缩", "动图压缩"}, priority=10)
    async def cmd_shrink(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图瘦身 [目标MB] — 逐步降分辨率/减色直到达标，默认瘦到 2 MB。"""

        target_mb = parse_bounded_float(self._args(event), 2.0, 0.1, 30.0)
        target_bytes = int(target_mb * 1024 * 1024)
        async for item in self._run(
            event,
            lambda: self._animation(event, media_effects.shrink_animation, target_bytes),
            busy=f"✂️ 正在压到 {target_mb:g} MB 以内…",
            action="shrink",
        ):
            yield item

    @filter.command("调色板", alias={"优化调色", "gif调色板", "重调色", "palette"}, priority=10)
    async def cmd_palette(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """调色板 [抖动] [色数] [全图] — 用一张全局调色板重绘动图，去色带更干净。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            dither, colors, scope = parse_palette_options(
                args, settings.palette_default_dither
            )
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                ffmpeg_ops.optimise_palette,
                data,
                settings.media_options(),
                dither=dither,
                colors=colors,
                scope=scope,
                output_format=self._animation_target(data, settings),
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="✂️ 正在重算调色板…", action="palette"
        ):
            yield item

    @filter.command("转格式", alias={"格式转换"}, priority=10)
    async def cmd_convert(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """转格式 gif / apng / webp / png / jpg — 在容器之间互转。"""

        target = parse_output_format(self._args(event))
        async for item in self._run(
            event,
            lambda: self._animation(
                event, media_effects.convert_format, target, pass_output_format=False
            ),
            busy=f"✂️ 正在转成 {target}…",
            action="convert",
        ):
            yield item

    # ------------------------------------------------------------------
    # ⟲ 变换
    # ------------------------------------------------------------------
    @filter.command("反色", alias={"负片"}, priority=10)
    async def cmd_invert(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """反色 — 反转所有通道，做出负片效果。"""

        async for item in self._effect_command(event, "invert", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("顺时针", alias={"右转"}, priority=10)
    async def cmd_rotate_cw(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """顺时针 — 整张图顺时针转 90°。"""

        async for item in self._effect_command(event, "rotate_cw", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("逆时针", alias={"左转"}, priority=10)
    async def cmd_rotate_ccw(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """逆时针 — 整张图逆时针转 90°。"""

        async for item in self._effect_command(event, "rotate_ccw", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("旋转", alias={"任意旋转"}, priority=10)
    async def cmd_rotate(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """旋转 [角度] — 正数顺时针，画布会自动放大以免切角。"""

        angle = parse_bounded_float(self._args(event), 90.0, -360.0, 360.0)
        async for item in self._effect_command(
            event, "rotate", {"angle": angle}, busy=f"⟲ 正在旋转 {angle:g}°…"
        ):
            yield item

    @filter.command("左右翻转", alias={"水平翻转"}, priority=10)
    async def cmd_flip_h(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """左右翻转 — 沿垂直轴镜像。"""

        async for item in self._effect_command(event, "flip_h", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("上下翻转", alias={"垂直翻转"}, priority=10)
    async def cmd_flip_v(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """上下翻转 — 沿水平轴镜像。"""

        async for item in self._effect_command(event, "flip_v", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("左对称", priority=10)
    async def cmd_mirror_left(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """左对称 — 用左半边拼出完整画面。"""

        async for item in self._effect_command(event, "mirror_left", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("右对称", priority=10)
    async def cmd_mirror_right(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """右对称 — 用右半边拼出完整画面。"""

        async for item in self._effect_command(event, "mirror_right", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("上对称", priority=10)
    async def cmd_mirror_top(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """上对称 — 用上半边拼出完整画面。"""

        async for item in self._effect_command(event, "mirror_top", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("下对称", priority=10)
    async def cmd_mirror_bottom(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """下对称 — 用下半边拼出完整画面。"""

        async for item in self._effect_command(event, "mirror_bottom", busy=BUSY_TRANSFORM):
            yield item

    @filter.command("缩放", alias={"改尺寸", "resize"}, priority=10)
    async def cmd_scale(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """缩放 0.5 / 320x240 / 宽480 — 按比例或目标尺寸重排画面。"""

        ratio, (width, height) = parse_scale_spec(self._args(event))
        params: dict[str, Any] = {}
        if ratio is not None:
            params["ratio"] = ratio
        if width is not None:
            params["width"] = width
        if height is not None:
            params["height"] = height
        if not params:
            params["ratio"] = 0.5
        async for item in self._effect_command(
            event, "scale", params, busy="⟲ 正在重排尺寸…"
        ):
            yield item

    # ------------------------------------------------------------------
    # ✦ 滤镜
    # ------------------------------------------------------------------
    @filter.command("线稿", alias={"图片转线稿", "描线"}, priority=10)
    async def cmd_line_art(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """线稿 [强度] — 提取边缘做成手绘线稿，强度 1~6。"""

        contrast = parse_bounded_float(self._args(event), 3.0, 1.0, 6.0)
        async for item in self._effect_command(
            event, "line_art", {"contrast": contrast}, busy="✦ 正在描线…"
        ):
            yield item

    @filter.command("做旧", alias={"表情包做旧", "包浆"}, priority=10)
    async def cmd_age(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """做旧 [次数] — 模拟反复转发的包浆感，次数 1~50。"""

        settings = self._settings()
        times = parse_bounded_int(self._args(event), settings.age_default_times, 1, 50)

        async def worker() -> Any:
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                age_image, data, times, settings.media_options()
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy=f"✦ 正在包浆 {times} 轮…", action="age"
        ):
            yield item

    @filter.command("黑白", alias={"灰度"}, priority=10)
    async def cmd_grayscale(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """黑白 — 去掉颜色只留明暗。"""

        async for item in self._effect_command(event, "grayscale"):
            yield item

    @filter.command("怀旧", alias={"复古", "泛黄"}, priority=10)
    async def cmd_sepia(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """怀旧 [强度] — 加一层泛黄的旧照片色调。"""

        strength = parse_bounded_float(self._args(event), 1.0, 0.1, 1.0)
        async for item in self._effect_command(event, "sepia", {"strength": strength}):
            yield item

    @filter.command("模糊", alias={"高斯模糊"}, priority=10)
    async def cmd_blur(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """模糊 [强度] — 高斯模糊，半径 0.4~30。"""

        radius = parse_bounded_float(self._args(event), 4.0, 0.4, 30.0)
        async for item in self._effect_command(event, "blur", {"radius": radius}):
            yield item

    @filter.command("像素化", alias={"马赛克"}, priority=10)
    async def cmd_pixelate(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """像素化 [块大小] — 打成马赛克，块 2~96。"""

        block = parse_bounded_int(self._args(event), 12, 2, 96)
        async for item in self._effect_command(event, "pixelate", {"block": block}):
            yield item

    @filter.command("锐化", priority=10)
    async def cmd_sharpen(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """锐化 [强度] — 提高边缘对比，强度 0.1~6。"""

        strength = parse_bounded_float(self._args(event), 2.0, 0.1, 6.0)
        async for item in self._effect_command(event, "sharpen", {"strength": strength}):
            yield item

    @filter.command("调色", alias={"调整"}, priority=10)
    async def cmd_adjust(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """调色 亮度1.2 对比0.9 饱和1.5 — 四个通道任意组合，1 为原样。"""

        params = parse_adjustments(self._args(event))
        async for item in self._effect_command(event, "adjust", params, busy="✦ 正在调色…"):
            yield item

    @filter.command("故障", alias={"glitch", "信号故障"}, priority=10)
    async def cmd_glitch(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """故障 [强度] — RGB 错位加行位移，强度 1~10。"""

        intensity = parse_bounded_int(self._args(event), 5, 1, 10)
        async for item in self._effect_command(
            event, "glitch", {"intensity": intensity}, busy="✦ 正在制造信号故障…"
        ):
            yield item

    @filter.command("浮雕", priority=10)
    async def cmd_emboss(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """浮雕 — 做出金属压印质感。"""

        async for item in self._effect_command(event, "emboss"):
            yield item

    @filter.command("描边", alias={"加边框", "画框"}, priority=10)
    async def cmd_border(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """描边 [粗细] [颜色] — 例如「描边 12 白色」。"""

        args = self._args(event)
        width = parse_bounded_int(args, 12, 1, 200)
        color = parse_color(args, (255, 255, 255, 255))
        async for item in self._effect_command(
            event, "border", {"width": width, "color": color}, busy="✦ 正在加边框…"
        ):
            yield item

    @filter.command("圆角", priority=10)
    async def cmd_rounded(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """圆角 [半径] — 半径按短边百分比，1~50。"""

        percent = parse_bounded_int(self._args(event), 18, 1, 50)
        async for item in self._effect_command(event, "rounded", {"percent": percent}):
            yield item

    @filter.command("裁圆", alias={"圆形", "圆形裁剪"}, priority=10)
    async def cmd_circle(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """裁圆 — 裁成正圆，背景透明。"""

        async for item in self._effect_command(event, "circle"):
            yield item

    @filter.command("抠白", alias={"去白底", "白底透明"}, priority=10)
    async def cmd_dewhite(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """抠白 [容差] [全图] — 抠掉白底，容差 0~90，默认只动外围背景。"""

        args = self._args(event)
        tolerance = parse_bounded_int(args, 24, 0, 90)
        scope = "all" if any(word in args for word in ("全图", "整张", "全部", "all")) else "edge"
        async for item in self._effect_command(
            event,
            "dewhite",
            {"tolerance": tolerance, "scope": scope},
            busy="✦ 正在抠掉白底…",
        ):
            yield item

    # ------------------------------------------------------------------
    # ✎ 文字与字符
    # ------------------------------------------------------------------
    @filter.command("配字", alias={"加字", "字幕", "caption"}, priority=10)
    async def cmd_caption(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """配字 文字内容 [位置] [排版] — 位置写 上/中/下/四角/平铺，排版写 内嵌/底板/渐隐/色带。"""

        text, position, layout = split_caption_style(self._args(event))
        if not text:
            yield event.plain_result(
                "✎ 想写什么？例如「配字 这就是命 下方 底板」——排版可选 内嵌 / 底板 / 渐隐 / 色带"
            )
            event.stop_event()
            return
        settings = self._settings()
        params: dict[str, Any] = {
            "text": text,
            "position": position,
            "layout": layout,
            "font_hint": await self._text_font_hint(settings),
        }
        async for item in self._effect_command(
            event, "caption", params, busy=BUSY_TEXT
        ):
            yield item

    @filter.command("水印", alias={"打水印"}, priority=10)
    async def cmd_watermark(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """水印 文字内容 [位置] [透明度] — 位置写「平铺」可斜向铺满整图。"""

        text, position, opacity = parse_watermark(self._args(event))
        if not text:
            yield event.plain_result("✎ 水印写什么？例如「水印 @爱丽丝 平铺 40」")
            event.stop_event()
            return
        settings = self._settings()
        params: dict[str, Any] = {
            "text": text,
            "position": position,
            "opacity": opacity,
            "font_hint": await self._text_font_hint(settings),
        }
        async for item in self._effect_command(event, "watermark", params, busy=BUSY_TEXT):
            yield item

    def _char_art_options(self, args: str, settings: RuntimeSettings) -> dict[str, Any]:
        """Shared parsing for 字符画 / 字符文本."""

        columns = parse_bounded_int(
            args,
            settings.char_art_default_width,
            char_art.MIN_COLUMNS,
            char_art.MAX_COLUMNS,
        )
        ramp: str | None = None
        for word in RAMP_WORDS:
            if word in args:
                ramp = word
                break
        return {
            "columns": columns,
            "ramp": ramp,
            "colored": any(token in args for token in ("彩色", "上色", "color")),
            "invert": any(token in args for token in ("反相", "反转", "invert")),
        }

    @filter.command("字符画", alias={"charpic", "ascii", "文字画"}, priority=10)
    async def cmd_char_art(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """字符画 [宽度] [标准|精细|方块|简约] [彩色] — 输出字符拼成的图片，动图逐帧处理。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            options = self._char_art_options(args, settings)
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                char_art.character_art,
                data,
                settings.media_options(),
                columns=options["columns"],
                ramp=options["ramp"],
                colored=options["colored"],
                invert=options["invert"],
                font_hint=settings.char_art_font_path or None,
                output_format=self._animation_target(data, settings),
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="✎ 正在把像素换成字符…", action="char_art"
        ):
            yield item

    @filter.command("字符文本", alias={"ascii文本", "字符画文本"}, priority=10)
    async def cmd_char_text(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """字符文本 [宽度] — 输出可直接复制的纯文本字符画（宽度上限 90）。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            options = self._char_art_options(args, settings)
            data = await self._load_image(settings, event)
            text = await render_gate.run_render(
                char_art.character_text,
                data,
                settings.media_options(),
                columns=min(options["columns"], char_art.MAX_TEXT_COLUMNS),
                ramp=options["ramp"],
                invert=options["invert"],
            )
            return event.plain_result(text)

        async for item in self._run(
            event, worker, busy="✎ 正在生成纯文本字符画…", action="char_text"
        ):
            yield item

    # ------------------------------------------------------------------
    # ▦ 合成
    # ------------------------------------------------------------------
    @filter.command("转动图", alias={"图片转gif", "单图转gif"}, priority=10)
    async def cmd_to_gif(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """转动图 [每帧时长] — 把一张静图封装成最小可用动图（适合当表情包）。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            duration = parse_duration_ms(args, settings.default_frame_duration_ms)
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                make_single_image_gif,
                data,
                duration,
                settings.default_gif_frames,
                settings.media_options(),
            )
            return self._image_result(event, note, result)

        async for item in self._run(event, worker, busy=BUSY_COMPOSE, action="to_gif"):
            yield item

    @filter.command("精灵图", alias={"合成1gif", "合成2gif", "序列图合成"}, priority=10)
    async def cmd_sprite_sheet(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """精灵图 [行x列] [时长] [边距] — 把一张序列图切格后按顺序播放。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            rows, columns = parse_grid(
                args, (settings.default_grid_rows, settings.default_grid_columns)
            )
            duration = parse_duration_ms(args, settings.default_frame_duration_ms)
            margins = parse_margins(args)
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                sprite_sheet_to_animation,
                data,
                rows,
                columns,
                duration,
                settings.media_options(),
                settings.animation_output_format,
                margins,
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="▦ 正在按格子重排序列…", action="sprite_sheet"
        ):
            yield item

    @filter.command("多图合成", alias={"多图合成gif", "图片合成gif"}, priority=10)
    async def cmd_multi_gif(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """多图合成 [每帧时长] — 一条消息里放多张图，按顺序串成动图。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            duration = parse_duration_ms(args, settings.default_frame_duration_ms)
            images = await self._resolver(settings).load_all_images(event)
            if len(images) < 2:
                raise MediaOperationError("至少要两张图，把它们放在同一条消息里再发一次")
            result, note = await render_gate.run_render(
                multi_image_to_gif, images, duration, settings.media_options()
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="▦ 正在串成动图…", action="multi_gif"
        ):
            yield item

    @filter.command("拼图", alias={"拼接", "长图"}, priority=10)
    async def cmd_collage(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """拼图 [横|竖|行x列] [间距] — 多张图拼成一张，横=一行，竖=一列。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            images = await self._resolver(settings).load_all_images(event)
            if len(images) < 2:
                raise MediaOperationError("至少要两张图才拼得起来")
            rows, columns, gap = parse_collage_layout(args, len(images))
            result, note = await render_gate.run_render(
                media_effects.collage_images,
                images,
                settings.media_options(),
                rows,
                columns,
                gap,
            )
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="▦ 正在拼版…", action="collage"
        ):
            yield item

    @filter.command("切图", alias={"裁剪", "网格切图", "九宫格"}, priority=10)
    async def cmd_grid(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """切图 [行x列] [边距] — 切成九宫格之类的碎片，用合并转发送回。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            rows, columns = parse_grid(args, (3, 3))
            if rows * columns > settings.max_forward_parts:
                raise MediaOperationError(
                    f"一次最多切 {settings.max_forward_parts} 块，{rows}×{columns} 太多了"
                )
            data = await self._load_image(settings, event)
            parts = await render_gate.run_render(
                crop_grid,
                data,
                rows,
                columns,
                parse_margins(args),
                settings.max_forward_parts,
                settings.media_options(),
            )
            return self._forward_result(event, "碎片", parts)

        async for item in self._run(
            event, worker, busy="▦ 正在切格子…", action="grid"
        ):
            yield item

    @filter.command("导出精灵图", alias={"雪碧图", "帧序列图"}, priority=10)
    async def cmd_to_sprite(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """导出精灵图 [列数] — 把动图摊平成一张网格贴图，方便二次编辑。"""

        args = self._args(event)
        columns = parse_bounded_int(args, 0, 0, 24) or None
        async for item in self._run(
            event,
            lambda: self._animation(
                event,
                media_effects.animation_to_sprite_sheet,
                pass_output_format=False,
                columns=columns,
            ),
            busy="▦ 正在摊平成贴图…",
            action="to_sprite",
        ):
            yield item

    @filter.command("视频转动图", alias={"视频转gif"}, priority=10)
    async def cmd_video_to_gif(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """视频转动图 [0-3秒] [fps 12] [缩放0.6] — 截一段视频转成动图。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            start, end, fps, scale = parse_video_options(
                args, settings.video_default_fps, settings.video_default_scale
            )
            path, temporary = await self._resolver(settings).load_video_path(event)
            try:
                result, note = await render_gate.run_render(
                    video_to_animation,
                    path,
                    start,
                    end,
                    fps,
                    scale,
                    settings.media_options(),
                    settings.animation_output_format,
                    settings.video_max_duration_seconds,
                    dither=settings.video_gif_dither,
                )
            finally:
                if temporary:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:  # pragma: no cover - locked file
                        logger.warning("[%s] 临时视频删不掉：%s", PLUGIN_ID, path)
            return self._image_result(event, note, result)

        async for item in self._run(
            event, worker, busy="▦ 正在抽帧转码…", action="video_to_gif"
        ):
            yield item

    @filter.command("动图转视频", alias={"gif转mp4", "动图转mp4"}, priority=10)
    async def cmd_to_video(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """动图转视频 [mp4|webm] [fps] — 导出视频，体积通常比原动图小很多。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            container, rest = parse_video_container(args, settings.video_clip_format)
            fps = parse_bounded_int(rest, 0, 0, 60) or None
            data = await self._load_image(settings, event)
            result, note = await render_gate.run_render(
                media_effects.animation_to_video,
                data,
                settings.media_options(),
                fps=fps,
                container=container,
            )
            path = await asyncio.to_thread(self._write_temp, result, "." + container)
            return event.chain_result(
                [Comp.Plain(note), Comp.Video.fromFileSystem(str(path))]
            )

        async for item in self._run(
            event, worker, busy="▦ 正在转码成视频…", action="to_video"
        ):
            yield item

    @filter.command(
        "视频剪辑",
        alias={"视频截取", "剪视频", "视频转mp4", "剪辑视频"},
        priority=10,
    )
    async def cmd_video_clip(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """视频剪辑 [0-8秒] [缩放0.8] [静音] — 剪一段本地视频并重新压制。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            start, end, scale, mute = parse_clip_options(
                args, settings.video_default_scale
            )
            path, temporary = await self._resolver(settings).load_video_path(event)
            try:
                result, note = await render_gate.run_render(
                    ffmpeg_ops.video_clip,
                    path,
                    start=start,
                    end=end,
                    scale=scale,
                    mute=mute,
                    container=settings.video_clip_format,
                    max_duration=settings.video_clip_max_seconds,
                    max_output_bytes=settings.max_output_bytes,
                )
            finally:
                if temporary:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:  # pragma: no cover - locked file
                        logger.warning("[%s] 临时视频删不掉：%s", PLUGIN_ID, path)
            suffix = "." + settings.video_clip_format
            clip = await asyncio.to_thread(self._write_temp, result, suffix)
            return event.chain_result(
                [Comp.Plain(note), Comp.Video.fromFileSystem(str(clip))]
            )

        async for item in self._run(
            event, worker, busy="▦ 正在剪辑视频…", action="video_clip"
        ):
            yield item

    # ------------------------------------------------------------------
    # ✧ 工具箱
    # ------------------------------------------------------------------
    def _command_prefix(self) -> str:
        """Best-effort wake prefix so the help card matches the deployment."""

        try:
            config = self.context.get_config()
        except Exception:  # pragma: no cover - host specific
            return "/"
        getter = getattr(config, "get", None)
        prefixes = getter("wake_prefix", None) if callable(getter) else None
        if isinstance(prefixes, str):
            return prefixes or "/"
        if isinstance(prefixes, (list, tuple)) and prefixes:
            first = str(prefixes[0] or "").strip()
            return first or "/"
        return "/"

    @filter.command(
        "工具箱",
        alias={
            "gif工具箱",
            "工具箱帮助",
            "gif工具箱帮助",
            "gif速查",
            "动图速查",
            "爱丽丝的GIF工具箱帮助",
        },
        priority=10,
    )
    async def cmd_toolbox(self, event: AstrMessageEvent) -> AsyncIterator[Any]:
        """工具箱 [主题 名称] — 发一张全指令速查卡，可指定 6 套主题之一。"""

        args = self._args(event)

        async def worker() -> Any:
            settings = self._settings()
            requested = clean(args.replace("主题", " ").replace("theme", " "))
            theme = resolve_theme(requested or settings.card_theme)
            card = await self._render_help_card(settings, theme.key)
            if card is None:
                return event.plain_result(
                    catalog.plain_text_help(self._command_prefix())
                )
            return self._image_result(
                event,
                f"✧ {PLUGIN_DISPLAY_NAME} {PLUGIN_VERSION} · {theme.name}"
                f"（{catalog.command_count()} 条指令 / {catalog.category_count()} 个分类）",
                card,
            )

        async for item in self._run(
            event, worker, busy=None, action="toolbox", failure="速查卡渲染失败了"
        ):
            yield item
