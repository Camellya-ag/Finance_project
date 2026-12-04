"""The same full-request budget is enforced before and during tool calls."""

import os
import unittest
from unittest.mock import patch

from app.core.exceptions.errors import BusinessError


class UpstreamBudgetTests(unittest.TestCase):
    def test_tool_results_and_tool_definitions_count_against_total(self):
        from app.ai.memory.budget import validate_upstream_budget
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            self.assertGreater(validate_upstream_budget([{"role": "user", "content": "hi"}]), 4096)
            for messages, tools in (([{"role": "tool", "content": "x" * 900}], None), ([{"role": "user", "content": "hi"}], [{"description": "x" * 900}])):
                with self.subTest(messages=messages[0]["role"]), self.assertRaises(BusinessError):
                    validate_upstream_budget(messages, tools=tools)

    def test_model_config_and_explicit_output_reserve_are_enforced(self):
        from app.ai.memory.budget import validate_upstream_budget
        with patch.dict(os.environ, {"MEMORY_MODEL_LIMITS_JSON": '{"small":{"context_tokens":500,"output_tokens":100,"safety_tokens":10}}'}):
            validate_upstream_budget([{"role": "user", "content": "hi"}], model="small")
            with self.assertRaises(BusinessError):
                validate_upstream_budget([{"role": "user", "content": "hi"}], model="small", output_tokens=490)

    def test_tool_calls_metadata_and_unicode_are_included(self):
        from app.ai.memory.budget import validate_upstream_budget
        with patch.dict(os.environ, {"MEMORY_DEFAULT_CONTEXT_TOKENS": "5000", "MEMORY_DEFAULT_OUTPUT_TOKENS": "4096", "MEMORY_TOKEN_SAFETY_MARGIN": "100"}):
            for messages in ([{"role": "assistant", "content": None, "tool_calls": [{"function": {"arguments": "x" * 900}}]}], [{"role": "user", "content": "字" * 300}]):
                with self.subTest(role=messages[0]["role"]), self.assertRaises(BusinessError):
                    validate_upstream_budget(messages)


if __name__ == "__main__":
    unittest.main()
