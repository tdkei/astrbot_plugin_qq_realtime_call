from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.conversation import TurnHistory  # noqa: E402
from core.intent import wants_call  # noqa: E402
from core.text_utils import (  # noqa: E402
    clean_for_speech,
    is_meaningful_transcript,
    split_speech_segments,
    truncate_for_speech,
)


class CleanForSpeechTests(unittest.TestCase):
    def test_removes_markdown_urls_and_emoji(self) -> None:
        cleaned = clean_for_speech(
            "**你好**，这是[链接](https://example.com)。\n"
            "- 第一项\n"
            "`code` 😊"
        )
        self.assertIn("你好", cleaned)
        self.assertIn("第一项", cleaned)
        self.assertIn("code", cleaned)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("😊", cleaned)

    def test_code_block_and_stage_direction_are_not_spoken(self) -> None:
        cleaned = clean_for_speech("（笑）看这里：\n```python\nprint('x')\n```\n结束")
        self.assertNotIn("print", cleaned)
        self.assertNotIn("（笑）", cleaned)
        self.assertIn("结束", cleaned)

    def test_empty_input(self) -> None:
        self.assertEqual(clean_for_speech("   "), "")
        self.assertEqual(clean_for_speech(None), "")


class SpeechSegmentTests(unittest.TestCase):
    def test_sentence_and_soft_comma_splitting(self) -> None:
        segments, rest = split_speech_segments("你好世界，今天天气真不错。我们", soft_limit=4, hard_limit=40)
        self.assertEqual(segments, ["你好世界，", "今天天气真不错。"])
        self.assertEqual(rest, "我们")

    def test_comma_below_soft_limit_is_kept(self) -> None:
        segments, rest = split_speech_segments("你好，今天天气真不错。我们", soft_limit=4, hard_limit=40)
        self.assertEqual(segments, ["你好，今天天气真不错。"])
        self.assertEqual(rest, "我们")

    def test_english_period_and_decimal(self) -> None:
        segments, rest = split_speech_segments("Pi is 3.14 here. That is fine. Next", soft_limit=10, hard_limit=80)
        self.assertEqual(segments, ["Pi is 3.14 here.", "That is fine."])
        self.assertEqual(rest, "Next")

    def test_hard_limit(self) -> None:
        text = "一二三四五六七八九十" * 3
        segments, rest = split_speech_segments(text, soft_limit=4, hard_limit=20)
        self.assertEqual(rest, "一二三四五六七八九十")
        self.assertEqual("".join(segments) + rest, text)
        self.assertTrue(all(len(segment) <= 20 for segment in segments))

    def test_flush_leaves_remainder_for_caller(self) -> None:
        segments, rest = split_speech_segments("没有标点", soft_limit=4, hard_limit=40)
        self.assertEqual(segments, [])
        self.assertEqual(rest, "没有标点")


class TranscriptTests(unittest.TestCase):
    def test_hallucination_filter(self) -> None:
        self.assertFalse(is_meaningful_transcript("Music"))
        self.assertFalse(is_meaningful_transcript("字幕由 Amara.org 社区提供"))
        self.assertFalse(is_meaningful_transcript("。。。"))
        self.assertFalse(is_meaningful_transcript(""))
        self.assertTrue(is_meaningful_transcript("你好，能听到吗？"))
        self.assertTrue(is_meaningful_transcript("Hello there."))

    def test_truncate_prefers_sentence_boundary(self) -> None:
        self.assertEqual(truncate_for_speech("你好世界。这是很长的话。", 8), "你好世界。")
        self.assertEqual(truncate_for_speech("短句。", 20), "短句。")


class TurnHistoryTests(unittest.TestCase):
    def test_max_messages_trim_and_start_with_user(self) -> None:
        history = TurnHistory(max_messages=4, max_chars=10000)
        for index in range(3):
            history.add_user(f"u{index}")
            history.add_assistant(f"a{index}")
        self.assertEqual(
            history.messages,
            [
                {"role": "user", "content": "u1"},
                {"role": "assistant", "content": "a1"},
                {"role": "user", "content": "u2"},
                {"role": "assistant", "content": "a2"},
            ],
        )

    def test_max_chars_removes_old_pairs_but_keeps_current_user(self) -> None:
        history = TurnHistory(max_messages=10, max_chars=200)
        history.add_user("u" * 100)
        history.add_assistant("a" * 100)
        history.add_user("current")
        self.assertEqual(history.messages, [{"role": "user", "content": "current"}])

    def test_duplicate_assistant_message_not_added_twice(self) -> None:
        history = TurnHistory()
        history.add_user("你好")
        history.add_assistant("你好")
        history.add_assistant("你好")
        self.assertEqual(len(history), 2)
        snapshot = history.messages_for_llm()
        snapshot.append({"role": "user", "content": "外部修改"})
        self.assertEqual(len(history), 2)


class IntentTests(unittest.TestCase):
    def test_positive_call_intents(self) -> None:
        for text in (
            "给我打个电话",
            "给我打个语音电话",
            "帮我拨打语音电话",
            "打电话给我",
            "能打给我吗",
            "call me please",
        ):
            self.assertTrue(wants_call(text), text)

    def test_negative_and_non_intents(self) -> None:
        for text in (
            "不要给我打电话",
            "别给我打语音电话",
            "我今天不想打电话",
            "我想给你打电话",
            "/voicecall call",
            "voicecall 给我打电话",
        ):
            self.assertFalse(wants_call(text), text)


if __name__ == "__main__":
    unittest.main()
