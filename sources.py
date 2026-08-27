"""Message-source resolution and safe fetching for Alice's GIF Toolbox.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.

This module knows how to dig an image or video out of an AstrBot message chain
(including reply chains and forward nodes) and how to turn the resulting
reference into bytes without letting a remote URL reach the host's private
network.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import re
import socket
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlparse

import aiohttp
import astrbot.api.message_components as Comp
from astrbot.api import logger

from .media_ops import MediaOperationError
from .settings import RuntimeSettings

PLUGIN_ID = "astrbot_plugin_gif_toolbox"
USER_AGENT = "Mozilla/5.0 (compatible; AstrBot Alice GIF Toolbox)"
ACCEPT_HEADER = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
MAX_REDIRECTS = 5
DOWNLOAD_CHUNK = 64 * 1024


@dataclass(frozen=True)
class SourceCandidate:
    """An image/video reference extracted from an AstrBot message component."""

    reference: str
    component: Any | None
    origin: str


def message_chain(event: Any) -> list[Any]:
    """Return the event's message component list across AstrBot revisions."""

    getter = getattr(event, "get_messages", None)
    if callable(getter):
        messages = getter()
        if isinstance(messages, list):
            return messages
    message_obj = getattr(event, "message_obj", None)
    messages = getattr(message_obj, "message", [])
    return messages if isinstance(messages, list) else []


def walk_components(items: Iterable[Any]) -> Iterator[Any]:
    """Yield nested message components, descending into replies and forwards."""

    for item in items:
        if isinstance(item, Comp.Reply):
            chain = getattr(item, "chain", None)
            if isinstance(chain, list):
                yield from walk_components(chain)
            continue
        if isinstance(item, Comp.Nodes):
            for node in getattr(item, "nodes", []) or []:
                content = getattr(node, "content", None)
                if isinstance(content, list):
                    yield from walk_components(content)
            continue
        if isinstance(item, Comp.Node):
            content = getattr(item, "content", None)
            if isinstance(content, list):
                yield from walk_components(content)
            continue
        if isinstance(item, dict):
            kind = str(item.get("type", "")).lower()
            data = item.get("data")
            if kind == "reply":
                chain = (data or {}).get("chain") if isinstance(data, dict) else item.get("chain")
                if isinstance(chain, list):
                    yield from walk_components(chain)
                continue
            if kind in {"node", "nodes", "forward"}:
                nested: list[Any] = []
                for container in (data if isinstance(data, dict) else {}, item):
                    for key in ("content", "messages", "chain"):
                        value = container.get(key)
                        if isinstance(value, list):
                            nested.append(value)
                for children in nested:
                    yield from walk_components(children)
                continue
        yield item


def refs_from_component(item: Any, expected_type: str) -> list[str]:
    """Return all plausible source fields from a component or adapter dict."""

    refs: list[str] = []
    if isinstance(item, dict):
        kind = str(item.get("type", "")).lower()
        if kind and kind != expected_type:
            return refs
        data = item.get("data")
        data = data if isinstance(data, dict) else {}
        for container in (data, item):
            for key in ("path", "file", "url"):
                value = container.get(key)
                if isinstance(value, str) and value.strip():
                    refs.append(value.strip())
    else:
        component_type = getattr(getattr(item, "type", None), "value", getattr(item, "type", ""))
        if component_type and str(component_type).lower() != expected_type:
            return refs
        for key in ("path", "file", "url"):
            value = getattr(item, key, None)
            if isinstance(value, str) and value.strip():
                refs.append(value.strip())

    unique: list[str] = []
    seen: set[str] = set()
    for reference in refs:
        if reference not in seen:
            unique.append(reference)
            seen.add(reference)
    return unique


def collect_sources(event: Any, expected_type: str) -> list[SourceCandidate]:
    """Collect every distinct image/video reference in the event, in order."""

    candidates: list[SourceCandidate] = []
    seen: set[str] = set()
    component_class = Comp.Image if expected_type == "image" else Comp.Video
    for item in walk_components(message_chain(event)):
        if not isinstance(item, (component_class, dict)):
            continue
        for reference in refs_from_component(item, expected_type):
            if reference in seen:
                continue
            seen.add(reference)
            candidates.append(
                SourceCandidate(
                    reference=reference,
                    component=item if isinstance(item, component_class) else None,
                    origin=expected_type,
                )
            )
    return candidates


def at_target_id(event: Any) -> str | None:
    """Return a numeric @ target suitable for the QQ avatar endpoint."""

    for item in walk_components(message_chain(event)):
        if isinstance(item, Comp.At):
            containers: tuple[Any, ...] = (item,)
        elif isinstance(item, dict) and str(item.get("type", "")).lower() in {"at", "mention"}:
            data = item.get("data")
            containers = (data, item) if isinstance(data, dict) else (item,)
        else:
            continue
        for container in containers:
            for key in ("qq", "target", "user_id", "id"):
                value = container.get(key) if isinstance(container, dict) else getattr(container, key, None)
                target = str(value).strip() if value is not None else ""
                if target.isdecimal():
                    return target
    return None


def at_avatar_candidate(event: Any) -> SourceCandidate | None:
    """Build an avatar URL candidate for an @ mention on QQ-family adapters."""

    # The qlogo endpoint identifies users by QQ number. Only follow this path
    # when the event carries an adapter bot, so numeric IDs from other
    # platforms are never mistaken for QQ accounts.
    if getattr(event, "bot", None) is None:
        return None
    target = at_target_id(event)
    if target is None:
        return None
    return SourceCandidate(
        reference=f"https://q1.qlogo.cn/g?b=qq&nk={quote(target, safe='')}&s=640",
        component=None,
        origin="at-avatar",
    )


def local_path_from_reference(reference: str) -> Path | None:
    """Resolve an existing ordinary or file:// path without treating it as a URL."""

    try:
        plain_path = Path(reference)
        if plain_path.is_file():
            return plain_path
    except (OSError, ValueError):
        # Very long Base64 strings and malformed file identifiers are not
        # filesystem paths; let their dedicated resolvers handle them.
        pass
    try:
        parsed = urlparse(reference)
    except ValueError:
        return None
    if parsed.scheme.lower() != "file":
        return None
    raw_path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc not in {"", "localhost"}:
        raw_path = f"//{parsed.netloc}{raw_path}"
    if re.match(r"^/[A-Za-z]:[\\/]", raw_path):
        raw_path = raw_path[1:]
    try:
        path = Path(raw_path)
        return path if path.is_file() else None
    except (OSError, ValueError):
        return None


def decode_inline_data(reference: str, size_limit: int) -> bytes | None:
    """Decode base64:// or data: URIs, enforcing the configured size limit."""

    payload = ""
    if reference.startswith("base64://"):
        payload = reference.removeprefix("base64://")
    elif reference.startswith("data:") and ";base64," in reference:
        payload = reference.split(";base64,", 1)[1]
    if not payload:
        return None
    try:
        decoded = base64.b64decode(payload, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise MediaOperationError("图片 Base64 数据无效") from exc
    if len(decoded) > size_limit:
        raise MediaOperationError("图片超过插件配置的输入体积限制")
    return decoded


def _is_blocked_address(host: str) -> bool:
    """Return True when the literal address is not a routable public address."""

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


async def assert_public_url(url: str, allow_private_network: bool) -> None:
    """Reject URLs that point at the host's own network unless explicitly allowed.

    Without this guard an attacker could ask the bot to "process" an image at
    http://127.0.0.1:6185/... and use the error message as an oracle for
    internal services. Both literal addresses and DNS answers are checked.
    """

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise MediaOperationError("只支持 http/https 链接")
    hostname = parsed.hostname
    if not hostname:
        raise MediaOperationError("链接缺少主机名")
    if allow_private_network:
        return
    if hostname.lower() in {"localhost", "localhost.localdomain"} or hostname.lower().endswith(".localhost"):
        raise MediaOperationError("出于安全考虑，插件不会访问内网或本机地址")
    if _is_blocked_address(hostname):
        raise MediaOperationError("出于安全考虑，插件不会访问内网或本机地址")
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, port, 0, socket.SOCK_STREAM
        )
    except OSError as exc:
        raise MediaOperationError("无法解析链接的域名") from exc
    for info in infos:
        candidate = info[4][0]
        if _is_blocked_address(str(candidate)):
            raise MediaOperationError("出于安全考虑，插件不会访问内网或本机地址")


class MediaSourceResolver:
    """Turn message components into bytes, with bounded and guarded downloads."""

    def __init__(self, settings: RuntimeSettings) -> None:
        self.settings = settings

    async def download_http(self, reference: str) -> bytes:
        """Fetch a URL, validating every redirect hop against the SSRF guard."""

        settings = self.settings
        timeout = aiohttp.ClientTimeout(total=settings.timeout_seconds)
        headers = {"User-Agent": USER_AGENT, "Accept": ACCEPT_HEADER}
        url = reference
        try:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=True) as session:
                for _ in range(MAX_REDIRECTS + 1):
                    await assert_public_url(url, settings.allow_private_network)
                    async with session.get(url, headers=headers, allow_redirects=False) as response:
                        if response.status in {301, 302, 303, 307, 308}:
                            location = response.headers.get("Location")
                            if not location:
                                raise MediaOperationError("图片下载失败（重定向缺少目标）")
                            url = urljoin(url, location)
                            continue
                        if response.status < 200 or response.status >= 300:
                            raise MediaOperationError(f"图片下载失败（HTTP {response.status}）")
                        content_length = response.content_length
                        if content_length is not None and content_length > settings.max_input_bytes:
                            raise MediaOperationError("图片超过插件配置的输入体积限制")
                        content = bytearray()
                        async for chunk in response.content.iter_chunked(DOWNLOAD_CHUNK):
                            content.extend(chunk)
                            if len(content) > settings.max_input_bytes:
                                raise MediaOperationError("图片超过插件配置的输入体积限制")
                        if not content:
                            raise MediaOperationError("图片下载结果为空")
                        return bytes(content)
                raise MediaOperationError("图片下载失败（重定向次数过多）")
        except MediaOperationError:
            raise
        except asyncio.TimeoutError as exc:
            raise MediaOperationError("图片下载超时") from exc
        except aiohttp.ClientError as exc:
            raise MediaOperationError("图片下载连接失败") from exc

    async def resolve_onebot_file(self, event: Any, file_id: str) -> bytes | None:
        """Ask a OneBot-compatible adapter to expand a file ID when available."""

        api = getattr(getattr(event, "bot", None), "api", None)
        call_action = getattr(api, "call_action", None)
        if not callable(call_action):
            return None
        try:
            result = await call_action("get_file", file_id=file_id)
        except Exception as exc:
            logger.debug("[%s] adapter could not resolve file id %r: %s", PLUGIN_ID, file_id, exc)
            return None
        if not isinstance(result, dict):
            return None
        for key in ("path", "file", "url"):
            expanded = result.get(key)
            if not isinstance(expanded, str) or not expanded or expanded == file_id:
                continue
            try:
                return await self.read_reference(event, expanded, allow_file_id=False)
            except MediaOperationError:
                continue
        return None

    async def read_reference(
        self,
        event: Any,
        reference: str,
        *,
        allow_file_id: bool = True,
    ) -> bytes:
        """Resolve a single reference into bytes."""

        inline = decode_inline_data(reference, self.settings.max_input_bytes)
        if inline is not None:
            return inline

        path = local_path_from_reference(reference)
        if path is not None:
            try:
                if path.stat().st_size > self.settings.max_input_bytes:
                    raise MediaOperationError("图片超过插件配置的输入体积限制")
                return await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                raise MediaOperationError("读取本地图片失败") from exc

        try:
            scheme = urlparse(reference).scheme.lower()
        except ValueError:
            scheme = ""
        if scheme in {"http", "https"}:
            return await self.download_http(reference)

        if allow_file_id:
            resolved = await self.resolve_onebot_file(event, reference)
            if resolved is not None:
                return resolved
        raise MediaOperationError("图片来源不是可访问的 URL、文件路径或 Base64 数据")

    async def load_image(self, event: Any) -> bytes:
        """Load the first usable image, falling back to an @ target's avatar."""

        candidates = collect_sources(event, "image")
        if not candidates and self.settings.enable_at_avatar:
            avatar = at_avatar_candidate(event)
            if avatar is not None:
                candidates = [avatar]
        if not candidates:
            raise MediaOperationError("没找到图片。直接发图、引用带图的消息，或者 @ 一位 QQ 用户都可以")
        errors: list[str] = []
        for candidate in candidates:
            try:
                return await self.read_reference(event, candidate.reference)
            except MediaOperationError as exc:
                errors.append(f"{candidate.reference[:80]!r}: {exc}")
        logger.warning("[%s] no usable image source: %s", PLUGIN_ID, "; ".join(errors))
        raise MediaOperationError("拿不到图片，可能已经过期了，重新发一次原图试试")

    async def load_all_images(self, event: Any) -> list[bytes]:
        """Load every image in the event, up to the configured cap."""

        candidates = collect_sources(event, "image")[: self.settings.max_multi_images]
        if not candidates:
            raise MediaOperationError("没找到图片。直接发图或引用带图的消息都可以")
        results = await asyncio.gather(
            *(self.read_reference(event, candidate.reference) for candidate in candidates),
            return_exceptions=True,
        )
        images: list[bytes] = []
        errors: list[str] = []
        for candidate, result in zip(candidates, results, strict=True):
            if isinstance(result, bytes):
                images.append(result)
            else:
                errors.append(f"{candidate.reference[:80]!r}: {result}")
        if not images:
            logger.warning("[%s] all image downloads failed: %s", PLUGIN_ID, "; ".join(errors))
            raise MediaOperationError("一张图都没拿到，可能已经过期了，重新发一次原图试试")
        if errors:
            logger.info("[%s] skipped %d unavailable image source(s)", PLUGIN_ID, len(errors))
        return images

    async def load_video_path(self, event: Any) -> tuple[Path, bool]:
        """Return a local video path plus whether the caller must delete it."""

        candidates = collect_sources(event, "video")
        if not candidates:
            raise MediaOperationError("没找到视频。引用视频消息，或者和指令一起发视频")
        errors: list[str] = []
        for candidate in candidates:
            local_path = local_path_from_reference(candidate.reference)
            if local_path is not None:
                try:
                    size = local_path.stat().st_size
                except OSError as exc:
                    errors.append(f"{candidate.reference[:80]!r}: {exc}")
                    continue
                if size > self.settings.max_input_bytes:
                    raise MediaOperationError("视频超过插件配置的输入体积限制")
                return local_path, False
            try:
                content = await self.read_reference(event, candidate.reference)
            except MediaOperationError as exc:
                errors.append(f"{candidate.reference[:80]!r}: {exc}")
                continue
            suffix = Path(urlparse(candidate.reference).path).suffix or ".mp4"
            if len(suffix) > 8 or not re.fullmatch(r"\.[A-Za-z0-9]+", suffix):
                suffix = ".mp4"
            handle = tempfile.NamedTemporaryFile(prefix=f"{PLUGIN_ID}_", suffix=suffix, delete=False)
            path = Path(handle.name)
            try:
                handle.write(content)
                handle.close()
                return path, True
            except OSError as exc:
                handle.close()
                path.unlink(missing_ok=True)
                raise MediaOperationError("保存临时视频文件失败") from exc
        logger.warning("[%s] no usable video source: %s", PLUGIN_ID, "; ".join(errors))
        raise MediaOperationError("拿不到视频，确认一下视频没过期再试")
