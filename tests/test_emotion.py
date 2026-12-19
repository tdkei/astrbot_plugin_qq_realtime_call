from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.emotion import (  # noqa: E402
    EmotionRegistry,
    EmotionTracker,
    parse_emotion_prefix,
    strip_emotion_tags,
)


def make_config() -> dict:
    return {
        "tts": {
            "emotion_refs": [
                {
                    "__template_key": "emotion",
                    "name": "default",
                    "keywords": [],
                    "ref_audio_path": "D:/voices/default.wav",
                    "prompt_text": "默认参考文本",
                    "prompt_lang": "ja",
                    "speed_factor": 1.0,
                },
                {
                    "name": "开心",
                    "keywords": ["哈哈", "太棒了"],
                    "ref_audio_path": "D:/voices/happy.wav",
                    "prompt_text": "开心参考文本",
                    "prompt_lang": "ja",
                    "speed_factor": 1.1,
                },
                {
                    "name": "温柔",
                    "keywords": ["轻轻", "安慰"],
                    "ref_audio_path": "D:/voices/gentle.wav",
                    "prompt_text": "温柔参考文本",
                    "prompt_lang": "zh",
                },
            ]
        }
    }


class EmotionParsingTests(unittest.TestCase):
    def test_loads_template_list_and_ignores_template_key(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        self.assertEqual(len(registry), 3)
        self.assertEqual(registry.find_by_name("开心").ref_audio_path, "D:/voices/happy.wav")
        self.assertEqual(registry.find_by_name("温柔").speed_factor, 1.0)
        self.assertEqual(registry.default_entry().name, "default")
        self.assertEqual(registry.prompt_names(), ("开心", "温柔"))

    def test_empty_or_invalid_config_has_no_registry(self) -> None:
        self.assertFalse(EmotionRegistry.from_config({}))
        self.assertFalse(EmotionRegistry.from_config({"tts": {"emotion_refs": {}}}))
        self.assertFalse(
            EmotionRegistry.from_config(
                {"tts": {"emotion_refs": [{"name": ""}, "invalid"]}}
            )
        )

    def test_parse_bracket_and_angle_prefixes(self) -> None:
        text, tag, had_tag = parse_emotion_prefix("[开心]太棒了！")
        self.assertEqual((text, tag, had_tag), ("太棒了！", "开心", True))
        text, tag, had_tag = parse_emotion_prefix("  <emo:开心> 太棒了！")
        self.assertEqual((text, tag, had_tag), ("太棒了！", "开心", True))
        text, tag, had_tag = parse_emotion_prefix("[开心]<emo:温柔>太棒了。")
        self.assertEqual((text, tag, had_tag), ("太棒了。", "温柔", True))

    def test_markdown_link_is_not_an_emotion_tag(self) -> None:
        text, tag, had_tag = parse_emotion_prefix("[链接文字](https://example.com) 你好")
        self.assertEqual(tag, None)
        self.assertFalse(had_tag)
        self.assertIn("链接文字", text)

    def test_strip_tags_from_history_text(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        cleaned = strip_emotion_tags(
            "好的。[开心]太棒了！<emo:温柔>今天也很开心。[未知]结束。",
            registry,
        )
        self.assertNotIn("[开心]", cleaned)
        self.assertNotIn("[未知]", cleaned)
        self.assertNotIn("<emo:温柔>", cleaned)
        self.assertIn("太棒了", cleaned)
        self.assertIn("今天也很开心", cleaned)

    def test_unknown_tag_falls_back_to_default(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        segment = EmotionTracker(registry).consume("[未知]你好。")
        self.assertTrue(segment.had_tag)
        self.assertEqual(segment.emotion.name, "default")
        self.assertNotIn("未知", segment.text)

    def test_explicit_tag_wins_and_sticks_to_later_sentences(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        tracker = EmotionTracker(registry)
        first = tracker.consume("[开心]哈哈，太棒了！")
        second = tracker.consume("不过还有一点小事。")
        self.assertEqual(first.emotion.name, "开心")
        self.assertEqual(second.emotion.name, "开心")

    def test_keyword_fallback_without_tag(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        tracker = EmotionTracker(registry)
        first = tracker.consume("哈哈，太棒了！")
        second = tracker.consume("今天天气不错。")
        self.assertEqual(first.emotion.name, "开心")
        self.assertEqual(second.emotion.name, "开心")

    def test_no_tag_or_keyword_uses_default(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        segment = EmotionTracker(registry).consume("你好。")
        self.assertEqual(segment.emotion.name, "default")

    def test_no_default_entry_falls_back_to_none(self) -> None:
        registry = EmotionRegistry.from_config(
            {
                "tts": {
                    "emotion_refs": [
                        {
                            "name": "开心",
                            "keywords": ["哈哈"],
                            "ref_audio_path": "D:/voices/happy.wav",
                            "prompt_text": "开心参考文本",
                            "prompt_lang": "ja",
                        }
                    ]
                }
            }
        )
        self.assertIsNone(EmotionTracker(registry).consume("你好。").emotion)

    def test_tag_can_match_configured_keyword(self) -> None:
        registry = EmotionRegistry.from_config(make_config())
        segment = EmotionTracker(registry).consume("[哈哈]太棒了！")
        self.assertEqual(segment.emotion.name, "开心")
        self.assertEqual(segment.text, "太棒了！")


if __name__ == "__main__":
    unittest.main()
