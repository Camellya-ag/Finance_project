"""代码里的英文枚举与库内中文取值的映射（表设计一"枚举"）。"""

from __future__ import annotations

from enum import StrEnum


class UserType(StrEnum):
    CUSTOMER = "CUSTOMER"
    EMPLOYEE = "EMPLOYEE"


class RoleCode(StrEnum):
    """6 个内置角色编码（表设计 3.11，OQ-38 增加内部员工），code 与 name 固定。"""

    CUSTOMER = "customer"
    ADVISOR = "advisor"
    MANAGER = "manager"
    RISK_OFFICER = "risk_officer"
    ADMIN = "admin"
    ANALYST = "analyst"  # 内部员工（经营分析，OQ-38）：只能查汇总统计


BUILTIN_ROLE_NAMES: dict[RoleCode, str] = {
    RoleCode.CUSTOMER: "客户",
    RoleCode.ADVISOR: "理财顾问",
    RoleCode.MANAGER: "客户经理",
    RoleCode.RISK_OFFICER: "风控专员",
    RoleCode.ADMIN: "管理员",
    RoleCode.ANALYST: "内部员工",
}

# sys_user.employee_role（岗位）↔ 内置员工角色。员工角色的 name 与岗位取值相同
EMPLOYEE_ROLE_TO_CODE: dict[str, RoleCode] = {
    "理财顾问": RoleCode.ADVISOR,
    "客户经理": RoleCode.MANAGER,
    "风控专员": RoleCode.RISK_OFFICER,
    "管理员": RoleCode.ADMIN,
    "内部员工": RoleCode.ANALYST,
}
EMPLOYEE_ROLE_CODES: frozenset[RoleCode] = frozenset(EMPLOYEE_ROLE_TO_CODE.values())

# 预警级别：代码与接口用 blue/yellow/red，库内 fin_risk_alert.alert_level 存需求原文的"低/中/高"（表设计 3.7）。
# 这份对应只在这里定义一次（架构 4.5）。
ALERT_LEVEL_TO_DB: dict[str, str] = {"blue": "低", "yellow": "中", "red": "高"}
DB_TO_ALERT_LEVEL: dict[str, str] = {v: k for k, v in ALERT_LEVEL_TO_DB.items()}

USER_STATUS_ACTIVE = "正常"
ROLE_STATUS_ENABLED = "启用"
ROLE_STATUS_DISABLED = "停用"

# ---- 风险等级（OQ-11：库内同时存名称和代码，比较只用代码）----
CUSTOMER_RISK_CODES: tuple[str, ...] = ("C1", "C2", "C3", "C4", "C5")
CUSTOMER_RISK_NAMES: dict[str, str] = {
    "C1": "保守型",
    "C2": "稳健型",
    "C3": "平衡型",
    "C4": "进取型",
    "C5": "激进型",
}
PRODUCT_RISK_CODES: tuple[str, ...] = ("R1", "R2", "R3", "R4", "R5")


def risk_rank(code: str) -> int:
    """C1–C5、R1–R5 的数字档位 1–5。比较等级一律用它，不比较字符串。"""
    if len(code) != 2 or code[0] not in "CR" or code[1] not in "12345":
        raise ValueError(f"不是合法的风险等级代码: {code!r}")
    return int(code[1])


def more_conservative(a: str, b: str) -> str:
    """两个客户等级里更保守的一个（OQ-25：正式等级取问卷与研判中更保守的）。"""
    return a if risk_rank(a) <= risk_rank(b) else b


# ---- 风评问卷分档（OQ-02，需求 Phase 2）：0–20 C1，21–40 C2，41–60 C3，61–80 C4，81–100 C5 ----
QUESTIONNAIRE_BANDS: tuple[tuple[int, int, str], ...] = (
    (0, 20, "C1"),
    (21, 40, "C2"),
    (41, 60, "C3"),
    (61, 80, "C4"),
    (81, 100, "C5"),
)


def questionnaire_level(score: int) -> str:
    for low, high, code in QUESTIONNAIRE_BANDS:
        if low <= score <= high:
            return code
    raise ValueError(f"问卷总分超出 0–100: {score}")
