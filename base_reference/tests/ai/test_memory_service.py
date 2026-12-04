"""Memory integration tests against an actual temporary SQLite database."""
import asyncio
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.core.exceptions.errors import BusinessError
from app.core.database import Base
from app.ai.memory.short_term import models_memory as _ai_memory  # register tables
from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage, MemorySettingsPutRequest
from app.ai.memory.memory_service import MemoryService


class FakeFacts:
    def __init__(self):
        self.facts = []
        self.writes = 0

    async def initialize(self): return True
    def availability(self): return True, None
    async def list_facts(self, user_id, session_id):
        return [f.copy() for f in self.facts if f['user_id'] == user_id and (f['scope'] == 'user' or f.get('session_id') == session_id)]
    async def search(self, user_id, session_id, query, limit=5):
        return (await self.list_facts(user_id, session_id))[:limit]
    async def add(self, user_id, session_id, messages, scope, **kwargs):
        self.writes += 1
        self.facts.append(dict(id=str(uuid4()), memory='喜欢中文', scope=scope, session_id=session_id if scope == 'session' else None, user_id=user_id))
    async def cleanup_session(self, user_id, session_id):
        self.facts = [f for f in self.facts if not (f['user_id'] == user_id and f.get('session_id') == session_id)]
    async def delete_fact(self, user_id, session_id, memory_id):
        matching = [f for f in await self.list_facts(user_id, session_id) if f['id'] == memory_id]
        if not matching: raise BusinessError('事实不存在', status_code=404)
        self.facts = [f for f in self.facts if f['id'] != memory_id]


class UnavailableFacts(FakeFacts):
    async def initialize(self):
        return False

    def availability(self):
        return False, "长期记忆不可用"


async def summarize(previous, turns, max_chars, model):
    return (previous + '\n' + '；'.join(m.content for turn in turns for m in turn))[:max_chars]


class MemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.storage_patch = patch('app.ai.memory.memory_service.resolve_chat_storage', return_value='localstorage')
        self.storage_patch.start()
        self.engine = create_async_engine('sqlite+aiosqlite:///:memory:')
        async with self.engine.begin() as conn:
            await conn.run_sync(lambda c: Base.metadata.create_all(c, tables=[t for t in Base.metadata.sorted_tables if t.name.startswith('ai_') and ('memory' in t.name)]))
        self.db = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.adapter = FakeFacts()
        self.svc = MemoryService(self.db, adapter=self.adapter, summarize=summarize)
        self.sid = str(uuid4())
        await self.svc.register_session(7, self.sid)

    async def asyncTearDown(self):
        self.storage_patch.stop()
        await self.db.close()
        await self.engine.dispose()

    def messages(self):
        return [DeepSeekChatMessage(role=r, content=c) for r,c in [('user','旧问题'),('assistant','旧回答'),('user','当前问题')]]

    async def test_default_preset_normalization(self):
        saved = await self.svc.put_settings(7, MemorySettingsPutRequest())
        self.assertEqual(saved.preset, 'default')
        self.assertEqual(saved.settings_version, 1)

    async def test_summary_generated_and_injected_without_losing_recent_turn(self):
        await self.svc.put_settings(7, MemorySettingsPutRequest(context_mode='summary_recent', window_turns=1))
        selected, meta = await self.svc.assemble_chat_messages(user_id=7, session_id=self.sid, messages=self.messages(), external_system_prompt=None)
        self.assertIn('旧问题', selected[0].content)
        self.assertEqual(selected[-1].content, '当前问题')
        self.assertEqual(sum(m.role == 'user' for m in selected), 1)
        page = await self.svc.get_memories_page(7, self.sid)
        self.assertTrue(page['session_summary']['injection_eligible'])
        self.assertEqual(page['update_status']['summary']['state'], 'success')

    async def test_successful_reply_writes_facts_once_and_paginates(self):
        await self.svc.put_settings(7, MemorySettingsPutRequest(long_term_enabled=True))
        _, meta = await self.svc.assemble_chat_messages(user_id=7, session_id=self.sid, messages=self.messages(), external_system_prompt=None)
        for _ in range(2):
            await self.svc.complete_chat(user_id=7, session_id=self.sid, messages=self.messages(), reply='你好', metadata=meta, request_id='same-request')
        self.assertEqual(self.adapter.writes, 1)
        self.adapter.facts.append(dict(id='second',user_id=7,memory='偏好简洁',scope='user'))
        page = await self.svc.get_memories_page(7,self.sid,limit=1)
        self.assertEqual(len(page['facts']),1)
        self.assertTrue(page['next_cursor'])
        other = await self.svc.get_memories_page(7,self.sid,limit=1,cursor=page['next_cursor'])
        self.assertNotEqual(page['facts'][0]['id'],other['facts'][0]['id'])

    async def test_deleted_session_cannot_be_revived_or_read_by_other_user(self):
        await self.svc.delete_session_memory(7,self.sid)
        with self.assertRaises(BusinessError): await self.svc.register_session(7,self.sid)
        with self.assertRaises(BusinessError): await self.svc.get_memories_page(8,self.sid)
        with self.assertRaises(BusinessError): await self.svc.register_session(8,self.sid)

    async def test_modified_prefix_rebuilds_summary(self):
        await self.svc.put_settings(7,MemorySettingsPutRequest(context_mode='summary_recent',window_turns=1))
        await self.svc.assemble_chat_messages(user_id=7,session_id=self.sid,messages=self.messages(),external_system_prompt=None)
        changed=self.messages(); changed[0]=DeepSeekChatMessage(role='user',content='修正的问题')
        selected,_=await self.svc.assemble_chat_messages(user_id=7,session_id=self.sid,messages=changed,external_system_prompt=None)
        self.assertIn('修正的问题',selected[0].content)
        self.assertNotIn('旧问题',selected[0].content)

    async def test_context_hint_marks_long_term_unready_when_store_unavailable(self):
        svc = MemoryService(self.db, adapter=UnavailableFacts(), summarize=summarize)
        await svc.put_settings(7, MemorySettingsPutRequest(long_term_enabled=True))
        page = await svc.get_memories_page(7, self.sid)
        self.assertIn("\u672a\u5c31\u7eea", page["context_hint"])
        self.assertEqual(page['memory_status'], 'unavailable')

    async def test_session_cleanup_reports_unavailable_store_as_failed(self):
        svc = MemoryService(self.db, adapter=UnavailableFacts(), summarize=summarize)
        result = await svc.delete_session_memory(7, self.sid)
        self.assertEqual(result['cleanup_status'], 'failed')

    def test_config_extensions_includes_memory_availability(self):
        ext = MemoryService.config_extensions()
        self.assertIn("memory_available", ext)
        self.assertIn("memory_default_settings", ext)
        self.assertIsInstance(ext["memory_available"], bool)


if __name__ == '__main__': unittest.main()
