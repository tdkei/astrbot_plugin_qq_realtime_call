from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.tts_weights import GsvWeightManager  # noqa: E402


class WeightManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.gpt_a = self.tmp / "example_a.ckpt"
        self.sovits_a = self.tmp / "example_a.pth"
        self.gpt_b = self.tmp / "example_b.ckpt"
        self.sovits_b = self.tmp / "example_b.pth"
        for path in (self.gpt_a, self.sovits_a, self.gpt_b, self.sovits_b):
            path.write_bytes(b"weights")
        self.calls: list[tuple[str, dict]] = []

    async def requester(self, endpoint: str, params: dict):
        self.calls.append((endpoint, dict(params)))
        return b"ok"

    def make_manager(self) -> GsvWeightManager:
        return GsvWeightManager(
            "http://127.0.0.1:9880", requester=self.requester
        )

    async def test_switches_pair_and_uses_cache_on_repeat(self) -> None:
        manager = self.make_manager()
        result = await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.assertTrue(result.ok)
        self.assertTrue(result.switched_gpt)
        self.assertTrue(result.switched_sovits)
        self.assertEqual(
            self.calls,
            [
                (
                    "http://127.0.0.1:9880/set_gpt_weights",
                    {"weights_path": str(self.gpt_a)},
                ),
                (
                    "http://127.0.0.1:9880/set_sovits_weights",
                    {"weights_path": str(self.sovits_a)},
                ),
            ],
        )
        self.calls.clear()
        again = await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.assertTrue(again.ok)
        self.assertFalse(again.switched_gpt)
        self.assertFalse(again.switched_sovits)
        self.assertEqual(self.calls, [])

    async def test_consecutive_profiles_switch_back_and_forth(self) -> None:
        manager = self.make_manager()
        await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.calls.clear()
        await manager.ensure_weights(str(self.gpt_b), str(self.sovits_b))
        self.assertEqual(len(self.calls), 2)
        await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(manager.loaded_gpt, str(self.gpt_a))
        self.assertEqual(manager.loaded_sovits, str(self.sovits_a))

    async def test_missing_file_does_not_switch(self) -> None:
        manager = self.make_manager()
        result = await manager.ensure_weights(
            str(self.tmp / "missing.ckpt"), str(self.sovits_a)
        )
        self.assertFalse(result.ok)
        self.assertIn("不存在", result.error)
        self.assertEqual(self.calls, [])
        self.assertEqual(manager.loaded_gpt, "")

    async def test_switches_are_mutually_exclusive(self) -> None:
        active = 0
        peak = 0

        async def slow_requester(endpoint: str, params: dict):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            return b"ok"

        manager = GsvWeightManager(
            "http://127.0.0.1:9880", requester=slow_requester
        )
        await asyncio.gather(
            manager.ensure_weights(str(self.gpt_a), str(self.sovits_a)),
            manager.ensure_weights(str(self.gpt_b), str(self.sovits_b)),
        )
        self.assertEqual(peak, 1)
        self.assertIn(manager.loaded_gpt, {str(self.gpt_a), str(self.gpt_b)})
        self.assertIn(manager.loaded_sovits, {str(self.sovits_a), str(self.sovits_b)})

    async def test_http_failure_is_returned_not_raised(self) -> None:
        async def failing_requester(endpoint: str, params: dict):
            raise RuntimeError("server unavailable")

        manager = GsvWeightManager(
            "http://127.0.0.1:9880", requester=failing_requester
        )
        result = await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.assertFalse(result.ok)
        self.assertIn("server unavailable", result.error)
        self.assertEqual(manager.loaded_gpt, "")

    async def test_switch_then_restart_releases_old_weight_cache(self) -> None:
        manager = self.make_manager()
        self.assertFalse(manager.needs_cleanup)
        await manager.ensure_weights(str(self.gpt_a), str(self.sovits_a))
        self.assertTrue(manager.needs_cleanup)
        self.calls.clear()
        restarted = await manager.restart_after_switch(
            ready_timeout=1.0, poll_interval=0.01
        )
        self.assertTrue(restarted)
        self.assertFalse(manager.needs_cleanup)
        self.assertEqual(
            self.calls[0],
            ("http://127.0.0.1:9880/control", {"command": "restart"}),
        )
        self.assertEqual(self.calls[1], ("http://127.0.0.1:9880/docs", {}))
        self.calls.clear()
        self.assertFalse(await manager.restart_after_switch())
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
