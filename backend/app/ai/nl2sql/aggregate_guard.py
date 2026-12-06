"""聚合查询校验：内部员工（经营分析）只能查汇总统计（OQ-38，G17"优先聚合"）。

    enforce_aggregate(tree) -> exp.Query   # 校验通过后注入人数门槛，返回新 AST；不通过抛 AggregateRejectedError
    verify_aggregate(tree) -> None         # 复检：同样的校验，并确认每个最外层 SELECT 都带人数门槛

只对 catalog.AGGREGATE_ONLY_ROLES 里的角色生效，在 sql_guard（check_sql）之后执行，输入是 check_sql 返回的 AST。
整条 SQL 没有引用任何客户维度视图（catalog.CUSTOMER_SCOPED_VIEWS，例如只查 v_product）时直接放行，
不要求聚合：产品数据里没有客户信息，OQ-38 限制的是客户明细。下面的规则只对引用了客户维度视图的 SQL 生效。

一、标识列（SENSITIVE_COLUMNS，按列名小写比较，集中定义在本文件）：
   客户编号、客户姓名、证件、手机号、银行卡、账号、流水号、各类记录编号等。另外两种情况也按标识列处理：
   - 子查询里把标识列起了别名（SELECT customer_id AS x），x 也算标识列；
   - UNION 里任何一支在第 i 列放了标识列，整个 UNION 第 i 列的输出名也算标识列。
   派生表写列名清单（AS t(a, b)）会绕开按名字的追踪，直接拒绝；UNION 的任何一支写 SELECT * 也拒绝。

二、标识列（以及输出标识列的标量子查询）在整条 SQL 的任何位置，只能出现在下面这些地方，别处一律拒绝：
   - 作为 SELECT 的输出列（裸列，或者起别名；标量子查询必须起别名）——子查询里可以有明细，最外层另有第三条约束；
   - GROUP BY、ORDER BY 的一项（裸列）；
   - COUNT(col)、COUNT(DISTINCT col, ...) 的参数；
   - 两边都是裸列的等值条件（JOIN ON h.customer_id = c.customer_id）；
   - col IN (子查询)，以及 裸列 IN (输出标识列的子查询)；
   - col IS NULL / IS NOT NULL。
   所以 WHERE customer_id = 5、customer_name LIKE '张%'、SUBSTR(customer_name, 1, 1)、CASE WHEN customer_id = 5、
   MAX(customer_name)、SUM(customer_id)、CAST(customer_id AS CHAR) 都被拒绝：
   不能按某个客户筛选，也不能把标识值换个形式带出去。

三、最外层 SELECT（UNION 的每一支都算最外层）：
   - 不允许 SELECT * 或 t.*；
   - 每一列要么是聚合表达式：COUNT、SUM、AVG、MIN、MAX，以及由它们、数字常量、只含聚合的标量子查询
     组成的四则运算或 ROUND；要么是常量；要么是 GROUP BY 里的分组列（表达式相同，或 GROUP BY 写别名、序号）；
   - 聚合参数里不能有标识列，只有 COUNT 可以直接数标识列（COUNT(DISTINCT customer_id)）；
   - GROUP BY 不能含标识列；没有 GROUP BY 时至少要有一列聚合；
   - 不允许窗口函数、GROUP_CONCAT、ANY_VALUE 等其他函数作输出列（它们都不在聚合白名单里，又不是分组列）。

四、客户来源与人数门槛。门槛数的是客户人数，不是行数：一位客户有 3 条持仓，JOIN 后就能凑满 3 行，
   再按年龄、职业筛选就能拿到个人的合计或平均。规则：
   - 每个 SELECT（任何层级）的 FROM、JOIN 里的客户来源：直接引用的客户维度视图，或者引用了它们的派生表。
     派生表必须原样输出 customer_id 一列（裸列 customer_id，或单一客户视图上的 SELECT *），否则拒绝；
     UNION 作派生表且引用了客户视图，也拒绝。
   - 同一个 SELECT 里有多个客户来源时，它们必须由 ON 或 WHERE 顶层 AND 里的 a.customer_id = b.customer_id
     连成一体（同一位客户），否则拒绝：CROSS JOIN 另一份客户数据会让门槛数的人和被聚合的人不是同一批。
   - 门槛注入在每个最外层 SELECT 和每个引用了客户视图的聚合标量子查询（如占比的分母）的 HAVING 里：
     有客户来源时是 COUNT(DISTINCT <来源别名>.customer_id) >= 3，来源按 v_customer、v_holdings、v_transaction、
     派生表的顺序取第一个（已连成一体，取哪个都是同一批客户）；没有客户来源（只查产品的那一支）是 COUNT(*) >= 3。
     原有 HAVING 用 AND 连接，带括号；不分组的聚合也注入（MySQL 把整张结果当一组）。
     LEFT JOIN 一侧为空时 COUNT(DISTINCT) 忽略 NULL，结果只会更严（失败即关闭）。
   - 引用了客户视图的其他子查询只允许 标识列 IN (SELECT 标识列 ...)（只是在筛客户集合，筛完仍受外层门槛约束）；
     EXISTS、非聚合的标量子查询一律拒绝，它们能对单个客户做"是/否"判定。
   选注入而不是拒绝：组里有几位客户执行前不知道，只能交给数据库在 HAVING 里过滤。
"""

from __future__ import annotations

from collections.abc import Iterator

from sqlglot import exp

from app.ai.nl2sql.catalog import CUSTOMER_SCOPED_VIEWS, SCOPE_COLUMN
from app.ai.nl2sql.guard import DIALECT, SqlRejectedError

MIN_GROUP_SIZE = 3
# 选门槛用哪个客户来源：越靠前越优先；派生表排在这些视图之后
KEY_VIEW_PRIORITY: tuple[str, ...] = ("v_customer", "v_holdings", "v_transaction")

# 标识列：能定位到单个客户或单条记录的列（按列名小写比较）
SENSITIVE_COLUMNS: frozenset[str] = frozenset(
    {
        # 客户本人
        "customer_id",
        "customer_name",
        "real_name",
        "username",
        "id_card",
        "id_card_no",
        "id_number",
        "phone",
        "mobile",
        "phone_number",
        "email",
        "address",
        "bank_card",
        "bank_card_no",
        "card_no",
        "account_no",
        # 单条记录的编号与流水号
        "transaction_id",
        "transaction_no",
        "holding_id",
        "assessment_id",
        "alert_id",
        "alert_no",
        "work_order_id",
        "work_order_no",
    }
)

_AGG_FUNCS: tuple[type[exp.Expression], ...] = (exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)
_ARITHMETIC: tuple[type[exp.Expression], ...] = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.IntDiv, exp.Mod)


class AggregateRejectedError(SqlRejectedError):
    """聚合校验拒绝。是 SqlRejectedError 的子类：调用方照旧按 guard 拒绝处理，可以据此换成内部员工的提示语。"""


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------
def _unparen(node: exp.Expression) -> exp.Expression:
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _unalias(node: exp.Expression) -> exp.Expression:
    return _unparen(node.this if isinstance(node, exp.Alias) else node)


def _branches(query: exp.Expression) -> Iterator[exp.Expression]:
    """UNION 拆成各支（从左到右）；不是 UNION 就是它本身。"""
    if isinstance(query, exp.Union):
        yield from _branches(query.left)
        yield from _branches(query.right)
    else:
        yield query


def _is_star(node: exp.Expression) -> bool:
    return isinstance(node, exp.Star) or (isinstance(node, exp.Column) and isinstance(node.this, exp.Star))


def _is_sensitive_column(node: exp.Expression, names: set[str]) -> bool:
    return isinstance(node, exp.Column) and not isinstance(node.this, exp.Star) and node.name.lower() in names


def _projection_sensitive(proj: exp.Expression, names: set[str]) -> bool:
    """一个输出列是否可能带标识值：标识列、* / t.*、或者输出标识值的标量子查询。"""
    inner = _unalias(proj)
    if _is_star(inner) or _is_sensitive_column(inner, names):
        return True
    return isinstance(inner, exp.Subquery) and _outputs_sensitive(inner.this, names)


def _outputs_sensitive(query: exp.Expression, names: set[str]) -> bool:
    """子查询的输出里是否可能带标识值（UNION 看每一支）。"""
    for branch in _branches(query):
        if not isinstance(branch, exp.Select):
            return True  # 认不出的结构按带标识处理（失败即关闭）
        if any(_projection_sensitive(p, names) for p in branch.expressions):
            return True
    return False


def _is_value_subquery(node: exp.Subquery) -> bool:
    """标量子查询或 IN 的子查询；FROM、JOIN 里的派生表不算（它的输出按列名追踪）。"""
    return not (isinstance(node.parent, exp.From | exp.Join) and node.arg_key == "this")


def _contains_sensitive(node: exp.Expression, names: set[str]) -> bool:
    return any(_is_sensitive_column(c, names) for c in node.find_all(exp.Column))


# ---------------------------------------------------------------------------
# 一、标识列名单（含别名、UNION 列位置的传递）
# ---------------------------------------------------------------------------
def _sensitive_names(tree: exp.Expression) -> set[str]:
    for alias in tree.find_all(exp.TableAlias):
        if alias.args.get("columns"):
            raise AggregateRejectedError("派生表不允许写列名清单")
    names = set(SENSITIVE_COLUMNS)
    while True:
        before = len(names)
        for alias in tree.find_all(exp.Alias):
            if _projection_sensitive(alias, names):
                names.add(alias.alias.lower())
        for union in tree.find_all(exp.Union):
            branches = list(_branches(union))
            if not all(isinstance(b, exp.Select) for b in branches):
                raise AggregateRejectedError("UNION 的分支结构无法识别")
            if any(_is_star(_unalias(p)) for b in branches for p in b.expressions):
                raise AggregateRejectedError("UNION 的分支不允许 SELECT *")
            first = branches[0].expressions
            for i, head in enumerate(first):
                if not any(_projection_sensitive(b.expressions[i], names) for b in branches if i < len(b.expressions)):
                    continue
                if not (isinstance(head, exp.Alias) or isinstance(_unparen(head), exp.Column)):
                    raise AggregateRejectedError("UNION 里带标识列的那一列在第一支必须是列名或别名")
                names.add(head.alias_or_name.lower())
        if len(names) == before:
            return names


# ---------------------------------------------------------------------------
# 二、标识值只能出现在允许的位置
# ---------------------------------------------------------------------------
def _allowed_position(value: exp.Expression) -> bool:
    is_col = isinstance(value, exp.Column)
    node = value
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    parent, key = node.parent, node.arg_key

    if isinstance(parent, exp.Select) and key == "expressions":
        return is_col  # 标量子查询作输出列必须起别名，否则输出名是表达式原文，追踪不到
    if isinstance(parent, exp.Alias):
        return isinstance(parent.parent, exp.Select) and parent.arg_key == "expressions"
    if not is_col:
        if isinstance(parent, exp.In) and key == "query":
            return isinstance(_unparen(parent.this), exp.Column)
        return False
    if isinstance(parent, exp.Group):
        return key == "expressions"
    if isinstance(parent, exp.Ordered | exp.Count):
        return key == "this"
    if isinstance(parent, exp.Distinct):
        return key == "expressions" and isinstance(parent.parent, exp.Count)
    if isinstance(parent, exp.EQ):
        return isinstance(_unparen(parent.this), exp.Column) and isinstance(_unparen(parent.expression), exp.Column)
    if isinstance(parent, exp.In):
        return key == "this" and parent.args.get("query") is not None and not parent.expressions
    if isinstance(parent, exp.Is):
        return key == "this" and isinstance(parent.expression, exp.Null)
    return False


def _check_positions(tree: exp.Expression, names: set[str]) -> None:
    for col in tree.find_all(exp.Column):
        if _is_sensitive_column(col, names) and not _allowed_position(col):
            raise AggregateRejectedError(f"标识列 {col.name} 出现在不允许的位置")
    for sub in tree.find_all(exp.Subquery):
        if _is_value_subquery(sub) and _outputs_sensitive(sub.this, names) and not _allowed_position(sub):
            raise AggregateRejectedError("输出标识列的子查询出现在不允许的位置")


# ---------------------------------------------------------------------------
# 三、最外层 SELECT 只能输出聚合与分组列
# ---------------------------------------------------------------------------
def _check_agg_args(func: exp.Expression, names: set[str]) -> None:
    arg = _unparen(func.this) if func.this is not None else None
    if isinstance(func, exp.Count):
        if arg is None or isinstance(arg, exp.Star | exp.Column):
            return
        if isinstance(arg, exp.Distinct) and all(isinstance(_unparen(e), exp.Column) for e in arg.expressions):
            return
    if _contains_sensitive(func, names):
        raise AggregateRejectedError(f"{func.key.upper()} 的参数里不能有标识列")


def _scalar_aggregate(query: exp.Expression, names: set[str]) -> bool:
    """只含一列聚合、不分组的标量子查询（如占比的分母）。"""
    if not isinstance(query, exp.Select) or query.args.get("group") or len(query.expressions) != 1:
        return False
    return _kind(_unalias(query.expressions[0]), names) == "agg"


def _kind(node: exp.Expression, names: set[str]) -> str | None:
    """'agg' 聚合表达式；'const' 常量；None 两者都不是。"""
    node = _unparen(node)
    if isinstance(node, exp.Neg):
        return _kind(node.this, names)
    if isinstance(node, exp.Literal | exp.Null | exp.Boolean):
        return "const"
    if isinstance(node, _AGG_FUNCS):
        _check_agg_args(node, names)
        return "agg"
    if isinstance(node, _ARITHMETIC):
        kinds = (_kind(node.this, names), _kind(node.expression, names))
        if None in kinds:
            return None
        return "agg" if "agg" in kinds else "const"
    if isinstance(node, exp.Round):
        decimals = node.args.get("decimals")
        if decimals is not None and not isinstance(_unparen(decimals), exp.Literal):
            return None
        return _kind(node.this, names)
    if isinstance(node, exp.Subquery):
        return "agg" if _scalar_aggregate(node.this, names) else None
    return None


def _group_keys(select: exp.Select, group: exp.Group, names: set[str]) -> list[exp.Expression]:
    """GROUP BY 的各项，连同它通过序号或别名指向的输出列表达式。"""
    if _contains_sensitive(group, names):
        raise AggregateRejectedError("不允许按标识列分组")
    if any(True for _ in group.find_all(exp.Subquery, exp.Select)):
        raise AggregateRejectedError("GROUP BY 里不允许子查询")
    projections = select.expressions
    by_alias = {p.alias.lower(): _unalias(p) for p in projections if isinstance(p, exp.Alias)}
    keys: list[exp.Expression] = []
    for item in group.expressions:
        item = _unparen(item)
        keys.append(item)
        if isinstance(item, exp.Literal) and not item.is_string and str(item.this).isdigit():
            n = int(str(item.this))
            if not 1 <= n <= len(projections):
                raise AggregateRejectedError("GROUP BY 序号超出范围")
            keys.append(_unalias(projections[n - 1]))
        elif isinstance(item, exp.Column) and not item.table and item.name.lower() in by_alias:
            keys.append(by_alias[item.name.lower()])
    for key in keys:
        if _contains_sensitive(key, names):
            raise AggregateRejectedError("不允许按标识列分组")
    return keys


def _check_outer_select(select: exp.Expression, names: set[str]) -> exp.Select:
    if not isinstance(select, exp.Select):
        raise AggregateRejectedError("最外层只能是 SELECT")
    group = select.args.get("group")
    keys = _group_keys(select, group, names) if group is not None else []
    has_agg = False
    for proj in select.expressions:
        inner = _unalias(proj)
        if _is_star(inner):
            raise AggregateRejectedError("不允许 SELECT *")
        kind = _kind(inner, names)
        if kind == "agg":
            has_agg = True
            continue
        if kind == "const":
            continue
        if _contains_sensitive(inner, names):
            raise AggregateRejectedError("最外层不能输出标识列")
        if any(True for _ in inner.find_all(exp.AggFunc, exp.Window, exp.Subquery, exp.Select)):
            raise AggregateRejectedError("最外层的输出列不是允许的聚合表达式")
        if not any(inner == key for key in keys):
            raise AggregateRejectedError("最外层的非聚合列必须是分组列")
    if group is None and not has_agg:
        raise AggregateRejectedError("最外层必须是聚合查询")
    return select


# ---------------------------------------------------------------------------
# 四、客户来源与人数门槛
# ---------------------------------------------------------------------------
def references_customer_views(node: exp.Expression) -> bool:
    return any(str(t.name).lower() in CUSTOMER_SCOPED_VIEWS for t in node.find_all(exp.Table))


def _conjuncts(cond: exp.Expression | None) -> list[exp.Expression]:
    if cond is None:
        return []
    cond = _unparen(cond)
    return [_unparen(c) for c in cond.flatten()] if isinstance(cond, exp.And) else [cond]


def _derived_outputs_customer_id(sub: exp.Subquery) -> bool:
    """派生表是否原样输出 customer_id：裸列 customer_id（不改名），或者单一客户视图上的 SELECT *。"""
    query = sub.this
    if not isinstance(query, exp.Select):
        return False
    for proj in query.expressions:
        inner = _unalias(proj)
        if isinstance(inner, exp.Column) and inner.name.lower() == SCOPE_COLUMN:
            if proj.alias_or_name.lower() == SCOPE_COLUMN:
                return True
        elif _is_star(inner):
            from_ = query.args.get("from_") or query.args.get("from")
            source = from_.this if from_ is not None else None
            if (
                not query.args.get("joins")
                and isinstance(source, exp.Table)
                and str(source.name).lower() in CUSTOMER_SCOPED_VIEWS
            ):
                return True
    return False


def _check_linked(select: exp.Select, aliases: list[str]) -> None:
    """多个客户来源必须由 a.customer_id = b.customer_id（ON 或 WHERE 的顶层 AND）连成一体。"""
    parent = {a: a for a in aliases}

    def find(a: str) -> str:
        while parent[a] != a:
            a = parent[a]
        return a

    where = select.args.get("where")
    conds = [where.this if where is not None else None] + [j.args.get("on") for j in select.args.get("joins") or []]
    for cond in conds:
        for c in _conjuncts(cond):
            if not isinstance(c, exp.EQ):
                continue
            left, right = _unparen(c.this), _unparen(c.expression)
            if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
                continue
            if left.name.lower() != SCOPE_COLUMN or right.name.lower() != SCOPE_COLUMN:
                continue
            a, b = left.table.lower(), right.table.lower()
            if a in parent and b in parent:
                parent[find(a)] = find(b)
    if len({find(a) for a in aliases}) > 1:
        raise AggregateRejectedError("多个客户相关的视图必须按 customer_id 等值连接")


def _customer_key(select: exp.Select) -> exp.Column | None:
    """该 SELECT 的门槛列 <来源别名>.customer_id；没有客户来源返回 None。顺带校验派生表与连接规则。"""
    from_ = select.args.get("from_") or select.args.get("from")
    sources = ([from_.this] if from_ is not None else []) + [j.this for j in select.args.get("joins") or []]
    found: list[tuple[int, str]] = []  # (优先级, 别名)
    for src in sources:
        if isinstance(src, exp.Table):
            view = str(src.name).lower()
            if view in CUSTOMER_SCOPED_VIEWS:
                rank = KEY_VIEW_PRIORITY.index(view) if view in KEY_VIEW_PRIORITY else len(KEY_VIEW_PRIORITY)
                found.append((rank, src.alias_or_name))
        elif isinstance(src, exp.Subquery) and references_customer_views(src):
            if not src.alias or not _derived_outputs_customer_id(src):
                raise AggregateRejectedError("引用客户相关视图的派生表必须有别名并原样输出 customer_id")
            found.append((len(KEY_VIEW_PRIORITY) + 1, src.alias))
    if not found:
        return None
    if len(found) > 1:
        _check_linked(select, [alias.lower() for _, alias in found])
    alias = min(found, key=lambda item: item[0])[1]  # min 取同优先级里的第一个
    return exp.Column(this=exp.to_identifier(SCOPE_COLUMN), table=exp.to_identifier(alias))


def _scalar_targets(tree: exp.Expression, names: set[str]) -> list[exp.Select]:
    """引用了客户视图的子查询：IN (SELECT 标识列) 放行；聚合标量子查询返回出去加门槛；其他拒绝。"""
    if any(references_customer_views(e) for e in tree.find_all(exp.Exists)):
        raise AggregateRejectedError("引用客户相关视图时不允许 EXISTS，请用 customer_id IN (子查询)")
    targets: list[exp.Select] = []
    for sub in tree.find_all(exp.Subquery):
        if not _is_value_subquery(sub) or not references_customer_views(sub):
            continue
        query = sub.this
        if isinstance(sub.parent, exp.In) and sub.arg_key == "query":
            ok = (
                isinstance(query, exp.Select)
                and len(query.expressions) == 1
                and _is_sensitive_column(_unalias(query.expressions[0]), names)
                and _is_sensitive_column(_unparen(sub.parent.this), names)
            )
            if not ok:
                raise AggregateRejectedError("引用客户相关视图的 IN 子查询只能是 标识列 IN (SELECT 标识列 ...)")
        elif _scalar_aggregate(query, names):
            targets.append(query)
        else:
            raise AggregateRejectedError("引用客户相关视图的标量子查询只能是聚合")
    return targets


def _threshold(key: exp.Column | None) -> exp.Expression:
    counted = exp.Star() if key is None else exp.Distinct(expressions=[key.copy()])
    return exp.GTE(this=exp.Count(this=counted), expression=exp.Literal.number(MIN_GROUP_SIZE))


def _targets(tree: exp.Expression) -> list[tuple[exp.Select, exp.Expression]]:
    """要加门槛的 SELECT 与各自的门槛条件。整条 SQL 不涉及客户视图时为空（只查产品，放行）。"""
    if not references_customer_views(tree):
        return []
    names = _sensitive_names(tree)
    _check_positions(tree, names)
    scalars = _scalar_targets(tree, names)
    for select in tree.find_all(exp.Select):
        _customer_key(select)  # 每一层都要满足派生表与连接规则
    outer = [_check_outer_select(branch, names) for branch in _branches(tree)]
    return [(select, _threshold(_customer_key(select))) for select in [*outer, *scalars]]


def _has_threshold(select: exp.Select, threshold: exp.Expression) -> bool:
    having = select.args.get("having")
    expected = threshold.sql(dialect=DIALECT)
    return having is not None and any(c.sql(dialect=DIALECT) == expected for c in _conjuncts(having.this))


def enforce_aggregate(tree: exp.Query) -> exp.Query:
    """校验通过后返回注入了人数门槛的新 AST，不改入参。"""
    tree = tree.copy()
    for select, threshold in _targets(tree):
        having = select.args.get("having")
        cond = threshold if having is None else exp.and_(having.this, threshold)
        select.set("having", exp.Having(this=cond))
    return tree


def verify_aggregate(tree: exp.Expression) -> None:
    """复检：最终 SQL 重新解析后仍满足聚合规则，且每个要加门槛的 SELECT 的 HAVING 顶层 AND 里都有对应门槛。"""
    for select, threshold in _targets(tree):
        if not _has_threshold(select, threshold):
            raise AggregateRejectedError("最终 SQL 缺少人数门槛")
