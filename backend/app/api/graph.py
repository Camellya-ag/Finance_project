"""图谱接口（API 2.10，FR-401、FR-402）。

- GET /api/graph/stats：权限码 graph.stats（理财顾问、客户经理、风控专员、管理员）。
- GET /api/graph/visualization/{customer_id}：权限码 graph.view（理财顾问、风控专员、管理员），
  再做对象级授权：理财顾问只能看名下客户，风控专员、管理员看全部；客户经理、客户没有该权限码，403。
  客户不存在 404；图库不可用 500（"图谱服务不可用，无法判断行业穿透"）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.neo4j_tool import Neo4jClient, get_neo4j
from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.responses.responses import ApiResponse, ok
from app.core.security.policy import CustomerResource, authorize, require_permission
from app.core.security.principal import Principal
from app.model.entities import SysUser
from app.service import graph as graph_svc

router = APIRouter(prefix="/api/graph", tags=["图谱"])

STATS = "graph.stats"
VIEW = "graph.view"
_MAX_ID = 2**63 - 1


class GraphStats(BaseModel):
    nodes: dict[str, int]
    relationships: dict[str, int]
    total_nodes: int
    total_relationships: int


class GraphNode(BaseModel):
    id: str
    label: str
    type: str


class GraphEdge(BaseModel):
    source: str
    target: str
    type: str
    weight: float | None = None


class GraphVisualization(BaseModel):
    nodes: list[GraphNode]
    edges: list[GraphEdge]


@router.get("/stats", response_model=ApiResponse[GraphStats], summary="图谱节点与关系计数")
async def graph_stats(
    _: Principal = Depends(require_permission(STATS)),
    client: Neo4jClient = Depends(get_neo4j),
) -> Any:
    return ok(await graph_svc.get_stats(client))


@router.get(
    "/visualization/{customer_id}",
    response_model=ApiResponse[GraphVisualization],
    response_model_exclude_none=True,
    summary="客户四层子图（客户、产品、行业、市场）",
)
async def graph_visualization(
    customer_id: int = Path(ge=1, le=_MAX_ID),
    principal: Principal = Depends(require_permission(VIEW)),
    db: AsyncSession = Depends(get_db),
    client: Neo4jClient = Depends(get_neo4j),
) -> Any:
    await authorize(principal, VIEW, CustomerResource(customer_id), db=db)
    exists = await db.scalar(select(SysUser.id).where(SysUser.id == customer_id, SysUser.user_type == "CUSTOMER"))
    if exists is None:
        raise NotFoundError("客户不存在")
    return ok(await graph_svc.get_visualization(client, customer_id))
