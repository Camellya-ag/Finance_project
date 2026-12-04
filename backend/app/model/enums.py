"""代码里的英文枚举与库内中文取值的映射（表设计一"枚举"）。"""

from __future__ import annotations

from enum import StrEnum


class UserType(StrEnum):
    CUSTOMER = "CUSTOMER"
    EMPLOYEE = "EMPLOYEE"


class RoleCode(StrEnum):
    """5 个内置角色编码（表设计 3.11），code 与 name 固定。"""

    CUSTOMER = "customer"
    ADVISOR = "advisor"
    MANAGER = "manager"
    RISK_OFFICER = "risk_officer"
    ADMIN = "admin"


BUILTIN_ROLE_NAMES: dict[RoleCode, str] = {
    RoleCode.CUSTOMER: "客户",
    RoleCode.ADVISOR: "理财顾问",
    RoleCode.MANAGER: "客户经理",
    RoleCode.RISK_OFFICER: "风控专员",
    RoleCode.ADMIN: "管理员",
}

# sys_user.employee_role（岗位）↔ 内置员工角色。员工角色的 name 与岗位取值相同
EMPLOYEE_ROLE_TO_CODE: dict[str, RoleCode] = {
    "理财顾问": RoleCode.ADVISOR,
    "客户经理": RoleCode.MANAGER,
    "风控专员": RoleCode.RISK_OFFICER,
    "管理员": RoleCode.ADMIN,
}
EMPLOYEE_ROLE_CODES: frozenset[RoleCode] = frozenset(EMPLOYEE_ROLE_TO_CODE.values())

USER_STATUS_ACTIVE = "正常"
ROLE_STATUS_ENABLED = "启用"
ROLE_STATUS_DISABLED = "停用"
