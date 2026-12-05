"""图谱测试的公共夹具。

- graph_client：真实 Neo4j（settings 里的连接）。连不上时依赖它的测试 skip，并说明原因。
- imported_graph：用已提交的 MySQL 种子数据 + graph_mock.json 重建一次图谱（先清后导，与手动运行
  scripts/import_graph.py 的结果相同），返回写入的数据，供测试对照。
  需要先运行过 scripts/seed_data.py（持仓、流水种子）。
- broken_graph_client：图库地址指向没有服务的端口，用来测"Neo4j 不可用返回 500"，不需要真实 Neo4j。
"""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

from app.ai.tools.neo4j_tool import GraphUnavailableError, Neo4jClient, close_neo4j, get_neo4j
from app.core.database import get_db, get_sessionmaker
from app.main import create_app
from scripts.import_graph import import_graph


@pytest.fixture(scope="session")
async def graph_client():
    client = get_neo4j()
    try:
        await client.read("RETURN 1 AS ok")
    except GraphUnavailableError:
        await close_neo4j()
        pytest.skip("Neo4j 连不上（检查 .env 的 NEO4J_URI、NEO4J_PASSWORD 和 Docker 里的 neo4j 容器），跳过图谱测试")
    yield client
    await close_neo4j()


@pytest.fixture(scope="session")
async def imported_graph(graph_client):
    async with get_sessionmaker()() as session:
        return await import_graph(session, graph_client)


@pytest.fixture
async def broken_graph_client(db_session):
    app = create_app()

    async def _db():
        yield db_session

    broken = Neo4jClient("bolt://127.0.0.1:1", "neo4j", "wrong")
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_neo4j] = lambda: broken
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await broken.close()
