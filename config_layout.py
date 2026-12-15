"""Migrate flat GIF Toolbox preferences before AstrBot normalizes plugin config.

Copyright (C) 2026 Whereis-Alice and AstrBot Plugin Authors.
Licensed under the GNU Affero General Public License v3.0 or later.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _field_paths(items: dict, parents: tuple[str, ...] = ()) -> dict[str, tuple[str, ...]]:
    """Use the Dashboard schema as the sole source of group membership."""
    paths = {}
    for key, spec in items.items():
        if spec["type"] == "object":
            paths.update(_field_paths(spec["items"], (*parents, key)))
        else:
            paths[key] = parents
    return paths


FIELD_PATHS = _field_paths(
    json.loads(Path(__file__).with_name("_conf_schema.json").read_text(encoding="utf-8-sig"))
)


def grouped_config(values: Mapping[str, Any]) -> dict[str, Any]:
    """Move known flat fields. Already grouped values take precedence, even false."""
    result = dict(values)
    for key, parents in FIELD_PATHS.items():
        if key not in result or not parents:
            continue
        value = result.pop(key)
        target = result
        for group in parents:
            current = target.get(group)
            if current is not None and not isinstance(current, Mapping):
                raise ValueError(f"配置分组 {group} 必须是对象，原文件已保留")
            target[group] = dict(current or {})
            target = target[group]
        target.setdefault(key, value)
    return result


def migrate_config_file(path: Path) -> Path | None:
    """Back up the exact original bytes and replace atomically, only on upgrade.

    Errors must stop this plugin import. Continuing would let AstrBot discard the
    flat keys while it applies the new defaults, before the constructor runs.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    original = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(original, dict):
        raise ValueError("插件配置根节点必须是对象，原文件已保留")
    if not FIELD_PATHS.keys() & original.keys():
        return None
    updated = grouped_config(original)
    encoded = (json.dumps(updated, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    backup = _write_copy(path, raw, f"{path.name}.before-groups-", ".bak")
    pending = _write_copy(path, encoded, f".{path.name}.", ".tmp")
    try:
        if path.read_bytes() != raw:
            raise RuntimeError("插件配置在迁移期间发生变化，请重新加载插件")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
    return backup


def _write_copy(path: Path, data: bytes, prefix: str, suffix: str) -> Path:
    """Write next to the config so a later rename stays on the same filesystem."""
    stream = tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=prefix, suffix=suffix, delete=False
    )
    copy_path = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        copy_path.unlink(missing_ok=True)
        raise
    return copy_path
