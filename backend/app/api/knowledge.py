"""知识库接口（API 2.4）：上传、列表、删除（管理员，knowledge.manage），检索（chat.customer，全部角色）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Path, UploadFile
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.contract import ALL_SCOPES, PUBLIC_ONLY, CollectionName, get_retriever
from app.ai.rag.factory import get_embedder, get_vector_store
from app.ai.rag.ingestion import MAX_UPLOAD_BYTES
from app.core.database import get_db, get_redis
from app.core.exceptions import BadRequestError, BizCode, BusinessError
from app.core.responses.responses import ApiResponse, PageData, PageParams, ok
from app.core.security.policy import require_permission
from app.core.security.principal import Principal
from app.core.storage.minio_storage import MinioStorage
from app.model.schemas import BjDatetime
from app.service.knowledge import KnowledgeService

router = APIRouter(prefix="/api/knowledge", tags=["知识库"])

MANAGE = "knowledge.manage"
SEARCH = "chat.customer"
NO_RESULT_MESSAGE = "知识库中没有找到足够相关的内容"


# ---------------------------------------------------------------- 模型
class UploadOut(BaseModel):
    id: int
    doc_key: str
    version: str
    status: str
    chunk_count: int
    milvus_collection: str


class KnowledgeItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doc_key: str
    title: str
    knowledge_type: str
    source_file: str
    version: str
    status: str
    access_scope: str
    chunk_count: int
    milvus_collection: str
    embedding_model: str | None
    uploaded_by: int | None
    expire_at: BjDatetime | None
    create_time: BjDatetime
    update_time: BjDatetime


class DeleteOut(BaseModel):
    id: int
    status: str
    deleted_vectors: int


class SearchRequest(BaseModel):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    collection: Literal["faq", "product", "policy"] | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    min_score: float | None = Field(default=None, ge=0, le=1)


class SearchResultItem(BaseModel):
    content: str
    score: float | None
    source: str
    source_id: int
    title: str
    chunk_index: int | None
    collection: str
    doc_key: str
    version: str
    access_scope: str


class SearchOut(BaseModel):
    results: list[SearchResultItem]
    degraded: list[str]


# ---------------------------------------------------------------- 依赖
def get_knowledge_service(db: AsyncSession = Depends(get_db)) -> KnowledgeService:
    return KnowledgeService(
        db,
        embedder=get_embedder(),
        store=get_vector_store(),
        storage=MinioStorage.from_settings(),
        redis=get_redis(),
    )


# ---------------------------------------------------------------- 接口
@router.post("/upload", response_model=ApiResponse[UploadOut], summary="上传文档或新版本")
async def upload(
    file: UploadFile = File(..., description="txt、md、docx，最大 10 MB，按内容判断类型"),
    knowledge_type: str = Form(..., description="产品说明、政策法规、FAQ、操作指南、市场研报"),
    doc_key: str | None = Form(None, description="传已有文档的 doc_key 表示上传新版本"),
    title: str | None = Form(None),
    access_scope: Literal["公开", "内部"] | None = Form(None, description="默认公开；新版本不传时沿用原文档"),
    expire_at: datetime | None = Form(None, description="默认：政策 1 年，产品半年"),
    principal: Principal = Depends(require_permission(MANAGE)),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise BadRequestError("文件超过 10 MB")
    result = await service.upload(
        filename=file.filename,
        data=data,
        knowledge_type=knowledge_type,
        uploaded_by=principal.user_id,
        doc_key=doc_key or None,
        title=title or None,
        access_scope=access_scope,
        expire_at=expire_at,
    )
    return ok(UploadOut(**result.__dict__))


@router.get("/list", response_model=ApiResponse[PageData[KnowledgeItem]], summary="文档列表")
async def list_documents(
    status: Literal["有效", "过期", "草稿"] | None = None,
    knowledge_type: str | None = None,
    doc_key: str | None = None,
    page: PageParams = Depends(),
    _: Principal = Depends(require_permission(MANAGE)),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    rows, total = await service.list_documents(
        offset=page.offset, limit=page.page_size, status=status, knowledge_type=knowledge_type, doc_key=doc_key
    )
    return ok(
        PageData[KnowledgeItem](
            items=[KnowledgeItem.model_validate(r) for r in rows], total=total, page=page.page, page_size=page.page_size
        )
    )


@router.delete("/{doc_id}", response_model=ApiResponse[DeleteOut], summary="删除文档（改为过期）")
async def delete_document(
    doc_id: int = Path(..., ge=1, le=2**63 - 1),
    principal: Principal = Depends(require_permission(MANAGE)),
    service: KnowledgeService = Depends(get_knowledge_service),
):
    result = await service.delete(doc_id, operator_id=principal.user_id)
    return ok(DeleteOut(**result.__dict__))


@router.post("/search", response_model=ApiResponse[SearchOut], summary="知识检索")
async def search(
    body: SearchRequest,
    principal: Principal = Depends(require_permission(SEARCH)),
):
    # 客户只召回公开资料；员工公开加内部（FR-108）。岗位识别不出来时按客户处理，失败即关闭
    scopes = PUBLIC_ONLY if principal.is_customer or principal.role is None else ALL_SCOPES
    collection: CollectionName | None = body.collection
    result = await get_retriever().retrieve(
        body.query, collection=collection, top_k=body.top_k, min_score=body.min_score, access_scopes=scopes
    )
    data: dict[str, Any] = {
        "results": [
            {
                "content": h.content,
                "score": h.score,
                "source": h.source,
                "source_id": h.source_id,
                "title": h.title,
                "chunk_index": h.chunk_index,
                "collection": h.collection,
                "doc_key": h.doc_key,
                "version": h.version,
                "access_scope": h.access_scope,
            }
            for h in result.hits
        ],
        "degraded": list(result.degraded),
    }
    if not result.hits:
        raise BusinessError(BizCode.KB_NO_RESULT, NO_RESULT_MESSAGE, data=data)
    return ok(data)
