"""FAQ 切片：一条问答一块，内容为 `问：…\n答：…`（FR-101）。

源文件格式：每行一条，问题与答案以制表符分隔（高频问答对.txt）。
"""

from __future__ import annotations

from app.ai.rag.chunking.models import Chunk


class FaqFormatError(ValueError):
    pass


def chunk_faq(text: str) -> list[Chunk]:
    chunks: list[Chunk] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        question, sep, answer = line.partition("\t")
        question, answer = question.strip(), answer.strip()
        if not sep or not question or not answer:
            raise FaqFormatError(f"FAQ 第 {lineno} 行格式不对：每行应是“问题<制表符>答案”")
        chunks.append(
            Chunk(
                index=len(chunks),
                content=f"问：{question}\n答：{answer}",
                title=question,
                title_path=(question,),
            )
        )
    if not chunks:
        raise FaqFormatError("FAQ 文件里没有问答")
    return chunks
