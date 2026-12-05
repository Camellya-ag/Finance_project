"""解析与切片（FR-101）：FAQ 一问一答一块；长文档 512/64；标题路径；按内容判断文件类型。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from docx import Document

from app.ai.rag.chunking import FaqFormatError, chunk_document, chunk_faq, count_tokens
from app.ai.rag.ingestion import UnsupportedDocument, parse_document
from app.ai.rag.retrieval.keyword import extract_terms
from app.core.config.settings import ENV_FILE, REPO_ROOT


def _input_dir() -> Path | None:
    """真实资料目录：仓库根的 input/，在 worktree 里则取 .env 所在目录的 input/。"""
    for base in (REPO_ROOT, ENV_FILE.parent):
        if (base / "input" / "公司信息" / "高频问答对.txt").exists():
            return base / "input"
    return None


# ---------------------------------------------------------------- FAQ
def test_faq_one_pair_one_chunk_with_format():
    text = "公司全称是什么?\tXX科技有限公司\n基金申购后多久确认?\t交易日15:00前提交，T+1确认。\n"
    chunks = chunk_faq(text)
    assert len(chunks) == 2
    assert chunks[1].content == "问：基金申购后多久确认?\n答：交易日15:00前提交，T+1确认。"
    assert chunks[1].title == "基金申购后多久确认?"
    assert [c.index for c in chunks] == [0, 1]


def test_faq_39_pairs_synthetic():
    text = "\n".join(f"问题{i}?\t答案{i}。" for i in range(39))
    assert len(chunk_faq(text)) == 39


@pytest.mark.parametrize("bad", ["只有一列没有制表符", "问题\t", "\t答案", ""])
def test_faq_rejects_bad_lines(bad):
    with pytest.raises(FaqFormatError):
        chunk_faq(bad)


def test_real_faq_file_is_39_chunks():
    base = _input_dir()
    if base is None:
        pytest.skip("没有找到 input/ 资料目录")
    text = parse_document("高频问答对.txt", (base / "公司信息" / "高频问答对.txt").read_bytes()).text
    assert len(chunk_faq(text)) == 39


# ---------------------------------------------------------------- 长文档
def _doc(sections: int = 3, paras: int = 14) -> str:
    out = ["# 手册"]
    for s in range(sections):
        out.append(f"## 第{s}章 标题")
        out.append(f"### {s}.1 小节")
        for p in range(paras):
            out.append("".join(f"章{s}段{p}句{k}：理财产品的风险等级与客户风险承受能力需要匹配。" for k in range(6)))
            out.append("")
    return "\n".join(out)


def test_long_document_chunks_within_512_tokens():
    chunks = chunk_document(_doc(), "手册")
    assert len(chunks) > 6
    assert max(count_tokens(c.content) for c in chunks) <= 512


def test_overlap_between_adjacent_chunks_is_at_most_64_tokens():
    # 短句（每个切分单元远小于 overlap 预算）时相邻块必须有重叠
    text = "# 手册\n## 章节\n" + "\n".join(f"第{i}句是理财产品风险等级说明。" for i in range(120))
    chunks = chunk_document(text, "手册")
    assert len(chunks) > 1
    for a, b in zip(chunks, chunks[1:], strict=False):
        # 找出 a 的结尾与 b 的开头最长的公共片段
        k = max(n for n in range(min(len(a.content), len(b.content)) + 1) if a.content.endswith(b.content[:n]))
        assert k > 0, "相邻块没有重叠"
        assert count_tokens(b.content[:k]) <= 64


def test_overlap_may_be_dropped_for_oversized_units():
    # LangChain 口径：重叠按完整切分单元携带，单元大于 64 token 预算时整块放弃重叠，
    # 宁可不重叠也不超 512——所以只断言上限，不断言一定有重叠
    chunks = chunk_document(_doc(sections=1, paras=30), "手册")
    assert len(chunks) > 1
    for a, b in zip(chunks, chunks[1:], strict=False):
        k = max(n for n in range(min(len(a.content), len(b.content)) + 1) if a.content.endswith(b.content[:n]))
        assert count_tokens(b.content[:k]) <= 64


def test_title_path_kept_and_chunks_do_not_cross_headings():
    chunks = chunk_document(_doc(sections=2, paras=3), "手册")
    paths = {c.title_path for c in chunks}
    assert ("手册", "第0章 标题", "0.1 小节") in paths
    assert ("手册", "第1章 标题", "1.1 小节") in paths
    for c in chunks:
        # 章编号在正文里出现，一个块里不会混进别的章
        chapters = {f"章{n}段" for n in range(2) if f"章{n}段" in c.content}
        assert len(chapters) == 1
        assert f"第{c.title_path[1][1]}章" in c.title_path[1]
        assert c.title == c.title_path[-1]


def test_embed_text_prefixes_title_path():
    c = chunk_document("# A\n## B\n正文内容", "")[0]
    assert c.title_path == ("A", "B")
    assert c.embed_text == "A > B\n正文内容"


def test_no_text_is_lost():
    text = _doc(sections=1, paras=20)
    chunks = chunk_document(text, "手册")
    joined = "\n".join(c.content for c in chunks)
    for p in range(20):
        for k in range(6):
            assert f"章0段{p}句{k}" in joined


def test_single_overlong_sentence_is_hard_split_within_limit():
    chunks = chunk_document("# T\n" + "无标点超长句" * 400, "T")
    assert len(chunks) > 1
    assert max(count_tokens(c.content) for c in chunks) <= 512


def test_chinese_long_paragraph_splits_at_periods():
    # 一段全是中文句子、总长超过 512 token：每块不在句子中间断开，且句号留在句末
    sentences = [f"第{i}条说明：理财产品风险等级与客户风险承受能力必须匹配。" for i in range(80)]
    text = "# 手册\n" + "".join(sentences)
    chunks = chunk_document(text, "手册")
    assert len(chunks) > 1
    assert max(count_tokens(c.content) for c in chunks) <= 512
    for c in chunks:
        assert c.content.endswith("。"), f"块在句子中间断开：{c.content[-20:]!r}"
        # 每块开头是完整句子的起始，不是上句的残尾
        assert c.content.startswith("第"), f"块以半截句子开头：{c.content[:20]!r}"


def test_headings_inside_code_fence_are_not_headings():
    chunks = chunk_document("# A\n```\n# 不是标题\n```\n正文", "A")
    assert len(chunks) == 1 and chunks[0].title_path == ("A",)


def test_untitled_text_uses_document_title():
    chunks = chunk_document("没有任何标题的一段话。", "文档名")
    assert chunks[0].title_path == ("文档名",)


def test_real_documents_chunk_within_limits():
    base = _input_dir()
    if base is None:
        pytest.skip("没有找到 input/ 资料目录")
    for rel in ("公司业务/个人理财产品手册.md", "金融政策/反洗钱合规操作手册.md", "公司信息/公司新人指南.md"):
        text = parse_document(rel, (base / rel).read_bytes()).text
        chunks = chunk_document(text, rel)
        assert chunks and max(count_tokens(c.content) for c in chunks) <= 512


# ---------------------------------------------------------------- 解析与类型判断
def _docx_bytes() -> bytes:
    doc = Document()
    doc.add_heading("适当性指南", level=1)
    doc.add_heading("第一章 总则", level=2)
    doc.add_paragraph("产品风险等级必须小于或等于客户风险承受能力。")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "客户", "可买"
    table.cell(1, 0).text, table.cell(1, 1).text = "C3", "R1-R3"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_docx_headings_and_tables_are_parsed():
    parsed = parse_document("指南.docx", _docx_bytes())
    assert parsed.format == "docx"
    assert "# 适当性指南" in parsed.text and "## 第一章 总则" in parsed.text
    assert "| C3 | R1-R3 |" in parsed.text
    chunks = chunk_document(parsed.text, "指南")
    assert chunks[0].title_path == ("适当性指南", "第一章 总则")


def test_txt_md_and_gbk_text_are_accepted():
    assert parse_document("a.md", "# 标题\n正文".encode()).format == "md"
    assert parse_document("a.txt", "正文".encode("gb18030")).text == "正文"
    assert parse_document("a.txt", "﻿正文".encode()).text == "正文"


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.pdf", b"%PDF-1.4 ..."),
        ("a.txt", b"MZ\x90\x00\x03\x00\x00\x00binary\x00\x00"),  # 扩展名是 txt，内容是二进制
        ("a.docx", "这其实是纯文本".encode()),  # 扩展名是 docx，内容不是
        ("a.txt", _docx_bytes()),  # 扩展名是 txt，内容是 docx
        ("a.docx", b"PK\x03\x04" + b"\x00" * 30),  # 假的 zip 头
        ("a", b"hello"),
        ("a.md", b""),
        ("a.md", b"   \n  "),
    ],
)
def test_content_sniffing_rejects(name, data):
    with pytest.raises(UnsupportedDocument):
        parse_document(name, data)


def test_other_zip_is_not_docx():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("x.txt", "hi")
    with pytest.raises(UnsupportedDocument):
        parse_document("a.docx", buf.getvalue())


# ---------------------------------------------------------------- 降级用的关键词抽取
def test_extract_terms_bigrams_and_words():
    terms = extract_terms("基金申购后多久确认 T+1")
    assert "申购" in terms and "确认" in terms
    assert extract_terms("") == []
