from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.conversation import TurnHistory  # noqa: E402
from core.emotion import EmotionRef, EmotionRegistry  # noqa: E402
from core.llm_stream import LLMStreamError, iter_llm_text  # noqa: E402
from core.pipeline import CallPipeline, PipelineSettings  # noqa: E402
from core.vad import Utterance  # noqa: E402


def make_utterance() -> Utterance:
    return Utterance(
        samples=np.zeros(16000, dtype=np.int16),
        sample_rate=16000,
        duration_s=1.0,
    )


class FakeResponse:
    def __init__(
        self,
        text: str,
        *,
        is_chunk: bool,
        role: str = "assistant",
        tools_call_name: list[str] | None = None,
        tools_call_args: list[dict] | None = None,
        tools_call_ids: list[str] | None = None,
    ) -> None:
        self.completion_text = text
        self.is_chunk = is_chunk
        self.role = role
        self.tools_call_name = tools_call_name or []
        self.tools_call_args = tools_call_args or []
        self.tools_call_ids = tools_call_ids or []


class FakeSTT:
    def __init__(self, text: str = "你好", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.paths: list[str] = []

    async def get_text(self, audio_url: str) -> str:
        self.paths.append(audio_url)
        self.assert_wav_exists(audio_url)
        if self.error is not None:
            raise self.error
        return self.text

    @staticmethod
    def assert_wav_exists(path: str) -> None:
        if not Path(path).is_file():
            raise AssertionError(f"utterance wav not found: {path}")


class FakeLLM:
    def __init__(
        self,
        chunks: list[str],
        *,
        hang_after: int | None = None,
    ) -> None:
        self.chunks = chunks
        self.hang_after = hang_after
        self.gate = asyncio.Event()
        self.calls: list[dict] = []

    async def text_chat_stream(
        self,
        contexts=None,
        system_prompt=None,
        request_max_retries=None,
        func_tool=None,
    ):
        self.calls.append(
            {
                "contexts": [dict(item) for item in (contexts or [])],
                "system_prompt": system_prompt,
                "request_max_retries": request_max_retries,
                "func_tool": func_tool,
            }
        )
        for index, chunk in enumerate(self.chunks):
            if self.hang_after is not None and index == self.hang_after:
                await self.gate.wait()
            yield FakeResponse(chunk, is_chunk=True)
        yield FakeResponse("".join(self.chunks), is_chunk=False)

    async def text_chat(self, **kwargs):  # pragma: no cover - stream is preferred
        raise AssertionError("stream should be used")


class FakeTTS:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def get_audio(self, text: str) -> str:
        self.texts.append(text)
        return f"/tmp/fake-tts-{len(self.texts)}.wav"


class FakeOverlay:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    async def get_audio(self, text: str, emotion: EmotionRef | None = None) -> str:
        self.calls.append((text, emotion.name if emotion else None))
        return f"/tmp/fake-emotion-tts-{len(self.calls)}.wav"


class FakeToolLLM:
    def __init__(
        self,
        tool_calls: list[dict],
        chunks: list[str] | None = None,
        farewell_chunks: list[str] | None = None,
        farewell_error: Exception | None = None,
    ) -> None:
        self.tool_calls = tool_calls
        self.chunks = chunks or []
        self.farewell_chunks = farewell_chunks or []
        self.farewell_error = farewell_error
        self.calls: list[dict] = []
        self.func_tool = None

    async def text_chat_stream(
        self,
        contexts=None,
        system_prompt=None,
        request_max_retries=None,
        func_tool=None,
    ):
        self.func_tool = func_tool
        self.calls.append(
            {
                "contexts": [dict(item) for item in (contexts or [])],
                "system_prompt": system_prompt,
                "request_max_retries": request_max_retries,
                "func_tool": func_tool,
            }
        )
        if len(self.calls) == 1:
            for chunk in self.chunks:
                yield FakeResponse(chunk, is_chunk=True)
            yield FakeResponse(
                "",
                is_chunk=False,
                role="tool",
                tools_call_name=[item["name"] for item in self.tool_calls],
                tools_call_args=[item.get("args", {}) for item in self.tool_calls],
                tools_call_ids=[item.get("id", "") for item in self.tool_calls],
            )
            return
        if self.farewell_error is not None:
            raise self.farewell_error
        for chunk in self.farewell_chunks:
            yield FakeResponse(chunk, is_chunk=True)
        yield FakeResponse("".join(self.farewell_chunks), is_chunk=False)


def make_custom_pipeline(
    tmp: str,
    *,
    llm=None,
    tts=None,
    speak=None,
    **pipeline_kwargs,
):
    stt = FakeSTT()
    llm = llm or FakeLLM(["你好。"])
    tts = tts or FakeTTS()
    spoken: list[str] = []

    async def default_speak(path: str, stop_event) -> bool:
        spoken.append(path)
        return True

    providers = SimpleNamespace(stt=stt, llm=llm, tts=tts)
    history = TurnHistory(max_messages=10, max_chars=5000)
    settings = PipelineSettings(
        system_prompt="SYS",
        error_reply="ERR",
        soft_split_chars=4,
        hard_split_chars=60,
        max_reply_chars=200,
        log_transcripts=False,
        max_history_messages=10,
    )
    pipeline = CallPipeline(
        providers=providers,
        history=history,
        settings=settings,
        temp_dir=tmp,
        speak=speak or default_speak,
        **pipeline_kwargs,
    )
    return pipeline, stt, llm, tts, spoken, history


class BlockingSTT(FakeSTT):
    def __init__(self, text: str = "你好") -> None:
        super().__init__(text)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_text(self, audio_url: str) -> str:
        self.paths.append(audio_url)
        self.assert_wav_exists(audio_url)
        self.started.set()
        await self.release.wait()
        return self.text


def make_pipeline(tmp: str, **setting_overrides):
    stt = FakeSTT()
    llm = FakeLLM(["你好！", "今天", "天气不错。", "再见"])
    tts = FakeTTS()
    spoken: list[str] = []

    async def speak(path: str, stop_event) -> bool:
        spoken.append(path)
        return True

    settings = PipelineSettings(
        system_prompt="SYS",
        error_reply="ERR",
        soft_split_chars=4,
        hard_split_chars=60,
        max_reply_chars=200,
        log_transcripts=False,
        max_history_messages=10,
    )
    for key, value in setting_overrides.items():
        setattr(settings, key, value)
    providers = SimpleNamespace(stt=stt, llm=llm, tts=tts)
    history = TurnHistory(max_messages=10, max_chars=5000)
    pipeline = CallPipeline(
        providers=providers,
        history=history,
        settings=settings,
        temp_dir=tmp,
        speak=speak,
    )
    return pipeline, stt, llm, tts, spoken, history


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_streaming_turn_splits_and_plays(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipeline, stt, llm, tts, spoken, history = make_pipeline(tmp)
            await pipeline.handle_utterance(make_utterance())

            self.assertEqual(len(stt.paths), 1)
            self.assertEqual(tts.texts, ["你好！", "今天天气不错。", "再见"])
            self.assertEqual(spoken, [
                "/tmp/fake-tts-1.wav",
                "/tmp/fake-tts-2.wav",
                "/tmp/fake-tts-3.wav",
            ])
            self.assertEqual(llm.calls[0]["system_prompt"], "SYS")
            self.assertEqual(
                llm.calls[0]["contexts"],
                [{"role": "user", "content": "你好"}],
            )
            self.assertEqual(
                history.messages,
                [
                    {"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "你好！今天天气不错。再见"},
                ],
            )
            # The temporary utterance WAV is removed after STT.
            self.assertEqual(list(Path(tmp).glob("utterance-*.wav")), [])

    async def test_second_turn_includes_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipeline, stt, llm, tts, spoken, history = make_pipeline(tmp)
            await pipeline.handle_utterance(make_utterance())
            stt.text = "再说一句"
            await pipeline.handle_utterance(make_utterance())
            second_contexts = llm.calls[1]["contexts"]
            self.assertEqual(second_contexts[-1], {"role": "user", "content": "再说一句"})
            self.assertEqual(
                [item["role"] for item in second_contexts],
                ["user", "assistant", "user"],
            )

    async def test_invalid_transcript_skips_llm_and_tts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipeline, stt, llm, tts, spoken, history = make_pipeline(tmp)
            stt.text = "Music"
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(llm.calls, [])
            self.assertEqual(tts.texts, [])
            self.assertEqual(history.messages, [])

    async def test_stt_error_speaks_error_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipeline, stt, llm, tts, spoken, history = make_pipeline(tmp)
            stt.error = RuntimeError("STT down")
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(llm.calls, [])
            self.assertEqual(tts.texts, ["ERR"])
            self.assertEqual(spoken, ["/tmp/fake-tts-1.wav"])
            self.assertEqual(history.messages, [])

    async def test_cancel_midstream_keeps_partial_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stt = FakeSTT("你好")
            llm = FakeLLM(["第一句。", "第二句。"], hang_after=1)
            tts = FakeTTS()
            spoken: list[str] = []
            first_spoken = asyncio.Event()

            async def speak(path: str, stop_event) -> bool:
                spoken.append(path)
                first_spoken.set()
                return True

            providers = SimpleNamespace(stt=stt, llm=llm, tts=tts)
            history = TurnHistory(max_messages=10, max_chars=5000)
            settings = PipelineSettings(
                system_prompt="SYS",
                error_reply="ERR",
                soft_split_chars=4,
                hard_split_chars=60,
                log_transcripts=False,
            )
            pipeline = CallPipeline(
                providers=providers,
                history=history,
                settings=settings,
                temp_dir=tmp,
                speak=speak,
            )
            task = asyncio.create_task(pipeline.handle_utterance(make_utterance()))
            await asyncio.wait_for(first_spoken.wait(), timeout=2.0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(tts.texts, ["第一句。"])
            self.assertEqual(
                history.messages,
                [
                    {"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "第一句。"},
                ],
            )

    async def test_stop_event_prevents_subsequent_tts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pipeline, stt, llm, tts, spoken, history = make_pipeline(tmp)
            stop_event = __import__("threading").Event()

            async def speak(path: str, stop_event_arg) -> bool:
                spoken.append(path)
                stop_event_arg.set()
                return False

            pipeline._speak = speak  # type: ignore[attr-defined]
            await pipeline.handle_utterance(make_utterance(), stop_event)
            self.assertEqual(tts.texts, ["你好！"])
            self.assertEqual(len(spoken), 1)
            # The chunk that produced the spoken segment is retained in history.
            self.assertEqual(history.messages[0]["role"], "user")

    async def test_cancelled_stt_keeps_wav_until_background_task_finishes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stt = BlockingSTT()
            llm = FakeLLM(["不会走到这里"])
            tts = FakeTTS()
            providers = SimpleNamespace(stt=stt, llm=llm, tts=tts)
            history = TurnHistory(max_messages=10, max_chars=5000)
            settings = PipelineSettings(
                system_prompt="SYS",
                error_reply="ERR",
                log_transcripts=False,
            )

            async def speak(path: str, stop_event) -> bool:
                raise AssertionError("TTS must not run for a cancelled STT turn")

            pipeline = CallPipeline(
                providers=providers,
                history=history,
                settings=settings,
                temp_dir=tmp,
                speak=speak,
            )
            task = asyncio.create_task(pipeline.handle_utterance(make_utterance()))
            await asyncio.wait_for(stt.started.wait(), timeout=2.0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

            # The executor thread cannot be cancelled; the temporary WAV must
            # survive until the provider's get_text coroutine finishes.
            wav_files = list(Path(tmp).glob("utterance-*.wav"))
            self.assertEqual(len(wav_files), 1)
            stt.release.set()
            for _ in range(50):
                if not list(Path(tmp).glob("utterance-*.wav")):
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(list(Path(tmp).glob("utterance-*.wav")), [])
            self.assertEqual(llm.calls, [])
            self.assertEqual(tts.texts, [])
            self.assertEqual(history.messages, [])

    async def test_llm_hangup_gets_one_farewell_before_actual_hangup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            llm = FakeToolLLM(
                [{"name": "end_qq_voice_call", "args": {}, "id": "call-1"}],
                farewell_chunks=["再见，保重。"],
            )
            hangup_calls: list[int] = []
            events: list[str] = []
            outcomes: list[dict] = []

            async def speak(path: str, stop_event) -> bool:
                events.append("speak")
                return True

            def request_hangup() -> None:
                events.append("hangup")
                hangup_calls.append(1)

            pipeline, _stt, _llm, tts, _spoken, history = make_custom_pipeline(
                tmp,
                llm=llm,
                llm_tools=object(),
                speak=speak,
                request_hangup=request_hangup,
                on_turn_finished=outcomes.append,
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(hangup_calls, [1])
            self.assertEqual(events, ["speak", "hangup"])
            self.assertEqual(tts.texts, ["再见，保重。"])
            self.assertEqual(len(llm.calls), 2)
            self.assertIsNotNone(llm.calls[0]["func_tool"])
            self.assertIsNone(llm.calls[1]["func_tool"])
            self.assertIn(
                "挂断前最后一次回答", llm.calls[1]["system_prompt"]
            )
            self.assertIn(
                "通话即将结束", llm.calls[1]["contexts"][-1]["content"]
            )
            self.assertEqual(
                history.messages,
                [
                    {"role": "user", "content": "你好"},
                    {"role": "assistant", "content": "再见，保重。"},
                ],
            )
            self.assertEqual(len(outcomes), 1)
            self.assertEqual(outcomes[0]["assistant_text"], "再见，保重。")
            self.assertTrue(outcomes[0]["completed"])
            self.assertFalse(outcomes[0]["interrupted"])

    async def test_llm_hangup_still_hangs_up_if_farewell_generation_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            llm = FakeToolLLM(
                [{"name": "end_qq_voice_call", "args": {}, "id": "call-1"}],
                farewell_error=RuntimeError("farewell model unavailable"),
            )
            hangup_calls: list[int] = []
            outcomes: list[dict] = []
            pipeline, _stt, _llm, tts, _spoken, history = make_custom_pipeline(
                tmp,
                llm=llm,
                llm_tools=object(),
                request_hangup=lambda: hangup_calls.append(1),
                on_turn_finished=outcomes.append,
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(hangup_calls, [1])
            self.assertEqual(tts.texts, [])
            self.assertEqual(len(llm.calls), 2)
            self.assertEqual(
                history.messages,
                [{"role": "user", "content": "你好"}],
            )
            self.assertFalse(outcomes[0]["error"])

    async def test_emotion_tag_guides_tts_and_is_stripped_from_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = EmotionRegistry.from_config(
                {
                    "tts": {
                        "emotion_refs": [
                            {
                                "name": "default",
                                "ref_audio_path": "default.wav",
                                "prompt_text": "默认",
                                "prompt_lang": "ja",
                            },
                            {
                                "name": "开心",
                                "keywords": ["哈哈"],
                                "ref_audio_path": "happy.wav",
                                "prompt_text": "开心",
                                "prompt_lang": "ja",
                                "speed_factor": 0.9,
                            },
                        ]
                    }
                }
            )
            overlay = FakeOverlay()
            llm = FakeLLM(["[开心]太棒了！", "今天天气不错。"])
            pipeline, _stt, _llm, _tts, _spoken, history = make_custom_pipeline(
                tmp,
                llm=llm,
                emotion_registry=registry,
                tts_overlay=overlay,
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(
                overlay.calls,
                [("太棒了！", "开心"), ("今天天气不错。", "开心")],
            )
            self.assertEqual(
                history.messages,
                [
                    {"role": "user", "content": "你好"},
                    {
                        "role": "assistant",
                        "content": "太棒了！今天天气不错。",
                    },
                ],
            )

    async def test_prompt_manager_is_used_for_call_turn(self) -> None:
        sentinel_event = object()

        class FakePromptManager:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            async def prepare_turn(
                self,
                *,
                history_before,
                current_text,
                hangup_tool_available=False,
            ):
                self.calls.append(
                    {
                        "history_before": history_before,
                        "current_text": current_text,
                        "hangup_tool_available": hangup_tool_available,
                    }
                )
                return SimpleNamespace(
                    system_prompt="PERSONA + MEMORY",
                    contexts=[{"role": "system", "content": "memorized"}],
                    prompt=current_text,
                    memory_context={"raw_memories": [{"id": "memory-1"}]},
                    memory_event=sentinel_event,
                )

        with tempfile.TemporaryDirectory() as tmp:
            manager = FakePromptManager()
            llm = FakeLLM(["好。"])
            outcomes: list[dict] = []
            pipeline, _stt, _llm, _tts, _spoken, history = make_custom_pipeline(
                tmp,
                llm=llm,
                llm_tools=object(),
                prompt_manager=manager,
                on_turn_finished=outcomes.append,
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(manager.calls[0]["current_text"], "你好")
            self.assertTrue(manager.calls[0]["hangup_tool_available"])
            self.assertEqual(llm.calls[0]["system_prompt"], "PERSONA + MEMORY")
            self.assertEqual(
                llm.calls[0]["contexts"],
                [
                    {"role": "system", "content": "memorized"},
                    {"role": "user", "content": "你好"},
                ],
            )
            self.assertEqual(history.messages[-1]["role"], "assistant")
            self.assertEqual(
                outcomes[0]["memory_context"],
                {"raw_memories": [{"id": "memory-1"}]},
            )
            self.assertIs(outcomes[0]["memory_event"], sentinel_event)

    async def test_subtitles_and_turn_outcome_are_emitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = EmotionRegistry.from_config(
                {
                    "tts": {
                        "emotion_refs": [
                            {
                                "name": "default",
                                "ref_audio_path": "default.wav",
                                "prompt_text": "默认",
                                "prompt_lang": "ja",
                            },
                            {
                                "name": "开心",
                                "ref_audio_path": "happy.wav",
                                "prompt_text": "开心",
                                "prompt_lang": "ja",
                            },
                        ]
                    }
                }
            )
            overlay = FakeOverlay()
            subtitles: list[dict] = []
            outcomes: list[dict] = []
            pipeline, _stt, _llm, _tts, _spoken, _history = make_custom_pipeline(
                tmp,
                llm=FakeLLM(["[开心]太棒了！"]),
                tts_overlay=overlay,
                emotion_registry=registry,
                on_subtitle=subtitles.append,
                on_turn_finished=outcomes.append,
            )
            await pipeline.handle_utterance(make_utterance())

        self.assertEqual(
            [(item["speaker"], item["text"], item["emotion"]) for item in subtitles],
            [
                ("user", "你好", ""),
                ("assistant", "太棒了！", "开心"),
            ],
        )
        self.assertEqual(subtitles[1]["ref_audio"], "happy.wav")
        self.assertEqual(len(outcomes), 1)
        outcome = outcomes[0]
        self.assertTrue(outcome["turn_id"])
        self.assertEqual(outcome["user_text"], "你好")
        self.assertEqual(outcome["assistant_text"], "太棒了！")
        self.assertEqual(outcome["spoken_text"], "太棒了！")
        self.assertTrue(outcome["completed"])
        self.assertFalse(outcome["interrupted"])
        self.assertFalse(outcome["error"])

    async def test_error_turn_outcome_is_marked_not_completed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            outcomes: list[dict] = []
            pipeline, stt, _llm, _tts, _spoken, _history = make_custom_pipeline(
                tmp,
                on_turn_finished=outcomes.append,
            )
            stt.error = RuntimeError("STT down")
            await pipeline.handle_utterance(make_utterance())
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["error"])
        self.assertFalse(outcomes[0]["completed"])


    async def test_utterance_gate_drops_text_before_history_and_llm(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            seen: list[tuple[np.ndarray, str]] = []

            async def gate(utterance, transcript):
                seen.append((utterance.samples.copy(), transcript))
                return None

            pipeline, _stt, llm, _tts, _spoken, history = make_custom_pipeline(
                tmp, utterance_gate=gate
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][1], "你好")
            self.assertEqual(llm.calls, [])
            self.assertEqual(history.messages, [])

    async def test_full_agent_driver_handles_turn_without_custom_llm(self) -> None:
        class AgentDriver:
            def __init__(self) -> None:
                self.calls: list[str] = []

            async def generate(self, transcript: str) -> str:
                self.calls.append(transcript)
                return "已经通过 AstrBot Agent 查好了。"

        with tempfile.TemporaryDirectory() as tmp:
            driver = AgentDriver()
            outcomes: list[dict] = []
            pipeline, _stt, llm, _tts, _spoken, history = (
                make_custom_pipeline(
                    tmp,
                    agent_driver=driver,
                    on_turn_finished=outcomes.append,
                )
            )
            await pipeline.handle_utterance(make_utterance())
            self.assertEqual(driver.calls, ["你好"])
            self.assertEqual(llm.calls, [])
            self.assertEqual(
                history.messages,
                [
                    {"role": "user", "content": "你好"},
                    {
                        "role": "assistant",
                        "content": "已经通过 AstrBot Agent 查好了。",
                    },
                ],
            )
            self.assertTrue(outcomes[0]["agent_managed"])
            self.assertTrue(outcomes[0]["completed"])

    async def test_opt_in_tool_driver_runs_tool_loop_then_summarizes(self) -> None:
        class SequenceToolLLM:
            def __init__(self) -> None:
                self.calls: list[dict] = []

            async def text_chat_stream(
                self,
                contexts=None,
                system_prompt=None,
                request_max_retries=None,
                func_tool=None,
            ):
                self.calls.append(
                    {
                        "contexts": [dict(item) for item in (contexts or [])],
                        "func_tool": func_tool,
                    }
                )
                if len(self.calls) == 1:
                    yield FakeResponse("好的，我查一下。", is_chunk=True)
                    yield FakeResponse(
                        "",
                        is_chunk=False,
                        role="tool",
                        tools_call_name=["lookup_weather"],
                        tools_call_args=[{"city": "北京"}],
                        tools_call_ids=["call-1"],
                    )
                    return
                yield FakeResponse("北京今天", is_chunk=True)
                yield FakeResponse("晴。", is_chunk=True)
                yield FakeResponse("北京今天晴。", is_chunk=False)

        class ToolDriver:
            max_rounds = 4

            def __init__(self) -> None:
                self.toolset = object()
                self.calls: list[tuple[str, dict]] = []

            def has_tool(self, name: str) -> bool:
                return name == "lookup_weather"

            async def execute(self, name: str, args: dict) -> str:
                self.calls.append((name, dict(args)))
                return "晴，22度"

        with tempfile.TemporaryDirectory() as tmp:
            driver = ToolDriver()
            llm = SequenceToolLLM()
            pipeline, _stt, _llm, _tts, _spoken, history = (
                make_custom_pipeline(tmp, llm=llm, tool_driver=driver)
            )
            await pipeline.handle_utterance(make_utterance())

            self.assertEqual(
                driver.calls, [("lookup_weather", {"city": "北京"})]
            )
            self.assertEqual(len(llm.calls), 2)
            self.assertIs(llm.calls[0]["func_tool"], driver.toolset)
            second_context = llm.calls[1]["contexts"]
            self.assertEqual(second_context[-1]["role"], "tool")
            self.assertEqual(second_context[-1]["tool_call_id"], "call-1")
            self.assertEqual(second_context[-1]["content"], "晴，22度")
            assistant_message = next(
                item for item in second_context if item.get("tool_calls")
            )
            self.assertEqual(assistant_message["content"], "好的，我查一下。")
            self.assertEqual(
                assistant_message["tool_calls"][0]["function"]["name"],
                "lookup_weather",
            )
            self.assertIn(
                '"city": "北京"',
                assistant_message["tool_calls"][0]["function"]["arguments"],
            )
            self.assertEqual(
                history.messages[-1]["content"],
                "好的，我查一下。北京今天晴。",
            )


class LLMStreamAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_chunks_then_final_are_not_duplicated(self) -> None:
        class Provider:
            def __init__(self) -> None:
                self.calls = 0

            async def text_chat_stream(self, contexts=None, system_prompt=None, request_max_retries=None):
                self.calls += 1
                yield FakeResponse("你", is_chunk=True)
                yield FakeResponse("好", is_chunk=True)
                yield FakeResponse("你好", is_chunk=False)

        provider = Provider()
        chunks = [chunk async for chunk in iter_llm_text(provider, [], "sys")]
        self.assertEqual("".join(chunks), "你好")
        self.assertEqual(provider.calls, 1)

    async def test_non_stream_provider_fallback(self) -> None:
        class Provider:
            async def text_chat(self, contexts=None, system_prompt=None, request_max_retries=None):
                return FakeResponse("只支持非流式", is_chunk=False)

        chunks = [chunk async for chunk in iter_llm_text(Provider(), [], "sys")]
        self.assertEqual(chunks, ["只支持非流式"])

    async def test_error_response_raises(self) -> None:
        class Provider:
            async def text_chat_stream(self, contexts=None, system_prompt=None, request_max_retries=None):
                yield FakeResponse("boom", is_chunk=False, role="err")

        with self.assertRaises(LLMStreamError):
            _ = [chunk async for chunk in iter_llm_text(Provider(), [], "sys")]

    async def test_tool_calls_are_collected_without_becoming_speech(self) -> None:
        class Provider:
            async def text_chat_stream(
                self,
                contexts=None,
                system_prompt=None,
                request_max_retries=None,
                func_tool=None,
            ):
                yield FakeResponse("好的。", is_chunk=True)
                yield FakeResponse(
                    "",
                    is_chunk=False,
                    role="tool",
                    tools_call_name=["end_qq_voice_call"],
                    tools_call_args=[{}],
                    tools_call_ids=["call-1"],
                )

        calls: list[dict] = []
        chunks = [
            chunk
            async for chunk in iter_llm_text(
                Provider(),
                [],
                "sys",
                tool_calls=calls,
            )
        ]
        self.assertEqual(chunks, ["好的。"])
        self.assertEqual(
            calls,
            [{"name": "end_qq_voice_call", "args": {}, "id": "call-1"}],
        )

    async def test_duplicate_streamed_tool_call_is_collected_once(self) -> None:
        class Provider:
            async def text_chat_stream(self, contexts=None, system_prompt=None, **kwargs):
                # Anthropic-style chunk emits a tool call early, then the
                # final assistant response repeats it.
                yield FakeResponse(
                    "",
                    is_chunk=True,
                    role="tool",
                    tools_call_name=["end_qq_voice_call"],
                    tools_call_args=[{}],
                    tools_call_ids=["call-1"],
                )
                yield FakeResponse(
                    "",
                    is_chunk=False,
                    role="assistant",
                    tools_call_name=["end_qq_voice_call"],
                    tools_call_args=[{}],
                    tools_call_ids=["call-1"],
                )

        calls: list[dict] = []
        chunks = [
            chunk
            async for chunk in iter_llm_text(
                Provider(),
                [],
                "sys",
                tool_calls=calls,
            )
        ]
        self.assertEqual(chunks, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["name"], "end_qq_voice_call")


if __name__ == "__main__":
    unittest.main()
