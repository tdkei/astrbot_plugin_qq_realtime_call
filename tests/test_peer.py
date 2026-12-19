from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.peer import (  # noqa: E402
    RELATION_ALLOWED,
    RELATION_OWNER,
    RELATION_UNKNOWN,
    SOURCE_ALIAS_MAP,
    SOURCE_CONFIGURED,
    SOURCE_UI_TEXT,
    SOURCE_WINDOW_TITLE,
    owner_peer,
    parse_caller_aliases,
    peer_allows_session,
    resolve_call_peer,
)


class PeerIdentityTests(unittest.TestCase):
    def test_outgoing_peer_is_configured_owner(self) -> None:
        peer = owner_peer(
            "10001",
            display_name="好友",
            aliases=[{"display_name": "主人", "qq": "10001"}],
        )
        self.assertEqual(peer.qq, "10001")
        self.assertEqual(peer.display_name, "好友")
        self.assertEqual(peer.relation, RELATION_OWNER)
        self.assertEqual(peer.source, SOURCE_CONFIGURED)
        self.assertEqual(
            peer.to_dict(),
            {
                "qq": "10001",
                "display_name": "好友",
                "relation": "owner",
                "source": "configured",
            },
        )
        alias_only = owner_peer(
            "10001", aliases=[{"display_name": "主人", "qq": "10001"}]
        )
        self.assertEqual(alias_only.display_name, "主人")

    def test_alias_parsing_accepts_ui_entries_and_strings(self) -> None:
        aliases = parse_caller_aliases(
            [
                {"display_name": "好友", "qq": "10001"},
                "妈妈 = 20002",
                "朋友:20003",
                "无效=abc",
            ]
        )
        self.assertEqual(
            [(item.display_name, item.qq) for item in aliases],
            [("好友", "10001"), ("妈妈", "20002"), ("朋友", "20003")],
        )

    def test_title_and_alias_resolve_allowed_peer(self) -> None:
        peer = resolve_call_peer(
            title="语音通话 - 张三",
            ui_texts=["挂断"],
            owner_qq="10001",
            allowed_callers=["张三"],
            caller_aliases=[{"display_name": "张三", "qq": "20002"}],
            call_window_title="语音通话",
        )
        self.assertEqual(peer.qq, "20002")
        self.assertEqual(peer.display_name, "张三")
        self.assertEqual(peer.relation, RELATION_ALLOWED)
        self.assertEqual(peer.source, SOURCE_ALIAS_MAP)

    def test_owner_requires_owner_qq_not_owner_like_name(self) -> None:
        peer = resolve_call_peer(
            title="好友的语音通话",
            ui_texts=["好友", "挂断"],
            owner_qq="10001",
            allowed_callers=["好友"],
            caller_aliases=[],
            call_window_title="语音通话",
        )
        self.assertEqual(peer.display_name, "好友")
        self.assertEqual(peer.qq, "")
        self.assertEqual(peer.relation, RELATION_ALLOWED)
        self.assertNotEqual(peer.relation, RELATION_OWNER)

    def test_owner_alias_maps_display_name_to_owner(self) -> None:
        peer = resolve_call_peer(
            title="与好友的语音通话",
            ui_texts=[],
            owner_qq="10001",
            allowed_callers=[],
            caller_aliases=[{"display_name": "好友", "qq": "10001"}],
            call_window_title="语音通话",
        )
        self.assertEqual(peer.qq, "10001")
        self.assertEqual(peer.relation, RELATION_OWNER)
        self.assertEqual(peer.source, SOURCE_ALIAS_MAP)

    def test_unknown_incoming_not_allowed_by_default(self) -> None:
        peer = resolve_call_peer(
            title="语音通话",
            ui_texts=["语音通话", "挂断"],
            owner_qq="10001",
            allowed_callers=["张三"],
            caller_aliases=[],
            call_window_title="语音通话",
        )
        self.assertEqual(peer, resolve_call_peer(title="语音通话"))
        self.assertEqual(peer.relation, RELATION_UNKNOWN)
        self.assertFalse(peer_allows_session(peer))
        self.assertTrue(peer_allows_session(peer, allow_unknown=True))

    def test_ui_text_name_is_extracted(self) -> None:
        peer = resolve_call_peer(
            title="语音通话",
            ui_texts=["挂断", "李四"],
            owner_qq="10001",
            allowed_callers=[],
            call_window_title="语音通话",
        )
        self.assertEqual(peer.display_name, "李四")
        self.assertEqual(peer.source, SOURCE_UI_TEXT)
        self.assertEqual(peer.relation, RELATION_UNKNOWN)

    def test_window_title_without_pattern_is_used(self) -> None:
        peer = resolve_call_peer(
            title="王五",
            ui_texts=[],
            owner_qq="10001",
            allowed_callers=[],
        )
        self.assertEqual(peer.display_name, "王五")
        self.assertEqual(peer.source, SOURCE_WINDOW_TITLE)

    def test_qq_number_from_ui_is_matched_against_whitelist(self) -> None:
        peer = resolve_call_peer(
            title="语音通话",
            ui_texts=["QQ号：20002", "挂断"],
            owner_qq="10001",
            allowed_callers=["20002"],
            call_window_title="语音通话",
            ignore_qqs=["99999"],
        )
        self.assertEqual(peer.qq, "20002")
        self.assertEqual(peer.relation, RELATION_ALLOWED)

    def test_bot_self_id_is_ignored_when_extracting_peer_qq(self) -> None:
        peer = resolve_call_peer(
            title="语音通话",
            ui_texts=["QQ号：99999", "张三"],
            owner_qq="10001",
            allowed_callers=["张三"],
            caller_aliases=[{"display_name": "张三", "qq": "20002"}],
            call_window_title="语音通话",
            ignore_qqs=["99999"],
        )
        self.assertEqual(peer.qq, "20002")
        self.assertEqual(peer.relation, RELATION_ALLOWED)

    def test_display_name_match_without_qq_is_allowed_but_not_owner(self) -> None:
        peer = resolve_call_peer(
            title="张三",
            ui_texts=[],
            owner_qq="10001",
            allowed_callers=["张三"],
            caller_aliases=[],
        )
        self.assertEqual(peer.relation, RELATION_ALLOWED)
        self.assertEqual(peer.qq, "")


if __name__ == "__main__":
    unittest.main()
