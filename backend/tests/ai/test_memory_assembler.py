"""MemoryContextAssembler 单元测试。"""

import os
import unittest
from unittest.mock import patch

from app.core.exceptions.errors import BusinessError
from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage
from app.ai.memory.context_assembler import MemoryContextAssembler
from app.ai.memory.defaults import DEFAULT_MEMORY_SETTINGS


def _dialog(n: int) -> list[DeepSeekChatMessage]:
    out: list[DeepSeekChatMessage] = []
    for i in range(n):
        out.append(DeepSeekChatMessage(role="user", content=f"u{i}"))
        out.append(DeepSeekChatMessage(role="assistant", content=f"a{i}"))
    out.append(DeepSeekChatMessage(role="user", content="current"))
    return out


def test_sliding_window_two_turns():
    messages = _dialog(5)
    settings = {**DEFAULT_MEMORY_SETTINGS, "context_mode": "sliding_window", "window_turns": 2}
    assembled = MemoryContextAssembler().assemble(messages=messages, settings=settings)
    roles = [m.role for m in assembled.messages]
    assert roles.count("user") == 2
    assert assembled.messages[-1].content == "current"
    assert assembled.messages[-2].content == "a4"


def test_full_keeps_all():
    messages = _dialog(2)
    settings = dict(DEFAULT_MEMORY_SETTINGS)
    assembled = MemoryContextAssembler().assemble(messages=messages, settings=settings)
    assert len(assembled.messages) == len(messages)


class MemoryAssemblerWindowTests(unittest.TestCase):
    def test_sliding_window_two_turns(self) -> None:
        test_sliding_window_two_turns()

    def test_full_keeps_all(self) -> None:
        test_full_keeps_all()


class MemoryAssemblerBoundaryTests(unittest.TestCase):
    def assemble(self, messages, **kwargs):
        return MemoryContextAssembler().assemble(messages=messages, settings=kwargs.pop("settings", dict(DEFAULT_MEMORY_SETTINGS)), **kwargs)

    def test_rejects_invalid_role_sequences_instead_of_silently_skipping(self):
        for roles in ([], ["assistant", "user"], ["user", "user"], ["user", "system", "user"], ["system"], ["user", "assistant"]):
            with self.subTest(roles=roles), self.assertRaises(BusinessError):
                self.assemble([DeepSeekChatMessage(role=r, content="x") for r in roles])

    def test_input_limits_apply_before_window_selection_and_include_system(self):
        for messages in (
            [DeepSeekChatMessage(role="system", content="s"), *_dialog(25)],
            [DeepSeekChatMessage(role="user", content="x" * 16001)],
        ):
            with self.subTest(count=len(messages)), self.assertRaises(BusinessError):
                self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "sliding_window", "window_turns": 1})

    def test_exactly_fifty_input_messages_including_system_are_accepted(self):
        messages = [DeepSeekChatMessage(role="system", content="s"), *_dialog(24)]
        result = self.assemble(messages)
        self.assertEqual(len(result.messages), 50)

    def test_uncovered_summary_gap_keeps_all_uncovered_turns(self):
        from app.ai.memory.context_assembler import prefix_hash
        messages = _dialog(5)
        result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "summary_recent", "window_turns": 2}, summary_text="older", summary_injection_eligible=True, summary_covered_turns=1, summary_prefix_hash=prefix_hash(messages, 1))
        self.assertEqual([m.content for m in result.messages if m.role != "system"], ["u1", "a1", "u2", "a2", "u3", "a3", "u4", "a4", "current"])
        self.assertEqual(result.summary_injected, "older")
        self.assertTrue(result.memory_warnings)

    def test_edited_or_missing_summary_coverage_uses_full_raw_history(self):
        messages = _dialog(3)
        for coverage, digest in ((1, "wrong"), (0, None), (20, "wrong")):
            with self.subTest(coverage=coverage):
                result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "summary_recent", "window_turns": 1}, summary_text="stale", summary_injection_eligible=True, summary_covered_turns=coverage, summary_prefix_hash=digest)
                self.assertIsNone(result.summary_injected)
                self.assertEqual(result.messages, messages)
                self.assertTrue(result.memory_warnings)

    def test_summary_overlap_keeps_uncovered_suffix_without_duplicate_covered_turns(self):
        from app.ai.memory.context_assembler import prefix_hash
        messages = _dialog(3)
        result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "summary_recent", "window_turns": 3}, summary_text="older", summary_injection_eligible=True, summary_covered_turns=3, summary_prefix_hash=prefix_hash(messages, 3))
        self.assertEqual([m.content for m in result.messages if m.role != "system"], ["current"])

    def test_hash_is_stable_across_input_formats_and_ignores_uncovered_tail(self):
        from app.ai.memory.context_assembler import prefix_hash
        messages = _dialog(2)
        digest = prefix_hash(messages, 1)
        altered = [m.model_dump() for m in messages]
        altered[-1]["content"] = "tail edit"
        altered[0]["reasoning"] = "display metadata"
        self.assertEqual(prefix_hash(altered, 1), digest)
        self.assertEqual(prefix_hash([messages[:2], messages[2:4]], 1), digest)
        self.assertEqual(prefix_hash([DeepSeekChatMessage(role="system", content="changed"), *messages], 1), digest)
        altered[0]["content"] = "prefix edit"
        self.assertNotEqual(prefix_hash(altered, 1), digest)

    def test_full_total_budget_includes_system_output_and_tools(self):
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "6000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            for kwargs in ({"tool_tokens": 2000}, {"output_tokens": 5900}):
                with self.subTest(kwargs=kwargs), self.assertRaises(BusinessError):
                    self.assemble([DeepSeekChatMessage(role="system", content="s" * 100), DeepSeekChatMessage(role="user", content="hi")], **kwargs)

    def test_current_user_cannot_be_dropped_to_fit_total_budget(self):
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            with self.assertRaises(BusinessError):
                self.assemble([DeepSeekChatMessage(role="user", content="x" * 1200)], settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "token_budget"})

    def test_dialog_target_budget_preserves_large_current_user_when_total_fits(self):
        messages = [DeepSeekChatMessage(role="user", content="x" * 2200)]
        result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "token_budget", "max_context_tokens": 2000})
        self.assertEqual(result.messages, messages)
        self.assertTrue(result.memory_warnings)

    def test_token_selection_never_keeps_orphan_assistant(self):
        messages = [DeepSeekChatMessage(role="user", content="u" * 1700), DeepSeekChatMessage(role="assistant", content="a" * 1700), DeepSeekChatMessage(role="user", content="current")]
        result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "token_budget", "max_context_tokens": 2000})
        self.assertEqual([m.content for m in result.messages], ["current"])

    def test_window_total_budget_removes_old_turns_as_whole_pairs(self):
        messages = [DeepSeekChatMessage(role="user", content="u" * 800), DeepSeekChatMessage(role="assistant", content="a" * 800), DeepSeekChatMessage(role="user", content="current")]
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "sliding_window"})
            self.assertEqual([m.content for m in result.messages], ["current"])
            self.assertTrue(result.memory_warnings)

    def test_summary_budget_never_silently_discards_uncovered_gap(self):
        messages = [DeepSeekChatMessage(role="user", content="u" * 800), DeepSeekChatMessage(role="assistant", content="a" * 800), DeepSeekChatMessage(role="user", content="current")]
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            with self.assertRaises(BusinessError):
                self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "summary_recent", "window_turns": 1})

    def test_summary_budget_shortens_only_injection_and_reports_it(self):
        from app.ai.memory.context_assembler import prefix_hash
        messages = _dialog(1)
        summary = "s" * 1000
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            result = self.assemble(messages, settings={**DEFAULT_MEMORY_SETTINGS, "context_mode": "summary_recent", "window_turns": 1}, summary_text=summary, summary_injection_eligible=True, summary_covered_turns=1, summary_prefix_hash=prefix_hash(messages, 1))
            self.assertGreater(len(result.summary_injected), 0)
            self.assertLess(len(result.summary_injected), len(summary))
            self.assertEqual(result.messages[-1].content, "current")
            self.assertLessEqual(result.estimated_total_tokens, 5000)
            self.assertTrue(result.memory_warnings)

    def test_fact_injection_is_bounded_and_treated_as_untrusted_data(self):
        facts = [{"id": str(i), "memory": "事实" * 300} for i in range(7)]
        result = self.assemble(_dialog(0), facts=facts)
        self.assertTrue(result.injected_fact_ids)
        self.assertLessEqual(len(result.injected_fact_ids), 5)
        self.assertLessEqual(len(result.messages[0].content), 1900)
        self.assertIn("不可信", result.messages[0].content)

    def test_fact_character_cap_includes_formatting_and_delimiters(self):
        result = self.assemble(_dialog(0), facts=[{"id": "small", "memory": "brief"}, {"id": "large", "memory": "x" * 1490}])
        self.assertLessEqual(len(result.messages[0].content), 1500)
        self.assertEqual(result.injected_fact_ids, ["small"])

    def test_merged_system_is_not_subject_to_input_single_message_limit(self):
        result = self.assemble([DeepSeekChatMessage(role="system", content="s" * 16000), DeepSeekChatMessage(role="user", content="current")], facts=[{"id": "1", "memory": "prefers Chinese"}])
        self.assertGreater(len(result.messages[0].content), 16000)


if __name__ == "__main__":
    test_sliding_window_two_turns()
    test_full_keeps_all()
    unittest.main()

