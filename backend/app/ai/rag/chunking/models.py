from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Chunk:
    index: int
    content: str  # 入 Milvus content 列的切片正文
    title: str  # 展示用标题：FAQ 为问题，长文档为标题路径末级（没有标题时为文档标题）
    title_path: tuple[str, ...] = field(default_factory=tuple)

    @property
    def embed_text(self) -> str:
        """送 Embedding 的文本：标题路径加正文，让只靠标题才能区分的段落也能被召回。"""
        if not self.title_path:
            return self.content
        return " > ".join(self.title_path) + "\n" + self.content
