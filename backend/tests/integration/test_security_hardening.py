"""不连接真实数据库的账号、日志和错误处理安全回归测试。"""
import asyncio
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.core.security.rbac_catalog import resolve_required_permission
from app.modules.system.repository_rbac import RbacRepository
from app.ai.llm.log_service import LlmLogService
from app.core.security.security import validate_production_settings
import app.ai.llm.log_service as logs
from scripts.init_admin import create_admin
from app.modules.auth.service import AuthService
from app.core.exceptions.errors import BusinessError
from sqlalchemy.exc import IntegrityError
from app.ai.llm.providers.deepseek import _log_request_messages, _log_upstream_json
from app.ai.agents.chat_agent.schemas import DeepSeekChatMessage
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.core.exceptions.handlers import register_exception_handlers


class SecurityHardeningTests(unittest.TestCase):
    def test_bootstrap_does_not_seed_or_restore_users(self):
        db = AsyncMock()
        with patch.object(RbacRepository, '_ensure_permissions', new_callable=AsyncMock), \
             patch.object(RbacRepository, '_ensure_builtin_roles', new_callable=AsyncMock), \
             patch.object(RbacRepository, '_users_roles_column_exists', new_callable=AsyncMock, return_value=False), \
             patch.object(RbacRepository, '_ensure_seed_users', new_callable=AsyncMock) as seed, \
             patch.object(RbacRepository, '_ensure_one_admin', new_callable=AsyncMock) as admin:
            asyncio.run(RbacRepository.bootstrap(db))
        seed.assert_not_awaited()
        admin.assert_not_awaited()

    def test_log_permission_is_explicit(self):
        self.assertEqual(resolve_required_permission('GET', '/api/v1/deepseek/logs/abc'), 'llm:logs')

    def test_request_id_is_exact_field(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / 'one.log').write_text('time | INFO | abc123 | app.llm | data\ntime | INFO | abc | app.llm | data\n', encoding='utf-8')
            with patch.object(logs, '_LLM_LOG_DIR', path):
                result = LlmLogService().get_lines_by_request_id('abc')
            self.assertEqual(len(result), 1)
            self.assertIn('| abc |', result[0])

    def test_production_requires_safe_secret_and_cookie(self):
        with patch.dict('os.environ', {'APP_ENV': 'production', 'JWT_SECRET': 'short', 'COOKIE_SECURE': 'false'}):
            with self.assertRaises(RuntimeError):
                validate_production_settings()
        with patch.dict('os.environ', {'APP_ENV': 'production', 'JWT_SECRET': 'x' * 40, 'COOKIE_SECURE': 'true'}):
            validate_production_settings()

    def test_admin_command_does_not_overwrite_existing_account(self):
        session = AsyncMock()
        rows = unittest.mock.MagicMock()
        rows.first.return_value = 1
        session.scalars.return_value = rows
        manager = unittest.mock.MagicMock()
        manager.__aenter__ = AsyncMock(return_value=session)
        manager.__aexit__ = AsyncMock(return_value=False)
        with patch('scripts.init_admin.session_factory', return_value=manager):
            with self.assertRaises(ValueError):
                asyncio.run(create_admin('existing', 'abcdefgh'))
        session.commit.assert_not_awaited()

    def test_duplicate_registration_is_conflict(self):
        # 模拟预检查后发生并发插入，数据库重复键仍应回滚并返回 409。
        db = AsyncMock()
        duplicate = IntegrityError('insert', {}, Exception(1062, 'duplicate'))
        with patch('app.modules.auth.service.UserRepository.username_exists', new_callable=AsyncMock, return_value=False), \
             patch('app.modules.auth.service.UserRepository.create_user', new_callable=AsyncMock, side_effect=duplicate), \
             patch('app.modules.auth.service.hash_password', return_value='hash'):
            with self.assertRaises(BusinessError) as result:
                asyncio.run(AuthService(db).register('alice', 'password'))
        self.assertEqual(result.exception.status_code, 409)
        db.rollback.assert_awaited_once()

    def test_llm_body_is_not_logged_by_default(self):
        with patch.dict('os.environ', {'LLM_LOG_CONTENT': 'false'}), \
             patch('app.ai.llm.providers.deepseek.llm_logger.info') as log:
            _log_request_messages([DeepSeekChatMessage(role='user', content='private')], stream=False)
            _log_upstream_json(stream=False, body={'content': 'private'})
        log.assert_not_called()

    def test_internal_value_error_is_not_exposed_as_validation_error(self):
        app = FastAPI()
        register_exception_handlers(app)

        @app.get('/error')
        def error():
            raise ValueError('internal details')

        with TestClient(app, raise_server_exceptions=False) as client:
            response = client.get('/error')
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('internal details', response.text)


if __name__ == '__main__':
    unittest.main()
