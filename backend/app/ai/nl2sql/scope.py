"""行范围改写（架构 4.3，NFR-12）。

理财顾问只能看 advisor_id 是本人的客户，客户经理只能看 manager_id 是本人的，风控专员和管理员看全部。
内部员工（经营分析）的行范围也是全部客户，但只能走聚合查询（aggregate_guard，OQ-38）。
做法是在 AST 上把每个带 customer_id 的视图引用换成过滤后的子查询：

    v_holdings h  →  (SELECT * FROM v_holdings WHERE customer_id IN (3, 7)) AS h

没有别名的引用用视图名作别名，原 SQL 里 v_holdings.shares 这样的写法照常可用。
名下没有客户时条件写成 FALSE，查不出任何行。改写在 AST 上做，LLM 生成的 SQL 怎么写都绕不开：
FROM、JOIN、WHERE 里的子查询、UNION 的每一支，所有表节点都会被替换。

verify_row_scope 在最终 SQL 重新解析后再查一遍：每个带客户维度的视图引用都必须正好包在
本次的过滤子查询里，否则拒绝执行。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlglot import exp

from app.ai.nl2sql.catalog import CUSTOMER_SCOPED_VIEWS, SCOPE_COLUMN
from app.ai.nl2sql.guard import SqlRejectedError
from app.core.exceptions import ForbiddenError
from app.core.security.principal import Principal
from app.model.entities import FinCustomerProfile
from app.model.enums import RoleCode


@dataclass(frozen=True)
class RowScope:
    """all_customers=True 表示不改写；否则只能看 customer_ids 里的客户。"""

    role: RoleCode
    user_id: int
    all_customers: bool
    customer_ids: tuple[int, ...] = ()

    def cache_part(self) -> str:
        ids = "*" if self.all_customers else ",".join(str(i) for i in self.customer_ids)
        return f"{self.role}:{self.user_id}:{ids}"


async def resolve_row_scope(principal: Principal, db: AsyncSession) -> RowScope:
    """按登录岗位确定可见客户。客户本人和不认识的岗位一律 403（失败即关闭）。"""
    role = principal.role
    if role in (RoleCode.RISK_OFFICER, RoleCode.ADMIN, RoleCode.ANALYST):
        # 内部员工看全公司的汇总；"只能聚合"由 pipeline.prepare_sql 按角色强制
        return RowScope(role=role, user_id=principal.user_id, all_customers=True)
    if role in (RoleCode.ADVISOR, RoleCode.MANAGER):
        col = FinCustomerProfile.advisor_id if role == RoleCode.ADVISOR else FinCustomerProfile.manager_id
        ids = (await db.scalars(select(FinCustomerProfile.customer_id).where(col == principal.user_id))).all()
        return RowScope(
            role=role, user_id=principal.user_id, all_customers=False, customer_ids=tuple(sorted(int(i) for i in ids))
        )
    raise ForbiddenError("不允许执行该操作")


def _scope_condition(scope: RowScope) -> exp.Expression:
    if not scope.customer_ids:
        return exp.false()
    return exp.column(SCOPE_COLUMN).isin(*(exp.Literal.number(i) for i in scope.customer_ids))


def _scoped_subquery(view: str, alias: str, scope: RowScope) -> exp.Subquery:
    inner = exp.select(exp.Star()).from_(exp.to_table(view)).where(_scope_condition(scope))
    return inner.subquery(alias=alias)


def apply_row_scope(tree: exp.Query, scope: RowScope) -> exp.Query:
    """返回改写后的新 AST，不改入参。"""
    tree = tree.copy()
    if scope.all_customers:
        return tree
    # 先收集再替换：替换进去的子查询里也有 v_xxx 表节点，不能再被改写一次
    targets = [t for t in tree.find_all(exp.Table) if str(t.name).lower() in CUSTOMER_SCOPED_VIEWS]
    for table in targets:
        view = str(table.name).lower()
        alias = table.alias or str(table.name)
        table.replace(_scoped_subquery(view, alias, scope))
    return tree


def _is_scope_wrapper(select_node: exp.Expression | None, table: exp.Table, scope: RowScope) -> bool:
    if not isinstance(select_node, exp.Select) or not isinstance(select_node.parent, exp.Subquery):
        return False
    from_ = select_node.args.get("from") or select_node.args.get("from_")
    if from_ is None or from_.this is not table:
        return False
    if select_node.args.get("joins") or select_node.args.get("group") or select_node.args.get("limit"):
        return False
    if len(select_node.expressions) != 1 or not isinstance(select_node.expressions[0], exp.Star):
        return False
    where = select_node.args.get("where")
    return where is not None and where.this == _scope_condition(scope)


def verify_row_scope(tree: exp.Expression, scope: RowScope) -> None:
    """确认每个带客户维度的视图引用都包在本次的过滤子查询里，否则抛 SqlRejectedError。"""
    if scope.all_customers:
        return
    for table in tree.find_all(exp.Table):
        if str(table.name).lower() not in CUSTOMER_SCOPED_VIEWS:
            continue
        from_ = table.parent
        if not isinstance(from_, exp.From) or not _is_scope_wrapper(from_.parent, table, scope):
            raise SqlRejectedError(f"视图 {table.name} 没有按行范围过滤")
