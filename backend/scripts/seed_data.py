"""种子数据（表设计第十节）：员工、6 个内置角色、权限码与初始授权、用户角色绑定、
32 位客户（样例 7、边界 9、普通 16）与画像、风评答卷、50 个产品、
持仓与近 90 天流水（后两项见 seed_trading.py，由 seed_all 一并写入）。

用法（在 backend/ 下）：
    .venv/Scripts/python.exe scripts/seed_data.py

- 用应用账号 app_rw 连接（只需 SELECT / INSERT / UPDATE，以及两张 RBAC 关联表的 DELETE）。
- 幂等：按唯一键（username、role.code、permission.code、customer_id）比对后只写有变化的列；
  第二次运行不改任何行。口令哈希只有在现有哈希验不过 Test@1234 时才重算。
- 恢复语义：内置角色的授权、种子用户的角色绑定恢复成本文件与 permissions.yaml 的初始状态
  （演示前改过授权时用它恢复，API 2.13）。多出来的关联行会被删除。
- 全部是合成数据：证件号校验位正确、手机号格式正确，但都是虚构的。
- 持仓与流水的生成规则见 scripts/seed_trading.py。
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from datetime import date, timedelta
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
    FinRiskAssessment,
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
    # 内部员工（经营分析，OQ-38）：只能用数据分析查汇总统计
    {"username": "analyst_zhao", "real_name": "赵思远", "employee_role": "内部员工"},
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


def birth_for_age(age: int, today: date) -> date:
    """按运行种子当天倒推出生日期，保证实足年龄正好是 age（FR-205 边界客户，表设计第十节）。

    取"今天减 age 年"的生日：今天生日刚好满 age 岁。2 月 29 日倒推到非闰年取 2 月 28 日。
    """
    try:
        return today.replace(year=today.year - age)
    except ValueError:  # 2 月 29 日
        return today.replace(year=today.year - age, month=2, day=28)


def minus_one_year(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return day.replace(year=day.year - 1, month=2, day=28)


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
# 边界客户（表设计第十节，FR-205、FR-808）：年龄、无收入资产、风评过期、无画像。
# 出生日期按运行种子当天倒推（保证年龄一直正确）；过期客户的风评日期也按当天计算，
# 所以这些客户的行在跨天重跑时会被更新（uptodate 针对同一天的重跑成立）。
# ---------------------------------------------------------------------------
def boundary_customers(today: date) -> list[dict[str, Any]]:
    yesterday = today - timedelta(days=1)
    return [
        # 年龄熔断边界：17 岁（<18，需人工审核）、18 岁（正常）、80 岁（正常）、81 岁（>80，需人工审核）
        _customer(
            "bound_age17", "边十七", "男", birth_for_age(17, today), "普通", 8, "13911010017", "6222020000000083307",
            date(2025, 6, 1), "advisor_li", "manager_sun", "C2", 30,
            need_manual_review=1,
            investment_experience="0-1年", occupation="高中学生", annual_income_range="10万以下",
            annual_income=Decimal("0.00"), total_assets=Decimal("20000.00"),
        ),
        _customer(
            "bound_age18", "边十八", "女", birth_for_age(18, today), "普通", 9, "13911010018", "6222020000000096650",
            date(2025, 6, 1), "advisor_zhou", "manager_wu", "C2", 30,
            investment_experience="0-1年", occupation="公司职员", annual_income_range="10万以下",
            annual_income=Decimal("60000.00"), total_assets=Decimal("30000.00"),
        ),
        _customer(
            "bound_age80", "边八十", "男", birth_for_age(80, today), "普通", 10, "13911010080", "6222020000000109914",
            date(2015, 3, 1), "advisor_li", "manager_wu", "C1", 12,
            investment_experience="5-10年", occupation="退休工人", annual_income_range="10万以下",
            annual_income=Decimal("60000.00"), total_assets=Decimal("500000.00"),
        ),
        _customer(
            "bound_age81", "边八一", "女", birth_for_age(81, today), "普通", 11, "13911010081", "6222020000000113201",
            date(2015, 3, 1), "advisor_zhou", "manager_sun", "C1", 12,
            need_manual_review=1,
            investment_experience="5-10年", occupation="退休教师", annual_income_range="10万以下",
            annual_income=Decimal("70000.00"), total_assets=Decimal("600000.00"),
        ),
        # 无收入且资产边界：9,999 元触发 FM-02（仅 R1–R2），10,000 元不触发（FR-205）
        _customer(
            "bound_poor9999", "边九九", "男", date(1990, 6, 15), "普通", 12, "13911019999", "6222020000000126645",
            date(2023, 1, 10), "advisor_li", "manager_wu", "C2", 35,
            investment_experience="0-1年", occupation="无固定职业", annual_income_range="10万以下",
            annual_income=Decimal("0.00"), total_assets=Decimal("9999.00"),
        ),
        _customer(
            "bound_poor10000", "边一万", "女", date(1990, 6, 15), "普通", 13, "13911010000", "6222020000000139988",
            date(2023, 1, 10), "advisor_zhou", "manager_sun", "C2", 35,
            investment_experience="0-1年", occupation="无固定职业", annual_income_range="10万以下",
            annual_income=Decimal("0.00"), total_assets=Decimal("10000.00"),
        ),
        # 风评有效期边界：昨天到期（过期，FR-205）、今天到期（仍有效）
        _customer(
            "bound_expired_y", "边昨期", "男", date(1985, 4, 20), "普通", 14, "13911020001", "6222020000000143256",
            date(2020, 5, 15), "advisor_li", "manager_sun", "C2", 35,
            investment_experience="3-5年", occupation="公司职员", annual_income_range="10-20万",
            annual_income=Decimal("150000.00"), total_assets=Decimal("200000.00"),
            assessment_valid_until=yesterday,
        ),
        _customer(
            "bound_expired_t", "边今期", "女", date(1985, 4, 20), "普通", 15, "13911020002", "6222020000000156699",
            date(2020, 5, 15), "advisor_zhou", "manager_wu", "C2", 35,
            investment_experience="3-5年", occupation="公司职员", annual_income_range="10-20万",
            annual_income=Decimal("160000.00"), total_assets=Decimal("220000.00"),
            assessment_valid_until=today,
        ),
        # 空画像客户（FR-808）：有用户、有归属，但没有画像行
        {
            "user": {
                "username": "bound_noprofile",
                "real_name": "边无像",
                "gender": "男",
                "birth_date": date(1992, 9, 9),
                "customer_level": "普通",
                "id_card": fake_id_card("310104", date(1992, 9, 9), 16, True),
                "phone": "13911020003",
                "bank_card": "6222020000000169023",
                "open_date": date(2026, 11, 20),
            },
            "advisor": "advisor_li",
            "manager": "manager_wu",
            "profile": None,
        },
    ]



# ---------------------------------------------------------------------------
# 普通客户 16 位（表设计第十节）：撑起 NL2SQL 统计与图谱规模。
# 等级 C1×3、C2×4、C3×4、C4×3、C5×2；服务等级、资产、归属均匀分布（4 种顾问 × 经理组合各 4 位）。
# 证件号校验位正确，手机号、银行卡号都是虚构的。出生日期、开户日期固定，不随运行日期变化。
# ---------------------------------------------------------------------------
_AD_MG = (
    ("advisor_li", "manager_sun"),
    ("advisor_zhou", "manager_sun"),
    ("advisor_li", "manager_wu"),
    ("advisor_zhou", "manager_wu"),
)
# (用户名, 姓名, 性别, 出生, 服务等级, 等级代码, 问卷分, 资产, 年收入, 收入区间, 投资经验, 职业, 开户日期)
_ORDINARY_ROWS: tuple[tuple[Any, ...], ...] = (
    ("cust_liufang", "刘芳", "女", date(1971, 2, 11), "普通", "C1", 12,
        "380000", "80000", "10万以下", "3-5年", "小学教师", date(2016, 3, 8)),
    ("cust_zhangjh", "张建华", "男", date(1966, 7, 3), "金卡", "C1", 19,
        "850000", "120000", "10-20万", "5-10年", "退休干部", date(2012, 9, 20)),
    ("cust_zhaomin", "赵敏", "女", date(1993, 9, 27), "普通", "C1", 8,
        "60000", "72000", "10万以下", "0-1年", "护士", date(2024, 4, 15)),
    ("cust_sunlei", "孙磊", "男", date(1988, 4, 18), "普通", "C2", 28,
        "260000", "180000", "10-20万", "1-3年", "销售经理", date(2021, 6, 1)),
    ("cust_zhouting", "周婷", "女", date(1991, 12, 5), "金卡", "C2", 36,
        "520000", "240000", "20-50万", "3-5年", "会计", date(2019, 11, 12)),
    ("cust_wuqiang", "吴强", "男", date(1979, 6, 22), "白金", "C2", 33,
        "1500000", "350000", "20-50万", "5-10年", "个体工商户", date(2014, 5, 6)),
    ("cust_zhengya", "郑雅", "女", date(1996, 1, 30), "普通", "C2", 25,
        "95000", "110000", "10-20万", "1-3年", "平面设计师", date(2023, 2, 20)),
    ("cust_majun", "马俊", "男", date(1983, 10, 9), "金卡", "C3", 45,
        "980000", "400000", "20-50万", "5-10年", "软件工程师", date(2018, 8, 30)),
    ("cust_fenglin", "冯琳", "女", date(1976, 3, 14), "白金", "C3", 58,
        "3200000", "900000", "50-100万", "10年以上", "执业律师", date(2011, 1, 17)),
    ("cust_xuchen", "许晨", "男", date(1990, 8, 8), "普通", "C3", 50,
        "720000", "320000", "20-50万", "3-5年", "产品经理", date(2020, 7, 9)),
    ("cust_caojing", "曹静", "女", date(1982, 11, 25), "金卡", "C3", 42,
        "1800000", "600000", "50-100万", "5-10年", "高校教师", date(2017, 10, 23)),
    ("cust_hanyu", "韩宇", "男", date(1987, 5, 2), "白金", "C4", 68,
        "2600000", "800000", "50-100万", "5-10年", "投资研究员", date(2016, 12, 5)),
    ("cust_dengwei", "邓薇", "女", date(1974, 9, 16), "私行", "C4", 74,
        "8500000", "2200000", "200万以上", "10年以上", "企业高管", date(2009, 4, 28)),
    ("cust_penghao", "彭浩", "男", date(1992, 2, 20), "普通", "C4", 63,
        "1100000", "500000", "50-100万", "3-5年", "游戏策划", date(2021, 9, 14)),
    ("cust_jiangtao", "蒋涛", "男", date(1981, 7, 7), "白金", "C5", 85,
        "5000000", "1200000", "200万以上", "10年以上", "连锁餐饮老板", date(2013, 6, 19)),
    ("cust_yuanmei", "袁梅", "女", date(1968, 5, 29), "私行", "C5", 91,
        "12000000", "2600000", "200万以上", "10年以上", "民营企业主", date(2007, 3, 12)),
)
_REGIONS = ("110105", "310104", "440305", "330106", "510104")
_PHONE_PREFIX = ("138", "139", "150", "158", "186", "136", "177", "189")


def _ordinary_customers() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, row in enumerate(_ORDINARY_ROWS):
        username, name, gender, birth, svc, code, score, assets, income, income_range, exp, job, opened = row
        seq = 17 + i
        advisor, manager = _AD_MG[i % 4]
        c = _customer(
            username, name, gender, birth, svc, seq,
            f"{_PHONE_PREFIX[i % len(_PHONE_PREFIX)]}{(seq * 7919) % 10**8:08d}",
            f"622202{(seq * 104729) % 10**13:013d}",
            opened, advisor, manager, code, score,
            investment_experience=exp, occupation=job, annual_income_range=income_range,
            annual_income=Decimal(income), total_assets=Decimal(assets),
        )
        c["user"]["id_card"] = fake_id_card(_REGIONS[i % len(_REGIONS)], birth, seq, gender == "男")
        out.append(c)
    return out


ORDINARY_CUSTOMERS: list[dict[str, Any]] = _ordinary_customers()


def all_customers(today: date) -> list[dict[str, Any]]:
    """样例 7 + 边界 9 + 普通 16，共 32 位客户。"""
    return CUSTOMERS + boundary_customers(today) + ORDINARY_CUSTOMERS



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
# RBAC：6 个内置角色、权限码、内置角色的授权
# ---------------------------------------------------------------------------
async def seed_rbac(session: AsyncSession, stats: Stats | None = None) -> Stats:
    stats = stats or Stats()
    roles_cfg, perms_cfg = load_permission_config()
    builtin_codes = {c.value for c in RoleCode}
    if {r["code"] for r in roles_cfg} != builtin_codes:
        raise ValueError("permissions.yaml 的 roles 必须正好是 RoleCode 里的内置角色")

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


async def seed_users(session: AsyncSession, stats: Stats, today: date | None = None) -> dict[str, SysUser]:
    today = today or date.today()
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

    # 常规风评日期（样例客户与多数边界客户）：评估日 = 今天 - 90 天，有效期 +1 年，必然晚于今天
    default_valid_until = (today - timedelta(days=90)).replace(year=(today - timedelta(days=90)).year + 1)

    users: dict[str, SysUser] = dict(employees)
    for c in all_customers(today):
        user = await _upsert_user(
            session,
            stats,
            {**c["user"], "user_type": "CUSTOMER", "employee_role": None, "status": "正常", "close_time": None},
        )
        await _bind_exactly(session, stats, user, roles[RoleCode.CUSTOMER.value])
        users[c["user"]["username"]] = user
        if c["profile"] is None:
            continue  # 空画像客户（FR-808）：不写画像行
        advisor, manager = employees[c["advisor"]], employees[c["manager"]]
        # 写引用列前确认类型（表设计第二节"写入校验"）
        assert advisor.employee_role == "理财顾问" and manager.employee_role == "客户经理"
        profile = dict(c["profile"])
        profile["assessment_valid_until"] = profile.get("assessment_valid_until") or default_valid_until
        if profile["assessment_valid_until"] == date(2027, 9, 30):  # _customer 的占位默认值
            profile["assessment_valid_until"] = default_valid_until
        await _upsert(
            session,
            stats,
            FinCustomerProfile,
            {"customer_id": user.id},
            {"advisor_id": advisor.id, "manager_id": manager.id, **profile},
        )
    return users


# ---------------------------------------------------------------------------
# 风评答卷与记录（D3，表设计第十节）：每位有画像的客户一条 fin_risk_assessment，
# 16 题答卷由问卷分值反解（answers_for_total），总分落在 OQ-24 指定的等级分档内。
# assessor_type=AI评估、operator_id 为空（客户自评口径）。
# ---------------------------------------------------------------------------
async def seed_assessments(
    session: AsyncSession, stats: Stats, users: dict[str, SysUser], today: date | None = None
) -> None:
    from app.model.enums import CUSTOMER_RISK_NAMES, questionnaire_level
    from app.service.assessment import answers_for_total, load_questionnaire

    today = today or date.today()
    version = load_questionnaire()["version"]
    default_assessment_date = today - timedelta(days=90)

    for c in all_customers(today):
        if c["profile"] is None:
            continue
        username = c["user"]["username"]
        user = users[username]
        valid_until = c["profile"]["assessment_valid_until"]
        if valid_until == date(2027, 9, 30):  # _customer 的占位默认值：与 seed_users 同一口径
            valid_until = default_assessment_date.replace(year=default_assessment_date.year + 1)
        assessment_date = minus_one_year(valid_until)  # valid_until = 评估日 + 1 年（表设计 3.6）
        total_score = int(c["profile"]["risk_score"])
        level_code = questionnaire_level(total_score)
        await _upsert(
            session,
            stats,
            FinRiskAssessment,
            {"request_id": f"seed-{username}-v1"},
            {
                "customer_id": user.id,
                "assessment_date": assessment_date,
                "questionnaire_version": version,
                "total_score": total_score,
                "risk_level": CUSTOMER_RISK_NAMES[level_code],
                "risk_level_code": level_code,
                "answers": answers_for_total(total_score),
                "assessor_type": "AI评估",
                "operator_id": None,
                "valid_until": valid_until,
            },
        )


async def seed_all(session: AsyncSession) -> Stats:
    today = date.today()
    from scripts.seed_products import seed_products
    from scripts.seed_trading import seed_trading

    stats = await seed_rbac(session)
    users = await seed_users(session, stats, today)
    await seed_assessments(session, stats, users, today)
    for kind, n in (await seed_products(session)).items():  # 产品 50 个：持仓和流水都引用它
        stats.bump("fin_product", kind, n)
    await seed_trading(session, stats, users, today)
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
