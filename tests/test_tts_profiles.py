from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.emotion import EmotionRegistry  # noqa: E402
from core.tts_profiles import (  # noqa: E402
    TTSProfileRegistry,
    effective_emotion_registry,
)


def make_config(**tts_overrides) -> dict:
    tts = {
        "default_profiles": "",
        "profiles": [
            {
                "id": "assistant_a",
                "name": "示例助手A",
                "match_self_id": ["123456789"],
                "match_persona": ["示例助手A"],
                "gpt_weights_path": "D:/weights/example_a.ckpt",
                "sovits_weights_path": "D:/weights/example_a.pth",
                "emotion_refs": [
                    {
                        "name": "默认",
                        "ref_audio_path": "D:/refs/sample_a_01.wav",
                        "prompt_text": "サンプル音声の参考テキストです。",
                        "prompt_lang": "ja",
                    },
                    {
                        "name": "开心",
                        "ref_audio_path": "D:/refs/sample_a_04.wav",
                        "prompt_text": "元気な口調のサンプルです。",
                        "prompt_lang": "ja",
                    },
                ],
            },
            {
                "id": "assistant_b",
                "name": "示例助手B",
                "match_self_id": [],
                "match_persona": ["示例助手B"],
                "gpt_weights_path": "D:/weights/example_b.ckpt",
                "sovits_weights_path": "D:/weights/example_b.pth",
                "emotion_refs": [
                    {
                        "name": "默认",
                        "ref_audio_path": "D:/refs/sample_b_01.wav",
                        "prompt_text": "テスト",
                        "prompt_lang": "ja",
                    }
                ],
            },
        ],
    }
    tts.update(tts_overrides)
    return {"tts": tts}


class TtsProfileTests(unittest.TestCase):
    def test_self_id_match_takes_priority_over_persona(self) -> None:
        registry = TTSProfileRegistry.from_config(make_config())
        match = registry.match("123456789", "示例助手B")
        self.assertIsNotNone(match)
        self.assertEqual(match.profile.id, "assistant_a")
        self.assertEqual(match.matched_by, "self_id")

    def test_persona_match_when_self_id_misses(self) -> None:
        registry = TTSProfileRegistry.from_config(make_config())
        match = registry.match("999999", "示例助手B")
        self.assertIsNotNone(match)
        self.assertEqual(match.profile.id, "assistant_b")
        self.assertEqual(match.profile.gpt_weights_path, "D:/weights/example_b.ckpt")
        self.assertEqual(match.matched_by, "persona")

    def test_default_profile_is_last_match(self) -> None:
        registry = TTSProfileRegistry.from_config(
            make_config(default_profiles="assistant_a")
        )
        match = registry.match("999999", "另一个人格")
        self.assertIsNotNone(match)
        self.assertEqual(match.profile.id, "assistant_a")
        self.assertEqual(match.matched_by, "default")

    def test_default_profile_list_and_missing_entries(self) -> None:
        registry = TTSProfileRegistry.from_config(
            make_config(default_profiles="missing, assistant_b")
        )
        match = registry.match("", "")
        self.assertIsNotNone(match)
        self.assertEqual(match.profile.id, "assistant_b")

    def test_profiles_empty_keeps_global_fallback(self) -> None:
        registry = TTSProfileRegistry.from_config(
            {"tts": {"emotion_refs": [], "profiles": []}}
        )
        self.assertFalse(registry)
        self.assertIsNone(registry.match("123", "示例助手A"))

    def test_duplicate_ids_are_ignored(self) -> None:
        config = make_config()
        config["tts"]["profiles"].append(dict(config["tts"]["profiles"][0]))
        registry = TTSProfileRegistry.from_config(config)
        self.assertEqual([p.id for p in registry.profiles], ["assistant_a", "assistant_b"])

    def test_profile_has_its_own_emotion_refs(self) -> None:
        registry = TTSProfileRegistry.from_config(make_config())
        assistant_a = registry.get("assistant_a")
        assistant_b = registry.get("assistant_b")
        assert assistant_a is not None and assistant_b is not None
        self.assertEqual(assistant_a.emotion_registry.prompt_names(), ("开心",))
        self.assertEqual(assistant_b.emotion_registry.prompt_names(), ())
        self.assertEqual(
            assistant_a.emotion_registry.default_entry().ref_audio_path,
            "D:/refs/sample_a_01.wav",
        )

    def test_invalid_items_are_skipped_without_raising(self) -> None:
        registry = TTSProfileRegistry.from_config(
            {"tts": {"profiles": ["x", {"name": "no id"}, {"id": "ok"}]}}
        )
        self.assertEqual([p.id for p in registry.profiles], ["ok"])
        self.assertEqual(registry.get("ok").gpt_weights_path, "")

    def test_shared_emotion_refs_filter_by_match_instances(self) -> None:
        config = make_config(
            emotion_refs=[
                {
                    "name": "开心",
                    "match_instances": ["assistant_a", "assistant_b"],
                    "ref_audio_path": "D:/refs/shared.wav",
                    "prompt_text": "共有",
                },
                {
                    "name": "温柔",
                    "match_instances": ["assistant_b"],
                    "ref_audio_path": "D:/refs/assistant_b.wav",
                    "prompt_text": "示例助手B",
                },
                {
                    "name": "default",
                    "match_instances": [],
                    "ref_audio_path": "D:/refs/default.wav",
                    "prompt_text": "通用",
                },
            ]
        )
        registry = TTSProfileRegistry.from_config(config)
        assistant_a = registry.get("assistant_a")
        assistant_b = registry.get("assistant_b")
        assert assistant_a is not None and assistant_b is not None
        profile_a_refs = effective_emotion_registry(
            config, assistant_a, self_id="123456789"
        )
        profile_b_refs = effective_emotion_registry(config, assistant_b, self_id="999")
        self.assertEqual(profile_a_refs.prompt_names(), ("开心",))
        self.assertEqual(set(profile_b_refs.prompt_names()), {"开心", "温柔"})
        self.assertEqual(profile_a_refs.default_entry().name, "default")
        generic = effective_emotion_registry(config, None, self_id="missing")
        self.assertEqual(generic.prompt_names(), ())
        self.assertEqual(generic.default_entry().name, "default")

    def test_shared_emotion_registry_parses_empty_matches_as_all(self) -> None:
        registry = EmotionRegistry.from_config(
            {
                "tts": {
                    "emotion_refs": [
                        {
                            "name": "默认",
                            "match_instances": [],
                            "ref_audio_path": "D:/refs/generic.wav",
                            "prompt_text": "通用",
                        }
                    ]
                }
            }
        )
        self.assertEqual(registry.prompt_names(), ())
        self.assertTrue(registry.default_entry().match_instances == ())
        self.assertEqual(
            registry.for_instances(["assistant_a"]).default_entry().ref_audio_path,
            "D:/refs/generic.wav",
        )


if __name__ == "__main__":
    unittest.main()
