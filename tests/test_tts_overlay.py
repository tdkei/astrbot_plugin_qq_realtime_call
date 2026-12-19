from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.emotion import EmotionRegistry  # noqa: E402
from core.tts_overlay import EmotionTTSService  # noqa: E402


class FakeGsvProvider:
    def __init__(self, *, fail_request: bool = False) -> None:
        self.provider_config = {
            "type": "gsv_tts_selfhost",
            "provider": "gpt_sovits",
            "api_base": "http://127.0.0.1:9880",
        }
        self.default_params = {
            "text_lang": "zh",
            "ref_audio_path": "D:/old/default.wav",
            "prompt_text": "旧默认提示文本",
            "prompt_lang": "ja",
            "speed_factor": "1.1",
        }
        self.requests: list[tuple[str, dict]] = []
        self.fallback_calls: list[str] = []
        self.fail_request = fail_request

    def build_synthesis_params(self, text: str) -> dict:
        return {**self.default_params, "text": text}

    async def _make_request(self, endpoint: str, params: dict):
        self.requests.append((endpoint, dict(params)))
        if self.fail_request:
            raise RuntimeError("connection refused")
        return b"RIFF-fake-wav"

    async def get_audio(self, text: str) -> str:
        self.fallback_calls.append(text)
        return "/tmp/provider-default.wav"


class TtsOverlayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.default_wav = self.tmp / "default.wav"
        self.happy_wav = self.tmp / "happy.wav"
        self.default_wav.write_bytes(b"default")
        self.happy_wav.write_bytes(b"happy")
        self.config = {
            "tts": {
                "emotion_refs": [
                    {
                        "name": "default",
                        "keywords": [],
                        "ref_audio_path": str(self.default_wav),
                        "prompt_text": "默认提示",
                        "prompt_lang": "ja",
                        "speed_factor": 1.0,
                    },
                    {
                        "name": "开心",
                        "keywords": ["哈哈"],
                        "ref_audio_path": str(self.happy_wav),
                        "prompt_text": "开心提示",
                        "prompt_lang": "ja",
                        "speed_factor": 0.9,
                    },
                ]
            }
        }

    def make_service(
        self,
        provider: FakeGsvProvider | None = None,
        config: dict | None = None,
    ) -> tuple[EmotionTTSService, FakeGsvProvider, EmotionRegistry]:
        provider = provider or FakeGsvProvider()
        cfg = config if config is not None else self.config
        registry = EmotionRegistry.from_config(cfg)
        service = EmotionTTSService(
            provider=provider,
            config=cfg,
            registry=registry,
            temp_dir=self.tmp,
        )
        return service, provider, registry

    async def test_build_params_overrides_defaults(self) -> None:
        service, _provider, registry = self.make_service()
        entry = registry.find_by_name("开心")
        params = service.build_params("太棒了", entry)
        self.assertEqual(params["ref_audio_path"], str(self.happy_wav))
        self.assertEqual(params["prompt_text"], "开心提示")
        self.assertEqual(params["prompt_lang"], "ja")
        self.assertEqual(params["speed_factor"], 0.9)
        self.assertEqual(params["text"], "太棒了")
        self.assertEqual(params["text_lang"], "zh")

    async def test_synthesized_audio_uses_requested_emotion(self) -> None:
        service, provider, registry = self.make_service()
        entry = registry.find_by_name("开心")
        path = await service.get_audio("太棒了", entry)
        self.assertTrue(Path(path).is_file())
        endpoint, params = provider.requests[-1]
        self.assertEqual(endpoint, "http://127.0.0.1:9880/tts")
        self.assertEqual(params["ref_audio_path"], str(self.happy_wav))
        self.assertEqual(params["speed_factor"], 0.9)
        self.assertEqual(provider.fallback_calls, [])

    async def test_untagged_uses_default_reference(self) -> None:
        service, provider, _registry = self.make_service()
        await service.get_audio("你好")
        self.assertEqual(
            provider.requests[-1][1]["ref_audio_path"],
            str(self.default_wav),
        )

    async def test_missing_selected_reference_falls_back_to_default(self) -> None:
        config = {
            "tts": {
                "emotion_refs": [
                    {
                        "name": "default",
                        "ref_audio_path": str(self.default_wav),
                        "prompt_text": "默认提示",
                        "prompt_lang": "ja",
                    },
                    {
                        "name": "开心",
                        "ref_audio_path": str(self.tmp / "missing.wav"),
                        "prompt_text": "开心提示",
                        "prompt_lang": "ja",
                    },
                ]
            }
        }
        service, provider, registry = self.make_service(config=config)
        await service.get_audio("太棒了", registry.find_by_name("开心"))
        self.assertEqual(
            provider.requests[-1][1]["ref_audio_path"],
            str(self.default_wav),
        )
        self.assertEqual(provider.fallback_calls, [])

    async def test_all_reference_paths_missing_falls_back_to_provider(self) -> None:
        config = {
            "tts": {
                "emotion_refs": [
                    {
                        "name": "default",
                        "ref_audio_path": str(self.tmp / "missing-default.wav"),
                    }
                ]
            }
        }
        service, provider, registry = self.make_service(config=config)
        result = await service.get_audio("你好", registry.default_entry())
        self.assertEqual(result, "/tmp/provider-default.wav")
        self.assertEqual(provider.requests, [])
        self.assertEqual(provider.fallback_calls, ["你好"])

    async def test_http_failure_falls_back_to_provider(self) -> None:
        service, provider, registry = self.make_service(
            FakeGsvProvider(fail_request=True)
        )
        result = await service.get_audio("你好", registry.find_by_name("开心"))
        self.assertEqual(result, "/tmp/provider-default.wav")
        self.assertEqual(provider.fallback_calls, ["你好"])

    async def test_empty_emotion_refs_delegates_to_provider(self) -> None:
        service, provider, _registry = self.make_service(
            config={"tts": {"emotion_refs": []}}
        )
        self.assertFalse(service.active)
        result = await service.get_audio("你好")
        self.assertEqual(result, "/tmp/provider-default.wav")
        self.assertEqual(provider.requests, [])
        self.assertEqual(provider.fallback_calls, ["你好"])
        self.assertEqual(service.prompt_names, ())

    async def test_non_gsv_provider_is_not_overridden(self) -> None:
        provider = FakeGsvProvider()
        provider.provider_config = {"type": "edge_tts", "provider": "edge_tts"}
        service, provider, _registry = self.make_service(provider=provider)
        self.assertFalse(service.active)
        result = await service.get_audio("你好")
        self.assertEqual(result, "/tmp/provider-default.wav")
        self.assertEqual(provider.requests, [])


if __name__ == "__main__":
    unittest.main()

