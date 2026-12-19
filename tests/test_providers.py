from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.providers import ProviderResolutionError, resolve_provider_bundle  # noqa: E402


class FakeProvider:
    def __init__(self, provider_id: str, provider_type: str, *, methods=()) -> None:
        self.provider_config = {
            "id": provider_id,
            "type": provider_type,
            "provider": provider_type,
        }
        for method in methods:
            setattr(self, method, self._method)

    @staticmethod
    async def _method(*args, **kwargs):
        return ""

    def get_model(self) -> str:
        return "fake-model"


class FakeContext:
    def __init__(
        self,
        *,
        stt=None,
        tts=None,
        llm=None,
        using_stt=None,
        using_tts=None,
        using_llm=None,
    ) -> None:
        self.stt = stt or []
        self.tts = tts or []
        self.llm = llm or []
        self.using_stt = using_stt
        self.using_tts = using_tts
        self.using_llm = using_llm

    def get_all_stt_providers(self):
        return list(self.stt)

    def get_all_tts_providers(self):
        return list(self.tts)

    def get_all_providers(self):
        return list(self.llm)

    def get_provider_by_id(self, provider_id: str):
        for provider in [*self.stt, *self.tts, *self.llm]:
            if provider.provider_config.get("id") == provider_id:
                return provider
        return None

    async def get_using_stt_provider_async(self, umo=None):
        return self.using_stt

    async def get_using_tts_provider_async(self, umo=None):
        return self.using_tts

    async def get_using_provider_async(self, umo=None):
        return self.using_llm


STT_OTHER = FakeProvider("other_stt", "some_stt", methods=("get_text",))
STT_WHISPER = FakeProvider("whisper_selfhost", "openai_whisper_selfhost", methods=("get_text",))
TTS_OTHER = FakeProvider("other_tts", "some_tts", methods=("get_audio",))
TTS_GSV = FakeProvider("gsv_tts", "gsv_tts_selfhost", methods=("get_audio",))
LLM_CURRENT = FakeProvider("current_llm", "openai_chat_completion", methods=("text_chat", "text_chat_stream"))


class ProviderResolutionTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_ids_are_used(self) -> None:
        context = FakeContext(
            stt=[STT_WHISPER],
            tts=[TTS_GSV],
            llm=[LLM_CURRENT],
        )
        config = {
            "providers": {
                "stt_provider_id": "whisper_selfhost",
                "tts_provider_id": "gsv_tts",
                "llm_provider_id": "current_llm",
            }
        }
        bundle = await resolve_provider_bundle(context, config)
        self.assertIs(bundle.stt, STT_WHISPER)
        self.assertIs(bundle.tts, TTS_GSV)
        self.assertIs(bundle.llm, LLM_CURRENT)
        self.assertIn("openai_whisper_selfhost", bundle.status()["stt"])

    async def test_prefers_local_types_when_ids_missing(self) -> None:
        context = FakeContext(
            stt=[STT_OTHER, STT_WHISPER],
            tts=[TTS_OTHER, TTS_GSV],
            llm=[LLM_CURRENT],
        )
        config = {"providers": {"stt_provider_id": "", "tts_provider_id": "", "llm_provider_id": ""}}
        bundle = await resolve_provider_bundle(context, config)
        self.assertIs(bundle.stt, STT_WHISPER)
        self.assertIs(bundle.tts, TTS_GSV)
        self.assertIs(bundle.llm, LLM_CURRENT)

    async def test_using_provider_takes_priority_over_type_fallback(self) -> None:
        context = FakeContext(
            stt=[STT_WHISPER, STT_OTHER],
            tts=[TTS_GSV, TTS_OTHER],
            llm=[LLM_CURRENT],
            using_stt=STT_OTHER,
            using_tts=TTS_OTHER,
        )
        config = {"providers": {"stt_provider_id": "missing", "tts_provider_id": "missing"}}
        bundle = await resolve_provider_bundle(context, config)
        self.assertIs(bundle.stt, STT_OTHER)
        self.assertIs(bundle.tts, TTS_OTHER)

    async def test_missing_tts_raises_useful_error(self) -> None:
        context = FakeContext(
            stt=[STT_WHISPER],
            tts=[],
            llm=[LLM_CURRENT],
        )
        config = {"providers": {"stt_provider_id": "whisper_selfhost", "tts_provider_id": "gsv_tts"}}
        with self.assertRaises(ProviderResolutionError) as ctx:
            await resolve_provider_bundle(context, config)
        self.assertIn("TTS", str(ctx.exception))
        self.assertIn("gsv_tts", str(ctx.exception))

    async def test_non_chat_llm_is_not_selected(self) -> None:
        not_llm = FakeProvider("embed", "embedding")
        context = FakeContext(stt=[STT_WHISPER], tts=[TTS_GSV], llm=[not_llm])
        with self.assertRaises(ProviderResolutionError):
            await resolve_provider_bundle(context, {})


if __name__ == "__main__":
    unittest.main()

