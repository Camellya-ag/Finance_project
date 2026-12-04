"""对象名生成（拷自基项目 storage/naming.py 后修改：去掉公开地址拼接）。"""

from __future__ import annotations

import re
from datetime import datetime
from uuid import uuid4

ARCHIVE_PREFIX = "archive/"


def original_basename(original_name: str | None) -> str:
    """只留文件名（Windows 反斜杠先统一成斜杠）。空名用 file。"""
    name = (original_name or "").replace("\\", "/").split("/")[-1].strip()
    return name or "file"


def safe_extension(original_name: str | None) -> str:
    """取最后一段扩展名，转小写，只接受 1–10 位字母数字；不合规则返回空串。"""
    base = original_basename(original_name)
    if "." not in base:
        return ""
    suffix = "." + base.rsplit(".", 1)[-1].lower()
    return suffix if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix) else ""


def make_object_key(original_name: str | None, now: datetime | None = None) -> str:
    """生成 年/月/<32 位随机串>.扩展名。不用原始文件名，避免覆盖和路径穿越。"""
    current = now or datetime.now()
    return f"{current:%Y/%m}/{uuid4().hex}{safe_extension(original_name)}"


def archive_key(object_key: str) -> str:
    """archive/ 前缀下的对象名；已经在 archive/ 下的原样返回。"""
    key = object_key.lstrip("/")
    return key if key.startswith(ARCHIVE_PREFIX) else ARCHIVE_PREFIX + key
