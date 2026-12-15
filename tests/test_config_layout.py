"""Dashboard groups, localized controls and migration of installed preferences."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot.api import AstrBotConfig
from astrbot_plugin_gif_toolbox import main
from astrbot_plugin_gif_toolbox.cards import theme_keys
from astrbot_plugin_gif_toolbox.config_layout import (
    FIELD_PATHS,
    grouped_config,
    migrate_config_file,
)
from astrbot_plugin_gif_toolbox.settings import resolve_settings

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text("utf-8"))


class DashboardSchemaTests(unittest.TestCase):
    def test_fold_state_controls_and_locales(self):
        self.assertEqual(
            list(SCHEMA),
            ["general", "compression", "video", "text", "appearance", "performance", "network"],
        )
        for lang in ("zh-CN", "en-US"):
            strings = json.loads((ROOT / f".astrbot-plugin/i18n/{lang}.json").read_text("utf-8"))
            seen = set()

            def visit(items, localized, lang, seen):
                for key, field in items.items():
                    label = localized[key]
                    for attr in ("description", "hint"):
                        self.assertTrue(label[attr], key)
                        if lang == "zh-CN":
                            self.assertEqual(label[attr], field[attr])
                    if field["type"] == "object":
                        self.assertIs(field["collapsed"], key != "general")
                        visit(field["items"], label, lang, seen)
                        continue
                    self.assertNotIn(key, seen)
                    seen.add(key)
                    for control, value in field.get("condition", {}).items():
                        self.assertEqual(items[control]["type"], "bool")
                        self.assertIs(value, True)
                    if field["type"] in {"int", "float"}:
                        self.assertLessEqual(field["min"], field["default"])
                        self.assertLessEqual(field["default"], field["max"])
                        self.assertEqual(field.get("integer", False), field["type"] == "int")
                    if "options" in field:
                        self.assertIn(field["default"], field["options"])
                        self.assertEqual(len(label["labels"]), len(field["options"]))

            visit(SCHEMA, strings["config"], lang, seen)
            self.assertEqual(seen, set(FIELD_PATHS))
            self.assertEqual(len(seen), 43)

    def test_mixed_values_use_grouped_settings_without_mutating_input(self):
        mixed = {
            "animation_auto_compress": True,
            "compression": {"animation_auto_compress": False},
            "text_font_path": "legacy.ttf",
            "text": {"text_font_path": ""},
            "max_frames": 75,
            "performance": {"images": {"max_side": 400}},
            "extra": "untouched",
        }
        grouped = grouped_config(mixed)
        self.assertEqual(grouped["extra"], "untouched")
        self.assertNotIn("max_frames", mixed["performance"]["images"])
        actual = resolve_settings(grouped, theme_keys())
        self.assertEqual(actual, resolve_settings(mixed, theme_keys()))
        self.assertFalse(actual.animation_auto_compress)
        self.assertEqual(actual.text_font_path, "")
        self.assertEqual((actual.max_side, actual.max_frames), (400, 75))


class MigrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / f"{ROOT.name}_config.json"

    def test_old_settings_survive_astrbot_load_save_and_reload(self):
        old = {}
        for key, parents in FIELD_PATHS.items():
            items = SCHEMA
            for parent in parents:
                items = items[parent]["items"]
            field = items[key]
            if field["type"] == "bool":
                old[key] = not field["default"]
            elif "options" in field:
                old[key] = field["options"][-1]
            elif field["type"] == "string":
                old[key] = "我的字体.ttf"
            else:
                old[key] = field["min"] if field["min"] != field["default"] else field["max"]
        original = json.dumps(old, ensure_ascii=False).encode("utf-8-sig")
        self.path.write_bytes(original)
        backup = migrate_config_file(self.path)
        self.assertEqual(backup.read_bytes(), original)
        config = AstrBotConfig(config_path=str(self.path), schema=SCHEMA)
        self.assertEqual(dict(config), grouped_config(old))
        self.assertEqual(
            resolve_settings(config, theme_keys()), resolve_settings(old, theme_keys())
        )
        config["compression"]["animation_target_mb"] = 4.5
        config.save_config()
        self.assertIsNone(migrate_config_file(self.path))
        again = AstrBotConfig(config_path=str(self.path), schema=SCHEMA)
        self.assertEqual(again["compression"]["animation_target_mb"], 4.5)
        self.assertFalse(again["compression"]["animation_auto_compress"])
        self.assertEqual(list(self.path.parent.glob("*.bak")), [backup])

    def test_prepare_only_for_installed_plugin_directory(self):
        self.path.write_text('{"webui_enabled": false}', encoding="utf-8")
        with (
            patch.object(main, "get_astrbot_config_path", return_value=str(self.path.parent)),
            patch.object(
                main, "get_astrbot_plugin_path", return_value=str(self.path.parent)
            ) as root,
        ):
            main._prepare_installed_config()
            self.assertFalse(list(self.path.parent.glob("*.bak")))
            root.return_value = str(ROOT.parent)
            main._prepare_installed_config()
        self.assertFalse(json.loads(self.path.read_text("utf-8"))["appearance"]["webui_enabled"])

    def test_missing_or_invalid_data(self):
        self.assertIsNone(migrate_config_file(self.path))
        for raw in (b"broken", b"[]", b'{"max_frames": 3, "performance": false}'):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                migrate_config_file(self.path)
            self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_backup_or_replace_failure_keeps_original(self):
        raw = b'{"max_side": 512}'
        self.path.write_bytes(raw)
        with (
            patch("os.fsync", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            migrate_config_file(self.path)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        with patch.object(Path, "replace", side_effect=OSError), self.assertRaises(OSError):
            migrate_config_file(self.path)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))
        self.assertEqual(next(self.path.parent.glob("*.bak")).read_bytes(), raw)

    def test_abort_if_user_edits_file_during_migration(self):
        original = b'{"max_side": 512}'
        edited = b'{"max_side": 700}'
        self.path.write_bytes(edited)
        with (
            patch.object(Path, "read_bytes", side_effect=[original, edited]),
            self.assertRaises(RuntimeError),
        ):
            migrate_config_file(self.path)
        self.assertEqual(self.path.read_bytes(), edited)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))
