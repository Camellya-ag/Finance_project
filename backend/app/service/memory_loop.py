"""记忆闭环（FR-701/704 的生产链路接入，OQ-52）。

背景：记忆体系的计算与存储早已完成——画像 API 里手工带 dialogue_text 可走
extract_tags → validate_unit → merge_tags → memory_units 落库；confidence.rerank 实现了
场景重排但运行时没有消费者。本模块把两端接入客服/投顾对话链路：

读侧（召回注入）：
- recall_memories(db, customer_id, scene)：取画像 memory_units 里 active 的单元，
  经 confidence.rerank 按场景重排，取前 MEMORY_TOP_K 条，格式化成注入提示词的文本块。
- 注入在 customer_graph / advisor_graph 的生成提示词里，作为独立的"客户长期记忆"分节，
  与参考资料、持仓事实分开，LLM 只可参考不可编造。
- 任何一步失败（DB 异常、无画像、无记忆）都降级为空文本，绝不阻断对话。
- recall_count 刷新：被采用单元的 recall_count+1、last_recall_time 写回（乐观锁），
  失败只记日志——计数是辅助信息。

写侧（自动抽取）：
- extract_and_merge(customer_id, dialogue_text)：复用画像 API 同一条管线
  （extract_tags → merge_tags，校验在 merge_tags 内部），按画像 API 的乐观锁模式写回，
  重试耗尽则放弃本轮（记日志），下轮对话会再抽——记忆是尽力而为的增强，不允许反向影响对话。
- 触发编排在骨架 base_graph 里（只对声明 memory_extraction 的 Agent 生效），
  归属口径（OQ-52）：按"被咨询客户"归档——客户本人会话与员工代查会话都写入
  被咨询客户的画像；由抽取提示词的"没有可抽取内容输出空"兜底防垃圾单元。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.mask import mask_text
from app.model.entities import FinCustomerProfile
from app.service.confidence import rerank
from app.service.profile import cache_delete
from app.service.profile_tags import (
    active_confidence_average,
    extract_tags,
    merge_conflict_log,
    merge_tags,
)

logger = logging.getLogger("app.memory_loop")

# 注入提示词的记忆条数与单条长度上限（OQ-52）：控量防止挤占上下文预算
MEMORY_TOP_K = 5
MEMORY_CONTENT_CHARS = 120
_EXTRACTION_INPUT_CHARS = 1800  # 送入抽取的上文总长度上限
_MERGE_RETRIES = 3

NO_MEMORY = ""


# ---------------------------------------------------------------------------
# 读侧：召回 + 场景重排 + 格式化
# ---------------------------------------------------------------------------
async def _load_profile(db: AsyncSession, customer_id: int) -> FinCustomerProfile | None:
    return (
        await db.scalars(
            select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id)
        )
    ).first()


def format_memory_block(units: list[dict[str, Any]]) -> str:
    """把重排后的记忆单元格式化成提示词分节文本；空列表返回空串。"""
    lines = []
    for u in units[:MEMORY_TOP_K]:
        content = str(u.get("content") or "").strip()
        if len(content) > MEMORY_CONTENT_CHARS:
            content = content[:MEMORY_CONTENT_CHARS] + "…"
        if content:
            lines.append(f"- {u.get('tag', '?')}：{content}")
    return "\n".join(lines)


async def recall_memories(
    db: AsyncSession,
    customer_id: int | None,
    scene: str,
    *,
    top_k: int = MEMORY_TOP_K,
) -> tuple[str, list[dict[str, Any]]]:
    """召回客户长期记忆并按场景重排。返回 (注入文本块, 采用的重排后单元列表)。

    降级口径：customer_id 为空、无画像、无 active 单元时返回空文本与空列表；
    异常不在此处捕获——调用方（图节点）负责 try/except 降级，保持单一职责。
    """
    if customer_id is None:
        return NO_MEMORY, []
    profile = await _load_profile(db, customer_id)
    if profile is None:
        return NO_MEMORY, []
    actives = [u for u in (profile.memory_units or []) if isinstance(u, dict) and u.get("status") == "active"]
    if not actives:
        return NO_MEMORY, []
    ranked = rerank(actives, scene)
    adopted = ranked[:top_k]
    return format_memory_block(adopted), adopted


async def touch_recall_counts(db: AsyncSession, customer_id: int, adopted: list[dict[str, Any]]) -> None:
    """被采用单元的 recall_count +1、last_recall_time 刷新。尽力而为：失败只记日志。

    与抽取并发时靠乐观锁版本条件保证不互相覆盖——失败方放弃，计数少记一次可以接受。
    """
    if not adopted:
        return
    try:
        ids = {u.get("id") for u in adopted}
        now_iso = datetime.now(UTC).astimezone().isoformat(timespec="seconds")
        for _attempt in range(_MERGE_RETRIES):
            profile = (
                await db.scalars(
                    select(FinCustomerProfile)
                    .where(FinCustomerProfile.customer_id == customer_id)
                    .execution_options(populate_existing=True)
                )
            ).first()
            if profile is None:
                return
            units = [dict(u) for u in (profile.memory_units or [])]
            changed = False
            for u in units:
                if u.get("id") in ids:
                    u["recall_count"] = int(u.get("recall_count", 0)) + 1
                    u["last_recall_time"] = now_iso
                    changed = True
            if not changed:
                return
            version = int(profile.profile_version)
            stmt = (
                update(FinCustomerProfile)
                .where(FinCustomerProfile.id == profile.id, FinCustomerProfile.profile_version == version)
                .values(profile_version=version + 1, memory_units=units)
            )
            result = await db.execute(stmt)
            if result.rowcount == 1:
                await db.commit()
                return
            await db.rollback()
        logger.info("记忆召回计数写回放弃（版本冲突）: customer_id=%s", customer_id)
    except Exception:  # noqa: BLE001 - 计数是辅助信息，任何失败都不影响对话
        logger.warning("记忆召回计数写回失败: customer_id=%s", customer_id, exc_info=True)
        try:
            await db.rollback()
        except Exception as rb_exc:  # noqa: BLE001
            logger.debug("记忆召回计数失败的会话回滚也失败: %s", type(rb_exc).__name__)


# ---------------------------------------------------------------------------
# 写侧：自动抽取 + 合并落库
# ---------------------------------------------------------------------------
def build_dialogue_text(history: list[dict[str, Any]], user_message: str, assistant_text: str) -> str:
    """拼装送入抽取的对话文本：最近几轮上文 + 本轮问答，整体限长。

    history 是短期记忆里的消息（写入前已脱敏），本轮消息由调用方脱敏后传入。
    assistant_text 保留参数位但默认不拼入正文：记忆抽取的对象是"客户自述"，
    助手自己生成的话（分析结论、建议话术）不是客户的偏好证据，拼进去会把系统输出
    当成客户自述落库（OQ-52 修正）。保留参数是为了调用方签名稳定。
    """
    parts: list[str] = []
    for m in history[-6:]:
        role = "客户" if m.get("role") == "user" else "客服"
        content = str(m.get("content") or "").strip()
        # 上文里的助手消息同样不采用：理由同上，只留客户侧发言
        if content and m.get("role") == "user":
            parts.append(f"{role}：{content}")
    parts.append(f"客户：{user_message.strip()}")
    text = "\n".join(parts)
    if len(text) > _EXTRACTION_INPUT_CHARS:
        text = text[-_EXTRACTION_INPUT_CHARS:]
    return text


async def _names_in_text(db: AsyncSession, text: str) -> list[str]:
    """文本里出现的客户姓名（与投顾 advisor_graph.customer_names 同一思路：
    数据库反查，命中才换占位符，避免误伤同名普通词）。"""
    from sqlalchemy import func, select

    from app.model.entities import SysUser

    stmt = (
        select(SysUser.real_name)
        .where(SysUser.user_type == "CUSTOMER", func.locate(SysUser.real_name, text) > 0)
        .distinct()
        .limit(50)
    )
    return sorted({n for n in (await db.scalars(stmt)).all() if n and len(n) >= 2})


async def extract_and_merge(
    db: AsyncSession, customer_id: int, dialogue_text: str, _mask_names: bool = False
) -> dict[str, Any]:
    """从对话文本抽取标签并合并进画像 memory_units。返回 {extracted, applied, rejected} 计数。

    管线与画像 API 完全一致（extract_tags → merge_tags，六维校验在 merge_tags 内部）；
    乐观锁模式照 update_profile：版本冲突重读重试，耗尽放弃本轮（dropped 标记）。
    画像不存在时不创建（画像是顾问建档的产物，对话不自动建档）。
    _mask_names：送 LLM 前把文本里出现的客户姓名换成占位符（OQ-52）；画像 API 的
    手工 dialogue_text 沿用原口径不传，生产自动抽取链路必传。
    """
    extract_kw: dict[str, Any] = {}
    if _mask_names:
        from app.core.mask import PlaceholderMasker

        names = await _names_in_text(db, dialogue_text)
        if names:
            extract_kw = {"masker": PlaceholderMasker(), "customer_names": names}
    extracted = await extract_tags(dialogue_text, **extract_kw)
    if not extracted:
        return {"extracted": 0, "applied": 0, "rejected": 0}
    incoming = [
        {
            "tag": t.tag,
            "content": t.value,
            "source": t.source,
            "evidence": t.evidence,
            "info_type": t.info_type,
        }
        for t in extracted
    ]
    extracted_detail = [
        {"tag": t.tag, "content": t.value, "evidence": t.evidence[:80]} for t in extracted
    ]
    for _attempt in range(_MERGE_RETRIES):
        profile = (
            await db.scalars(
                select(FinCustomerProfile)
                .where(FinCustomerProfile.customer_id == customer_id)
                .execution_options(populate_existing=True)
            )
        ).first()
        if profile is None:
            return {"extracted": len(extracted), "applied": 0, "rejected": 0, "dropped": "no_profile"}

        merged = merge_tags(list(profile.memory_units or []), incoming)
        memory_units = merged.memory_units
        tag_conflicts = merge_conflict_log(profile.tag_conflicts or [], merged.conflicts_added)
        confidence = active_confidence_average(memory_units)
        version = int(profile.profile_version)
        stmt = (
            update(FinCustomerProfile)
            .where(FinCustomerProfile.id == profile.id, FinCustomerProfile.profile_version == version)
            .values(
                profile_version=version + 1,
                memory_units=memory_units,
                tag_conflicts=tag_conflicts,
                confidence_score=confidence,
            )
        )
        result = await db.execute(stmt)
        if result.rowcount == 1:
            await db.commit()
            await cache_delete(customer_id)
            return {
                "extracted": len(extracted),
                "applied": len(merged.applied),
                "rejected": len(merged.rejected),
                "extracted_detail": extracted_detail,
                "applied_detail": merged.applied,
            }
        await db.rollback()
    logger.warning("记忆自动抽取写回放弃（版本冲突耗尽重试）: customer_id=%s", customer_id)
    return {"extracted": len(extracted), "applied": 0, "rejected": 0, "dropped": "version_conflict"}


async def run_extraction_pass(
    *,
    customer_id: int,
    user_message: str,
    assistant_text: str,
    history: list[dict[str, Any]],
    trace_id: str | None = None,
) -> None:
    """后台抽取入口：自己开独立会话，全程异常吞掉（记日志），绝不反向影响对话。

    送入抽取的文本先过 mask_text 兜底（短期记忆里的上文写入前已脱敏，
    本轮用户原文在这里脱敏）；送外部 LLM 前姓名换占位符（OQ-52 补齐：
    抽取链路与对话主链路同一口径，文本里出现的客户姓名都换成 <CUST_n>，
    返回内容里的占位符由客户端还原，落库的摘录保持可读）。
    """
    from app.core.database import get_sessionmaker

    try:
        masked_user = mask_text(user_message) or ""
        masked_reply = mask_text(assistant_text) or ""
        dialogue = build_dialogue_text(history, masked_user, masked_reply)
        async with get_sessionmaker()() as db:
            outcome = await extract_and_merge(db, customer_id, dialogue, _mask_names=True)
            if outcome.get("applied"):
                logger.info(
                    "记忆自动抽取写入: customer_id=%s extracted=%s applied=%s",
                    customer_id, outcome["extracted"], outcome["applied"],
                )
            else:
                logger.info(
                    "记忆自动抽取无写入: customer_id=%s outcome=%s",
                    customer_id, outcome,
                )
        if trace_id:
            await _append_extraction_span(trace_id, outcome)
        if outcome.get("applied"):
            await _mirror_long_term(customer_id)
    except Exception:  # noqa: BLE001 - 记忆是增强信息，失败不允许影响对话
        logger.warning("记忆自动抽取失败: customer_id=%s", customer_id, exc_info=True)


async def _mirror_long_term(customer_id: int) -> None:
    """抽取写库成功后把该客户的记忆单元镜像到 Milvus / Neo4j / MinIO（FR-701 长期层）。

    单独开一次只读会话取最新单元；镜像本身 best-effort，失败只记日志，不影响对话和画像。
    """
    from app.core.database import get_sessionmaker
    from app.service.memory_long_term import mirror_memory_units

    try:
        async with get_sessionmaker()() as db:
            profile = (
                await db.scalars(
                    select(FinCustomerProfile).where(FinCustomerProfile.customer_id == customer_id)
                )
            ).first()
            units = list(profile.memory_units or []) if profile else []
        result = await mirror_memory_units(customer_id, units)
        logger.info("长期记忆镜像: customer_id=%s result=%s", customer_id, result)
    except Exception:  # noqa: BLE001 - 长期层是增强存储，失败不阻断
        logger.warning("长期记忆镜像失败: customer_id=%s", customer_id, exc_info=True)


_TRACE_EVIDENCE_CHARS = 40


async def _append_extraction_span(trace_id: str, outcome: dict[str, Any]) -> None:
    """把本轮记忆抽取结果补写进调用链路（OQ-55）：抽取是异步的，主链路保存时还没跑完，
    采用事后补写而不是让用户等待。只放摘要：标签、内容、证据截断，不含原文大段。"""
    try:
        from app.ai.tracing import append_span_to_trace

        detail = outcome.get("extracted_detail") or []
        applied = outcome.get("applied_detail") or []
        items = []
        for d in detail[:5]:
            evidence = str(d.get("evidence") or "")
            if len(evidence) > _TRACE_EVIDENCE_CHARS:
                evidence = evidence[:_TRACE_EVIDENCE_CHARS] + "…"
            items.append(f"{d.get('tag')}={d.get('content')}（{evidence}）")
        attrs: dict[str, Any] = {
            "extracted": outcome.get("extracted", 0),
            "applied": outcome.get("applied", 0),
            "rejected": outcome.get("rejected", 0),
        }
        if items:
            attrs["extracted_items"] = items
        if outcome.get("dropped"):
            attrs["dropped"] = outcome["dropped"]
        elif not detail:
            attrs["note"] = "本轮未抽取到新记忆"
        elif not applied:
            attrs["note"] = "抽取内容未写入（校验拒绝或证据合并）"
        await append_span_to_trace(trace_id, "记忆抽取结果", "memory", attrs)
    except Exception as exc:  # noqa: BLE001 - 补写是增强展示，失败只记日志
        logger.warning("记忆抽取链路补写失败: %s", type(exc).__name__)
