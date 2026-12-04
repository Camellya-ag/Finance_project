"""知识库服务：入库、版本切换、列表、删除（表设计 3.10、API 2.4，FR-101 至 FR-108）。

入库顺序（任何一步失败都不会留下"有效"的半成品）：
1. 校验、解析、切片、Embedding。纯计算和外部调用，此时还没有任何持久化，失败直接返回。
2. 原文传 MinIO（对象名服务端生成）。
3. 新版本以"草稿"写入 fin_knowledge_meta 并提交，拿到 id 作为 Milvus 的 source_id。
4. 向量写入 Milvus。
5. 一个事务里：旧有效版本→过期，新版本→有效（active_doc_key 唯一索引由数据库保证只有一个有效版本）。
6. 提交后：按旧 source_id 删旧向量、更新 Redis knowledge:version:{doc_key}、发 knowledge_update。
   这三步失败只记日志：旧版本已是"过期"，检索时按 MySQL 状态复核，不会被召回。
第 3 步之后失败：删掉已写的向量，把草稿行标为"过期"（app_rw 没有 DELETE 权限），原文移到 archive/。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.chunking import Chunk, FaqFormatError, chunk_document, chunk_faq
from app.ai.rag.contract import COLLECTION_TABLE, CollectionName
from app.ai.rag.embeddings.base import Embedder, EmbeddingError
from app.ai.rag.ingestion import MAX_UPLOAD_BYTES, UnsupportedDocument, parse_document
from app.ai.rag.retrieval.config import TABLE_TO_COLLECTION, TYPE_TO_COLLECTION
from app.ai.rag.retrieval.vector_store import VectorRow, VectorStore, VectorStoreError
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, BadRequestError, NotFoundError
from app.core.middleware.request_context import get_trace_id
from app.core.security.audit import audit
from app.core.storage.base import StorageStrategy
from app.core.storage.naming import make_object_key, original_basename
from app.model.entities import FinKnowledgeMeta

logger = logging.getLogger(__name__)
event_logger = logging.getLogger("app.events")

_BJ = timezone(timedelta(hours=8))
KNOWLEDGE_TYPES = ("产品说明", "政策法规", "FAQ", "操作指南", "市场研报")
ACCESS_SCOPES = ("公开", "内部")
# DR-06：政策默认 1 年，产品说明默认半年
DEFAULT_EXPIRE_DAYS = {"政策法规": 365, "产品说明": 183}
_DOC_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CONTENT_TYPES = {
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class UnchangedContentError(BadRequestError):
    default_message = "内容未变化"


class KnowledgeIngestError(AppError):
    http_status = 500
    code = 500
    default_message = "知识入库失败"


@dataclass(frozen=True)
class IngestResult:
    id: int
    doc_key: str
    version: str
    status: str
    chunk_count: int
    milvus_collection: str


@dataclass(frozen=True)
class DeleteResult:
    id: int
    status: str
    deleted_vectors: int


def _now_bj() -> datetime:
    return datetime.now(_BJ).replace(tzinfo=None)


def _to_bj_naive(value: datetime) -> datetime:
    return value.astimezone(_BJ).replace(tzinfo=None) if value.tzinfo else value


def _version_number(version: str) -> int:
    m = re.fullmatch(r"v(\d+)", version)
    return int(m.group(1)) if m else 0


def publish_knowledge_update(payload: dict[str, Any]) -> None:
    """发布 knowledge_update 事件。事件总线在 D7 接入，现在只写一行日志。"""
    event_logger.info(
        "event=knowledge_update trace_id=%s payload=%s", get_trace_id(), json.dumps(payload, ensure_ascii=False)
    )


class KnowledgeService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        embedder: Embedder,
        store: VectorStore,
        storage: StorageStrategy,
        redis: Redis | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.store = store
        self.storage = storage
        self.redis = redis
        self.s = settings or get_settings()

    # ------------------------------------------------------------ 入库
    async def upload(
        self,
        *,
        filename: str | None,
        data: bytes,
        knowledge_type: str,
        uploaded_by: int | None,
        doc_key: str | None = None,
        title: str | None = None,
        access_scope: str | None = None,
        expire_at: datetime | None = None,
        create_if_missing: bool = False,
    ) -> IngestResult:
        """上传新文档或新版本。doc_key 已存在表示新版本；不存在时，create_if_missing 为 False 返回 404。"""
        if knowledge_type not in KNOWLEDGE_TYPES:
            raise BadRequestError("knowledge_type 取值不合法")
        if access_scope is not None and access_scope not in ACCESS_SCOPES:
            raise BadRequestError("access_scope 取值不合法")
        if doc_key is not None and not _DOC_KEY_RE.fullmatch(doc_key):
            raise BadRequestError("doc_key 只能含字母、数字、下划线、点、连字符，最长 64 位")
        if not data:
            raise BadRequestError("文件内容为空")
        if len(data) > MAX_UPLOAD_BYTES:
            raise BadRequestError("文件超过 10 MB")
        try:
            parsed = parse_document(filename, data)
        except UnsupportedDocument as exc:
            raise BadRequestError(str(exc)) from None
        content_hash = hashlib.sha256(parsed.text.encode("utf-8")).hexdigest()

        versions: list[FinKnowledgeMeta] = []
        if doc_key is not None:
            versions = list(
                (await self.db.scalars(select(FinKnowledgeMeta).where(FinKnowledgeMeta.doc_key == doc_key))).all()
            )
            if not versions and not create_if_missing:
                raise NotFoundError("doc_key 对应的文档不存在")
        else:
            doc_key = "kb-" + uuid.uuid4().hex[:16]
        active = next((v for v in versions if v.status == "有效"), None)
        if active is not None and active.content_hash == content_hash:
            raise UnchangedContentError()
        latest = max(versions, key=lambda v: v.id) if versions else None
        if latest is not None and latest.knowledge_type != knowledge_type:
            raise BadRequestError("新版本的知识类型必须与原文档一致")

        # 新版本沿用原文档的标题和访问范围（没传时）。内部资料重传不带参数时仍然是内部，不会误变公开
        scope = access_scope or (latest.access_scope if latest else "公开")
        doc_title = (title or "").strip() or (latest.title if latest else None) or _stem(filename)
        doc_title = doc_title[:255]
        if expire_at is None:
            days = DEFAULT_EXPIRE_DAYS.get(knowledge_type)
            expire = _now_bj() + timedelta(days=days) if days else None
        else:
            expire = _to_bj_naive(expire_at)

        collection = TYPE_TO_COLLECTION[knowledge_type]
        chunks = self._chunk(knowledge_type, parsed.text, doc_title)
        try:
            vectors = await self.embedder.embed_documents([c.embed_text for c in chunks])
        except EmbeddingError as exc:
            raise KnowledgeIngestError(f"Embedding 服务不可用，文档未入库：{exc}") from None
        try:
            await self.store.ensure_collections()
        except VectorStoreError:
            raise KnowledgeIngestError("向量库不可用，文档未入库") from None

        object_key = make_object_key(filename)
        minio_path = await self.storage.upload(
            data=data, object_key=object_key, content_type=_CONTENT_TYPES[parsed.format]
        )
        version = f"v{max((_version_number(v.version) for v in versions), default=0) + 1}"
        row = FinKnowledgeMeta(
            doc_key=doc_key,
            knowledge_type=knowledge_type,
            title=doc_title,
            source_file=original_basename(filename)[:255],
            minio_path=minio_path,
            milvus_collection=COLLECTION_TABLE[collection],
            version=version,
            status="草稿",
            access_scope=scope,
            content=parsed.text,
            content_hash=content_hash,
            chunk_count=len(chunks),
            embedding_model=self.embedder.model,
            uploaded_by=uploaded_by,
            expire_at=expire,
        )
        try:
            self.db.add(row)
            await self.db.flush()
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            await self._archive_quietly(minio_path)
            raise BadRequestError("同一文档的版本冲突，请重试") from None
        except Exception:
            await self.db.rollback()
            await self._archive_quietly(minio_path)
            raise
        doc_id = row.id

        try:
            await self.store.insert(collection, self._rows(chunks, vectors, row, scope))
            if active is not None:
                active.status = "过期"
                await self.db.flush()  # 先让旧版本让出 active_doc_key，再把新版本改为有效
            row.status = "有效"
            await self.db.flush()
            await self.db.commit()
        except Exception as exc:
            await self._abort_ingest(doc_id, collection, minio_path)
            if isinstance(exc, AppError):
                raise
            logger.exception("知识入库失败 doc_key=%s version=%s", doc_key, version)
            raise KnowledgeIngestError("知识入库失败，已回滚") from None

        old_id = active.id if active is not None else None
        if active is not None:
            await self._delete_vectors_quietly(TABLE_TO_COLLECTION[active.milvus_collection], active.id)
        await self._set_version_key(doc_key, version)
        publish_knowledge_update(
            {
                "action": "upload",
                "doc_key": doc_key,
                "version": version,
                "source_id": doc_id,
                "old_source_id": old_id,
                "collection": COLLECTION_TABLE[collection],
                "chunk_count": len(chunks),
            }
        )
        audit("knowledge.upload", user_id=uploaded_by, doc_key=doc_key, version=version, source_id=doc_id)
        return IngestResult(
            id=doc_id,
            doc_key=doc_key,
            version=version,
            status="有效",
            chunk_count=len(chunks),
            milvus_collection=COLLECTION_TABLE[collection],
        )

    def _chunk(self, knowledge_type: str, text: str, title: str) -> list[Chunk]:
        try:
            chunks = (
                chunk_faq(text)
                if knowledge_type == "FAQ"
                else chunk_document(
                    text, title, chunk_tokens=self.s.RAG_CHUNK_TOKENS, overlap_tokens=self.s.RAG_CHUNK_OVERLAP
                )
            )
        except FaqFormatError as exc:
            raise BadRequestError(str(exc)) from None
        if not chunks:
            raise BadRequestError("文件里没有可入库的正文")
        return chunks

    def _rows(self, chunks: list[Chunk], vectors: list[list[float]], row: FinKnowledgeMeta, scope: str):
        now = _now_bj().isoformat(timespec="seconds")
        return [
            VectorRow(
                content=c.content,
                embedding=v,
                source_id=row.id,
                access_scope=scope,
                metadata={
                    "source": row.source_file,
                    "type": row.knowledge_type,
                    "title": c.title,
                    "title_path": list(c.title_path),
                    "chunk_index": c.index,
                    "version": row.version,
                    "embedding_model": self.embedder.model,
                    "create_time": now,
                },
            )
            for c, v in zip(chunks, vectors, strict=True)
        ]

    async def _abort_ingest(self, doc_id: int, collection: CollectionName, minio_path: str) -> None:
        await self._delete_vectors_quietly(collection, doc_id)
        try:
            await self.db.rollback()
            row = await self.db.get(FinKnowledgeMeta, doc_id, populate_existing=True)
            if row is not None and row.status == "草稿":
                row.status = "过期"
                await self.db.commit()
        except Exception:
            logger.exception("入库失败后标记草稿为过期失败 id=%s", doc_id)
            await self.db.rollback()
        await self._archive_quietly(minio_path)

    async def _delete_vectors_quietly(self, collection: CollectionName, source_id: int) -> None:
        try:
            await self.store.delete_by_source(collection, source_id)
        except Exception:
            logger.exception("删除向量失败 collection=%s source_id=%s", collection, source_id)

    async def _archive_quietly(self, minio_path: str) -> str | None:
        try:
            return await self.storage.move_to_archive(minio_path.split("/", 1)[1])
        except Exception:
            logger.exception("MinIO 对象归档失败 path=%s", minio_path)
            return None

    async def _set_version_key(self, doc_key: str, version: str | None) -> None:
        """knowledge:version:{doc_key}：当前有效版本号；变化时清理关联缓存（目前没有关联缓存要清）。"""
        if self.redis is None:
            return
        key = f"knowledge:version:{doc_key}"
        try:
            if version is None:
                await self.redis.delete(key)
            else:
                await self.redis.set(key, version)
        except Exception:
            logger.exception("更新 Redis %s 失败", key)

    # ------------------------------------------------------------ 列表
    async def list_documents(
        self,
        *,
        offset: int,
        limit: int,
        status: str | None = None,
        knowledge_type: str | None = None,
        doc_key: str | None = None,
    ) -> tuple[list[FinKnowledgeMeta], int]:
        cond = []
        if status:
            cond.append(FinKnowledgeMeta.status == status)
        if knowledge_type:
            cond.append(FinKnowledgeMeta.knowledge_type == knowledge_type)
        if doc_key:
            cond.append(FinKnowledgeMeta.doc_key == doc_key)
        total = (await self.db.execute(select(func.count()).select_from(FinKnowledgeMeta).where(*cond))).scalar_one()
        rows = (
            await self.db.scalars(
                select(FinKnowledgeMeta).where(*cond).order_by(FinKnowledgeMeta.id.desc()).offset(offset).limit(limit)
            )
        ).all()
        return list(rows), int(total)

    # ------------------------------------------------------------ 删除
    async def delete(self, doc_id: int, *, operator_id: int | None = None) -> DeleteResult:
        """状态改为过期，删向量，MinIO 原文移到 archive/（FR-103）。重复调用安全：会再清一次向量。"""
        row = await self.db.get(FinKnowledgeMeta, doc_id, populate_existing=True)
        if row is None:
            raise NotFoundError("文档不存在")
        was_active = row.status == "有效"
        row.status = "过期"
        await self.db.flush()
        await self.db.commit()  # 先改状态：之后即使向量没删干净，检索也会按 MySQL 状态复核而不召回

        collection = TABLE_TO_COLLECTION[row.milvus_collection]
        try:
            deleted = await self.store.delete_by_source(collection, doc_id)
        except Exception:
            logger.exception("删除向量失败 id=%s", doc_id)
            raise KnowledgeIngestError("文档已标为过期，但向量删除失败，请重试删除") from None

        archived = await self._archive_quietly(row.minio_path)
        if archived and archived != row.minio_path:
            row.minio_path = archived
            await self.db.commit()
        if was_active:
            await self._set_version_key(row.doc_key, None)
        publish_knowledge_update(
            {
                "action": "delete",
                "doc_key": row.doc_key,
                "version": row.version,
                "source_id": doc_id,
                "collection": row.milvus_collection,
                "deleted_vectors": deleted,
            }
        )
        audit("knowledge.delete", user_id=operator_id, doc_key=row.doc_key, source_id=doc_id)
        return DeleteResult(id=doc_id, status="过期", deleted_vectors=deleted)


def _stem(filename: str | None) -> str:
    base = original_basename(filename)
    return base.rsplit(".", 1)[0] if "." in base else base
