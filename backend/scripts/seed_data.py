"""种子数据（表设计第十节，D1 部分）：员工、5 个内置角色、权限码与初始授权、用户角色绑定、7 位样例客户与画像。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/seed_data.py

- 用应用账号 app_rw 连接（只需 SELECT / INSERT / UPDATE，以及两张 RBAC 关联表的 DELETE）。
- 幂等：按唯一键（username、role.code、permission.code、customer_id）比对后只写有变化的列；
  第二次运行不改任何行。口令哈希只有在现有哈希验不过 Test@1234 时才重算。
- 恢复语义：内置角色的授权、种子用户的角色绑定恢复成本文件与 permissions.yaml 的初始状态
  （演示前改过授权时用它恢复，API 2.13）。多出来的关联行会被删除。
- 全部是合成数据：证件号校验位正确、手机号格式正确，但都是虚构的。
- 产品、流水、持仓、风评答卷在用到的那天补齐（开发计划 D1 步骤 6）。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core.config import BACKEND_ROOT  # noqa: E402
from app.core.security.security import hash_password, verify_password  # noqa: E402
from app.model.entities import (  # noqa: E402
    FinCustomerProfile,
    SysPermission,
    SysRole,
    SysRolePermission,
    SysUser,
    SysUserRole,
)
from app.model.enums import EMPLOYEE_ROLE_TO_CODE, RoleCode  # noqa: E402

PERMISSIONS_YAML = BACKEND_ROOT / "app" / "config_data" / "permissions.yaml"
SEED_PASSWORD = "Test@1234"


# ---------------------------------------------------------------------------
# 合成身份数据
# ---------------------------------------------------------------------------
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"


def fake_id_card(region: str, birth: date, seq: int, male: bool) -> str:
    """生成校验位正确的 18 位身份证号（虚构）。顺序码奇数为男、偶数为女。"""
    seq3 = seq * 2 + (1 if male else 0)
    body = f"{region}{birth:%Y%m%d}{seq3 % 1000:03d}"
    total = sum(int(d) * w for d, w in zip(body, _ID_WEIGHTS, strict=True))
    return body + _ID_CHECK[total % 11]


EMPLOYEES: list[dict[str, Any]] = [
    {"username": "advisor_li", "real_name": "李明哲", "employee_role": "理财顾问"},
    {"username": "advisor_zhou", "real_name": "周雨桐", "employee_role": "理财顾问"},
    {"username": "manager_sun", "real_name": "孙浩然", "employee_role": "客户经理"},
    {"username": "manager_wu", "real_name": "吴静怡", "employee_role": "客户经理"},
    {"username": "risk_qian", "real_name": "钱志远", "employee_role": "风控专员"},
    {"username": "admin", "real_name": "何建平", "employee_role": "管理员"},
    # 系统账号：系统自动生成工单的提交人；状态禁用，不能登录（表设计 3.1）
    {"username": "system", "real_name": "系统账号", "employee_role": "管理员", "status": "禁用"},
]

_LEVELS = {"C1": "保守型", "C2": "稳健型", "C3": "平衡型", "C4": "进取型", "C5": "激进型"}


def _customer(
    username, real_name, gender, birth, level, seq, phone, card, open_date, advisor, manager, code, score, **profile
):
    male = gender == "男"
    return {
        "user": {
            "username": username,
            "real_name": real_name,
            "gender": gender,
            "birth_date": birth,
            "customer_level": level,
            "id_card": fake_id_card("110105" if seq < 5 else "310104", birth, seq, male),
            "phone": phone,
            "bank_card": card,
            "open_date": open_date,
        },
        "advisor": advisor,
        "manager": manager,
        "profile": {
            "risk_level": _LEVELS[code],
            "risk_level_code": code,
            # 问卷分落在需求分档内（OQ-02、OQ-24）；风评答卷 D3 补齐
            "risk_score": score,
            "assessment_valid_until": date(2027, 9, 30),
            **profile,
        },
    }


# 7 位样例客户（表设计第十节；等级按 OQ-24）。两个数据集各有一位王建国、陈秀兰，手机尾号不同（FR-507）
CUSTOMERS: list[dict[str, Any]] = [
    # 年龄、职业、收入、资产、投资经验、开户时间取自 input/用户研判规则/用户信息数据示例.md（前 5 位）
    # 和 input/用户测试数据/客户A、客户B（后 2 位）。源文件只写到月份的出生日期、开户日期取当月某日；
    # 资产取源文件的"资产规模"，客户 A 取 AUM 3000 万、客户 B 取金融资产 120 万（需求分析 DR-03）。
    # 服务等级：源文件写"VIP""钻石VIP"的取钻石，其余为普通；本期不由系统计算（OQ-18）。
    _customer(
        "zhangxiaoming", "张晓明", "男", date(1999, 3, 15), "普通", 1, "13811020321", "6222020000000013245",
        date(2022, 5, 16), "advisor_li", "manager_sun", "C2", 35,
        judge_score=63, judge_level_code="C4", need_manual_review=1,
        investment_experience="1-3年", occupation="互联网公司产品经理", annual_income_range="10-20万",
        annual_income=Decimal("150000.00"), total_assets=Decimal("120000.00"),
    ),
    _customer(
        "wangjianguo", "王建国", "男", date(1979, 8, 15), "钻石", 2, "13910021234", "6222020000000027781",
        date(2008, 3, 10), "advisor_li", "manager_wu", "C4", 72,
        professional_investor="认定中",
        investment_experience="10年以上", occupation="民营企业主", annual_income_range="200万以上",
        annual_income=Decimal("2000000.00"), total_assets=Decimal("30000000.00"),
    ),
    _customer(
        "chenxiulan", "陈秀兰", "女", date(1964, 11, 15), "普通", 3, "13601235566", "6222020000000034410",
        date(2019, 12, 2), "advisor_zhou", "manager_sun", "C1", 15,
        investment_experience="3-5年", occupation="退休教师", annual_income_range="10万以下",
        annual_income=Decimal("96000.00"), total_assets=Decimal("1200000.00"),
    ),
    _customer(
        "liwei", "李伟", "男", date(1989, 5, 15), "普通", 4, "13512348899", "6222020000000048862",
        date(2019, 6, 3), "advisor_zhou", "manager_wu", "C3", 52,
        investment_experience="3-5年", occupation="外科副主任医师", annual_income_range="50-100万",
        annual_income=Decimal("500000.00"), total_assets=Decimal("2000000.00"),
    ),
    _customer(
        "zhaopeng", "赵鹏", "男", date(1996, 7, 15), "普通", 5, "18612347788", "6222020000000052297",
        date(2021, 4, 12), "advisor_li", "manager_sun", "C5", 88,
        investment_experience="1-3年", occupation="算法工程师", annual_income_range="20-50万",
        annual_income=Decimal("300000.00"), total_assets=Decimal("450000.00"),
    ),
    _customer(
        "customer_a", "王建国", "男", date(1979, 8, 15), "钻石", 6, "13700135678", "6222020000000066603",
        date(2008, 9, 1), "advisor_zhou", "manager_wu", "C4", 70,
        professional_investor="认定中",
        investment_experience="10年以上", occupation="民营企业主", annual_income_range="200万以上",
        annual_income=Decimal("2000000.00"), total_assets=Decimal("30000000.00"),
    ),
    _customer(
        "customer_b", "陈秀兰", "女", date(1964, 11, 22), "普通", 7, "15800132468", "6222020000000071159",
        date(2019, 12, 2), "advisor_li", "manager_wu", "C1", 18,
        investment_experience="3-5年", occupation="退休教师", annual_income_range="10-20万",
        annual_income=Decimal("138000.00"), total_assets=Decimal("1200000.00"),
    ),
]


# ---------------------------------------------------------------------------
# 通用：按唯一键比对后写入
# ---------------------------------------------------------------------------
@dataclass
class Stats:
    counts: dict[str, dict[str, int]] = field(default_factory=dict)
    affected_users: set[int] = field(default_factory=set)
    affected_roles: set[int] = field(default_factory=set)

    def bump(self, table: str, kind: str, n: int = 1) -> None:
        self.counts.setdefault(table, {"inserted": 0, "updated": 0, "deleted": 0, "unchanged": 0})
        self.counts[table][kind] += n

    @property
    def changed(self) -> bool:
        return any(c["inserted"] or c["updated"] or c["deleted"] for c in self.counts.values())


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return a is not None and b is not None and Decimal(a) == Decimal(b)
    return a == b


async def _upsert(session: AsyncSession, stats: Stats, model, key: dict[str, Any], values: dict[str, Any]):
    table = model.__tablename__
    stmt = select(model).filter_by(**key)
    row = (await session.scalars(stmt)).first()
    if row is None:
        row = model(**key, **values)
        session.add(row)
        await session.flush()
        stats.bump(table, "inserted")
        return row, True
    dirty = False
    for col, val in values.items():
        if not _same(getattr(row, col), val):
            setattr(row, col, val)
            dirty = True
    if dirty:
        await session.flush()
        stats.bump(table, "updated")
    else:
        stats.bump(table, "unchanged")
    return row, dirty


def load_permission_config(path: Path = PERMISSIONS_YAML) -> tuple[list[dict], list[dict]]:
    """读取 permissions.yaml，展开 grant 里的分组名。"""
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    groups: dict[str, list[str]] = cfg.get("groups", {})
    roles = cfg["roles"]
    role_codes = {r["code"] for r in roles}
    perms = []
    for p in cfg["permissions"]:
        grant: list[str] = []
        for g in p.get("grant", []):
            grant.extend(groups.get(g, [g]))
        unknown = set(grant) - role_codes
        if unknown:
            raise ValueError(f"{p['code']} 的 grant 里有未定义的角色: {unknown}")
        perms.append({**p, "grant": sorted(set(grant))})
    codes = [p["code"] for p in perms]
    if len(codes) != len(set(codes)):
        raise ValueError("permissions.yaml 里有重复的权限码")
    return roles, perms


# ---------------------------------------------------------------------------
# RBAC：5 个内置角色、权限码、内置角色的授权
# ---------------------------------------------------------------------------
async def seed_rbac(session: AsyncSession, stats: Stats | None = None) -> Stats:
    stats = stats or Stats()
    roles_cfg, perms_cfg = load_permission_config()
    builtin_codes = {c.value for c in RoleCode}
    if {r["code"] for r in roles_cfg} != builtin_codes:
        raise ValueError("permissions.yaml 的 roles 必须正好是 5 个内置角色")

    roles: dict[str, SysRole] = {}
    for r in roles_cfg:
        role, _ = await _upsert(
            session, stats, SysRole, {"code": r["code"]},
            {"name": r["name"], "is_builtin": 1, "status": "启用", "remark": r.get("remark")},
        )
        roles[r["code"]] = role

    perms: dict[str, SysPermission] = {}
    for p in perms_cfg:
        perm, _ = await _upsert(
            session, stats, SysPermission, {"code": p["code"]}, {"name": p["name"], "module": p["module"]}
        )
        perms[p["code"]] = perm

    for code, role in roles.items():
        wanted = {perms[p["code"]].id for p in perms_cfg if code in p["grant"]}
        current = set(
            await session.scalars(select(SysRolePermission.permission_id).where(SysRolePermission.role_id == role.id))
        )
        add, remove = wanted - current, current - wanted
        for pid in sorted(add):
            session.add(SysRolePermission(role_id=role.id, permission_id=pid))
        if remove:
            await session.execute(
                delete(SysRolePermission).where(
                    SysRolePermission.role_id == role.id, SysRolePermission.permission_id.in_(remove)
                )
            )
        await session.flush()
        stats.bump("sys_role_permission", "inserted", len(add))
        stats.bump("sys_role_permission", "deleted", len(remove))
        stats.bump("sys_role_permission", "unchanged", len(wanted & current))
        if add or remove:
            stats.affected_roles.add(role.id)
    return stats


# ---------------------------------------------------------------------------
# 用户、绑定、画像
# ---------------------------------------------------------------------------
async def _upsert_user(session: AsyncSession, stats: Stats, values: dict[str, Any]) -> SysUser:
    username = values["username"]
    existing = (await session.scalars(select(SysUser).where(SysUser.username == username))).first()
    fields = {k: v for k, v in values.items() if k != "username"}
    if existing is not None and verify_password(SEED_PASSWORD, existing.password_hash):
        fields["password_hash"] = existing.password_hash
    else:
        fields["password_hash"] = hash_password(SEED_PASSWORD)
    user, _ = await _upsert(session, stats, SysUser, {"username": username}, fields)
    return user


async def _bind_exactly(session: AsyncSession, stats: Stats, user: SysUser, role: SysRole) -> None:
    links = (await session.scalars(select(SysUserRole).where(SysUserRole.user_id == user.id))).all()
    current = {link.role_id for link in links}
    remove = current - {role.id}
    if remove:
        await session.execute(
            delete(SysUserRole).where(SysUserRole.user_id == user.id, SysUserRole.role_id.in_(remove))
        )
        stats.bump("sys_user_role", "deleted", len(remove))
    if role.id not in current:
        session.add(SysUserRole(user_id=user.id, role_id=role.id))
        stats.bump("sys_user_role", "inserted")
    else:
        stats.bump("sys_user_role", "unchanged")
    if remove or role.id not in current:
        stats.affected_users.add(user.id)
    await session.flush()


async def seed_users(session: AsyncSession, stats: Stats) -> None:
    roles = {r.code: r for r in (await session.scalars(select(SysRole))).all()}
    employees: dict[str, SysUser] = {}
    for e in EMPLOYEES:
        user = await _upsert_user(
            session,
            stats,
            {
                "username": e["username"],
                "user_type": "EMPLOYEE",
                "employee_role": e["employee_role"],
                "customer_level": None,
                "status": e.get("status", "正常"),
                "real_name": e["real_name"],
            },
        )
        await _bind_exactly(session, stats, user, roles[EMPLOYEE_ROLE_TO_CODE[e["employee_role"]].value])
        employees[e["username"]] = user

    for c in CUSTOMERS:
        user = await _upsert_user(
            session,
            stats,
            {**c["user"], "user_type": "CUSTOMER", "employee_role": None, "status": "正常", "close_time": None},
        )
        await _bind_exactly(session, stats, user, roles[RoleCode.CUSTOMER.value])
        advisor, manager = employees[c["advisor"]], employees[c["manager"]]
        # 写引用列前确认类型（表设计第二节"写入校验"）
        assert advisor.employee_role == "理财顾问" and manager.employee_role == "客户经理"
        await _upsert(
            session,
            stats,
            FinCustomerProfile,
            {"customer_id": user.id},
            {"advisor_id": advisor.id, "manager_id": manager.id, **c["profile"]},
        )


async def seed_all(session: AsyncSession) -> Stats:
    stats = await seed_rbac(session)
    await seed_users(session, stats)
    return stats


async def _affected_user_ids(session: AsyncSession, stats: Stats) -> set[int]:
    ids = set(stats.affected_users)
    if stats.affected_roles:
        rows = await session.scalars(select(SysUserRole.user_id).where(SysUserRole.role_id.in_(stats.affected_roles)))
        ids.update(rows)
    return ids


async def main() -> int:
    from app.core.database import close_redis, dispose_engines, get_sessionmaker
    from app.core.security import perm_cache

    try:
        async with get_sessionmaker()() as session:
            async with session.begin():
                stats = await seed_all(session)
                invalidate = await _affected_user_ids(session, stats)
        if invalidate:
            await perm_cache.invalidate(invalidate)
        for table, c in stats.counts.items():
            print(
                f"{table:22s} 新增 {c['inserted']:3d}  更新 {c['updated']:3d}  "
                f"删除 {c['deleted']:3d}  未变 {c['unchanged']:3d}"
            )
        print("种子数据有变化，已提交。" if stats.changed else "种子数据与库中一致，没有任何改动。")
        return 0
    finally:
        await dispose_engines()
        await close_redis()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
