# 导入用途说明
# scheme.base.ResponseModel：出参模型。ok() 会按这里声明的字段收进信封的 data。

"""文件上传的响应数据。没有对应的数据库表，这些字段只存在于这一次响应里。"""

from app.shared.types.base import ResponseModel


class FileUploadResult(ResponseModel):
    """一次上传的结果。url 知道即可打开，打开时不再登录。"""

    storage: str  # 实际用的策略：local、minio、aliyun、qiniu。请求没传时是当时的默认存储。
    object_key: str  # 存储内部的路径，形如 2026/11/<32位随机串>.txt。不是调用方电脑上的原名。
    url: str  # 公开地址。本地跟着当前请求的站点，云存储跟着桶或访问域名。
    original_name: str  # 原始文件名的最后一段，已去掉目录。只用于展示。
    size: int  # 实际保存的字节数。空文件在进入这里之前已被拒绝。
    content_type: str  # 请求带来的内容类型。没传时是 application/octet-stream。
