"""scripts/import_knowledge.py：幂等、FAQ 切片数检查、缺 Key 的提示。用合成资料，写库在回滚的事务里。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import get_settings
from app.model.entities import FinKnowledgeMeta
from scripts.import_knowledge import DOCUMENTS, ImportCheckError, main, plan_chunks, run_import
from tests.rag.conftest import make_service

pytestmark = pytest.mark.db


def write_corpus(root, faq_pairs: int = 39) -> None:
    for doc in DOCUMENTS:
        path = root / doc.rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        if doc.knowledge_type == "FAQ":
            path.write_text("\n".join(f"问题{i}?\t答案{i}。" for i in range(faq_pairs)), encoding="utf-8")
        else:
            path.write_text(
                f"# {doc.title}\n## 第一章\n{doc.title}的正文内容。\n## 第二章\n更多内容。", encoding="utf-8"
            )


@pytest.fixture
def corpus():
    # 不用 pytest 的 tmp_path：它的根目录在部分机器上没有写权限
    with tempfile.TemporaryDirectory(prefix="wealth-corpus-") as d:
        yield Path(d)


@pytest.fixture
def svc(db_session, embedder, mem_store, storage, redis_knowledge):
    return make_service(db_session, embedder, mem_store, storage, redis_knowledge)


def test_document_table_matches_dr05():
    assert len(DOCUMENTS) == 9
    by_type = {}
    for d in DOCUMENTS:
        by_type.setdefault(d.knowledge_type, []).append(d)
    assert len(by_type["FAQ"]) == 2 and len(by_type["产品说明"]) == 3 and len(by_type["政策法规"]) == 3
    supplement = next(d for d in by_type["FAQ"] if d.doc_key == "faq-supplement-qa")
    assert supplement.access_scope == "公开" and supplement.expected_chunks is None
    guide = by_type["操作指南"][0]
    assert guide.rel_path.endswith("公司新人指南.md") and guide.access_scope == "内部"
    assert all(d.access_scope == "公开" for d in DOCUMENTS if d is not guide)
    assert len({d.doc_key for d in DOCUMENTS}) == 9


def test_plan_checks_faq_chunk_count(corpus):
    write_corpus(corpus)
    assert plan_chunks(corpus)["faq-high-frequency-qa"] == 39
    write_corpus(corpus, faq_pairs=38)
    with pytest.raises(ImportCheckError, match="39"):
        plan_chunks(corpus)


def test_missing_file_is_reported(corpus):
    write_corpus(corpus)
    (corpus / DOCUMENTS[1].rel_path).unlink()
    with pytest.raises(ImportCheckError, match="找不到"):
        plan_chunks(corpus)


async def test_import_is_idempotent_and_versions_changes(corpus, svc, db_session, mem_store):
    write_corpus(corpus)
    first = await run_import(corpus, svc)
    assert all("已导入" in note for _, note in first)
    rows = (
        await db_session.scalars(
            select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key.in_([d.doc_key for d in DOCUMENTS]))
        )
    ).all()
    assert len(rows) == 9 and all(r.status == "有效" and r.version == "v1" for r in rows)
    scopes = {r.doc_key: (r.access_scope, r.milvus_collection) for r in rows}
    assert scopes["guide-new-employee"] == ("内部", "fin_policy_collection")
    assert scopes["faq-high-frequency-qa"] == ("公开", "fin_faq_collection")
    assert scopes["faq-supplement-qa"] == ("公开", "fin_faq_collection")
    assert next(r for r in rows if r.doc_key == "faq-high-frequency-qa").chunk_count == 39
    assert len(mem_store.rows["faq"]) == 39 * 2  # 高频问答 39 块 + 补充问答（合成语料同样 39 块）

    second = await run_import(corpus, svc)
    assert all("跳过" in note for _, note in second)
    again = (
        await db_session.scalars(
            select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key.in_([d.doc_key for d in DOCUMENTS]))
        )
    ).all()
    assert len(again) == 9 and len(mem_store.rows["faq"]) == 39 * 2

    changed = corpus / DOCUMENTS[1].rel_path
    changed.write_text(changed.read_text(encoding="utf-8") + "\n## 第三章\n新增内容。", encoding="utf-8")
    third = await run_import(corpus, svc)
    assert [n for d, n in third if d is DOCUMENTS[1]][0].startswith("已导入 v2")
    versions = (
        await db_session.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key == DOCUMENTS[1].doc_key))
    ).all()
    assert {v.version: v.status for v in versions} == {"v1": "过期", "v2": "有效"}


async def test_wrong_faq_count_writes_nothing(corpus, svc, db_session):
    write_corpus(corpus, faq_pairs=38)
    with pytest.raises(ImportCheckError):
        await run_import(corpus, svc)
    rows = (
        await db_session.scalars(
            select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key.in_([d.doc_key for d in DOCUMENTS]))
        )
    ).all()
    assert rows == []


def test_main_fails_clearly_without_api_key(corpus, capsys):
    write_corpus(corpus)
    no_key = get_settings().model_copy(update={"DASHSCOPE_API_KEY": SecretStr("")})
    assert main(["--source-dir", str(corpus)], settings=no_key) == 2
    assert "DASHSCOPE_API_KEY" in capsys.readouterr().err


def test_main_dry_run_needs_no_key(corpus, capsys):
    write_corpus(corpus)
    no_key = get_settings().model_copy(update={"DASHSCOPE_API_KEY": SecretStr("")})
    assert main(["--source-dir", str(corpus), "--dry-run"], settings=no_key) == 0
    assert "FAQ 切片数 39" in capsys.readouterr().out


def test_main_rejects_missing_source_dir(corpus, capsys):
    assert main(["--source-dir", str(corpus / "nope"), "--dry-run"]) == 2
