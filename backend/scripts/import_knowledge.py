"""初始知识库导入（FR-107，需求 DR-05）：把 8 份资料切片、Embedding、写入 Milvus 并登记到 fin_knowledge_meta。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/import_knowledge.py [--source-dir D:/document/jingrong/input] [--dry-run]

- 7 份 DR-05 资料加《公司新人指南》（内部资料，FR-108）。FAQ 必须切出 39 块，否则在写任何数据前就报错。
- 幂等：doc_key 固定，正文哈希与当前有效版本相同的文档跳过；改过的文档作为新版本入库，旧版本变为过期。
- 写库走 app_rw（只 INSERT/UPDATE，没有 DELETE，所以"删除"是改状态）。
- 需要 DASHSCOPE_API_KEY（Embedding）。没配时直接退出并提示，不会往集合里写假向量。
  --dry-run 只解析和切片，不联网、不写任何东西，用来先核对切片数。
- --source-dir 默认是仓库根的 input/；在 git worktree 里没有这个目录时，退到 .env 所在目录的 input/。
退出码：0 成功；1 有文档导入失败或切片数不符；2 缺少 Key 或资料目录有问题。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai.rag.chunking import chunk_document, chunk_faq  # noqa: E402
from app.ai.rag.ingestion import UnsupportedDocument, parse_document  # noqa: E402
from app.core.config import REPO_ROOT, Settings, get_settings  # noqa: E402
from app.core.config.settings import ENV_FILE  # noqa: E402
from app.core.exceptions import AppError  # noqa: E402

FAQ_EXPECTED_CHUNKS = 39


@dataclass(frozen=True)
class ImportDoc:
    rel_path: str  # 相对资料目录
    doc_key: str  # 固定不变，幂等和版本管理都靠它
    knowledge_type: str
    access_scope: str
    expected_chunks: int | None = None

    @property
    def title(self) -> str:
        return Path(self.rel_path).stem


DOCUMENTS: tuple[ImportDoc, ...] = (
    ImportDoc("公司信息/高频问答对.txt", "faq-high-frequency-qa", "FAQ", "公开", FAQ_EXPECTED_CHUNKS),
    ImportDoc("公司业务/个人理财产品手册.md", "product-personal-wealth-manual", "产品说明", "公开"),
    ImportDoc("公司业务/企业金融服务方案.md", "product-enterprise-finance-plan", "产品说明", "公开"),
    ImportDoc("公司业务/高净值客户服务规范.md", "product-high-net-worth-service", "产品说明", "公开"),
    ImportDoc("金融政策/个人投资者适当性管理指南.md", "policy-investor-suitability-guide", "政策法规", "公开"),
    ImportDoc("金融政策/反洗钱合规操作手册.md", "policy-aml-operation-manual", "政策法规", "公开"),
    ImportDoc("金融政策/理财产品销售管理办法.md", "policy-wealth-sales-measures", "政策法规", "公开"),
    ImportDoc("公司信息/公司新人指南.md", "guide-new-employee", "操作指南", "内部"),
    # 补充 FAQ（验收修复 2026-12-09）：资管新规净值型、私募公募区别、定投选择、私募准入、
    # 保本红线、资产配置六个高频问题的覆盖缺口。一条问答一块，不限定块数。
    ImportDoc("公司信息/补充问答对.txt", "faq-supplement-qa", "FAQ", "公开"),
)


class ImportCheckError(Exception):
    """资料缺失、解析失败或切片数不符。message 直接给人看。"""


def default_source_dir() -> Path:
    for base in (REPO_ROOT, ENV_FILE.parent):
        if (base / "input").is_dir():
            return base / "input"
    return REPO_ROOT / "input"


def plan_chunks(source_dir: Path, docs: tuple[ImportDoc, ...] = DOCUMENTS) -> dict[str, int]:
    """解析并切片所有文档（不联网、不写库），返回 {doc_key: 切片数}。FAQ 切片数不符时抛 ImportCheckError。"""
    counts: dict[str, int] = {}
    for doc in docs:
        path = source_dir / doc.rel_path
        if not path.is_file():
            raise ImportCheckError(f"找不到资料文件：{path}")
        try:
            text = parse_document(path.name, path.read_bytes()).text
            chunks = chunk_faq(text) if doc.knowledge_type == "FAQ" else chunk_document(text, doc.title)
        except (UnsupportedDocument, ValueError) as exc:
            raise ImportCheckError(f"{doc.rel_path} 解析失败：{exc}") from None
        if doc.expected_chunks is not None and len(chunks) != doc.expected_chunks:
            raise ImportCheckError(f"{doc.rel_path} 应切出 {doc.expected_chunks} 块，实际 {len(chunks)} 块")
        counts[doc.doc_key] = len(chunks)
    return counts


async def run_import(source_dir: Path, service, docs: tuple[ImportDoc, ...] = DOCUMENTS) -> list[tuple[ImportDoc, str]]:
    """逐份导入。返回 [(文档, 结果说明)]；任何一份失败会抛出，已导入的保留（再跑一次会跳过它们）。"""
    from app.service.knowledge import UnchangedContentError

    plan_chunks(source_dir, docs)  # 写任何数据之前先核对切片数
    results: list[tuple[ImportDoc, str]] = []
    for doc in docs:
        path = source_dir / doc.rel_path
        try:
            res = await service.upload(
                filename=path.name,
                data=path.read_bytes(),
                knowledge_type=doc.knowledge_type,
                uploaded_by=None,
                doc_key=doc.doc_key,
                title=doc.title,
                access_scope=doc.access_scope,
                create_if_missing=True,
            )
            if doc.expected_chunks is not None and res.chunk_count != doc.expected_chunks:
                raise ImportCheckError(f"{doc.rel_path} 入库切片数 {res.chunk_count}，应为 {doc.expected_chunks}")
            results.append((doc, f"已导入 {res.version}，{res.chunk_count} 块 → {res.milvus_collection}"))
        except UnchangedContentError:
            results.append((doc, "跳过（内容未变化）"))
    return results


async def _main_async(source_dir: Path) -> int:
    from app.ai.rag.factory import get_embedder, get_vector_store
    from app.core.database import close_redis, dispose_engines, get_redis, get_sessionmaker
    from app.core.storage.minio_storage import MinioStorage
    from app.service.knowledge import KnowledgeService

    try:
        async with get_sessionmaker()() as db:
            service = KnowledgeService(
                db,
                embedder=get_embedder(),
                store=get_vector_store(),
                storage=MinioStorage.from_settings(),
                redis=get_redis(),
            )
            results = await run_import(source_dir, service)
    except ImportCheckError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except AppError as exc:
        print(f"导入失败：{exc.message}", file=sys.stderr)
        return 1
    finally:
        await dispose_engines()
        await close_redis()
    for doc, note in results:
        print(f"  {doc.rel_path}: {note}")
    return 0


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    parser = argparse.ArgumentParser(description="导入初始知识库（DR-05 的 7 份资料加公司新人指南）")
    parser.add_argument("--source-dir", type=Path, default=None, help="资料目录，默认仓库根的 input/")
    parser.add_argument("--dry-run", action="store_true", help="只解析和切片，不联网、不写库")
    args = parser.parse_args(argv)
    source_dir = (args.source_dir or default_source_dir()).resolve()
    s = settings or get_settings()

    if not source_dir.is_dir():
        print(f"错误：资料目录不存在：{source_dir}（用 --source-dir 指定）", file=sys.stderr)
        return 2
    try:
        counts = plan_chunks(source_dir)
    except ImportCheckError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    for doc in DOCUMENTS:
        print(f"  {doc.rel_path}: {counts[doc.doc_key]} 块 → {doc.knowledge_type}/{doc.access_scope}")
    print(f"FAQ 切片数 {counts[DOCUMENTS[0].doc_key]}，符合预期 {FAQ_EXPECTED_CHUNKS}")
    if args.dry_run:
        print("dry-run：未联网，未写入任何数据")
        return 0

    if not s.DASHSCOPE_API_KEY.get_secret_value():
        print(
            "错误：DASHSCOPE_API_KEY 为空。入库需要调用百炼 Embedding，请在 .env 里填入 Key 后重试。\n"
            "（只想核对切片数可加 --dry-run；本脚本不会写入假向量。）",
            file=sys.stderr,
        )
        return 2
    return asyncio.run(_main_async(source_dir))


if __name__ == "__main__":
    sys.exit(main())
