"""Exercise real HTTP routing, database state and both chat response modes."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.agents.chat_agent.router import router
from app.core.security.security import get_current_user
from app.core.database import Base
from app.ai.agents.chat_agent.schemas import DeepSeekChatResult
from app.ai.llm.providers.deepseek import deepseek_service
from app.ai.llm.providers.deepseek import DeepSeekService
from app.ai.agents.chat_agent.schemas import DeepSeekChatRequest
from app.ai.memory.memory_service import MemoryService, memory_service
import importlib.util

_mem_svc_path = Path(__file__).resolve().with_name("test_memory_service.py")
_spec = importlib.util.spec_from_file_location("_mem_svc_test", _mem_svc_path)
_mem_svc = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_mem_svc)
FakeFacts = _mem_svc.FakeFacts
summarize = _mem_svc.summarize


class FakeChat:
    async def chat(self, body, *, memory_metadata=None):
        return DeepSeekChatResult(model=body.model, content="测试回复", memory_metadata=memory_metadata)

    async def iter_stream(self, body, *, memory_metadata=None, on_complete=None):
        result = DeepSeekChatResult(model=body.model, content="测试回复")
        if on_complete:
            await on_complete(result)
        yield 'data: ' + json.dumps({"choices": [{"delta": {"content": result.content}}], "memory_metadata": memory_metadata}, ensure_ascii=False) + '\n\n'
        yield 'data: [DONE]\n\n'


class MemoryHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patch = patch('app.ai.memory.memory_service.resolve_chat_storage', return_value='localstorage')
        self.patch.start()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[t for t in Base.metadata.sorted_tables if t.name.startswith('ai_') and 'memory' in t.name]))
        self.db = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.adapter = FakeFacts()
        app = FastAPI()
        app.include_router(router, prefix='/api/v1')
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7)
        app.dependency_overrides[memory_service] = lambda: MemoryService(self.db, adapter=self.adapter, summarize=summarize)
        app.dependency_overrides[deepseek_service] = lambda: FakeChat()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.sid = str(uuid4())

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.db.close()
        await self.engine.dispose()
        self.patch.stop()

    async def test_nonstream_and_stream_update_summary_and_return_metadata(self):
        settings = {'context_mode':'summary_recent','window_turns':1,'max_context_tokens':8000,'summary_max_chars':2000,'long_term_enabled':False,'long_term_scope':'user'}
        self.assertEqual((await self.client.put('/api/v1/deepseek/memory/settings',json=settings)).status_code,200)
        self.assertEqual((await self.client.put('/api/v1/deepseek/memory/sessions/'+self.sid)).status_code,200)
        body = {'session_id':self.sid,'messages':[{'role':'user','content':'旧问题'},{'role':'assistant','content':'旧回复'},{'role':'user','content':'当前问题'}]}
        response = await self.client.post('/api/v1/deepseek/chat',json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['data']['memory_metadata']['session_id'],self.sid)
        page = await self.client.get('/api/v1/deepseek/memories',params={'session_id':self.sid})
        self.assertIn('旧问题',page.json()['data']['session_summary']['text'])
        response = await self.client.post('/api/v1/deepseek/chat',json={**body,'stream':True})
        self.assertEqual(response.status_code,200,response.text)
        self.assertIn('memory_metadata',response.text)
        self.assertIn('[DONE]',response.text)

    async def test_real_stream_service_invokes_completion_once_before_metadata(self):
        async_calls = []
        async def completed(result):
            async_calls.append(result.content)
        body = DeepSeekChatRequest(messages=[{'role':'user','content':'你好'}], stream=True)
        response = DeepSeekChatResult(model='deepseek-chat',content='测试回复')
        with patch('app.ai.llm.providers.deepseek._load_api_key', return_value='test'), patch('app.ai.llm.providers.deepseek._chat_with_tools_sync', return_value=response):
            chunks = [chunk async for chunk in DeepSeekService().iter_stream(body, memory_metadata={'session_id':self.sid}, on_complete=completed)]
        self.assertEqual(async_calls, ['测试回复'])
        self.assertTrue(any('memory_metadata' in chunk for chunk in chunks))
        self.assertEqual(chunks[-1], 'data: [DONE]\n\n')


if __name__ == '__main__': unittest.main()
