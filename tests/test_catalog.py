"""Structural tests for the command catalog."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox.catalog import (
    CATEGORIES,
    Command,
    all_commands,
    category_count,
    command_count,
    duplicate_triggers,
    find_command,
    iter_commands,
    plain_text_help,
)

EXPECTED_COMMANDS = 52
EXPECTED_CATEGORIES = 7
EXPECTED_CATEGORY_KEYS = ("tempo", "edit", "transform", "filter", "text", "compose", "meta")


class CatalogShapeTests(unittest.TestCase):
    def test_counts(self) -> None:
        self.assertEqual(command_count(), EXPECTED_COMMANDS)
        self.assertEqual(category_count(), EXPECTED_CATEGORIES)
        self.assertEqual(len(all_commands()), EXPECTED_COMMANDS)
        self.assertEqual(len(list(iter_commands())), EXPECTED_COMMANDS)

    def test_category_keys_and_metadata(self) -> None:
        self.assertEqual(tuple(category.key for category in CATEGORIES), EXPECTED_CATEGORY_KEYS)
        for category in CATEGORIES:
            with self.subTest(category=category.key):
                self.assertTrue(category.title)
                self.assertTrue(category.icon)
                self.assertTrue(category.blurb)
                self.assertGreater(len(category.commands), 0)

    def test_no_duplicate_triggers(self) -> None:
        """Regression: 合成2gif used to be registered twice."""

        self.assertEqual(duplicate_triggers(), [])

    def test_every_command_is_documented(self) -> None:
        for command in all_commands():
            with self.subTest(command=command.name):
                self.assertIsInstance(command, Command)
                self.assertTrue(command.name.strip())
                self.assertTrue(command.usage.strip())
                self.assertTrue(command.summary.strip())
                self.assertTrue(command.usage.startswith(command.name))
                self.assertTrue(command.trigger)
                self.assertIn(command.name, command.triggers)

    def test_alias_text_mentions_every_alias(self) -> None:
        for command in all_commands():
            if not command.aliases:
                continue
            with self.subTest(command=command.name):
                text = command.alias_text()
                for alias in command.aliases:
                    self.assertIn(alias, text)


class LookupTests(unittest.TestCase):
    def test_find_command_resolves_every_trigger(self) -> None:
        for command in all_commands():
            for trigger in command.triggers:
                with self.subTest(trigger=trigger):
                    self.assertIs(find_command(trigger), command)

    def test_find_command_ignores_prefix_and_case(self) -> None:
        self.assertIsNotNone(find_command("/工具箱"))
        self.assertIsNotNone(find_command("  倒放  "))

    def test_find_command_returns_none_for_unknown(self) -> None:
        self.assertIsNone(find_command("不存在的指令"))


class HelpTextTests(unittest.TestCase):
    def test_plain_text_help_lists_all_categories(self) -> None:
        text = plain_text_help("/")
        for category in CATEGORIES:
            self.assertIn(category.title, text)

    def test_plain_text_help_honours_prefix(self) -> None:
        self.assertIn("!倒放", plain_text_help("!"))


if __name__ == "__main__":
    unittest.main()
