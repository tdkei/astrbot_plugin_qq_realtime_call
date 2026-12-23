from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.microphone_usage import (  # noqa: E402
    _decode_nonpackaged_path,
    microphone_use_mode_from_config,
    normalize_microphone_app_list,
    other_microphone_users_from_snapshot,
    resolve_other_microphone_use,
    validate_microphone_app_list,
)


class MicrophoneUsageTests(unittest.TestCase):
    def test_registry_path_decoding(self) -> None:
        self.assertEqual(
            _decode_nonpackaged_path(
                r"C:#Program Files#Tencent#QQNT#QQ.exe"
            ),
            r"C:\Program Files\Tencent\QQNT\QQ.exe",
        )

    def test_other_app_must_have_a_live_process_and_not_be_our_own_tree(
        self,
    ) -> None:
        entries = [
            ("path", r"C:\Apps\QQ.exe"),
            ("path", r"C:\Apps\own.exe"),
            ("path", r"C:\Apps\closed.exe"),
            ("path", r"C:\Python\python.exe"),
            ("package", "WindowsCamera"),
        ]
        processes = [
            (100, r"C:\Apps\QQ.exe", "QQ.exe"),
            (200, r"C:\Apps\own.exe", "own.exe"),
            (300, r"C:\Python\python.exe", "python.exe"),
            (400, r"C:\Python\python.exe", "python.exe"),
        ]
        self.assertEqual(
            other_microphone_users_from_snapshot(
                entries, processes, own_pids={200, 300}
            ),
            ["QQ.exe", "WindowsCamera", "python.exe"],
        )

    def test_only_own_microphone_entry_is_not_an_other_app(self) -> None:
        self.assertEqual(
            other_microphone_users_from_snapshot(
                [("path", r"C:\AstrBot\python.exe")],
                [(42, r"C:\AstrBot\python.exe", "python.exe")],
                own_pids={42, 41},
            ),
            [],
        )

    def test_microphone_app_lists_normalize_and_validate(self) -> None:
        self.assertEqual(
            normalize_microphone_app_list(
                [
                    r"C:\Program Files\Tencent\QQ.exe",
                    " qq ",
                    "chrome.exe",
                    "CHROME",
                    "",
                    "Microsoft.WindowsCamera_8wekyb3d8bbwe",
                ]
            ),
            (
                "QQ.exe",
                "chrome.exe",
                "Microsoft.WindowsCamera_8wekyb3d8bbwe",
            ),
        )
        self.assertEqual(
            normalize_microphone_app_list("QQ, chrome.exe\nchrome；"),
            ("QQ", "chrome.exe"),
        )
        self.assertIsNone(validate_microphone_app_list(["QQ.exe", "chrome"]))
        self.assertIsNotNone(validate_microphone_app_list([123]))
        self.assertIsNotNone(validate_microphone_app_list(["x" * 129]))
        self.assertIsNotNone(
            validate_microphone_app_list(
                [f"app{index}.exe" for index in range(65)]
            )
        )

    def test_other_microphone_modes_choose_expected_decision(
        self,
    ) -> None:
        self.assertEqual(
            resolve_other_microphone_use(
                ["QQ.exe"], "allow_all", ["ignored"], ["ignored"]
            ),
            (True, "allow_all"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["QQ.exe"], "block_all", ["QQ"], ["QQ"]
            ),
            (False, "block_all"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["QQ.exe"], "blacklist", [], ["qq.exe"]
            ),
            (False, "blacklist"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["Other.exe"], "blacklist", ["Other"], ["QQ"]
            ),
            (True, "blacklist"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["QQ.exe"], "whitelist", ["qq"], []
            ),
            (True, "whitelist"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["Other.exe"], "whitelist", ["QQ"], ["Other"]
            ),
            (False, "whitelist"),
        )
        self.assertEqual(
            resolve_other_microphone_use(
                ["QQ.exe", "chrome.exe"], "whitelist", ["chrome"], []
            ),
            (True, "whitelist"),
        )
        self.assertEqual(
            resolve_other_microphone_use([], "block_all", [], []),
            (True, "none"),
        )

    def test_microphone_use_mode_migrates_legacy_boolean_and_lists(
        self,
    ) -> None:
        self.assertEqual(
            microphone_use_mode_from_config(
                "whitelist", legacy_allow=True, blacklist=["QQ"]
            ),
            "whitelist",
        )
        self.assertEqual(
            microphone_use_mode_from_config("", legacy_allow=True),
            "allow_all",
        )
        self.assertEqual(
            microphone_use_mode_from_config("", legacy_allow=False),
            "block_all",
        )
        self.assertEqual(
            microphone_use_mode_from_config("block_all", legacy_allow=True),
            "allow_all",
        )
        self.assertEqual(
            microphone_use_mode_from_config(
                "", legacy_allow=False, whitelist=["QQ"]
            ),
            "whitelist",
        )
        self.assertEqual(
            microphone_use_mode_from_config(
                "", legacy_allow=True, blacklist=["chrome"]
            ),
            "blacklist",
        )
        self.assertEqual(
            microphone_use_mode_from_config(
                "",
                legacy_allow=True,
                whitelist=["QQ"],
                blacklist=[],
            ),
            "allow_all",
        )


if __name__ == "__main__":
    unittest.main()
