"""Mem0 OSS with real local Qdrant and deterministic provider responses."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ai.memory.fact_store import MemoryFactStore, _create_client


class Mem0IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_store_add_update_search_and_delete(self):
        with tempfile.TemporaryDirectory(dir="data", ignore_cleanup_errors=True) as tmp:
            key = Path(tmp) / 'key'
            key.write_text('test-key', encoding='utf-8')
            env = {'MEM0_DATA_DIR': str(Path(tmp).resolve()), 'MEMORY_EMBEDDING_KEY_FILE': str(key.resolve())}
            with patch.dict(os.environ, env), patch('app.ai.llm.providers.deepseek._load_api_key', return_value='test-key'):
                client = _create_client()
            # Real Mem0 and Qdrant; no external model calls.
            client.embedding_model._wrapped.embed = lambda text, memory_action=None: [1.0] + [0.0] * 1023
            answers = iter([
                '{"facts":["用户希望用中文回答"]}',
                '{"memory":[{"text":"用户希望用中文回答","event":"ADD"}]}',
                '{"facts":["用户希望用英文回答"]}',
                '{"memory":[{"id":"0","text":"用户希望用英文回答","event":"UPDATE"}]}',
            ])
            client.llm._wrapped.generate_response = lambda **kwargs: next(answers)
            store = MemoryFactStore(client=client)
            try:
                await store.add(7, 'a', [{'role': 'user', 'content': '希望用中文回答'}], 'user')
                first = await store.search(7, 'a', '回答语言')
                self.assertEqual(first[0]['memory'], '用户希望用中文回答')
                await store.add(7, 'a', [{'role': 'user', 'content': '希望用英文回答'}], 'user')
                updated = await store.list_facts(7, 'a')
                self.assertEqual(len(updated), 1)
                self.assertEqual(updated[0]['memory'], '用户希望用英文回答')
                self.assertEqual(updated[0]['id'], first[0]['id'])
                self.assertEqual(await store.list_facts(8, 'a'), [])
                client.vector_store.client.close()
                client.db.close()
                with patch.dict(os.environ, env), patch('app.ai.llm.providers.deepseek._load_api_key', return_value='test-key'):
                    client = _create_client()
                store = MemoryFactStore(client=client)
                self.assertEqual((await store.list_facts(7, 'a'))[0]['memory'], '用户希望用英文回答')
                await store.delete_fact(7, 'a', updated[0]['id'])
                self.assertEqual(await store.list_facts(7, 'a'), [])
            finally:
                client.vector_store.client.close()
                client.db.close()

    async def test_update_model_failure_is_reported(self):
        from app.ai.memory.safety import MemoryUnavailableError
        with tempfile.TemporaryDirectory(dir="data", ignore_cleanup_errors=True) as tmp:
            key = Path(tmp) / 'key'
            key.write_text('test-key', encoding='utf-8')
            env = {'MEM0_DATA_DIR': str(Path(tmp).resolve()), 'MEMORY_EMBEDDING_KEY_FILE': str(key.resolve())}
            with patch.dict(os.environ, env), patch('app.ai.llm.providers.deepseek._load_api_key', return_value='test-key'):
                client = _create_client()
            client.embedding_model._wrapped.embed = lambda text, memory_action=None: [1.0] + [0.0] * 1023
            calls = iter(['{"facts":["用户希望用中文回答"]}', RuntimeError('provider failure')])
            def reply(**kwargs):
                result = next(calls)
                if isinstance(result, Exception):
                    raise result
                return result
            client.llm._wrapped.generate_response = reply
            try:
                with self.assertRaises(MemoryUnavailableError):
                    await MemoryFactStore(client=client).add(7, 'a', [{'role': 'user', 'content': '希望用中文回答'}], 'user')
                calls = iter(['{"facts":["用户希望用中文回答"]}', 'not valid json'])
                with self.assertRaises(MemoryUnavailableError):
                    await MemoryFactStore(client=client).add(7, 'a', [{'role': 'user', 'content': '希望用中文回答'}], 'user')
            finally:
                client.vector_store.client.close()
                client.db.close()


if __name__ == '__main__':
    unittest.main()
