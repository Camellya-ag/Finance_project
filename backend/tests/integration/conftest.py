"""复用对话测试的替身，禁止访问真实模型。"""

from tests.chat.conftest import _isolated_capabilities, chat_redis, llm, retriever, tokens  # noqa: F401
