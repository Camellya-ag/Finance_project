"""工单状态机与流转记录（API 接口设计 2.9，表设计 3.8，FR-606）。D6 主会话定义，两边共用：

- 工单服务（workorder.py）用它判定人工流转是否合法；
- 下单服务创建业务留痕工单、由系统账号关闭时（assign → submit → approve 三步）也用它，
  保证 flow_log 的格式和迁移规则只有一份。

本模块只有纯函数，不访问数据库，不判断"谁能做"（操作人权限由工单服务按 API 2.9 校验）。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

_TZ = ZoneInfo("Asia/Shanghai")

Action = Literal["assign", "submit", "request_info", "approve", "reject", "send_back", "resubmit"]

# 工单类型（ck_wo_type）
BUSINESS_TRACE_TYPES = frozenset({"产品申购", "产品赎回", "资金转账", "信息变更"})  # 系统生成、系统关闭
MANUAL_CREATE_TYPES = frozenset({"投诉建议", "风评重做"})  # 员工手工创建
ALERT_TYPE = "可疑交易上报"  # 风控监测生成，必须关联预警
ALL_TYPES = BUSINESS_TRACE_TYPES | MANUAL_CREATE_TYPES | {ALERT_TYPE}


@dataclass(frozen=True)
class Transition:
    from_status: str
    to_status: str
    node: str | None  # 迁移后的 current_node；None 表示不变


# 7 条合法迁移（需求 §3 状态图）。其余组合一律非法，返回 400、状态不变。
TRANSITIONS: dict[str, Transition] = {
    "assign": Transition("待处理", "处理中", "初审"),
    "submit": Transition("处理中", "待审核", "复核"),
    "request_info": Transition("处理中", "处理中", None),
    "approve": Transition("待审核", "已完成", "完成"),
    "reject": Transition("待审核", "已驳回", None),
    "send_back": Transition("待审核", "处理中", "初审"),
    "resubmit": Transition("已驳回", "待处理", "初审"),
}

# 系统账号关闭业务留痕工单时依次走的三步（表设计 3.8）
SYSTEM_CLOSE_ACTIONS: tuple[Action, ...] = ("assign", "submit", "approve")


class IllegalTransition(ValueError):
    """非法迁移。调用方转成 400，状态不变。"""


def next_state(current_status: str, current_node: str, action: str) -> tuple[str, str]:
    """返回 (新状态, 新节点)。action 不认识或当前状态不匹配时抛 IllegalTransition。"""
    t = TRANSITIONS.get(action)
    if t is None:
        raise IllegalTransition(f"未知的工单操作：{action}")
    if current_status != t.from_status:
        raise IllegalTransition(f"工单状态为{current_status}，不能执行 {action}")
    return t.to_status, (t.node if t.node is not None else current_node)


def new_work_order_no(now: datetime | None = None) -> str:
    """工单编号：WO + 年月日时分秒 + 6 位随机十六进制，如 WO20261204143500a1b2c3（库内唯一索引兜底）。"""
    return f"WO{(now or datetime.now(_TZ)):%Y%m%d%H%M%S}{secrets.token_hex(3)}"


def flow_entry(from_status: str | None, to_status: str, by_user_id: int, action: str, note: str | None = None,
               at: datetime | None = None) -> dict[str, Any]:
    """flow_log 的一条记录，格式与 01_schema.sql 列注释一致：{"from","to","by","at","note"}，另加 action。

    新建工单的第一条记录 from 为 None、action 为 "create"。
    """
    return {
        "from": from_status,
        "to": to_status,
        "by": by_user_id,
        "at": (at or datetime.now(_TZ)).isoformat(timespec="seconds"),
        "action": action,
        "note": note,
    }
