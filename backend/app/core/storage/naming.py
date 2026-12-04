# 导入用途说明
# datetime.datetime：对象名按当前年月分目录，避免所有文件堆在同一层。
# re：扩展名只接受短的小写字母和数字，挡掉空格、中文和路径符号。
# uuid.uuid4：对象名用随机串。公开地址不校验登录，不能让人从原文件名猜到路径。
# urllib.parse.quote：地址里转义特殊字符。safe="/" 保留年月目录的斜杠，避免 %2F 把一层目录变成文件名。

"""上传对象名与公开地址。四种策略共用，不在各自的 SDK 里再改名。"""

from datetime import datetime
import re
from uuid import uuid4
from urllib.parse import quote


def original_basename(original_name: str | None) -> str:
    """只留文件名，放进响应的 original_name。磁盘和云上的对象名不使用它。

    Windows 路径用反斜杠。先统一成斜杠再取最后一段，这样 ``..\\笔记.TXT`` 在任何系统上都得到 ``笔记.TXT``。
    名字是空的、或只剩目录时，用 file，避免响应里出现空字符串。
    """
    name = (original_name or "").replace("\\", "/").split("/")[-1].strip()
    return name or "file"


def safe_extension(original_name: str | None) -> str:
    """从原始文件名取出可以拼进对象名的扩展名。不合规则就返回空串，对象名不带点。

    只看最后一段扩展名：``档案.tar.gz`` 得到 ``.gz``，不会保留 ``.tar.gz``。
    字母转成小写，``.TXT`` 变成 ``.txt``，静态目录才能按常见类型打开。
    长度限制在 1 到 10 位，挡住把整段说明文字当成扩展名。
    """
    base = original_basename(original_name)
    if "." not in base:
        return ""
    suffix = "." + base.rsplit(".", 1)[-1].lower()
    if re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        return suffix
    return ""


def make_object_key(original_name: str | None, now: datetime | None = None) -> str:
    """生成 ``年/月/<32位随机串>.扩展名``。

    不用原始文件名，避免两个人上传同名文件时互相覆盖，也避免 ``../`` 写到 upload 目录外面。
    now 只给测试固定日期。正式请求用本机当前时间。
    """
    current = now or datetime.now()
    # uuid4().hex 是 32 位十六进制，没有连字符，适合直接放进 URL。
    return f"{current:%Y/%m}/{uuid4().hex}{safe_extension(original_name)}"


def join_public_url(base: str, object_key: str) -> str:
    """把前缀和对象名拼成公开地址。调用方拿到这个字符串就能打开文件。

    去掉前缀末尾的斜杠，避免出现 ``//2026``。
    对象名里的斜杠代表目录，必须保留；其余字符按 URL 转义。
    """
    return base.rstrip("/") + "/" + quote(object_key, safe="/")
