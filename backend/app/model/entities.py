"""业务库 wealth 的 15 张表（backend/sql/01_schema.sql 为准，ORM 只映射，不建表）。

- 不建物理外键，引用列只是普通列（表设计第二节）。
- 会话通过 is_deleted 软删除；其他业务删除通过状态表示，两张 RBAC 关联表可物理删除。
- create_time / update_time 由数据库默认值维护（DEFAULT CURRENT_TIMESTAMP / ON UPDATE），
  ORM 不写这两列，只在插入或更新后按需读回。
- 列类型与数据库一致性由 tests/test_entities_schema.py 对照 information_schema 自检。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DECIMAL, JSON, Computed, Date, DateTime, FetchedValue, String, Text, text
from sqlalchemy.dialects.mysql import BIGINT, CHAR, INTEGER, MEDIUMTEXT, TINYINT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# 主键和所有引用列：BIGINT UNSIGNED
UBigInt = BIGINT(unsigned=True)


class Base(DeclarativeBase):
    """声明基类。不自动附加任何列（基项目差异清单 Q2）。

    eager_defaults：INSERT/UPDATE 之后立即读回数据库默认值（status、create_time、update_time 等），
    否则这些属性处于过期状态，异步会话里访问会触发隐式 IO（MissingGreenlet）。
    """

    __mapper_args__ = {"eager_defaults": True}


class CreateTimeMixin:
    create_time: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=text("CURRENT_TIMESTAMP")
    )


class TimestampMixin(CreateTimeMixin):
    update_time: Mapped[datetime] = mapped_column(
        DateTime,
        nullable=False,
        server_default=text("CURRENT_TIMESTAMP"),
        server_onupdate=FetchedValue(),
    )


def _pk() -> Mapped[int]:
    return mapped_column(UBigInt, primary_key=True, autoincrement=True)


# ---------------------------------------------------------------------------
# 表1 sys_user
# ---------------------------------------------------------------------------
class SysUser(TimestampMixin, Base):
    __tablename__ = "sys_user"

    id: Mapped[int] = _pk()
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    user_type: Mapped[str] = mapped_column(String(16), nullable=False)
    employee_role: Mapped[str | None] = mapped_column(String(32))
    customer_level: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'正常'"))
    real_name: Mapped[str] = mapped_column(String(64), nullable=False)
    gender: Mapped[str | None] = mapped_column(String(4))
    birth_date: Mapped[date | None] = mapped_column(Date)
    id_card: Mapped[str | None] = mapped_column(String(18))
    phone: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(128))
    address: Mapped[str | None] = mapped_column(String(255))
    bank_card: Mapped[str | None] = mapped_column(String(32))
    open_date: Mapped[date | None] = mapped_column(Date)
    close_time: Mapped[datetime | None] = mapped_column(DateTime)
    last_login_time: Mapped[datetime | None] = mapped_column(DateTime)


# ---------------------------------------------------------------------------
# 表2 fin_customer_profile
# ---------------------------------------------------------------------------
class FinCustomerProfile(TimestampMixin, Base):
    __tablename__ = "fin_customer_profile"

    id: Mapped[int] = _pk()
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    advisor_id: Mapped[int | None] = mapped_column(UBigInt)
    manager_id: Mapped[int | None] = mapped_column(UBigInt)
    risk_level: Mapped[str | None] = mapped_column(String(16))
    risk_level_code: Mapped[str | None] = mapped_column(CHAR(2))
    risk_score: Mapped[int | None] = mapped_column(INTEGER)
    judge_score: Mapped[int | None] = mapped_column(INTEGER)
    judge_level_code: Mapped[str | None] = mapped_column(CHAR(2))
    need_manual_review: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("0"))
    assessment_valid_until: Mapped[date | None] = mapped_column(Date)
    investment_experience: Mapped[str | None] = mapped_column(String(16))
    occupation: Mapped[str | None] = mapped_column(String(64))
    annual_income_range: Mapped[str | None] = mapped_column(String(32))
    annual_income: Mapped[Decimal | None] = mapped_column(DECIMAL(18, 2))
    total_assets: Mapped[Decimal | None] = mapped_column(DECIMAL(18, 2))
    asset_allocation: Mapped[Any | None] = mapped_column(JSON)
    product_preference: Mapped[Any | None] = mapped_column(JSON)
    confidence_score: Mapped[Decimal | None] = mapped_column(DECIMAL(5, 2))
    professional_investor: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'否'"))
    is_pep: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("0"))
    identity_changed_at: Mapped[datetime | None] = mapped_column(DateTime)
    memory_units: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    tag_conflicts: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    profile_version: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("1"))


# ---------------------------------------------------------------------------
# 表3 fin_product
# ---------------------------------------------------------------------------
class FinProduct(TimestampMixin, Base):
    __tablename__ = "fin_product"

    id: Mapped[int] = _pk()
    product_code: Mapped[str] = mapped_column(String(32), nullable=False)
    product_name: Mapped[str] = mapped_column(String(128), nullable=False)
    product_type: Mapped[str] = mapped_column(String(32), nullable=False)
    risk_level: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    expected_return: Mapped[Decimal | None] = mapped_column(DECIMAL(7, 4))
    min_amount: Mapped[Decimal] = mapped_column(DECIMAL(16, 2), nullable=False, server_default=text("0"))
    term_days: Mapped[int] = mapped_column(INTEGER, nullable=False, server_default=text("0"))
    fund_manager: Mapped[str | None] = mapped_column(String(64))
    nav: Mapped[Decimal | None] = mapped_column(DECIMAL(12, 6))
    nav_date: Mapped[date | None] = mapped_column(Date)
    purchase_fee_rate: Mapped[Decimal] = mapped_column(DECIMAL(6, 4), nullable=False, server_default=text("0"))
    redeem_fee_rate: Mapped[Decimal] = mapped_column(DECIMAL(6, 4), nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'在售'"))


# ---------------------------------------------------------------------------
# 表4 fin_transaction
# ---------------------------------------------------------------------------
class FinTransaction(TimestampMixin, Base):
    __tablename__ = "fin_transaction"

    id: Mapped[int] = _pk()
    transaction_no: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(64))
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    product_id: Mapped[int | None] = mapped_column(UBigInt)
    transaction_type: Mapped[str] = mapped_column(String(16), nullable=False)
    direction: Mapped[str | None] = mapped_column(String(8))
    fund_channel: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'账户'"))
    amount: Mapped[Decimal | None] = mapped_column(DECIMAL(18, 2))
    shares: Mapped[Decimal | None] = mapped_column(DECIMAL(18, 4))
    nav: Mapped[Decimal | None] = mapped_column(DECIMAL(12, 6))
    fee: Mapped[Decimal] = mapped_column(DECIMAL(12, 2), nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'待确认'"))
    operator_id: Mapped[int | None] = mapped_column(UBigInt)
    counterparty_account: Mapped[str | None] = mapped_column(String(64))
    counterparty_name: Mapped[str | None] = mapped_column(String(128))
    counterparty_region: Mapped[str | None] = mapped_column(String(64))
    payer_name: Mapped[str | None] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'业务操作'"))
    trade_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    confirm_date: Mapped[date | None] = mapped_column(Date)
    confirm_time: Mapped[datetime | None] = mapped_column(DateTime)
    monitored_at: Mapped[datetime | None] = mapped_column(DateTime)


# ---------------------------------------------------------------------------
# 表5 fin_holdings
# ---------------------------------------------------------------------------
class FinHoldings(TimestampMixin, Base):
    __tablename__ = "fin_holdings"

    id: Mapped[int] = _pk()
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    product_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    shares: Mapped[Decimal] = mapped_column(DECIMAL(18, 4), nullable=False, server_default=text("0"))
    frozen_shares: Mapped[Decimal] = mapped_column(DECIMAL(18, 4), nullable=False, server_default=text("0"))
    cost_amount: Mapped[Decimal] = mapped_column(DECIMAL(18, 2), nullable=False, server_default=text("0"))
    current_value: Mapped[Decimal] = mapped_column(DECIMAL(18, 2), nullable=False, server_default=text("0"))
    profit_loss: Mapped[Decimal] = mapped_column(DECIMAL(18, 2), nullable=False, server_default=text("0"))
    profit_ratio: Mapped[Decimal] = mapped_column(DECIMAL(8, 4), nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'持有中'"))
    first_buy_time: Mapped[datetime | None] = mapped_column(DateTime)
    last_trade_time: Mapped[datetime | None] = mapped_column(DateTime)


# ---------------------------------------------------------------------------
# 表6 fin_risk_assessment（只有 create_time）
# ---------------------------------------------------------------------------
class FinRiskAssessment(CreateTimeMixin, Base):
    __tablename__ = "fin_risk_assessment"

    id: Mapped[int] = _pk()
    request_id: Mapped[str] = mapped_column(String(64), nullable=False)
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    assessment_date: Mapped[date] = mapped_column(Date, nullable=False)
    questionnaire_version: Mapped[str] = mapped_column(String(16), nullable=False)
    total_score: Mapped[int] = mapped_column(INTEGER, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    risk_level_code: Mapped[str] = mapped_column(CHAR(2), nullable=False)
    answers: Mapped[Any] = mapped_column(JSON, nullable=False)
    assessor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    operator_id: Mapped[int | None] = mapped_column(UBigInt)
    valid_until: Mapped[date] = mapped_column(Date, nullable=False)


# ---------------------------------------------------------------------------
# 表7 fin_risk_alert
# ---------------------------------------------------------------------------
class FinRiskAlert(TimestampMixin, Base):
    __tablename__ = "fin_risk_alert"

    id: Mapped[int] = _pk()
    alert_no: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    alert_source: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(32), nullable=False)
    alert_level: Mapped[str] = mapped_column(String(8), nullable=False)
    confidence: Mapped[Decimal] = mapped_column(DECIMAL(3, 2), nullable=False)
    trigger_rules: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    rule_version: Mapped[str | None] = mapped_column(String(32))
    trigger_detail: Mapped[str | None] = mapped_column(Text)
    history_hits: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    transaction_ids: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    session_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'未处理'"))
    report_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'未上报'"))
    handler_id: Mapped[int | None] = mapped_column(UBigInt)
    handle_result: Mapped[str | None] = mapped_column(Text)
    handle_time: Mapped[datetime | None] = mapped_column(DateTime)


# ---------------------------------------------------------------------------
# 表8 biz_work_order
# ---------------------------------------------------------------------------
class BizWorkOrder(TimestampMixin, Base):
    __tablename__ = "biz_work_order"

    id: Mapped[int] = _pk()
    work_order_no: Mapped[str] = mapped_column(String(64), nullable=False)
    order_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sub_type: Mapped[str | None] = mapped_column(String(32))
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    submitter_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    handler_id: Mapped[int | None] = mapped_column(UBigInt)
    reviewer_id: Mapped[int | None] = mapped_column(UBigInt)
    current_node: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'初审'"))
    priority: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'普通'"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'待处理'"))
    biz_content: Mapped[Any | None] = mapped_column(JSON)
    flow_log: Mapped[Any] = mapped_column(JSON, nullable=False, server_default=text("(JSON_ARRAY())"))
    alert_id: Mapped[int | None] = mapped_column(UBigInt)
    transaction_id: Mapped[int | None] = mapped_column(UBigInt)


# ---------------------------------------------------------------------------
# 表9 conversation_archive（只有 create_time）
# ---------------------------------------------------------------------------
class CustomerHandoff(TimestampMixin, Base):
    __tablename__ = "customer_handoff"

    id: Mapped[int] = _pk()
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    turn_no: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    requester_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    customer_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'待处理'"))


class ConversationArchive(CreateTimeMixin, Base):
    __tablename__ = "conversation_archive"

    id: Mapped[int] = _pk()
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    turn_no: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    agent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(UBigInt)
    intent: Mapped[str | None] = mapped_column(String(32))
    content: Mapped[str] = mapped_column(MEDIUMTEXT, nullable=False)
    tool_calls: Mapped[Any | None] = mapped_column(JSON)
    trace_id: Mapped[str | None] = mapped_column(String(64))


# ---------------------------------------------------------------------------
# conversation_session 会话级状态
# ---------------------------------------------------------------------------
class ConversationSession(TimestampMixin, Base):
    __tablename__ = "conversation_session"

    id: Mapped[int] = _pk()
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    agent_type: Mapped[str] = mapped_column(String(32), nullable=False)
    customer_id: Mapped[int | None] = mapped_column(UBigInt)
    title: Mapped[str] = mapped_column(String(100), nullable=False)
    is_deleted: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("0"))
    deleted_time: Mapped[datetime | None] = mapped_column(DateTime)
    last_message_time: Mapped[datetime] = mapped_column(DateTime, nullable=False)


# ---------------------------------------------------------------------------
# 表10 fin_knowledge_meta
# ---------------------------------------------------------------------------
class FinKnowledgeMeta(TimestampMixin, Base):
    __tablename__ = "fin_knowledge_meta"

    id: Mapped[int] = _pk()
    doc_key: Mapped[str] = mapped_column(String(64), nullable=False)
    knowledge_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_file: Mapped[str] = mapped_column(String(255), nullable=False)
    minio_path: Mapped[str] = mapped_column(String(512), nullable=False)
    milvus_collection: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'草稿'"))
    access_scope: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'公开'"))
    content: Mapped[str | None] = mapped_column(MEDIUMTEXT)
    content_hash: Mapped[str | None] = mapped_column(CHAR(64))
    chunk_count: Mapped[int] = mapped_column(INTEGER(unsigned=True), nullable=False, server_default=text("0"))
    embedding_model: Mapped[str | None] = mapped_column(String(64))
    uploaded_by: Mapped[int | None] = mapped_column(UBigInt)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime)
    # 派生列（STORED），由数据库计算，ORM 只读
    active_doc_key: Mapped[str | None] = mapped_column(
        String(64), Computed("CASE WHEN status = '有效' THEN doc_key END", persisted=True)
    )


# ---------------------------------------------------------------------------
# RBAC 4 张表（表设计 3.11）
# ---------------------------------------------------------------------------
class SysRole(TimestampMixin, Base):
    __tablename__ = "sys_role"

    id: Mapped[int] = _pk()
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    is_builtin: Mapped[int] = mapped_column(TINYINT(1), nullable=False, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'启用'"))
    remark: Mapped[str | None] = mapped_column(String(255))


class SysPermission(TimestampMixin, Base):
    __tablename__ = "sys_permission"

    id: Mapped[int] = _pk()
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    module: Mapped[str] = mapped_column(String(50), nullable=False)


class SysUserRole(CreateTimeMixin, Base):
    __tablename__ = "sys_user_role"

    id: Mapped[int] = _pk()
    user_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    role_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    granted_by: Mapped[int | None] = mapped_column(UBigInt)


class SysRolePermission(CreateTimeMixin, Base):
    __tablename__ = "sys_role_permission"

    id: Mapped[int] = _pk()
    role_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    permission_id: Mapped[int] = mapped_column(UBigInt, nullable=False)
    granted_by: Mapped[int | None] = mapped_column(UBigInt)


ALL_ENTITIES: tuple[type[Base], ...] = (
    SysUser,
    FinCustomerProfile,
    FinProduct,
    FinTransaction,
    FinHoldings,
    FinRiskAssessment,
    FinRiskAlert,
    BizWorkOrder,
    ConversationArchive,
    ConversationSession,
    FinKnowledgeMeta,
    SysRole,
    SysPermission,
    SysUserRole,
    SysRolePermission,
)
