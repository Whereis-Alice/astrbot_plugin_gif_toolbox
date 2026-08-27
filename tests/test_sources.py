"""Tests for message-source extraction and the SSRF guard (regression: bug #8)."""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astrbot.api import message_components as Comp
from astrbot_plugin_gif_toolbox.media_ops import MediaOperationError
from astrbot_plugin_gif_toolbox.sources import (
    MAX_REDIRECTS,
    SourceCandidate,
    assert_public_url,
    at_avatar_candidate,
    at_target_id,
    collect_sources,
    decode_inline_data,
    local_path_from_reference,
    message_chain,
    refs_from_component,
    walk_components,
)

PUBLIC_ADDRINFO = [(2, 1, 6, "", ("93.184.216.34", 443))]
PRIVATE_ADDRINFO = [(2, 1, 6, "", ("10.1.2.3", 443))]


class FakeEvent:
    """Minimal stand-in for AstrbotMessageEvent: only what sources.py touches."""

    def __init__(self, chain: list[Any] | None = None, *, bot: Any = None) -> None:
        self._chain = list(chain or [])
        self.bot = bot

    def get_messages(self) -> list[Any]:
        return self._chain


class LegacyEvent:
    """Older revisions only expose event.message_obj.message."""

    def __init__(self, chain: list[Any] | None = None) -> None:
        self.message_obj = type("Obj", (), {"message": list(chain or [])})()


def image(**fields: Any) -> Comp.Image:
    return Comp.Image(**fields)


class MessageChainTests(unittest.TestCase):
    def test_prefers_get_messages(self) -> None:
        item = image(file="a.gif")
        self.assertEqual(message_chain(FakeEvent([item])), [item])

    def test_falls_back_to_message_obj(self) -> None:
        item = image(file="a.gif")
        self.assertEqual(message_chain(LegacyEvent([item])), [item])

    def test_unknown_event_shape_is_empty(self) -> None:
        self.assertEqual(message_chain(object()), [])

    def test_non_list_payloads_are_ignored(self) -> None:
        broken = type("Broken", (), {"get_messages": lambda self: "nope"})()
        self.assertEqual(message_chain(broken), [])


class WalkComponentsTests(unittest.TestCase):
    def test_plain_items_pass_through(self) -> None:
        first, second = image(file="a.gif"), image(file="b.gif")
        self.assertEqual(list(walk_components([first, second])), [first, second])

    def test_descends_into_replies(self) -> None:
        inner = image(file="quoted.gif")
        reply = Comp.Reply(id=1, chain=[inner])
        self.assertEqual(list(walk_components([reply])), [inner])

    def test_descends_into_forward_nodes(self) -> None:
        inner = image(file="forwarded.gif")
        nodes = Comp.Nodes(nodes=[Comp.Node(content=[inner])])
        self.assertEqual(list(walk_components([nodes])), [inner])

    def test_descends_into_a_bare_node(self) -> None:
        inner = image(file="node.gif")
        self.assertEqual(list(walk_components([Comp.Node(content=[inner])])), [inner])

    def test_descends_into_adapter_dicts(self) -> None:
        payload = {"type": "image", "data": {"url": "https://example.com/a.gif"}}
        reply = {"type": "reply", "data": {"chain": [payload]}}
        forward = {"type": "forward", "data": {"messages": [payload]}}
        self.assertEqual(list(walk_components([reply])), [payload])
        self.assertEqual(list(walk_components([forward])), [payload])

    def test_reply_without_a_chain_yields_nothing(self) -> None:
        self.assertEqual(list(walk_components([Comp.Reply(id=1)])), [])


class RefsFromComponentTests(unittest.TestCase):
    def test_path_file_url_order_without_duplicates(self) -> None:
        item = image(file="a.gif", url="https://example.com/a.gif", path="/tmp/a.gif")
        self.assertEqual(
            refs_from_component(item, "image"),
            ["/tmp/a.gif", "a.gif", "https://example.com/a.gif"],
        )

    def test_identical_fields_collapse(self) -> None:
        item = image(file="a.gif", url="a.gif")
        self.assertEqual(refs_from_component(item, "image"), ["a.gif"])

    def test_blank_fields_are_skipped(self) -> None:
        self.assertEqual(refs_from_component(image(file="   "), "image"), [])

    def test_type_mismatch_returns_nothing(self) -> None:
        self.assertEqual(refs_from_component(image(file="a.gif"), "video"), [])
        self.assertEqual(
            refs_from_component({"type": "record", "data": {"url": "x"}}, "image"), []
        )

    def test_dicts_read_both_data_and_top_level(self) -> None:
        payload = {"type": "image", "url": "https://top.example/a.gif", "data": {"file": "inner.gif"}}
        self.assertEqual(
            refs_from_component(payload, "image"),
            ["inner.gif", "https://top.example/a.gif"],
        )

    def test_untyped_dicts_are_accepted(self) -> None:
        self.assertEqual(refs_from_component({"url": "a.gif"}, "image"), ["a.gif"])


class CollectSourcesTests(unittest.TestCase):
    def test_collects_images_in_order(self) -> None:
        event = FakeEvent([image(file="a.gif"), Comp.Plain("加速 2"), image(file="b.gif")])
        candidates = collect_sources(event, "image")
        self.assertEqual([item.reference for item in candidates], ["a.gif", "b.gif"])
        self.assertTrue(all(item.origin == "image" for item in candidates))
        self.assertTrue(all(item.component is not None for item in candidates))

    def test_videos_are_isolated_from_images(self) -> None:
        event = FakeEvent([image(file="a.gif"), Comp.Video(file="v.mp4")])
        self.assertEqual([item.reference for item in collect_sources(event, "video")], ["v.mp4"])
        self.assertEqual([item.reference for item in collect_sources(event, "image")], ["a.gif"])

    def test_quoted_images_are_found(self) -> None:
        event = FakeEvent([Comp.Reply(id=7, chain=[image(file="quoted.gif")])])
        self.assertEqual([item.reference for item in collect_sources(event, "image")], ["quoted.gif"])

    def test_duplicate_references_collapse_across_components(self) -> None:
        event = FakeEvent([image(file="same.gif"), image(file="same.gif")])
        self.assertEqual(len(collect_sources(event, "image")), 1)

    def test_adapter_dicts_have_no_component(self) -> None:
        event = FakeEvent([{"type": "image", "data": {"url": "https://example.com/a.gif"}}])
        candidate = collect_sources(event, "image")[0]
        self.assertIsNone(candidate.component)
        self.assertEqual(candidate.reference, "https://example.com/a.gif")

    def test_empty_event_is_empty(self) -> None:
        self.assertEqual(collect_sources(FakeEvent([]), "image"), [])


class AtMentionTests(unittest.TestCase):
    def test_numeric_at_component(self) -> None:
        self.assertEqual(at_target_id(FakeEvent([Comp.At(qq="10001")])), "10001")

    def test_integer_ids_are_stringified(self) -> None:
        self.assertEqual(at_target_id(FakeEvent([Comp.At(qq=10001)])), "10001")

    def test_adapter_dict_mentions(self) -> None:
        self.assertEqual(
            at_target_id(FakeEvent([{"type": "at", "data": {"qq": "22222"}}])), "22222"
        )
        self.assertEqual(
            at_target_id(FakeEvent([{"type": "mention", "user_id": "33333"}])), "33333"
        )

    def test_non_numeric_mentions_are_ignored(self) -> None:
        self.assertIsNone(at_target_id(FakeEvent([Comp.At(qq="all")])))
        self.assertIsNone(at_target_id(FakeEvent([Comp.Plain("@someone")])))

    def test_avatar_candidate_requires_an_adapter_bot(self) -> None:
        chain = [Comp.At(qq="10001")]
        self.assertIsNone(at_avatar_candidate(FakeEvent(chain)))
        candidate = at_avatar_candidate(FakeEvent(chain, bot=object()))
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertEqual(candidate.origin, "at-avatar")
        self.assertIn("nk=10001", candidate.reference)
        self.assertTrue(candidate.reference.startswith("https://"))

    def test_avatar_candidate_without_a_mention(self) -> None:
        self.assertIsNone(at_avatar_candidate(FakeEvent([Comp.Plain("hi")], bot=object())))


class LocalPathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(__file__).with_name("_tmp_source_probe.png")
        self.temp.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.addCleanup(lambda: self.temp.unlink(missing_ok=True))

    def test_plain_existing_path(self) -> None:
        self.assertEqual(local_path_from_reference(str(self.temp)), self.temp)

    def test_file_uri(self) -> None:
        resolved = local_path_from_reference(self.temp.resolve().as_uri())
        self.assertIsNotNone(resolved)
        assert resolved is not None
        self.assertEqual(resolved.resolve(), self.temp.resolve())

    def test_missing_file_is_none(self) -> None:
        self.assertIsNone(local_path_from_reference(str(self.temp.with_name("nope.png"))))

    def test_http_urls_are_not_paths(self) -> None:
        self.assertIsNone(local_path_from_reference("https://example.com/a.png"))

    def test_absurdly_long_references_do_not_raise(self) -> None:
        self.assertIsNone(local_path_from_reference("base64://" + "A" * 40_000))


class InlineDataTests(unittest.TestCase):
    def test_base64_scheme(self) -> None:
        payload = base64.b64encode(b"hello").decode()
        self.assertEqual(decode_inline_data(f"base64://{payload}", 1024), b"hello")

    def test_data_uri(self) -> None:
        payload = base64.b64encode(b"hello").decode()
        self.assertEqual(
            decode_inline_data(f"data:image/png;base64,{payload}", 1024), b"hello"
        )

    def test_plain_references_are_ignored(self) -> None:
        self.assertIsNone(decode_inline_data("https://example.com/a.png", 1024))
        self.assertIsNone(decode_inline_data("base64://", 1024))
        self.assertIsNone(decode_inline_data("data:image/png,notbase64", 1024))

    def test_invalid_base64_raises(self) -> None:
        with self.assertRaises(MediaOperationError):
            decode_inline_data("base64://!!!not base64!!!", 1024)

    def test_size_limit_is_enforced(self) -> None:
        payload = base64.b64encode(b"x" * 4096).decode()
        with self.assertRaises(MediaOperationError):
            decode_inline_data(f"base64://{payload}", 1024)


class PublicUrlGuardTests(unittest.IsolatedAsyncioTestCase):
    """Bug #8 regression: the bot must never be used as an internal-network probe."""

    BLOCKED = (
        "http://127.0.0.1/a.png",
        "http://127.0.0.1:6185/dashboard",
        "http://10.0.0.1/a.png",
        "http://192.168.1.1/a.png",
        "http://172.16.0.5/a.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/a.png",
        "http://[fd00::1]/a.png",
        "http://0.0.0.0/a.png",
        "http://localhost/a.png",
        "http://LocalHost:8080/a.png",
        "http://svc.localhost/a.png",
    )

    async def test_private_targets_are_rejected(self) -> None:
        for url in self.BLOCKED:
            with self.subTest(url=url), self.assertRaises(MediaOperationError):
                await assert_public_url(url, False)

    async def test_opt_in_allows_private_targets(self) -> None:
        for url in self.BLOCKED:
            with self.subTest(url=url):
                await assert_public_url(url, True)

    async def test_non_http_schemes_are_rejected(self) -> None:
        for url in ("ftp://example.com/a.png", "file:///etc/passwd", "gopher://example.com"):
            with self.subTest(url=url), self.assertRaises(MediaOperationError):
                await assert_public_url(url, False)

    async def test_missing_hostname_is_rejected(self) -> None:
        with self.assertRaises(MediaOperationError):
            await assert_public_url("http:///a.png", False)

    async def test_public_hostnames_pass(self) -> None:
        with mock.patch("socket.getaddrinfo", return_value=PUBLIC_ADDRINFO) as resolver:
            await assert_public_url("https://example.com/a.png", False)
        self.assertTrue(resolver.called)

    async def test_dns_rebinding_is_rejected(self) -> None:
        with (
            mock.patch("socket.getaddrinfo", return_value=PRIVATE_ADDRINFO),
            self.assertRaises(MediaOperationError),
        ):
            await assert_public_url("https://evil.example/a.png", False)

    async def test_unresolvable_hostnames_are_rejected(self) -> None:
        with (
            mock.patch("socket.getaddrinfo", side_effect=OSError("nope")),
            self.assertRaises(MediaOperationError),
        ):
            await assert_public_url("https://nx.example/a.png", False)

    async def test_dns_is_skipped_when_private_access_is_allowed(self) -> None:
        with mock.patch("socket.getaddrinfo", side_effect=AssertionError) as resolver:
            await assert_public_url("https://example.com/a.png", True)
        self.assertFalse(resolver.called)


class ContractTests(unittest.TestCase):
    def test_source_candidate_is_frozen(self) -> None:
        candidate = SourceCandidate(reference="a.gif", component=None, origin="image")
        with self.assertRaises((AttributeError, TypeError)):
            candidate.reference = "b.gif"  # type: ignore[misc]

    def test_redirect_budget_is_bounded(self) -> None:
        self.assertGreaterEqual(MAX_REDIRECTS, 1)
        self.assertLessEqual(MAX_REDIRECTS, 10)


if __name__ == "__main__":
    unittest.main()
