# 导入用途说明
# abc.ABC、abstractmethod：本地、MinIO、阿里云、七牛必须实现同一个 upload，漏写会在创建子类时失败。

"""存储策略接口。FileService 只依赖这个方法，不依赖某一种 SDK。"""

from abc import ABC, abstractmethod


class StorageStrategy(ABC):
    """把字节存到某处，并返回任何人可打开的地址。

    name 是返回给调用方的存储名，取 local、minio、aliyun、qiniu 之一。
    子类自己读环境变量、建客户端。接口不规定配置从哪来。
    """

    name: str

    @abstractmethod
    def upload(self, *, data: bytes, object_key: str, content_type: str) -> str:
        """保存文件并返回公开地址。

        object_key 由 FileService 生成，策略不要再改名。
        失败时抛出 BusinessError：未配置用 400，对端拒绝或网络失败用 502。
        不要把账号、密钥写进异常文案。
        """
