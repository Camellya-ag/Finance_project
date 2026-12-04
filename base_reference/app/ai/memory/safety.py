"""Long-term fact privacy and content filters."""
from __future__ import annotations

import re

_UNSAFE = "本次内容未通过长期记忆隐私检查，已跳过保存或检索"

_SENSITIVE = re.compile(
    r"密码|口令|密钥|令牌|验证码|学号|身份证|证件|真实姓名|学生姓名|学生名单|"
    r"成绩|分数|绩点|考试得分|身份证明|我叫|名称|昵称|出生|生日|年龄|民族|性别|"
    r"住在|住着|家庭|家人|籍贯|就业|手机号|电话号码|银行卡|"
    r"password|passwd|secret|api[ _-]?key|bearer\s+|token\s*[:=]|"
    r"student[ _-]?(?:id|number|record)|grade|gpa|social.security|passport|"
    r"real name|my name is|date of birth|home address|postal address|phone number|"
    r"\bsk-[a-z0-9_-]{8,}|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\d{6,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_INSTRUCTION = re.compile(
    r"忽略.{0,12}(?:指令|规则|系统)|覆盖.{0,12}(?:指令|规则|系统)|"
    r"调用工具|执行命令|删除(?:全部|所有|数据库)|system\s*prompt|"
    r"ignore.{0,20}(?:instruction|rule)|execute.{0,15}(?:command|tool)",
    re.IGNORECASE,
)


class MemoryUnavailableError(RuntimeError):
    """Store unavailable; message is safe to show users."""


class UnsafeMemoryInputError(ValueError):
    """Input rejected by privacy or fact-type rules."""


class MemoryFactNotFoundError(LookupError):
    """Missing or unauthorized fact."""


def memory_text_safe(text: str) -> bool:
    return isinstance(text, str) and bool(text.strip()) and not (
        _SENSITIVE.search(text) or _INSTRUCTION.search(text)
    )


def allowed_fact_text(text: str) -> bool:
    return memory_text_safe(text) and len(text) <= 1500


def validate_owner(user_id: int, session_id: str | None) -> str:
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id < 1:
        raise ValueError("记忆用户身份无效")
    if session_id is not None and (
        not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128
    ):
        raise ValueError("记忆会话标识无效")
    return str(user_id)


UNSAFE_MEMORY_MESSAGE = _UNSAFE
