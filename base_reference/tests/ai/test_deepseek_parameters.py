import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pydantic import ValidationError
from app.ai.agents.chat_agent.schemas import DeepSeekChatRequest
from app.ai.llm.providers.deepseek import _generation_fields, _resolve_model


class ParameterTests(unittest.TestCase):
    def test_documented_parameters_are_forwarded(self):
        request = DeepSeekChatRequest(messages=[{"role": "user", "content": "hi"}], model="deepseek-chat", stream=True,
            thinking={"type": "enabled"}, reasoning_effort="max", max_tokens=8192,
            response_format={"type": "json_object"}, stop=["END"], stream_options={"include_usage": True},
            logprobs=True, top_logprobs=3, user_id="student_1")
        fields = _generation_fields(request)
        self.assertEqual(_resolve_model(request.model), "deepseek-chat")
        self.assertEqual(fields["thinking"], {"type": "enabled"})
        self.assertEqual(fields["stop"], ["END"])
        self.assertEqual(fields["stream_options"], {"include_usage": True})
        self.assertEqual(fields["top_logprobs"], 3)

    def test_invalid_combinations_are_rejected(self):
        for kwargs in ({"top_p": 0}, {"top_logprobs": 2}, {"stream_options": {"include_usage": True}}, {"stop": ["x"] * 17}, {"user_id": "中"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                DeepSeekChatRequest(messages=[{"role": "user", "content": "hi"}], **kwargs)


if __name__ == "__main__":
    unittest.main()
