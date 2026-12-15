"""Edit GIF frame delays without decoding or requantizing image pixels.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

from collections.abc import Callable


def retime_gif(
    data: bytes,
    factor: float,
    *,
    max_side: int,
    max_frames: int,
    max_colors: int,
    max_pixels: float,
    max_bytes: int,
    allow_frame_drop: bool,
    check: Callable[[], None],
) -> tuple[bytes, int, int] | None:
    """Return bytes and old/new durations, or defer to the regular encoder.

    Only timing changes. Preserve compressed image blocks, partial-frame
    disposal, local palettes, transparency, loop count and comments exactly.
    Limits are checked before accepting this path. A smaller requested output
    size or frame skipping still uses the regular processing pipeline.
    """
    if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a") or len(data) > max_bytes:
        return None
    width = int.from_bytes(data[6:8], "little")
    height = int.from_bytes(data[8:10], "little")
    if not width or not height or max(width, height) > max_side:
        return None

    def palette_size(packed: int) -> int:
        return 1 << ((packed & 7) + 1) if packed & 128 else 0

    def skip_blocks(offset: int) -> int:
        while offset < len(data):
            count = data[offset]
            offset += 1
            if not count:
                return offset
            offset += count
        raise IndexError("Truncated GIF sub-blocks")

    colors = palette_size(data[10])
    if colors > max_colors:
        return None
    position = 13 + 3 * colors
    control = None
    edits = []
    old_total = new_total = 0
    frames = 0
    try:
        while position < len(data):
            check()
            kind = data[position]
            if kind == 0x3B:
                if frames < 2:
                    return None
                if allow_frame_drop and new_total > old_total / factor:
                    return None
                # A missing graphic control extension needs an eight-byte one.
                if len(data) + sum(8 for _, count, _ in edits if not count) > max_bytes:
                    return None
                out = bytearray()
                start = 0
                for offset, count, replacement in edits:
                    out.extend(data[start:offset])
                    out.extend(replacement)
                    start = offset + count
                out.extend(data[start:])
                return bytes(out), old_total, new_total
            if kind == 0x21:
                label = data[position + 1]
                if label == 0xF9:
                    if data[position + 2] != 4 or data[position + 7] != 0:
                        return None
                    control = position + 4
                    position += 8
                elif label == 0x01:
                    # Plain text consumes its own control block. Defer uncommon
                    # mixed text/image GIFs rather than changing text timing.
                    return None
                else:
                    position = skip_blocks(position + 2)
            elif kind == 0x2C:
                frames += 1
                if frames > max_frames or width * height * frames > max_pixels:
                    return None
                left = int.from_bytes(data[position + 1 : position + 3], "little")
                top = int.from_bytes(data[position + 3 : position + 5], "little")
                frame_width = int.from_bytes(data[position + 5 : position + 7], "little")
                frame_height = int.from_bytes(data[position + 7 : position + 9], "little")
                if (
                    not frame_width
                    or not frame_height
                    or left + frame_width > width
                    or top + frame_height > height
                ):
                    return None
                local = palette_size(data[position + 9])
                if local > max_colors:
                    return None
                # The LZW minimum code size follows the image descriptor/table.
                codes = position + 10 + 3 * local
                if not 2 <= data[codes] <= 8 or data[codes + 1] == 0:
                    return None
                milliseconds = (
                    int.from_bytes(data[control : control + 2], "little") * 10 if control else 0
                )
                duration = max(20, milliseconds or 100)
                adjusted = max(20, round(duration / factor))
                ticks = adjusted // 10
                if ticks > 65535:
                    return None
                delay = ticks.to_bytes(2, "little")
                if control is None:
                    edits.append((position, 0, b"\x21\xf9\x04\x00" + delay + b"\x00\x00"))
                else:
                    edits.append((control, 2, delay))
                old_total += duration
                new_total += adjusted
                control = None
                position = skip_blocks(codes + 1)
            else:
                return None
    except IndexError:
        return None
    return None
