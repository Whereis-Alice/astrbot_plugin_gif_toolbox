"""main.py 契约测试：静态分析指令注册表 + 纯函数行为。

不实例化 GifToolboxPlugin（需要活的 astrbot Context），改用 ast 静态分析源码，
校验 52 条指令的装饰器写法、别名、优先级、handler 形态，以及模块级常量契约。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot_plugin_gif_toolbox import catalog
from astrbot_plugin_gif_toolbox import main as plugin_main
from astrbot_plugin_gif_toolbox.cards import REPO_URL, theme_keys
from astrbot_plugin_gif_toolbox.char_art import resolve_ramp
from astrbot_plugin_gif_toolbox.settings import resolve_settings
from astrbot_plugin_gif_toolbox.webapi import PLUGIN_NAME

PLUGIN_DIR = Path(plugin_main.__file__).resolve().parent
SOURCE = Path(plugin_main.__file__).read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
PLUGIN_CLASS = next(
    node
    for node in TREE.body
    if isinstance(node, ast.ClassDef) and node.name == "GifToolboxPlugin"
)


class _Registration:
    __slots__ = ("aliases", "attr", "keywords", "name", "node", "priority")

    def __init__(self, name, aliases, priority, keywords, node, attr):
        self.name = name
        self.aliases = aliases
        self.priority = priority
        self.keywords = keywords
        self.node = node
        self.attr = attr

    @property
    def handler(self) -> str:
        return self.node.name

    @property
    def docstring(self) -> str:
        return ast.get_docstring(self.node) or ""

    @property
    def segment(self) -> str:
        return ast.get_source_segment(SOURCE, self.node) or ""


def _decorator_calls(node):
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
            yield decorator


def _collect_registrations():
    found = []
    undecorated = []
    for node in PLUGIN_CLASS.body:
        if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        calls = list(_decorator_calls(node))
        if not calls:
            if node.name.startswith("cmd_"):
                undecorated.append(node.name)
            continue
        for call in calls:
            keywords = {kw.arg: kw.value for kw in call.keywords}
            aliases = (
                frozenset(ast.literal_eval(keywords["alias"]))
                if "alias" in keywords
                else frozenset()
            )
            priority = (
                ast.literal_eval(keywords["priority"]) if "priority" in keywords else None
            )
            found.append(
                _Registration(
                    name=ast.literal_eval(call.args[0]),
                    aliases=aliases,
                    priority=priority,
                    keywords=tuple(sorted(k for k in keywords if k)),
                    node=node,
                    attr=call.func.attr,
                )
            )
    return found, undecorated


REGISTRATIONS, UNDECORATED_COMMANDS = _collect_registrations()


class RegistryTests(unittest.TestCase):
    def test_registration_count_matches_catalog(self):
        self.assertEqual(len(REGISTRATIONS), catalog.command_count())
        self.assertEqual(len(REGISTRATIONS), 54)

    def test_command_names_match_catalog_exactly(self):
        registered = {item.name for item in REGISTRATIONS}
        expected = {command.name for command in catalog.all_commands()}
        self.assertEqual(registered, expected)

    def test_no_duplicate_command_names(self):
        names = [item.name for item in REGISTRATIONS]
        self.assertEqual(len(names), len(set(names)))

    def test_aliases_match_catalog(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                command = catalog.find_command(item.name)
                self.assertIsNotNone(command)
                self.assertEqual(item.aliases, frozenset(command.aliases))

    def test_alias_keyword_present_only_when_needed(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                command = catalog.find_command(item.name)
                if command.aliases:
                    self.assertIn("alias", item.keywords)
                else:
                    self.assertNotIn("alias", item.keywords)

    def test_no_trigger_collisions_across_commands(self):
        seen = {}
        for item in REGISTRATIONS:
            for trigger in (item.name, *sorted(item.aliases)):
                self.assertNotIn(
                    trigger,
                    seen,
                    msg=f"trigger {trigger!r} used by both {seen.get(trigger)} and {item.name}",
                )
                seen[trigger] = item.name
        self.assertEqual(catalog.duplicate_triggers(), [])

    def test_every_command_uses_priority_ten(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                self.assertEqual(item.priority, 10)

    def test_no_unexpected_decorator_keywords(self):
        allowed = {"alias", "priority"}
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                self.assertTrue(set(item.keywords) <= allowed, item.keywords)

    def test_handlers_are_async_annotated_and_documented(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                self.assertIsInstance(item.node, ast.AsyncFunctionDef)
                self.assertIsNotNone(item.node.returns)
                self.assertTrue(item.docstring.strip())

    def test_handler_names_are_unique_and_prefixed(self):
        handlers = [item.handler for item in REGISTRATIONS]
        self.assertEqual(len(handlers), len(set(handlers)))
        for handler in handlers:
            with self.subTest(handler=handler):
                self.assertTrue(handler.startswith("cmd_"))

    def test_no_orphan_command_methods(self):
        self.assertEqual(UNDECORATED_COMMANDS, [])

    def test_docstring_starts_with_a_real_trigger(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                command = catalog.find_command(item.name)
                first = item.docstring.split()[0]
                self.assertIn(first, set(command.triggers))


class ModernApiTests(unittest.TestCase):
    def test_deprecated_register_decorator_is_gone(self):
        self.assertNotIn("@register", SOURCE)

    def test_only_filter_command_is_used(self):
        attrs = {item.attr for item in REGISTRATIONS}
        self.assertEqual(attrs, {"command"})

    def test_plugin_class_extends_star(self):
        bases = {
            base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
            for base in PLUGIN_CLASS.bases
        }
        self.assertIn("Star", bases)

    def test_state_uses_async_kv_helpers(self):
        self.assertIn("get_kv_data(", SOURCE)
        self.assertIn("put_kv_data(", SOURCE)

    def test_stop_event_lives_in_the_shared_driver(self):
        """bug #2 回归：统一在 _run 的 finally 收口。"""
        run_node = next(
            node
            for node in PLUGIN_CLASS.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "_run"
        )
        finalbodies = [
            "\n".join(ast.unparse(stmt) for stmt in node.finalbody)
            for node in ast.walk(run_node)
            if isinstance(node, ast.Try) and node.finalbody
        ]
        self.assertTrue(finalbodies, msg="_run 里没有带 finally 的 try")
        self.assertTrue(
            any("event.stop_event()" in block for block in finalbodies),
            msg=finalbodies,
        )

    def test_only_early_return_guards_call_stop_event_directly(self):
        offenders = []
        for node in PLUGIN_CLASS.body:
            if not isinstance(node, ast.AsyncFunctionDef):
                continue
            if node.name == "_run":
                continue
            segment = ast.get_source_segment(SOURCE, node) or ""
            if "event.stop_event()" in segment:
                offenders.append(node.name)
        self.assertEqual(sorted(offenders), ["cmd_caption", "cmd_watermark"])
        for name in offenders:
            with self.subTest(handler=name):
                node = next(
                    item
                    for item in PLUGIN_CLASS.body
                    if isinstance(item, ast.AsyncFunctionDef) and item.name == name
                )
                rendered = ast.unparse(node)
                self.assertRegex(
                    rendered, r"event\.stop_event\(\)\n\s*return\b"
                )

    def test_stop_event_occurrence_count_is_pinned(self):
        # 1 处在 _run 的 finally，2 处在 cmd_caption / cmd_watermark 的参数缺失守卫。
        self.assertEqual(SOURCE.count("event.stop_event()"), 3)

    def test_every_handler_delegates_to_the_shared_driver(self):
        for item in REGISTRATIONS:
            with self.subTest(command=item.name):
                segment = item.segment
                self.assertTrue(
                    "self._run(" in segment or "self._effect_command(" in segment,
                    msg=f"{item.handler} 未走统一驱动",
                )

    def test_driver_helpers_are_actually_reused(self):
        self.assertEqual(SOURCE.count("self._run("), 29)
        self.assertEqual(SOURCE.count("self._effect_command("), 26)

    def test_no_synchronous_sleep_in_handlers(self):
        self.assertNotIn("time.sleep(", SOURCE)


class TriggerTests(unittest.TestCase):
    def test_triggers_cover_the_whole_catalog(self):
        expected = set()
        for command in catalog.iter_commands():
            expected.update(command.triggers)
        self.assertEqual(set(plugin_main.TRIGGERS), expected)

    def test_triggers_have_no_duplicates(self):
        self.assertEqual(len(plugin_main.TRIGGERS), len(set(plugin_main.TRIGGERS)))

    def test_triggers_are_sorted_longest_first(self):
        lengths = [len(trigger) for trigger in plugin_main.TRIGGERS]
        self.assertEqual(lengths, sorted(lengths, reverse=True))


class FakeEvent:
    """_args 只读 message_str。"""

    def __init__(self, message_str: str) -> None:
        self.message_str = message_str


class ArgumentStrippingTests(unittest.TestCase):
    def setUp(self):
        self.args = plugin_main.GifToolboxPlugin._args

    def test_args_is_a_staticmethod(self):
        raw = inspect.getattr_static(plugin_main.GifToolboxPlugin, "_args")
        self.assertIsInstance(raw, staticmethod)

    def test_strips_command_word(self):
        cases = {
            "加速 2": "2",
            "调速 0.5 倍": "0.5 倍",
            "gif加速 4": "4",
            "变快 4": "4",
            "倒放": "",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(self.args(FakeEvent(raw)), expected)

    def test_strips_every_supported_prefix(self):
        for prefix in ("/", "!", "#", ".", "。", ""):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.args(FakeEvent(prefix + "加速 2")), "2")

    def test_longest_trigger_wins(self):
        # 若按短词优先，"动图裁剪" 会被 "裁剪" 抢走并留下残缺参数。
        self.assertEqual(self.args(FakeEvent("动图裁剪 3x4")), "3x4")

    def test_blank_and_unknown_inputs(self):
        self.assertEqual(self.args(FakeEvent("")), "")
        self.assertEqual(self.args(FakeEvent("   ")), "")
        self.assertEqual(self.args(FakeEvent("你好 世界")), "你好 世界")

    def test_missing_message_str_is_tolerated(self):
        self.assertEqual(self.args(object()), "")


class ModuleContractTests(unittest.TestCase):
    def test_plugin_id_matches_webapi(self):
        self.assertEqual(plugin_main.PLUGIN_ID, PLUGIN_NAME)
        self.assertEqual(plugin_main.PLUGIN_ID, "astrbot_plugin_gif_toolbox")

    def test_repo_url_is_shared_with_cards(self):
        self.assertEqual(plugin_main.REPO_URL, REPO_URL)

    def test_version_matches_metadata(self):
        self.assertEqual(plugin_main.PLUGIN_VERSION, "v3.4.2")
        metadata = (PLUGIN_DIR / "metadata.yaml").read_text(encoding="utf-8")
        match = re.search(r"^version:\s*(\S+)\s*$", metadata, re.MULTILINE)
        self.assertIsNotNone(match)
        declared = match.group(1).strip().strip("\"'")
        self.assertEqual(plugin_main.PLUGIN_VERSION, declared)

    def test_display_name_is_present(self):
        self.assertTrue(plugin_main.PLUGIN_DISPLAY_NAME.strip())

    def test_temp_dir_lives_under_system_temp(self):
        self.assertTrue(
            str(plugin_main.TEMP_DIR).startswith(tempfile.gettempdir()),
            msg=str(plugin_main.TEMP_DIR),
        )
        self.assertGreater(plugin_main.TEMP_TTL_SECONDS, 0)

    def test_busy_hints_are_defined_for_every_category(self):
        busy = {
            name: getattr(plugin_main, name)
            for name in dir(plugin_main)
            if name.startswith("BUSY_")
        }
        self.assertGreaterEqual(len(busy), 6)
        for name, value in busy.items():
            with self.subTest(constant=name):
                self.assertIsInstance(value, str)
                self.assertTrue(value.strip())

    def test_ramp_words_all_resolve(self):
        self.assertTrue(plugin_main.RAMP_WORDS)
        for word in plugin_main.RAMP_WORDS:
            with self.subTest(word=word):
                self.assertTrue(resolve_ramp(word))

    def test_theme_keys_exposed_to_commands(self):
        keys = theme_keys()
        self.assertEqual(len(keys), 6)
        self.assertIn("midnight", keys)


class FontHintMemoTests(unittest.TestCase):
    """A dead 配字 font link must cost one download timeout, not one per message."""

    def hint(self, state: SimpleNamespace, settings: object) -> str | None:
        return asyncio.run(plugin_main.GifToolboxPlugin._text_font_hint(state, settings))

    def settings_for(self, spec: str) -> object:
        return resolve_settings({"text_font_path": spec}, theme_keys())

    def test_failure_is_remembered_then_retried(self) -> None:
        state = SimpleNamespace(_font_hint_failures={})
        settings = self.settings_for("https://img.example.com/dead.ttf")
        calls: list[str] = []

        def boom(spec: str, **_kwargs: object) -> str:
            calls.append(spec)
            raise plugin_main.fonts.FontResolveError("字体下载失败")

        with mock.patch.object(plugin_main.fonts, "resolve_font_spec", boom):
            self.assertIsNone(self.hint(state, settings))
            self.assertIsNone(self.hint(state, settings))
        self.assertEqual(len(calls), 1)
        # Once the window lapses the link is tried again, so a transient outage heals.
        state._font_hint_failures[settings.text_font_path] -= (
            plugin_main.FONT_HINT_RETRY_SECONDS + 1
        )
        with mock.patch.object(plugin_main.fonts, "resolve_font_spec", boom):
            self.assertIsNone(self.hint(state, settings))
        self.assertEqual(len(calls), 2)

    def test_a_different_spec_is_tried_immediately(self) -> None:
        """Editing the config to fix a typo must not wait out the retry window."""

        state = SimpleNamespace(
            _font_hint_failures={"https://img.example.com/typo.ttf": plugin_main.time.monotonic()}
        )
        settings = self.settings_for("https://img.example.com/fixed.ttf")
        with mock.patch.object(
            plugin_main.fonts, "resolve_font_spec", lambda *_a, **_k: "C:/fixed.ttf"
        ):
            self.assertEqual(self.hint(state, settings), "C:/fixed.ttf")

    def test_success_clears_the_memo(self) -> None:
        state = SimpleNamespace(_font_hint_failures={})
        settings = self.settings_for("https://img.example.com/ok.ttf")
        with mock.patch.object(
            plugin_main.fonts, "resolve_font_spec", lambda *_a, **_k: "C:/ok.ttf"
        ):
            self.assertEqual(self.hint(state, settings), "C:/ok.ttf")
        self.assertEqual(state._font_hint_failures, {})

    def test_blank_spec_asks_for_nothing(self) -> None:
        state = SimpleNamespace(_font_hint_failures={})
        settings = self.settings_for("")
        with mock.patch.object(plugin_main.fonts, "resolve_font_spec", mock.Mock()) as resolver:
            self.assertIsNone(self.hint(state, settings))
        resolver.assert_not_called()


class FontWarmTests(unittest.TestCase):
    """The inventory scan must stay off the boot path of a chat-only install."""

    def initialize_node(self) -> ast.AsyncFunctionDef:
        return next(
            node
            for node in PLUGIN_CLASS.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "initialize"
        )

    def test_the_warm_up_is_gated_on_a_mounted_webui(self) -> None:
        guards = [
            node
            for node in ast.walk(self.initialize_node())
            if isinstance(node, ast.If)
            and "_warm_fonts" in ast.unparse(node)
            and any(
                isinstance(inner, ast.Attribute) and inner.attr == "_registered_routes"
                for inner in ast.walk(node.test)
            )
        ]
        self.assertEqual(len(guards), 1)

    def test_the_warm_up_waits_for_astrbot_to_finish_booting(self) -> None:
        self.assertGreaterEqual(plugin_main.FONT_WARM_DELAY_SECONDS, 1.0)
        source = inspect.getsource(plugin_main.GifToolboxPlugin._warm_fonts)
        self.assertIn("asyncio.sleep(FONT_WARM_DELAY_SECONDS)", source)

    def test_cancelling_during_the_delay_never_scans(self) -> None:
        calls: list[int] = []

        def fake_inventory(*_args: object, **_kwargs: object) -> tuple[object, ...]:
            calls.append(1)
            return ()

        async def scenario() -> None:
            task = asyncio.create_task(plugin_main.GifToolboxPlugin._warm_fonts(None))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        with mock.patch.object(plugin_main.fonts, "font_inventory", fake_inventory):
            asyncio.run(scenario())
        self.assertEqual(calls, [])

    def test_the_scan_runs_once_the_delay_lapses(self) -> None:
        calls: list[int] = []

        def fake_inventory(*_args: object, **_kwargs: object) -> tuple[object, ...]:
            calls.append(1)
            return ("a", "b")

        with (
            mock.patch.object(plugin_main, "FONT_WARM_DELAY_SECONDS", 0),
            mock.patch.object(plugin_main.fonts, "font_inventory", fake_inventory),
        ):
            asyncio.run(plugin_main.GifToolboxPlugin._warm_fonts(None))
        self.assertEqual(calls, [1])

    def test_a_broken_scan_is_swallowed(self) -> None:
        def boom(*_args: object, **_kwargs: object) -> tuple[object, ...]:
            raise OSError("字体目录读不了")

        with (
            mock.patch.object(plugin_main, "FONT_WARM_DELAY_SECONDS", 0),
            mock.patch.object(plugin_main.fonts, "font_inventory", boom),
        ):
            asyncio.run(plugin_main.GifToolboxPlugin._warm_fonts(None))


if __name__ == "__main__":
    unittest.main()
