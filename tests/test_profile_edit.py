from __future__ import annotations

import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.profile_edit import (  # noqa: E402
    migrate_legacy_emotion_refs,
    scan_import_candidates,
    validate_profile_payload,
)
from astrbot_plugin_qq_realtime_call.webui import is_dashboard_admin  # noqa: E402


def write_test_wav(path: Path, seconds: float = 4.0, rate: int = 8000) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(rate * seconds))


class ProfileEditTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.gpt = self.tmp / "example_a.ckpt"
        self.sovits = self.tmp / "example_a.pth"
        self.ref_wav = self.tmp / "sample_a_01.wav"
        self.gpt.write_bytes(b"x")
        self.sovits.write_bytes(b"x")
        write_test_wav(self.ref_wav)

    def profile(self, profile_id: str = "assistant_a", name: str = "示例助手A") -> dict:
        return {
            "id": profile_id,
            "name": name,
            "match_self_id": ["10001"],
            "match_persona": ["示例助手A"],
            "gpt_weights_path": str(self.gpt),
            "sovits_weights_path": str(self.sovits),
        }

    def ref(self, name: str = "default", **extra) -> dict:
        value = {
            "name": name,
            "keywords": [],
            "ref_audio_path": str(self.ref_wav),
            "prompt_text": "サンプル音声の参考テキストです。",
            "prompt_lang": "ja",
            "speed_factor": 1.0,
            "match_instances": ["assistant_a"],
        }
        value.update(extra)
        return value

    def test_valid_payload_is_normalized(self) -> None:
        profiles, defaults, refs, errors = validate_profile_payload(
            [self.profile()], "assistant_a", [self.ref()]
        )
        self.assertEqual(errors, [])
        self.assertEqual(defaults, "assistant_a")
        self.assertEqual(profiles[0]["__template_key"], "profile")
        self.assertNotIn("emotion_refs", profiles[0])
        self.assertEqual(refs[0]["__template_key"], "emotion")
        self.assertEqual(refs[0]["match_instances"], ["assistant_a"])
        self.assertEqual(refs[0]["prompt_lang"], "ja")

    def test_match_instances_are_multi_select_and_empty_means_all(self) -> None:
        profiles, _defaults, refs, errors = validate_profile_payload(
            [
                self.profile("assistant_a", "示例助手A"),
                self.profile("assistant_b", "示例助手B"),
            ],
            "",
            [
                self.ref("开心", match_instances=["assistant_a", "assistant_b"]),
                self.ref("default", match_instances=[]),
                # Display names are accepted and canonicalized to profile ids.
                self.ref("温柔", match_instances=["示例助手B"]),
            ],
        )
        self.assertEqual(errors, [])
        self.assertEqual(refs[0]["match_instances"], ["assistant_a", "assistant_b"])
        self.assertEqual(refs[1]["match_instances"], [])
        self.assertEqual(refs[2]["match_instances"], ["assistant_b"])

    def test_unknown_instance_and_duplicate_emotion_names_are_errors(self) -> None:
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            [self.profile()],
            "",
            [
                self.ref("开心"),
                self.ref("开心", match_instances=["assistant_a"]),
                self.ref("生气", match_instances=["nobody"]),
            ],
        )
        text = "\n".join(errors)
        self.assertIn("实例「assistant_a」的情绪名「开心」重复", text)
        self.assertIn("匹配实例不存在：nobody", text)

    def test_generic_and_specific_entry_share_name_collision_per_instance(self) -> None:
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            [self.profile()],
            "",
            [
                self.ref("开心", match_instances=[]),
                self.ref("开心", match_instances=["assistant_a"]),
            ],
        )
        text = "\n".join(errors)
        self.assertIn("实例「assistant_a」的情绪名「开心」重复", text)

    def test_missing_files_and_prompt_text_are_errors(self) -> None:
        bad_ref = self.ref(prompt_text="", ref_audio_path=str(self.tmp / "missing.wav"))
        profile = self.profile()
        profile["gpt_weights_path"] = str(self.tmp / "missing.ckpt")
        profiles, _defaults, _refs, errors = validate_profile_payload(
            [profile], "assistant_a", [bad_ref]
        )
        self.assertEqual(len(profiles), 1)
        text = "\n".join(errors)
        self.assertIn("GPT 权重路径不存在", text)
        self.assertIn("prompt_text 不能为空", text)
        self.assertIn("参考音频不存在", text)

    def test_reference_audio_duration_must_be_3_to_10_seconds(self) -> None:
        short = self.tmp / "short.wav"
        long = self.tmp / "long.wav"
        write_test_wav(short, 2.5)
        write_test_wav(long, 10.5)
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            [self.profile()],
            "",
            [
                self.ref("短", ref_audio_path=str(short)),
                self.ref("长", ref_audio_path=str(long)),
            ],
        )
        text = "\n".join(errors)
        self.assertIn("3~10 秒", text)
        self.assertIn("2.50 秒", text)
        self.assertIn("10.50 秒", text)

    def test_reference_audio_duration_boundaries_are_inclusive(self) -> None:
        three = self.tmp / "three.wav"
        ten = self.tmp / "ten.wav"
        write_test_wav(three, 3.0)
        write_test_wav(ten, 10.0)
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            [self.profile()],
            "",
            [
                self.ref("边界3", ref_audio_path=str(three)),
                self.ref("边界10", ref_audio_path=str(ten)),
            ],
        )
        self.assertEqual(errors, [])

    def test_legacy_profile_emotion_refs_are_not_preserved(self) -> None:
        profile = self.profile()
        profile["emotion_refs"] = [self.ref()]
        profiles, _defaults, _refs, errors = validate_profile_payload(
            [profile], "", [self.ref()]
        )
        self.assertEqual(errors, [])
        self.assertNotIn("emotion_refs", profiles[0])

    def test_duplicate_ids_and_bad_default_are_errors(self) -> None:
        profiles = [self.profile(), self.profile()]
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            profiles, "nobody", [self.ref()]
        )
        text = "\n".join(errors)
        self.assertIn("重复", text)
        self.assertIn("default_profiles 指向不存在", text)

    def test_emotion_refs_must_be_a_list(self) -> None:
        _profiles, _defaults, _refs, errors = validate_profile_payload(
            [self.profile()], "", None
        )
        self.assertIn("emotion_refs 必须是列表", "\n".join(errors))

    def test_legacy_profile_refs_migrate_to_shared_list_with_instance_ids(self) -> None:
        profiles = [
            {"id": "assistant_a", "emotion_refs": [self.ref("开心")]},
            {"id": "assistant_b", "emotion_refs": [self.ref("生气")]},
        ]
        old_global = [self.ref("旧全局", match_instances=[])]
        migrated = migrate_legacy_emotion_refs(profiles, old_global)
        self.assertEqual(
            [(item["name"], item["match_instances"]) for item in migrated],
            [("开心", ["assistant_a"]), ("生气", ["assistant_b"])],
        )
        self.assertTrue(all(item["__template_key"] == "emotion" for item in migrated))

    def test_global_assignments_win_over_legacy_when_both_exist(self) -> None:
        global_refs = [self.ref("新公共", match_instances=["assistant_a", "assistant_b"])]
        migrated = migrate_legacy_emotion_refs(
            [{"id": "assistant_a", "emotion_refs": [self.ref("旧")]}], global_refs
        )
        self.assertEqual(migrated[0]["name"], "新公共")

    def test_scan_import_candidates_reads_pipe_format(self) -> None:
        write_test_wav(self.tmp / "sample_a_01.wav")
        write_test_wav(self.tmp / "sample_a_04.wav")
        all_txt = self.tmp / "all.txt"
        all_txt.write_text(
            "\n".join(
                [
                    "/workspace/wav/all/sample_a_01.wav|all|JA|サンプル音声の参考テキストです。",
                    "/workspace/wav/all/sample_a_04.wav|all|JA|元気な口調のサンプルです。",
                    "/workspace/wav/all/missing.wav|all|JA|欠落",
                    "broken line",
                ]
            ),
            encoding="utf-8",
        )
        result = scan_import_candidates(
            str(self.tmp), str(all_txt), search="sample_a_04"
        )
        self.assertEqual(result["returned"], 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["filename"], "sample_a_04.wav")
        self.assertEqual(candidate["prompt_lang"], "ja")
        self.assertTrue(candidate["exists"])
        self.assertTrue(candidate["duration_ok"])
        self.assertAlmostEqual(candidate["duration_seconds"], 4.0, places=2)
        self.assertEqual(candidate["prompt_text"], "元気な口調のサンプルです。")

    def test_scan_import_reports_out_of_range_duration(self) -> None:
        short = self.tmp / "short.wav"
        write_test_wav(short, 2.0)
        all_txt = self.tmp / "all.txt"
        all_txt.write_text(
            "/workspace/short.wav|all|JA|短い。\n", encoding="utf-8"
        )
        result = scan_import_candidates(str(self.tmp), str(all_txt))
        candidate = result["candidates"][0]
        self.assertTrue(candidate["exists"])
        self.assertFalse(candidate["duration_ok"])
        self.assertEqual(candidate["duration_seconds"], 2.0)
        self.assertIn("3~10 秒", candidate["duration_error"])

    def test_scan_import_without_search_reports_missing_files(self) -> None:
        all_txt = self.tmp / "all.txt"
        all_txt.write_text(
            "/workspace/a.wav|all|JA|ある|文\n", encoding="utf-8"
        )
        result = scan_import_candidates(str(self.tmp), str(all_txt))
        self.assertEqual(result["returned"], 1)
        self.assertFalse(result["candidates"][0]["exists"])

    def test_scan_import_rejects_bad_paths(self) -> None:
        with self.assertRaises(ValueError):
            scan_import_candidates(str(self.tmp / "missing"), str(self.tmp / "x.txt"))

    def test_dashboard_admin_check(self) -> None:
        root = {"dashboard": {"username": "admin"}}
        self.assertTrue(is_dashboard_admin("admin", root))
        self.assertFalse(is_dashboard_admin("", root))
        self.assertFalse(is_dashboard_admin("other", root))
        self.assertFalse(is_dashboard_admin("api_key:abc", root))
        self.assertFalse(is_dashboard_admin("admin", {}))


if __name__ == "__main__":
    unittest.main()
